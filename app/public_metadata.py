"""Public reception metadata derived from recorded evidence."""

import csv
import json
import math
import re
import sqlite3

from datetime import datetime, timedelta, timezone
from pathlib import Path

from skyfield.api import EarthSatellite, load, wgs84
from app.doppler import calculate_doppler_from_state
from app.public_export import matched_orbcomm_identity, public_orbcomm_telemetry


def parse_json(value):
    try:
        result = json.loads(value or "{}")
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def timestamp(value):
    result = datetime.fromisoformat(value)
    return (
        result.replace(tzinfo=timezone.utc)
        if result.tzinfo is None
        else result.astimezone(timezone.utc)
    )


def number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def compact(data):
    return {
        key: value
        for key, value in data.items()
        if value is not None and value != {}
    }


def satellite_identity_metadata(catalog, norad, name):
    """Return curated metadata only when identity matches."""
    record = catalog.get(str(norad))

    if not isinstance(record, dict):
        return {}

    def normalize(value):
        return re.sub(
            r"[^A-Z0-9]", "", str(value or "").upper()
        )

    aliases = {
        normalize(alias)
        for alias in record.get("aliases", [])
    }

    if not normalize(name) or normalize(name) not in aliases:
        return {}

    return compact({
        "type": record.get("type"),
        "operator": record.get("operator"),
        "metadata_sources": record.get("sources") or None,
    })


