import json
import logging
import math
import re
from datetime import datetime
from pathlib import Path
import yaml
from app.database import save_radio_frequencies
from app.satnogs_snapshot import download_snapshot

logger = logging.getLogger(__name__)


class RadioCatalog:
    SATNOGS_API_URL = (
        "https://db.satnogs.org/api/transmitters/"
    )

    AMSAT_CSV_URL = (
        "https://raw.githubusercontent.com/palewire/"
        "amateur-satellite-database/main/data/"
        "amsat-all-frequencies.csv"
    )

    MIN_FREQUENCY_HZ = 500_000
    MAX_FREQUENCY_HZ = 1_766_000_000

    CACHE_HOURS = 24

    GR_SATELLITES_DIR = (
        "/var/lib/ground-station/satellites/"
        "gr-satellites-satyaml"
    )

    def __init__(self, cache_dir, session):
        self.cache_dir = Path(cache_dir)
        self.session = session
        self._satnogs_authoritative = False

        self.satnogs_cache_path = (
            self.cache_dir / "satnogs_transmitters.json"
        )
        self.amsat_cache_path = (
            self.cache_dir / "amsat_frequencies.csv"
        )

        self.cache_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

    def _cache_is_fresh(self, path):
        if not path.exists():
            return False

        age = (
            datetime.now().timestamp()
            - path.stat().st_mtime
        )

        return age < self.CACHE_HOURS * 3600

    @staticmethod
    def _confirm_removals(marker, previous_keys, incoming_keys):
        removed = previous_keys - incoming_keys
        if not removed:
            return True

        fingerprint = json.dumps(sorted(json.dumps(key) for key in removed))
        try:
            if marker.read_text(encoding="utf-8") == fingerprint:
                return True
        except (FileNotFoundError, UnicodeError):
            pass

        temporary_path = marker.with_suffix(marker.suffix + ".tmp")
        temporary_path.write_text(fingerprint, encoding="utf-8")
        temporary_path.replace(marker)
        return False

    def _load_catalog(
        self, url, cache_path, label, parse=None, snapshot_keys=None,
    ):
        def read_cache():
            content = cache_path.read_text(encoding="utf-8")
            return parse(content) if parse else content

        if self._cache_is_fresh(cache_path):
            try:
                result = read_cache()
            except (OSError, ValueError, RuntimeError):
                logger.warning("Invalid cached %s catalog; refreshing", label)
            else:
                logger.info("Using cached %s catalog", label)
                return result

        try:
            logger.info("Downloading %s catalog", label)
            response = self.session.get(url, timeout=90)
            self._require_complete_response(response, label)
            if "next" in response.links:
                raise RuntimeError("Incomplete %s catalog response" % label)
            content = response.text

            if not content.strip():
                raise RuntimeError("Empty %s catalog response" % label)

            result = parse(content) if parse else content
            if snapshot_keys is not None:
                try:
                    previous = read_cache()
                except (FileNotFoundError, ValueError, RuntimeError):
                    previous = []
                if not self._confirm_removals(
                    cache_path.with_suffix(cache_path.suffix + ".removed.json"),
                    snapshot_keys(previous), snapshot_keys(result),
                ):
                    logger.warning("Keeping previous %s catalog pending removal confirmation", label)
                    return previous

            temporary_path = cache_path.with_suffix(cache_path.suffix + ".tmp")
            temporary_path.write_text(content, encoding="utf-8")
            if snapshot_keys is not None:
                marker = cache_path.with_suffix(cache_path.suffix + ".removed.json")
                marker.unlink(missing_ok=True)
            temporary_path.replace(cache_path)

            logger.info("%s catalog downloaded: %d bytes", label, len(content))
            return result
        except Exception:
            logger.exception("Could not download %s catalog", label)
            if cache_path.exists():
                logger.warning("Using previous %s cache", label)
                return read_cache()
            raise

    @staticmethod
    def _require_complete_response(response, label):
        response.raise_for_status()
        if response.status_code != 200 or "Content-Range" in response.headers:
            raise RuntimeError("Incomplete %s catalog response" % label)

    @staticmethod
    def _has_norad_record(records, field):
        for record in records:
            try:
                if int(record[field]) > 0:
                    return True
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        return False

    @classmethod
    def _satnogs_snapshot_keys(cls, records):
        keys = set()
        for record in records:
            try:
                norad_id = int(record["norad_cat_id"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            low = cls._frequency(record.get("downlink_low"))
            high = cls._frequency(record.get("downlink_high"))
            if norad_id > 0 and (low is not None or high is not None):
                if low is not None and high is not None and low > high:
                    low, high = high, low
                keys.add((
                    norad_id, low, high,
                    record.get("mode") or "", record.get("status") or "",
                ))
        return keys

    @classmethod
    def _satnogs_transmitter_key(cls, record):
        norad = record["norad_cat_id"]
        if norad is not None and int(norad) <= 0:
            raise ValueError("Invalid SatNOGS transmitter NORAD ID")
        for field in ("downlink_low", "downlink_high"):
            if record.get(field) not in (None, "", 0, "0") and cls._frequency(record[field]) is None:
                raise ValueError(f"Invalid SatNOGS {field}")
        for field in ("mode", "status", "description", "uuid"):
            if record.get(field) is not None and not isinstance(record[field], str):
                raise ValueError(f"Invalid SatNOGS {field}")
        uuid = (record.get("uuid") or "").strip().lower()
        return ("uuid", uuid) if uuid else ("legacy", json.dumps(record, sort_keys=True))

    def _load_satnogs_records(self):
        cache = self.satnogs_cache_path
        marker = cache.with_suffix(cache.suffix + ".counted-removed.json")
        self._satnogs_authoritative = False
        previous = {}
        previous_authority = False
        cache_valid = True
        try:
            content = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(content, dict):
                if content.get("schema_version") != 1:
                    raise ValueError("Unknown SatNOGS cache version")
                previous_authority = content.get("count_verified") is True
                content = content["records"]
            if not isinstance(content, list):
                raise ValueError("Invalid cached transmitter list")
            for row in content:
                try:
                    key = self._satnogs_transmitter_key(row)
                    if key in previous:
                        raise ValueError("Duplicate cached SatNOGS transmitter")
                except (KeyError, TypeError, ValueError, OverflowError):
                    cache_valid = False
                else:
                    previous[key] = row
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RuntimeError, KeyError):
            logger.warning("Invalid cached SatNOGS transmitters; refreshing")

        prior_records = list(previous.values())
        if prior_records and cache_valid and self._cache_is_fresh(cache):
            self._satnogs_authoritative = previous_authority
            return prior_records

        try:
            incoming, counted = download_snapshot(
                self.session, self.SATNOGS_API_URL, self._satnogs_transmitter_key, timeout=90,
            )
            if not self._has_norad_record(incoming, "norad_cat_id"):
                raise ValueError("SatNOGS catalog contains no usable NORAD IDs")
            if counted:
                if not self._confirm_removals(
                    marker, self._satnogs_snapshot_keys(prior_records), self._satnogs_snapshot_keys(incoming),
                ):
                    logger.warning("Keeping previous SatNOGS transmitters pending counted removal confirmation")
                    return prior_records
                result = incoming
            else:
                # A complete link traversal does not prove that the server
                # supplied every record. Keep missing entries and only upsert SQLite.
                updates = {}
                for row in incoming:
                    key = self._satnogs_transmitter_key(row)
                    older = previous.get(key)
                    if older is not None and self._satnogs_snapshot_keys([older]):
                        if not self._satnogs_snapshot_keys([row]):
                            continue
                    updates[key] = row
                result = list((previous | updates).values())

            temporary = cache.with_suffix(cache.suffix + ".tmp")
            temporary.write_text(json.dumps({
                "schema_version": 1, "records": result, "count_verified": counted,
            }), encoding="utf-8")
            temporary.replace(cache)
            marker.unlink(missing_ok=True)
            self._satnogs_authoritative = counted
            return result
        except Exception:
            logger.exception("Could not refresh SatNOGS transmitters")
            # A failed traversal cannot authorize a deletion in SQLite.
            if prior_records:
                return prior_records
            raise

    @classmethod
    def _parse_amsat_catalog(cls, content):
        import csv
        import io

        reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
        fields = set(reader.fieldnames or ())
        if "norad_id" not in fields or not fields.intersection({"downlink", "beacon"}):
            raise RuntimeError("Invalid AMSAT catalog columns")
        records = list(reader)
        if not cls._has_norad_record(records, "norad_id"):
            raise RuntimeError("Invalid or empty AMSAT catalog")
        return records

    @classmethod
    def _amsat_snapshot_keys(cls, records):
        keys = set()
        for record in records:
            try:
                norad_id = int(record["norad_id"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if norad_id > 0:
                for field in ("downlink", "beacon"):
                    for frequency in cls._parse_amsat_frequency(record.get(field)):
                        keys.add((
                            norad_id, frequency,
                            record.get("mode") or "", record.get("status") or "",
                        ))
        return keys

    def _load_amsat_records(self):
        return self._load_catalog(
            self.AMSAT_CSV_URL,
            self.amsat_cache_path,
            "AMSAT",
            parse=self._parse_amsat_catalog,
            snapshot_keys=self._amsat_snapshot_keys,
        )

    def _load_gr_satellites_records(self):
        directory = Path(self.GR_SATELLITES_DIR)

        if not directory.exists():
            raise FileNotFoundError(
                "gr-satellites directory not found: %s"
                % directory
            )

        records = []
        yaml_files = sorted(
            list(directory.glob("*.yml"))
            + list(directory.glob("*.yaml"))
        )

        if not yaml_files:
            raise RuntimeError(
                "No gr-satellites YAML files found"
            )

        for path in yaml_files:
            try:
                data = yaml.safe_load(
                    path.read_text(encoding="utf-8")
                )

                if not isinstance(data, dict):
                    continue

                norad_id = int(data["norad"])
                satellite_name = data.get(
                    "name",
                    path.stem,
                )

                transmitters = data.get(
                    "transmitters",
                    {},
                )

                if not isinstance(transmitters, dict):
                    continue

                for transmitter_name, transmitter in transmitters.items():
                    if not isinstance(transmitter, dict):
                        continue

                    frequency = self._frequency(
                        transmitter.get("frequency")
                    )

                    if frequency is None or not self._is_in_band(
                        frequency, frequency
                    ):
                        continue

                    records.append({
                        "norad_id": norad_id,
                        "satellite_name": satellite_name,
                        "transmitter_name": transmitter_name,
                        "frequency_hz": frequency,
                        "modulation": transmitter.get(
                            "modulation"
                        ),
                        "baudrate": transmitter.get(
                            "baudrate"
                        ),
                        "framing": transmitter.get(
                            "framing"
                        ),
                    })

            except Exception:
                logger.exception(
                    "Could not parse gr-satellites file: %s",
                    path.name,
                )

        logger.info(
            "gr-satellites loaded: %d YAML files, %d transmitters",
            len(yaml_files),
            len(records),
        )

        return records

    @staticmethod
    def _frequency(value):
        if value is None or value == "":
            return None

        try:
            frequency = float(value)

            if not math.isfinite(frequency) or frequency < 1:
                return None

            return frequency

        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_amsat_frequency(value):
        if not value:
            return []

        value = value.strip()

        # Only accept numeric MHz values, optionally
        # separated by "/". Ignore modes such as 2k4 GMSK.
        if not re.fullmatch(
            r"\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)*",
            value,
        ):
            return []

        frequencies = []

        for item in value.split("/"):
            try:
                frequency_mhz = float(item.strip())

                if frequency_mhz > 0:
                    frequencies.append(frequency_mhz)

            except ValueError:
                continue

        return frequencies

    def _is_in_band(self, low_hz, high_hz):
        return (
            high_hz >= self.MIN_FREQUENCY_HZ
            and low_hz <= self.MAX_FREQUENCY_HZ
        )

    def classify(self, satellite_ids):
        satellite_ids = {
            int(norad_id)
            for norad_id in satellite_ids
        }

        self._satnogs_authoritative = False
        satnogs_records = self._load_satnogs_records()
        amsat_records = self._load_amsat_records()
        gr_satellites_records = self._load_gr_satellites_records()

        known_ids = set()
        downlink_ids = set()
        in_band_ids = set()

        source_membership = {}
        frequency_details = {}
        valid_source_records = {
            "satnogs": 0,
            "amsat": 0,
            "gr_satellites": len(gr_satellites_records),
        }

        def add_frequency(
            norad_id,
            low_hz,
            high_hz,
            source,
            frequency_type,
            mode=None,
            status=None,
            description=None,
            modulation=None,
            baudrate=None,
            framing=None,
            transmitter_name=None,
        ):
            known_ids.add(norad_id)
            downlink_ids.add(norad_id)

            source_membership.setdefault(
                norad_id,
                set(),
            ).add(source)

            frequency_details.setdefault(
                norad_id,
                [],
            ).append({
                "low_hz": int(low_hz),
                "high_hz": int(high_hz),
                "frequency_type": frequency_type,
                "source": source,
                "mode": mode,
                "status": status,
                "description": description,
                "modulation": modulation,
                "baudrate": baudrate,
                "framing": framing,
                "transmitter_name": transmitter_name,
            })

            if self._is_in_band(low_hz, high_hz):
                in_band_ids.add(norad_id)

        # SatNOGS frequencies are expressed in Hz.
        for record in satnogs_records:
            try:
                norad_id = int(
                    record["norad_cat_id"]
                )
            except (KeyError, TypeError, ValueError):
                continue

            if norad_id <= 0:
                continue

            valid_source_records["satnogs"] += 1
            known_ids.add(norad_id)
            low = self._frequency(
                record.get("downlink_low")
            )
            high = self._frequency(
                record.get("downlink_high")
            )

            if low is None and high is None:
                continue

            if low is None or high is None:
                frequency_type = "incomplete"
                if low is None:
                    low = high
                else:
                    high = low
            else:
                frequency_type = "exact" if low == high else "range"

            if low > high:
                low, high = high, low

            add_frequency(
                norad_id=norad_id,
                low_hz=low,
                high_hz=high,
                source="satnogs",
                mode=record.get("mode"),
                status=record.get("status"),
                description=record.get("description"),
                frequency_type=frequency_type,
            )

        # AMSAT frequencies are expressed in MHz.
        for record in amsat_records:
            try:
                norad_id = int(record["norad_id"])
            except (KeyError, TypeError, ValueError):
                continue

            if norad_id <= 0:
                continue

            valid_source_records["amsat"] += 1
            known_ids.add(norad_id)
            frequencies = (
                self._parse_amsat_frequency(
                    record.get("downlink", "")
                )
                + self._parse_amsat_frequency(
                    record.get("beacon", "")
                )
            )

            for frequency_mhz in frequencies:
                frequency_hz = frequency_mhz * 1_000_000

                add_frequency(
                    norad_id=norad_id,
                    low_hz=frequency_hz,
                    high_hz=frequency_hz,
                    source="amsat",
                    frequency_type="exact",
                    mode=record.get("mode"),
                    status=record.get("status"),
                    description=record.get("name"),
                )

        # gr-satellites frequencies are expressed in Hz.
        for record in gr_satellites_records:
            norad_id = record["norad_id"]

            mode_parts = [
                record.get("modulation"),
            ]

            baudrate = record.get("baudrate")
            if baudrate:
                mode_parts.append("%s baud" % baudrate)

            framing = record.get("framing")
            if framing:
                mode_parts.append(framing)

            mode = " / ".join(
                str(part)
                for part in mode_parts
                if part
            )

            add_frequency(
                norad_id=norad_id,
                low_hz=record["frequency_hz"],
                high_hz=record["frequency_hz"],
                source="gr_satellites",
                frequency_type="exact",
                mode=mode,
                status="definition",
                description="%s: %s" % (
                    record["satellite_name"],
                    record["transmitter_name"],
                ),
                modulation=record.get("modulation"),
                baudrate=baudrate,
                framing=framing,
                transmitter_name=record.get("transmitter_name"),
            )

        outside_only_ids = downlink_ids - in_band_ids
        unknown_ids = satellite_ids - known_ids
        no_frequency_ids = known_ids - downlink_ids

        result = {
            "candidate_ids": in_band_ids,
            "outside_only_ids": outside_only_ids,
            "unknown_ids": unknown_ids,
            "no_frequency_ids": no_frequency_ids,
            "source_membership": source_membership,
            "frequency_details": frequency_details,
            "statistics": {
                "total_satellites": len(satellite_ids),
                "in_band": len(in_band_ids),
                "outside_only": len(outside_only_ids),
                "no_catalog_record": len(unknown_ids),
                "no_downlink_frequency": len(no_frequency_ids),
                "satnogs_transmitter_records": len(
                    satnogs_records
                ),
                "amsat_records": len(amsat_records),
                "gr_satellites_files": len({
                    record["norad_id"]
                    for record in gr_satellites_records
                }),
                "gr_satellites_transmitters": len(
                    gr_satellites_records
                ),
                "gr_satellites_candidates": len({
                    norad_id
                    for norad_id, sources in source_membership.items()
                    if "gr_satellites" in sources
                    and norad_id in in_band_ids
                }),
                "satnogs_candidates": len(
                    {
                        norad_id
                        for norad_id, sources
                        in source_membership.items()
                        if "satnogs" in sources
                        and norad_id in in_band_ids
                    }
                ),
                "amsat_candidates": len(
                    {
                        norad_id
                        for norad_id, sources
                        in source_membership.items()
                        if "amsat" in sources
                        and norad_id in in_band_ids
                    }
                ),
            },
        }

        logger.info(
            "Combined radio classification: %s",
            result["statistics"],
        )

        saved = save_radio_frequencies(
            frequency_details,
            reconcile_sources={
                source
                for source, count in valid_source_records.items()
                if count > 0 and (source != "satnogs" or self._satnogs_authoritative)
            },
        )

        logger.info(
            "Radio frequencies saved to database: %d",
            saved,
        )

        return result
