import csv
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path

import requests
from skyfield.api import EarthSatellite, load, wgs84
from app.database import save_satellite_passes
from app.doppler import calculate_doppler_from_state
from app.radio_catalog import RadioCatalog
from app.satnogs_snapshot import download_snapshot

logger = logging.getLogger(__name__)

class SatelliteTracker:
    """Multi-catalog satellite tracker using CelesTrak OMM data."""

    CELESTRAK_URL = "https://celestrak.org/NORAD/elements/gp.php"
    CACHE_HOURS = 2

    SOURCES = {
        "active": ("GROUP", "active"),
        "stations": ("GROUP", "stations"),
        "weather": ("GROUP", "weather"),
        "amateur": ("GROUP", "amateur"),
        "science": ("GROUP", "science"),
        "earth_resources": ("GROUP", "resource"),
        "cubesat": ("GROUP", "cubesat"),
        "visual": ("GROUP", "visual"),
        "last_30_days": ("GROUP", "last-30-days"),
        "meteor_search": ("NAME", "METEOR-M"),
        "iss_search": ("NAME", "ISS"),
    }

    # Catalogs used for radio-relevant pass predictions.
    PASS_SOURCES = {
        "stations",
        "weather",
        "amateur",
        "science",
        "cubesat",
        "earth_resources",
        "meteor_search",
        "iss_search",
    }

    def __init__(
        self,
        config_path="/opt/ground-station/config/station.json",
        cache_dir="/var/lib/ground-station/satellites",
    ):
        self.config_path = Path(config_path)
        self.cache_dir = Path(cache_dir)

        with self.config_path.open("r", encoding="utf-8") as file:
            self.config = json.load(file)

        location = self.config["location"]
        self.latitude = float(location["latitude"])
        self.longitude = float(location["longitude"])
        self.elevation_m = float(location["elevation_m"])

        self.observer = wgs84.latlon(
            latitude_degrees=self.latitude,
            longitude_degrees=self.longitude,
            elevation_m=self.elevation_m,
        )

        self.timescale = load.timescale(builtin=True)
        self.satellites = {}
        self.source_membership = {}
        self.pass_candidate_ids = set()

        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "GroundStation/0.2.0",
            "Accept-Encoding": "gzip",
        })

        self.radio_catalog = RadioCatalog(
            cache_dir=self.cache_dir,
            session=self.session,
        )

        logger.info(
            "Tracker initialized at %.6f, %.6f, %.1f m",
            self.latitude,
            self.longitude,
            self.elevation_m,
        )

    def _cache_path(self, source):
        return self.cache_dir / f"{source}.csv"

    def _cache_is_fresh(self, path):
        if not path.exists():
            return False

        age = datetime.now().timestamp() - path.stat().st_mtime
        return age < self.CACHE_HOURS * 3600

    def _validate_omm_csv(self, content):
        integer_fields = ("EPHEMERIS_TYPE", "ELEMENT_SET_NO", "REV_AT_EPOCH")
        numeric_fields = (
            "MEAN_MOTION", "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE",
            "ARG_OF_PERICENTER", "MEAN_ANOMALY", "BSTAR", "MEAN_MOTION_DOT",
            "MEAN_MOTION_DDOT",
        )
        required_fields = {
            "NORAD_CAT_ID", "EPOCH", "OBJECT_NAME", "OBJECT_ID",
            "CLASSIFICATION_TYPE", *integer_fields, *numeric_fields,
        }

        reader = csv.DictReader(StringIO(content), strict=True)
        headers = reader.fieldnames or []
        if not required_fields.issubset(headers) or len(headers) != len(set(headers)):
            raise ValueError("Invalid CelesTrak OMM CSV header")

        norad_ids = set()
        record_count = 0
        for row in reader:
            try:
                if None in row or None in row.values():
                    raise ValueError("CSV row width differs from header")
                norad_id = int(row["NORAD_CAT_ID"])
                if norad_id <= 0:
                    raise ValueError("Invalid NORAD ID")
                self._parse_omm_epoch(row["EPOCH"])
                for field in integer_fields:
                    int(row[field])
                if not all(math.isfinite(float(row[field])) for field in numeric_fields):
                    raise ValueError("Non-finite orbital field")
                if float(row["MEAN_MOTION"]) <= 0 or not 0 <= float(row["ECCENTRICITY"]) < 1:
                    raise ValueError("Invalid mean motion or eccentricity")
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid CelesTrak OMM record at line {reader.line_num}") from exc
            norad_ids.add(norad_id)
            record_count += 1

        if not record_count:
            raise ValueError("CelesTrak OMM CSV contains no records")
        return record_count, norad_ids

    def _catalog_removals_confirmed(self, cache_path, incoming_ids, pending_path):
        try:
            previous_content = cache_path.read_text(encoding="utf-8-sig")
            _, previous_ids = self._validate_omm_csv(previous_content)
        except (FileNotFoundError, UnicodeError, ValueError, csv.Error):
            # A missing or malformed cache must not block a valid replacement.
            return True

        removed_ids = previous_ids - incoming_ids
        if not removed_ids:
            return True

        # A structurally valid but partial HTTP 200 can omit whole rows.
        # Require the same removals in a subsequent validated download.
        candidate = json.dumps(sorted(removed_ids))
        try:
            if pending_path.read_text(encoding="utf-8") == candidate:
                return True
        except (FileNotFoundError, UnicodeError):
            pass

        temporary_path = pending_path.with_suffix(pending_path.suffix + ".tmp")
        temporary_path.write_text(candidate, encoding="utf-8")
        temporary_path.replace(pending_path)
        logger.warning(
            "Keeping %s until the removal of %d NORAD IDs is confirmed",
            cache_path.name, len(removed_ids),
        )
        return False

    def _download_source(
        self,
        source,
        query_type,
        query_value,
        force=False,
    ):
        cache_path = self._cache_path(source)

        if not force and self._cache_is_fresh(cache_path):
            logger.info("Using cached catalog: %s", source)
            return "cached"

        logger.info("Downloading catalog: %s", source)

        try:
            response = self.session.get(
                self.CELESTRAK_URL,
                params={
                    query_type: query_value,
                    "FORMAT": "CSV",
                },
                timeout=90,
            )
            response.raise_for_status()

            if (
                response.status_code == 206
                or "Content-Range" in response.headers
                or "next" in response.links
            ):
                raise ValueError("Incomplete CelesTrak catalog response")

            content = response.text.lstrip("\ufeff")
            record_count, incoming_ids = self._validate_omm_csv(content)
            pending_path = cache_path.with_suffix(".removed.json")
            if not self._catalog_removals_confirmed(cache_path, incoming_ids, pending_path):
                return "stale"

            temporary_path = cache_path.with_suffix(".tmp")
            temporary_path.write_text(content, encoding="utf-8")
            pending_path.unlink(missing_ok=True)
            temporary_path.replace(cache_path)

            logger.info(
                "Catalog %s downloaded: %d records",
                source,
                record_count,
            )
            return "downloaded"

        except Exception:
            logger.exception("Could not download catalog: %s", source)

            if cache_path.exists():
                logger.warning("Keeping previous cache for %s", source)
                return "stale"

            return "failed"

    def download_catalogs(self, force=False, stop_event=None):
        results = {}

        for source, (query_type, query_value) in self.SOURCES.items():
            if stop_event is not None and stop_event.is_set():
                break
            results[source] = self._download_source(
                source,
                query_type,
                query_value,
                force=force,
            )

        return results

    @staticmethod
    def _parse_omm_epoch(value):
        epoch = datetime.fromisoformat(value)
        if epoch.tzinfo is None:
            return epoch.replace(tzinfo=timezone.utc)
        return epoch.astimezone(timezone.utc)

    def _satnogs_omm(self, record):
        if not isinstance(record, dict):
            raise ValueError("Invalid SatNOGS orbital record")
        omm = {key.upper(): value for key, value in record.items()}
        norad_id = int(omm["NORAD_CAT_ID"])
        if norad_id <= 0:
            raise ValueError("Invalid NORAD ID")
        epoch = self._parse_omm_epoch(omm["EPOCH"])
        omm["EPOCH"] = epoch.strftime("%Y-%m-%dT%H:%M:%S.%f")
        return norad_id, epoch, omm

    def _same_satnogs_orbital_elements(self, first, second):
        metadata = {"SAT_ID", "SOURCE_NAME", "SOURCE_URI", "UPDATED_ON"}
        _, _, first_omm = self._satnogs_omm(first)
        _, _, second_omm = self._satnogs_omm(second)
        return (
            {key: value for key, value in first_omm.items() if key not in metadata}
            == {key: value for key, value in second_omm.items() if key not in metadata}
        )

    def _validate_satnogs_orbit(self, record):
        norad_id, epoch, omm = self._satnogs_omm(record)
        numeric_fields = (
            "MEAN_MOTION", "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE",
            "ARG_OF_PERICENTER", "MEAN_ANOMALY", "BSTAR", "MEAN_MOTION_DOT",
            "MEAN_MOTION_DDOT",
        )
        if (
            not all(math.isfinite(float(omm[field])) for field in numeric_fields)
            or float(omm["MEAN_MOTION"]) <= 0
            or not 0 <= float(omm["ECCENTRICITY"]) < 1
        ):
            raise ValueError("Invalid SatNOGS orbital elements")
        satellite = EarthSatellite.from_omm(self.timescale, omm)
        if satellite.model.error:
            raise ValueError(f"Unusable SatNOGS orbital elements for {norad_id}")
        return norad_id, epoch

    def _load_satnogs_orbital(self, candidate_ids):
        """Keep the newest valid elements per NORAD ID across refreshes."""
        cache = self.cache_dir / "satnogs_orbital.json"
        now = datetime.now(timezone.utc)
        previous = []
        fresh = False
        try:
            content = json.loads(cache.read_text(encoding="utf-8"))
            if not isinstance(content, list) or not content:
                raise ValueError("Invalid SatNOGS orbital cache")
            previous = content
            for row in previous:
                self._satnogs_omm(row)
            fresh = now.timestamp() - cache.stat().st_mtime < 24 * 3600
        except FileNotFoundError:
            pass
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            logger.warning("SatNOGS orbital cache is invalid")

        records = previous
        if not fresh:
            try:
                def identity(record):
                    norad_id, epoch = self._validate_satnogs_orbit(record)
                    return norad_id, epoch, record.get("source_name")

                incoming, _ = download_snapshot(
                    self.session, "https://db.satnogs.org/api/orbital/", identity, timeout=60,
                    equivalent=self._same_satnogs_orbital_elements,
                )
                latest = {}
                for row in previous:
                    try:
                        norad_id, epoch = self._validate_satnogs_orbit(row)
                    except (KeyError, TypeError, ValueError, OverflowError):
                        continue
                    if epoch <= now and (norad_id not in latest or epoch > latest[norad_id][0]):
                        latest[norad_id] = (epoch, row)
                for row in incoming:
                    norad_id, epoch, _ = self._satnogs_omm(row)
                    if epoch <= now and (norad_id not in latest or epoch >= latest[norad_id][0]):
                        latest[norad_id] = (epoch, row)
                if not latest:
                    raise ValueError("No usable SatNOGS orbital elements")
                merged = [row for _, row in latest.values()]
                temporary = cache.with_suffix(".tmp")
                temporary.write_text(json.dumps(merged), encoding="utf-8")
                temporary.replace(cache)
                records = merged
                logger.info("SatNOGS orbital cache contains %d records", len(records))
            except Exception:
                logger.exception("Could not refresh SatNOGS orbital data; keeping previous cache")

        satellites = {}
        selected_epochs = {}
        statistics = {"loaded": 0, "stale": 0, "invalid": 0}
        for record in records:
            try:
                if isinstance(record, dict) and int(record["norad_cat_id"]) not in candidate_ids:
                    continue
                norad_id, epoch, omm = self._satnogs_omm(record)
                age_days = (now - epoch).total_seconds() / 86400
                if age_days < 0:
                    statistics["invalid"] += 1
                    continue
                if age_days > 30:
                    statistics["stale"] += 1
                    continue
                if norad_id in selected_epochs and epoch <= selected_epochs[norad_id]:
                    continue
                satellites[norad_id] = EarthSatellite.from_omm(self.timescale, omm)
                selected_epochs[norad_id] = epoch
            except (KeyError, TypeError, ValueError, OverflowError):
                statistics["invalid"] += 1
                logger.warning("Invalid SatNOGS orbital record: %s",
                               record.get("norad_cat_id") if isinstance(record, dict) else None)

        statistics["loaded"] = len(satellites)
        logger.info("SatNOGS orbital fallback: %s", statistics)
        return satellites, statistics

    def load_satellites(self, stop_event=None):
        satellites = {}
        selected_epochs = {}
        source_membership = {}
        source_counts = {}

        for source in self.SOURCES:
            if stop_event is not None and stop_event.is_set():
                return None
            cache_path = self._cache_path(source)

            if not cache_path.exists():
                source_counts[source] = 0
                continue

            loaded_from_source = 0

            try:
                with cache_path.open(
                    "r",
                    encoding="utf-8-sig",
                    newline="",
                ) as file:
                    reader = csv.DictReader(file)

                    for row in reader:
                        try:
                            norad_id = int(row["NORAD_CAT_ID"])

                            epoch = self._parse_omm_epoch(row["EPOCH"])
                            previous_epoch = selected_epochs.get(norad_id)
                            if previous_epoch is None or epoch > previous_epoch:
                                row["EPOCH"] = epoch.strftime("%Y-%m-%dT%H:%M:%S.%f")
                                satellites[norad_id] = EarthSatellite.from_omm(
                                    self.timescale,
                                    row,
                                )
                                selected_epochs[norad_id] = epoch

                            source_membership.setdefault(
                                norad_id,
                                set(),
                            ).add(source)

                            loaded_from_source += 1

                        except Exception:
                            logger.debug(
                                "Invalid record in %s: %s",
                                source,
                                row.get("OBJECT_NAME"),
                                exc_info=True,
                            )

                source_counts[source] = loaded_from_source

            except Exception:
                logger.exception("Could not read catalog: %s", source)
                source_counts[source] = 0

        if stop_event is not None and stop_event.is_set():
            return None

        radio_classification = self.radio_catalog.classify(
            satellites.keys()
        )

        radio_candidate_ids = radio_classification["candidate_ids"]

        missing_orbital_ids = (
            radio_candidate_ids - set(satellites.keys())
        )

        if stop_event is not None and stop_event.is_set():
            return None

        satnogs_satellites, satnogs_statistics = (
            self._load_satnogs_orbital(missing_orbital_ids)
        )

        if stop_event is not None and stop_event.is_set():
            return None

        for norad_id, satellite in satnogs_satellites.items():
            satellites[norad_id] = satellite
            source_membership.setdefault(norad_id, set()).add(
                "satnogs_orbital"
            )

        self.radio_candidate_ids = radio_candidate_ids
        self.satnogs_orbital_statistics = satnogs_statistics
        self.satellites = satellites
        self.source_membership = source_membership

        self.pass_candidate_ids = (
            self.radio_candidate_ids & set(satellites.keys())
        )

        self.radio_classification = radio_classification

        logger.info(
            "Loaded %d unique satellites; %d pass candidates; "
            "%d added from SatNOGS",
            len(satellites),
            len(self.pass_candidate_ids),
            satnogs_statistics["loaded"],
        )

        logger.info(
            "Loaded %d unique satellites; %d pass candidates",
            len(satellites),
            len(self.pass_candidate_ids),
        )

        return {
            "total_unique": len(satellites),
            "source_counts": source_counts,
            "pass_candidates": len(self.pass_candidate_ids),
            "radio_classification": radio_classification["statistics"],
            "satnogs_orbital": satnogs_statistics,
        }

    def update(self, force=False, stop_event=None):
        download_results = self.download_catalogs(force=force, stop_event=stop_event)
        if stop_event is not None and stop_event.is_set():
            return None
        load_results = self.load_satellites(stop_event=stop_event)
        if load_results is None:
            return None

        if not load_results.get("total_unique", 0):
            raise RuntimeError(
                "Satellite catalog update produced no usable orbital data."
            )

        return {
            "downloads": download_results,
            "loaded": load_results,
        }

    def get_positions(self, at_time=None):
        if not self.satellites:
            raise RuntimeError("No satellites loaded. Run update() first.")

        if at_time is None:
            at_time = datetime.now(timezone.utc)

        if at_time.tzinfo is None:
            at_time = at_time.replace(tzinfo=timezone.utc)

        skyfield_time = self.timescale.from_datetime(at_time)
        positions = []

        for norad_id, satellite in self.satellites.items():
            try:
                topocentric = (satellite - self.observer).at(skyfield_time)
                altitude, azimuth, distance = topocentric.altaz()

                positions.append({
                    "name": satellite.name,
                    "norad_id": norad_id,
                    "azimuth_deg": round(azimuth.degrees, 2),
                    "elevation_deg": round(altitude.degrees, 2),
                    "distance_km": round(distance.km, 2),
                    "above_horizon": altitude.degrees > 0,
                    "sources": sorted(
                        self.source_membership.get(norad_id, set())
                    ),
                })

            except Exception:
                logger.exception(
                    "Position calculation failed: %s",
                    satellite.name,
                )

        positions.sort(
            key=lambda item: item["elevation_deg"],
            reverse=True,
        )
        return positions

    def get_doppler(
        self,
        norad_id,
        transmit_frequency_hz,
        at_time=None,
    ):
        """
        Calculate satellite Doppler correction for a ground station.

        Returns Doppler shift, observed frequency and radial velocity.
        """
        if not self.satellites:
            raise RuntimeError("No satellites loaded. Run update() first.")

        satellite = self.satellites.get(norad_id)

        if satellite is None:
            raise KeyError(f"Satellite not found: {norad_id}")

        if at_time is None:
            at_time = datetime.now(timezone.utc)

        if at_time.tzinfo is None:
            at_time = at_time.replace(tzinfo=timezone.utc)

        skyfield_time = self.timescale.from_datetime(at_time)

        topocentric = (satellite - self.observer).at(skyfield_time)

        position_m = tuple(
            component * 1000.0
            for component in topocentric.position.km
        )

        velocity_m_s = tuple(
            component * 1000.0
            for component in topocentric.velocity.km_per_s
        )

        result = calculate_doppler_from_state(
            position_m,
            velocity_m_s,
            transmit_frequency_hz,
        )

        result["norad_id"] = norad_id
        result["satellite_name"] = satellite.name
        result["timestamp"] = at_time.isoformat()

        return result

    def find_passes(
        self,
        hours=24,
        minimum_elevation=10,
        sample_minutes=5,
        stop_event=None,
    ):
        """Find passes for every radio candidate using Skyfield's event search.

        sample_minutes is retained for compatibility with existing callers.
        """

        if not self.satellites:
            raise RuntimeError("No satellites loaded. Run update() first.")

        start_datetime = datetime.now(timezone.utc)
        end_datetime = start_datetime + timedelta(hours=hours)

        event_search_start = start_datetime - timedelta(hours=3)
        start_time = self.timescale.from_datetime(event_search_start)
        end_time = self.timescale.from_datetime(end_datetime)

        reference_time = self.timescale.from_datetime(start_datetime)

        passes = []
        candidate_ids = self.pass_candidate_ids

        logger.info(
            "Checking %d pass candidates over %d hours",
            len(candidate_ids),
            hours,
        )

        for index, norad_id in enumerate(candidate_ids, start=1):
            if stop_event is not None and stop_event.is_set():
                return []
            satellite = self.satellites.get(norad_id)
            if satellite is None:
                continue
            candidate_started = time.perf_counter()

            logger.info(
                "Pass candidate started: %d/%d NORAD=%s name=%s",
                index,
                len(candidate_ids),
                norad_id,
                satellite.name,
            )
            try:
                times, events = satellite.find_events(
                    self.observer,
                    start_time,
                    end_time,
                    altitude_degrees=minimum_elevation,
                )
                events_elapsed = time.perf_counter() - candidate_started

                logger.info(
                    "Pass candidate events completed: NORAD=%s elapsed=%.3fs events=%d",
                    norad_id,
                    events_elapsed,
                    len(events),
                )

                if stop_event is not None and stop_event.is_set():
                    return []

                relative = satellite - self.observer
                sources = sorted(self.source_membership.get(norad_id, set()))
                current_pass = None

                if not len(events) or events[0] != 0:
                    elevation = relative.at(reference_time).altaz()[0].degrees
                    if elevation >= minimum_elevation:
                        current_pass = {
                            "satellite": satellite.name,
                            "norad_id": norad_id,
                            "rise": start_datetime.isoformat(),
                            "sources": sources,
                            "max_elevation_deg": round(elevation, 2),
                        }

                def consume_events(event_times, event_codes, *, closing_only=False):
                    nonlocal current_pass
                    for event_time, event in zip(event_times, event_codes):
                        event_datetime = event_time.utc_datetime()
                        if event == 0:
                            if closing_only:
                                break
                            current_pass = {
                                "satellite": satellite.name,
                                "norad_id": norad_id,
                                "rise": event_datetime.isoformat(),
                                "sources": sources,
                                "max_elevation_deg": round(minimum_elevation, 2),
                            }
                        elif event == 1 and current_pass is not None:
                            elevation = relative.at(event_time).altaz()[0].degrees
                            current_pass["max_elevation_deg"] = max(
                                current_pass["max_elevation_deg"], round(elevation, 2),
                            )
                        elif event == 2 and current_pass is not None:
                            if event_datetime > start_datetime:
                                current_pass["set"] = event_datetime.isoformat()
                                passes.append(current_pass)
                            current_pass = None
                            if closing_only:
                                break

                consume_events(times, events)
                if current_pass is not None:
                    # Only extend a window with an open pass. Use the actual
                    # setting event so capture never relies on a made-up set time.
                    continuation_end = self.timescale.from_datetime(end_datetime + timedelta(hours=3))
                    more_times, more_events = satellite.find_events(
                        self.observer, end_time, continuation_end,
                        altitude_degrees=minimum_elevation,
                    )
                    consume_events(more_times, more_events, closing_only=True)
                    if current_pass is not None:
                        logger.debug("No setting event found for open pass NORAD=%s", norad_id)

            except Exception:
                logger.exception(
                    "Pass calculation failed: %s",
                    satellite.name,
                )

            if index % 50 == 0:
                logger.info(
                    "Pass search progress: %d/%d",
                    index,
                    len(candidate_ids),
                )

        if stop_event is not None and stop_event.is_set():
            return []

        passes.sort(key=lambda item: item["rise"])
        save_satellite_passes(passes)
        return passes


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    tracker = SatelliteTracker()
    result = tracker.update()

    print("\nCATALOG UPDATE")
    for source, status in result["downloads"].items():
        print(f"{source:<20} {status}")

    print("\nSATELLITE COUNTS")
    print("Unique satellites:", result["loaded"]["total_unique"])
    print("Pass candidates:", result["loaded"]["pass_candidates"])

    for source, count in result["loaded"]["source_counts"].items():
        print(f"{source:<20} {count}")

    print("\nTOP 20 SATELLITES")
    for satellite in tracker.get_positions()[:20]:
        print(
            f"{satellite['name'][:28]:<28} "
            f"NORAD: {satellite['norad_id']:<7} "
            f"Az: {satellite['azimuth_deg']:>6.2f}° "
            f"El: {satellite['elevation_deg']:>6.2f}° "
            f"Distance: {satellite['distance_km']:>9.2f} km"
        )

    print("\nNEXT 24 HOURS - PASSES ABOVE 10 DEGREES")

    upcoming_passes = tracker.find_passes(
        hours=24,
        minimum_elevation=10,
        sample_minutes=5,
    )

    for satellite_pass in upcoming_passes[:30]:
        print(
            f"{satellite_pass['satellite']}: "
            f"Rise {satellite_pass['rise']} | "
            f"Max {satellite_pass['max_elevation_deg']}° | "
            f"Set {satellite_pass['set']}"
        )

    print(f"\nTotal upcoming passes: {len(upcoming_passes)}")