class PublicMetadata:

    def __init__(self, config_path):
        self.config = json.loads(
            Path(config_path).read_text()
        )
        self.root = Path(
            self.config["storage"]["satellites_dir"]
        )
        self.ts = load.timescale(builtin=True)

        location = self.config["location"]
        self.observer = wgs84.latlon(
            location["latitude"],
            location["longitude"],
            elevation_m=location["elevation_m"],
        )

        metadata_path = (
            Path(__file__).resolve().parents[1]
            / "config"
            / "satellite_metadata.json"
        )

        self.identity_catalog = {}

        if metadata_path.is_file():
            try:
                data = json.loads(metadata_path.read_text())

                if isinstance(data, dict):
                    self.identity_catalog = data

            except (OSError, ValueError):
                pass

        self.catalog = {}
        self.models = {}
        self.load_catalog()

    def load_catalog(self):
        def add(record, source):
            try:
                row = {
                    k.upper(): v
                    for k, v in record.items()
                }
                norad = int(row["NORAD_CAT_ID"])
                epoch = timestamp(row["EPOCH"])
                self.catalog.setdefault(
                    norad, []
                ).append((epoch, row, source))
            except (KeyError, ValueError, TypeError):
                return

        for path in self.root.glob("*.csv"):
            try:
                with path.open(
                    encoding="utf-8-sig"
                ) as stream:
                    for row in csv.DictReader(stream):
                        add(row, path.name)
            except (OSError, ValueError, csv.Error):
                continue

        path = self.root / "satnogs_orbital.json"

        if path.exists():
            for row in json.loads(path.read_text()):
                add(row, "SatNOGS")

    def pass_bearings(self, norad, arrival, departure):
        """Return predicted bearings at the recorded pass boundaries."""
        records = self.catalog.get(norad, ())
        if not records:
            return None
        midpoint = arrival + (departure - arrival) / 2
        epoch, row, source = min(
            records, key=lambda item: abs((midpoint - item[0]).total_seconds())
        )
        if abs((midpoint - epoch).total_seconds()) > 86400:
            return None
        try:
            key = (norad, epoch, source)
            if key not in self.models:
                omm = dict(row)
                omm["EPOCH"] = epoch.strftime("%Y-%m-%dT%H:%M:%S.%f")
                self.models[key] = EarthSatellite.from_omm(self.ts, omm)
            relative = self.models[key] - self.observer
            bearings = []
            for instant in (arrival, departure):
                position = relative.at(self.ts.from_datetime(instant))
                _, azimuth, _ = position.altaz()
                if position.message or not math.isfinite(azimuth.degrees):
                    return None
                bearings.append(round(azimuth.degrees, 2))
            return bearings
        except (ValueError, KeyError, TypeError, ArithmeticError):
            return None

    def orbital(self, norad, received, frequency):
        records = self.catalog.get(norad, [])

        if not records:
            return {}

        epoch, row, source = min(
            records,
            key=lambda item: abs(
                (received - item[0]).total_seconds()
            ),
        )

        satellite = compact({
            "cospar_id": row.get("OBJECT_ID"),
        })

        result = {"satellite": satellite}

        # Conservative age limit for historical estimates.
        age = abs((received - epoch).total_seconds())

        if age > 86400:
            return result

        try:
            key = (norad, epoch, source)

            if key not in self.models:
                omm = dict(row)
                omm["EPOCH"] = epoch.strftime(
                    "%Y-%m-%dT%H:%M:%S.%f"
                )
                self.models[key] = (
                    EarthSatellite.from_omm(
                        self.ts, omm
                    )
                )

            sat = self.models[key]
            t = self.ts.from_datetime(received)
            geo = sat.at(t)

            if geo.message:
                return result

            point = wgs84.geographic_position_of(geo)
            relative = (sat - self.observer).at(t)
            el, az, distance = relative.altaz()

            position = {
                "latitude": round(
                    point.latitude.degrees, 4
                ),
                "longitude": round(
                    point.longitude.degrees, 4
                ),
                "altitude_km": round(
                    point.elevation.km, 3
                ),
                "azimuth_deg": round(az.degrees, 2),
                "elevation_deg": round(el.degrees, 2),
                "distance_km": round(distance.km, 3),
                "timestamp": received.isoformat(),
                "orbital_elements_epoch": (
                    epoch.isoformat()
                ),
                "source": (
                    f"SGP4 estimate / {source}"
                ),
            }

            if not all(
                math.isfinite(v)
                for v in position.values()
                if isinstance(v, (int, float))
            ):
                return result

            if point.elevation.km <= 0:
                return result

            mean_motion = float(row["MEAN_MOTION"])
            eccentricity = float(row["ECCENTRICITY"])

            # Approximate apogee from mean orbital elements.
            period = 86400 / mean_motion
            axis = (
                398600.4418 *
                (period / (2 * math.pi)) ** 2
            ) ** (1 / 3)

            apogee = (
                axis * (1 + eccentricity) - 6378.137
            )

            if apogee < 2000:
                satellite["orbit_type"] = "LEO"

            result["satellite_position"] = position

            samples = []
            for offset in range(-900, 901, 15):
                instant = received + timedelta(seconds=offset)
                direction = (sat - self.observer).at(
                    self.ts.from_datetime(instant)
                )
                height, bearing, _ = direction.altaz()
                if direction.message or not all(math.isfinite(v) for v in
                    (height.degrees, bearing.degrees)):
                    continue
                if height.degrees >= 0:
                    samples.append([
                        instant.isoformat(),
                        round(bearing.degrees, 2),
                        round(height.degrees, 2),
                    ])
            if samples:
                result["pass_track"] = samples

            if frequency and frequency > 0:
                doppler = calculate_doppler_from_state(
                    relative.position.km * 1000,
                    relative.velocity.km_per_s * 1000,
                    frequency,
                )

                result["rf"] = {
                    "doppler_hz": round(
                        doppler["doppler_shift_hz"], 2
                    ),
                    "doppler_source": "SGP4 prediction",
                }

        except (ValueError, TypeError, KeyError,
                ArithmeticError):
            return result

        return result

    def measurement_position(self, norad, received, meta):
        from app.science_measurements import verified_measurement_time
        report = meta.get("science_measurements")
        if not isinstance(report, dict) or not report.get("measurement_count"):
            return None
        measured = verified_measurement_time(report, received.isoformat())
        if not measured:
            return None
        # Run the existing age and SGP4 checks at the measurement epoch.
        # Do not reuse the position or RF Doppler at reception.
        return self.orbital(norad, timestamp(measured), None).get("satellite_position")

    def enrich(self, row, segment=None, jobs=()):
        meta = parse_json(row["metadata"])
        received = timestamp(row["captured_at"])

        result = {
            "id": f"msg-{row['id']}",
            "received_at": received.isoformat(),
        }

        orbcomm = public_orbcomm_telemetry(row)
        identity = orbcomm and matched_orbcomm_identity(
            orbcomm["satellite_id"], row["norad_id"], row["frequency_hz"]
        )
        if row["protocol"] != "ORBCOMM" or identity:
            result.update(self.orbital(
                row["norad_id"],
                received,
                number(row["frequency_hz"]),
            ))
        if identity:
            result.setdefault("satellite", {}).update(identity)

        if row["protocol"] != "ORBCOMM":
            result["measurement_position"] = self.measurement_position(
                row["norad_id"], received, meta)
            identity = satellite_identity_metadata(
                self.identity_catalog,
                row["norad_id"],
                row["satellite_name"],
            )

            if identity:
                result.setdefault("satellite", {}).update(identity)

        rf = result.setdefault("rf", {})

        for key in (
            "snr_db", "rssi_dbm",
            "bandwidth_hz", "symbol_rate_baud",
        ):
            value = number(meta.get(key))
            if value is not None:
                rf[key] = value

        payload = row["payload_hex"]

        if isinstance(payload, str) and re.fullmatch(
            r"(?:[0-9a-fA-F]{2})+", payload
        ):
            result["packet_length_bytes"] = (
                len(payload) // 2
            )

        if isinstance(meta.get("crc_valid"), bool):
            result["crc_valid"] = meta["crc_valid"]

        if segment:
            segment_meta = parse_json(
                segment["metadata"]
            )

            result["receiver"] = segment["device_name"]

            rf.update(compact({
                "sample_rate_hz": number(
                    segment["sample_rate_hz"]
                ),
                "center_frequency_hz": number(
                    segment["center_frequency_hz"]
                ),
                "capture_bandwidth_hz": number(
                    segment_meta.get("bandwidth_hz")
                ),
                "gain_db": number(segment["gain_db"]),
            }))

            if segment_meta.get("iq_verified") is True:
                result["iq_verified"] = True

            if segment_meta.get("capture_mode") == "live":
                result["station_name"] = (
                    "Canary Islands Ground Station"
                )

            antenna = segment_meta.get("antenna")

            if isinstance(antenna, str) and antenna:
                result["antenna"] = antenna

        rates = set()
        versions = set()

        for job in jobs:
            if (
                job["status"] != "decoded"
                or job["norad_id"] != row["norad_id"]
                or job["decoder_name"] != row["decoder"]
            ):
                continue

            context = parse_json(
                job["decode_context"]
            )
            ctx = context.get("context") or {}

            if ctx.get("protocol") != row["protocol"]:
                continue

            if number(ctx.get("frequency_hz")) != number(
                row["frequency_hz"]
            ):
                continue

            rate = number(
                context.get("symbol_rate")
                or ctx.get("symbol_rate")
            )

            if rate and rate > 0:
                rates.add(rate)

            version = job["decoder_version"]

            if version and version != "unknown":
                versions.add(version)

        if len(rates) == 1:
            rf.setdefault(
                "symbol_rate_baud", rates.pop()
            )

        version = row["decoder_version"]

        if version and version != "unknown":
            result["decoder_version"] = version
        elif len(versions) == 1:
            result["decoder_version"] = versions.pop()

        result.update(public_analysis(meta))

        return compact(result)


def public_analysis(meta):
    verification = meta.get("verification") or {}

    if verification.get("publication_status") in (
        "technical_only",
        "unverified_eligible",
        "raw_transport_eligible", "morse_eligible", "audio_eligible",
    ):
        return {}

    result = {}

    protocol = meta.get("protocol_analysis")

    if isinstance(protocol, dict):
        allowed = (
            "protocol", "structure_valid", "reason",
            "source", "destination", "digipeaters",
            "control", "pid", "frame_type",
            "address_bytes", "header_bytes",
            "frame_bytes", "information_bytes",
            "content_type",
        )

        result["protocol_analysis"] = {
            key: protocol[key]
            for key in allowed
            if key in protocol
        }

    application = meta.get("application_telemetry")

    if isinstance(application, dict):
        allowed = (
            "decoder", "decoder_version",
            "interpretation_status", "application_bytes",
            "sequence_candidate", "subtype_candidate",
            "identifier_raw", "timestamp_candidate",
            "event_timestamp_candidate",
            "uptime_seconds_candidate",
            "boot_timestamp_candidate",
            "decoded_text",
            "packet_type", "record_count", "channel_count",
            "payload_identity", "candidate_norad_id",
            "identity_status", "science_payload_verified",
            "records",
            "numeric_fields",
            "calibration_source",
            "measurement_time_status",
            "chunk_index",
        )

        result["application_telemetry"] = {
            key: application[key]
            for key in allowed
            if key in application and application[key] is not None
        }

    if meta.get("content_text") and meta["content_text"].get("public") is not True:
        result.get("application_telemetry",{}).pop("decoded_text",None)
    assembly = meta.get("funcube_whole_orbit")

    if (
        isinstance(assembly, dict)
        and assembly.get("decoder") == "funcube_1"
        and assembly.get("packet_type") == "WO-ASSEMBLED"
        and assembly.get("science_payload_verified") is False
        and isinstance(assembly.get("records"), list)
        and type(assembly.get("record_count")) is int
        and 0 <= assembly["record_count"] <= 104
        and len(assembly["records"]) == assembly["record_count"]
    ):
        allowed = (
            "decoder", "decoder_version",
            "packet_type", "interpretation_status",
            "sequence_candidate",
            "chunk_count", "expected_chunks",
            "record_count", "expected_records",
            "recovered_cross_frame_records",
            "complete", "records",
            "measurement_time_status",
            "science_payload_verified",
            "calibration_source",
            "source_message_ids",
            "first_reception_at",
            "last_reception_at",
            "assembly_scope",
        )

        result["funcube_whole_orbit"] = {
            key: assembly[key]
            for key in allowed
            if key in assembly
        }

    return result


def merge_reception_metadata(existing, fresh):
    """Fill missing reception fields without replacing recorded evidence."""
    result = dict(existing)

    if "measurement_position" in fresh:
        result["measurement_position"] = fresh["measurement_position"]
    elif "application_telemetry" in fresh:
        result.pop("measurement_position", None)

    # Whole Orbit is derived data, not immutable reception evidence.
    # Its absence from fresh FUNcube metadata invalidates old assemblies.
    application = fresh.get("application_telemetry")

    if (
        isinstance(application, dict)
        and application.get("decoder") == "funcube_1"
        and "funcube_whole_orbit" not in fresh
    ):
        result.pop("funcube_whole_orbit", None)


    def missing(value):
        return value is None or value in (
            "", "unknown", "Not available"
        )

    for key, value in fresh.items():
        if key in ("id", "received_at"):
            continue

        if key == "pass_track":
            result[key] = value
            continue

        if key in (
            "protocol_analysis",
            "application_telemetry",
            "funcube_whole_orbit",
        ):
            result[key] = value
            continue

        if key in ("satellite", "satellite_position", "rf"):
            previous = result.get(key)

            if missing(previous):
                previous = {}

            if not isinstance(previous, dict):
                continue

            merged = dict(previous)

            for field, item in value.items():
                if missing(merged.get(field)) and not missing(item):
                    merged[field] = item

            if merged:
                result[key] = merged

        elif missing(result.get(key)) and not missing(value):
            result[key] = value

    return result


def reception_segment(conn, row):
    segment_id = row["capture_segment_id"]

    if segment_id is not None:
        return conn.execute(
            """
            SELECT * FROM capture_segments
            WHERE id = ?
              AND capture_session_key = ?
            """,
            (segment_id, row["capture_session_key"]),
        ).fetchone()

    return conn.execute(
        """
        SELECT * FROM capture_segments
        WHERE capture_session_key = ?
          AND started_at <= ?
          AND ended_at >= ?
        ORDER BY id DESC LIMIT 1
        """,
        (
            row["capture_session_key"],
            row["captured_at"],
            row["captured_at"],
        ),
    ).fetchone()


def preview(db_path, config_path, message_id):
    with sqlite3.connect(
        Path(db_path).resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=5,
    ) as conn:
        conn.row_factory = sqlite3.Row

        row = conn.execute(
            "SELECT * FROM messages WHERE id=?",
            (message_id,),
        ).fetchone()

        if row is None:
            raise ValueError("Message not found")

        segment = reception_segment(conn, row)

        jobs = []

        if segment:
            jobs = conn.execute(
                """
                SELECT * FROM decode_jobs
                WHERE capture_segment_id=?
                """,
                (segment["id"],),
            ).fetchall()

    return PublicMetadata(config_path).enrich(
        row, segment, jobs
    )


def publish_metadata(db_path, config_path, cache):
    import tempfile
    from app.public_publish import (
        git, PUBLIC_PATH, load_index, page_messages,
        prepare_products,
    )
    from app.public_media_recovery import recover_media
    import base64

    git(cache, "fetch", "--no-tags",
        "origin", "refs/heads/main")

    revision = git(cache, "rev-parse", "FETCH_HEAD")

    with tempfile.TemporaryDirectory(
        prefix="metadata-", dir=cache.parent
    ) as temp:

        checkout = Path(temp) / "tree"

        git(cache, "worktree", "add",
            "--detach", str(checkout), revision)

        try:
            metadata_dir = checkout / PUBLIC_PATH / "metadata"
            metadata_dir.mkdir(parents=True, exist_ok=True)

            registry_path = metadata_dir.parent / "retractions.json"
            withdrawn = {}

            if registry_path.is_file():
                registry = json.loads(registry_path.read_text())

                if (
                    not isinstance(registry, dict)
                    or registry.get("schema_version") != 1
                    or not isinstance(registry.get("messages"), dict)
                ):
                    raise ValueError("Invalid retraction registry")

                withdrawn = registry["messages"]

            public = checkout / PUBLIC_PATH
            archive = public / "messages"
            index = load_index((archive / "index.json").read_bytes())
            published_messages = {}

            for page in index:
                for message in page_messages(
                    page, (archive / page).read_bytes()
                ):
                    if message["id"] in published_messages:
                        raise ValueError("Duplicate archive message")
                    published_messages[message["id"]] = message

            conn = sqlite3.connect(
                Path(db_path).resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=5,
            )
            conn.row_factory = sqlite3.Row

            records = []

            try:
                rows = conn.execute("""
                    SELECT m.*
                    FROM messages m
                    JOIN public_publish_queue q
                      ON q.message_id = m.id
                    JOIN public_publish_batches b
                      ON b.id = q.batch_id
                    WHERE m.decode_status = 'decoded'
                      AND json_extract(m.metadata, '$.verified') IS NOT 0
                      AND json_extract(m.metadata, '$.crc_valid') IS NOT 0
                      AND json_extract(m.metadata, '$.crc_ok') IS NOT 0
                      AND json_extract(m.metadata, '$.protocol_analysis.structure_valid') IS NOT 0
                      AND COALESCE(json_extract(m.metadata, '$.application_telemetry.identity_status'), '') != 'mismatch'
                      AND COALESCE(json_extract(m.metadata, '$.verification.publication_status'), '') != 'technical_only'
                      AND b.confirmed_at IS NOT NULL
                    ORDER BY m.id DESC
                """).fetchall()

                enricher = PublicMetadata(config_path)

                for row in rows:
                    if f"msg-{row['id']}" in withdrawn:
                        continue

                    try:
                        path = metadata_dir / f"msg-{row['id']}.json"

                        segment = reception_segment(conn, row)

                        jobs = []

                        if segment:
                            jobs = conn.execute("""
                                SELECT * FROM decode_jobs
                                WHERE capture_segment_id=?
                                """, (segment["id"],)).fetchall()

                        fresh = enricher.enrich(row, segment, jobs)

                        published = published_messages.get(fresh["id"])
                        recovered = None

                        if published is not None:
                            recovered = recover_media(row, published)

                        if recovered is not None:
                            fields, image_data = recovered
                            dark_path = checkout / "web/assets/dark-lrpt.json"
                            hidden = set(json.loads(dark_path.read_text()))

                            if any(
                                item["path"] in hidden
                                for item in fields["media"]
                            ):
                                recovered = None
                            else:
                                fresh.update(fields)

                        existing = None
                        if path.exists():
                            existing = json.loads(path.read_text())

                            if not isinstance(existing, dict):
                                continue

                            if existing.get("id") != fresh["id"]:
                                continue

                            if existing.get("received_at") != fresh["received_at"]:
                                continue

                            data = merge_reception_metadata(
                                existing, fresh
                            )

                        else:
                            data = dict(fresh)

                        media_repaired = False

                        if recovered is not None:
                            fields, image_data = recovered
                            previous = existing or {}

                            if not previous.get("media"):
                                data.update(fields)

                            if all(
                                data.get(key) == value
                                for key, value in fields.items()
                            ):
                                media_target = public / fields["media"][0]["path"]

                                if media_target.is_symlink() or media_target.parent.is_symlink():
                                    raise ValueError("Unsafe media path")

                                if media_target.exists():
                                    if media_target.read_bytes() != image_data:
                                        raise ValueError("Media content mismatch")
                                else:
                                    product = {
                                        **published,
                                        **fields,
                                        "_product": base64.b64encode(
                                            image_data
                                        ).decode("ascii"),
                                    }
                                    prepare_products(public, [product])
                                    media_repaired = True
                            else:
                                # Keep existing media evidence intact.
                                for key in fields:
                                    if key in previous:
                                        data[key] = previous[key]
                                    else:
                                        data.pop(key, None)

                        if data == existing and not media_repaired:
                            continue

                        records.append((path, data))

                        if len(records) >= 500:
                            break

                    except (
                        OSError, ValueError, TypeError,
                        KeyError, IndexError, ArithmeticError
                    ) as error:
                        print(
                            f"Metadata skipped msg-{row['id']}: {error}",
                            flush=True,
                        )

            finally:
                conn.close()

            if not records:
                return 0

            count = 0

            for path, data in records:
                try:
                    path.write_text(
                        json.dumps(
                            data,
                            ensure_ascii=False,
                            allow_nan=False,
                            indent=2,
                        ) + '\n'
                    )
                    count += 1

                except (OSError, ValueError, TypeError) as error:
                    print(
                        f"Metadata skipped {path.name}: {error}",
                        flush=True,
                    )

            if count:
                git(checkout, "add", "--",
                    (PUBLIC_PATH / "metadata").as_posix(),
                    (PUBLIC_PATH / "media").as_posix())

                git(checkout, "commit", "-m",
                    f"Enrich {count} reception records")

                git(checkout, "push",
                    "origin", "HEAD:refs/heads/main")

                print(
                    f"Metadata published: {count} messages",
                    flush=True,
                )

            return count

        finally:
            git(cache, "worktree", "remove",
                "--force", str(checkout))
