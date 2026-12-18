"""Read-only, rolling operations journal. Never export logs, IQ or station config."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import math
from pathlib import Path
import sqlite3

from app.public_export import public_message, public_telemetry


def reason(error):
    """Only publish categories, never exception strings or subprocess output."""
    if not error:
        return None
    text = error.lower()
    for fragment, label in (
        ("unverified audio", "WAV saved locally for review"),
        ("silent audio", "Silent audio channel"),
        ("ax25 address", "Invalid AX.25 address or structure"),
        ("constant iq", "Constant IQ samples"),
        ("quiet ax25", "No AX.25 frames, low channel contrast"),
        ("no kiss", "No KISS data frames"),
        ("kiss control", "Only control or empty frames"),
        ("meteor no cadu", "No Meteor CADU"),
        ("meteor cadu without", "Meteor data without a usable image"),
        ("satdump pipeline", "SatDump pipeline failed"),
        ("transmitter profile", "No matching decoder profile"),
        ("morse candidate", "Unverified Morse candidate"),
        ("lora candidate budget", "LoRa candidate scan incomplete"),
        ("lora worker timed out", "LoRa worker time limit reached"),
        ("timed out", "Processing time limit reached"),
        ("returned non-zero", "Decoder process failed"),
        ("sample rate is too low", "Insufficient IQ sample rate"),
        ("doppler provider", "Doppler estimate unavailable"),
        ("tnc_nx", "Mobitex module missing"),
        ("database is locked", "SQLite write contention"),
        ("storage budget", "IQ storage limit reached"),
        ("scratch budget", "Decoder workspace full"),
        ("no messages", "No valid frame"),
        ("after 0/", "No IQ samples from SDR"),
        ("transfer status: 5", "SDR disconnected"),
        ("rtl_sdr exited", "SDR process stopped"),
        ("restart", "Service restarted"),
        ("no remaining capture", "Parent capture ended"),
        ("before all segments", "Incomplete capture"),
        ("unambiguous", "No matching decoder profile"),
        ("no listening task", "No overlapping pass"),
        ("expired", "Recording window expired"),
        ("cancel", "Capture cancelled"),
        ("not found", "Required resource missing"),
        ("interrupted", "Processing interrupted"),
        ("checksum", "IQ integrity check failed"),
        ("gr-satellites exited", "Decoder process failed"),
    ):
        if fragment in text:
            return label
    return "Processing error"


def stamp(value):
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


def number(value):
    try:
        n = float(value)
        return round(n, 2) if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


from app.pass_window import live_window


def target(row):
    return {"name": str(row.get("satellite_name") or "Unidentified")[:80],
            "norad": int(row["norad_id"]), "hz": number(row.get("frequency_hz")),
            "rise": stamp(row.get("rise_at")), "set": stamp(row.get("set_at"))}


@lru_cache(maxsize=1)
def live_planner():
    from app.decoder_registry import DecoderRegistry
    from app.gr_satellites_decoder import register_gr_satellites_decoder
    from app.orbcomm_decoder import register_orbcomm_decoder
    from app.runtime_planner import RuntimePlanner
    registry = DecoderRegistry()
    from app.special_decoders import register_special
    register_special(registry)
    register_orbcomm_decoder(registry, doppler_at=None)
    register_gr_satellites_decoder(registry)
    return RuntimePlanner(decoder_registry=registry)


@lru_cache(maxsize=1)
def journal_orbits(cache_version):
    """Read local orbital caches only; never refresh catalogs from publisher."""
    import csv
    from skyfield.api import EarthSatellite
    from app.main import CONFIG_PATH, load_config
    from app.satellite_tracker import SatelliteTracker
    config = load_config()
    storage = config["storage"]
    tracker = SatelliteTracker(config_path=str(CONFIG_PATH), cache_dir=(
        storage.get("satellites_dir") or storage.get("satellites")
        or "/var/lib/ground-station/satellites"))
    epochs = {}
    for source in tracker.SOURCES:
        try:
            with tracker._cache_path(source).open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    try:
                        norad = int(row["NORAD_CAT_ID"])
                        epoch = tracker._parse_omm_epoch(row["EPOCH"])
                        if norad in epochs and epoch <= epochs[norad]:
                            continue
                        row["EPOCH"] = epoch.strftime("%Y-%m-%dT%H:%M:%S.%f")
                        tracker.satellites[norad] = EarthSatellite.from_omm(tracker.timescale, row)
                        epochs[norad] = epoch
                    except (KeyError, ValueError, TypeError, OverflowError):
                        continue
        except OSError:
            continue
    try:
        records = json.loads((tracker.cache_dir / "satnogs_orbital.json").read_text())
        fallback_epochs = {}
        now = datetime.now(timezone.utc)
        for row in records:
            try:
                norad, epoch, omm = tracker._satnogs_omm(row)
                if norad in epochs or not timedelta(0) <= now-epoch <= timedelta(days=30):
                    continue
                if norad in fallback_epochs and epoch <= fallback_epochs[norad]:
                    continue
                tracker.satellites[norad] = EarthSatellite.from_omm(tracker.timescale, omm)
                fallback_epochs[norad] = epoch
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
    except (OSError, ValueError, TypeError):
        pass
    return tracker, config["sdr"].get("visibility_deg", [90, 270, 20])


def candidate_visibility(window, now, tracker, sector):
    from app.pass_window import utc
    from app.visibility import pass_visibility
    start, end = max(now, utc(window["rise_at"])), utc(window["set_at"])
    if window["norad_id"] in (57166, 59051):
        return dict(visibility="exempt", visible_start=int(start.timestamp()), visible_end=int(end.timestamp()))
    if tracker is None:
        return dict(visibility="unknown")
    try:
        span = pass_visibility(tracker, window["norad_id"], start, end, sector)
    except Exception:
        return dict(visibility="unknown")
    if span is None:
        return dict(visibility="outside")
    return dict(visibility="visible", visible_start=int(span[0].timestamp()), visible_end=int(span[1].timestamp()))


ENGINES = ("orbcomm", "gr-satellites", "direwolf", "satdump", "lora", "cw", "sstv", "audio", "multimon-ng")


def decoder_metrics(work, generated):
    """Count final outcomes per engine. A retry is still open, not another failure."""
    stats = {name: dict(decoded=0, partial=0, failed=0, unsupported=0,
                        open=0, reasons=Counter()) for name in ENGINES}
    for job in work:
        name = job["decoder"]
        if name not in stats:
            stats.setdefault("Other",dict(decoded=0, partial=0, failed=0, unsupported=0,
                                          open=0, reasons=Counter()))
            name = "Other"
        state = job["status"]
        if state in ("processing","pending") or job["retry"]:
            stats[name]["open"] += 1
            continue
        if not job["done"] or not generated-86400 <= job["done"] <= generated:
            continue
        if name in ("gr-satellites","direwolf") and job.get("fallback") in ("direwolf","multimon-ng") and name != job["fallback"]:
            stats[name]["partial"] += 1
            stats[name]["reasons"]["No valid frame"] += 1
            name = job["fallback"]
        if state in ("decoded", "partial", "failed", "unsupported"):
            stats[name][state] += 1
            if state != "decoded":
                stats[name]["reasons"][job["error"] or {
                    "partial":"No valid frame", "failed":"Processing error",
                    "unsupported":"Unsupported signal"}[state]] += 1
    for item in stats.values():
        total = sum(item[key] for key in ("decoded","partial","failed","unsupported"))
        item["finished"] = total
        item["percent"] = round(100*item["decoded"]/total, 1) if total else None
    return stats


def snapshot(path, now, receiver, planner=None):
    """Take a consistent short SQLite snapshot, then classify outside the lock."""
    now = now.astimezone(timezone.utc)
    lo, hi = [(now + timedelta(days=d)).isoformat() for d in (-1, 1)]
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True,
                                 timeout=4)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        sessions = db.execute("""
            SELECT id, session_key, status, planned_start_at, planned_end_at, started_at,
                   ended_at, center_frequency_hz, error_message, attempts,
                   json_extract(metadata,'$.tasks') AS tasks
              FROM capture_sessions
             WHERE (coalesce(ended_at,planned_end_at)>=? OR status='capturing')
               AND planned_start_at<? AND json_extract(metadata,'$.capture_mode')='live'
             ORDER BY planned_start_at DESC
        """, (lo, hi)).fetchall()
        segments = db.execute("""
            SELECT s.id,c.id sid,s.status,s.started_at,s.ended_at,s.sample_rate_hz,
                   s.file_size_bytes,s.error_message,s.segment_index,
                   json_extract(s.metadata,'$.decode_dispatch_pending') pending,
                   coalesce(json_extract(s.metadata,'$.decode_dispatch_error'),
                            json_extract(s.metadata,'$.decode_dispatch_skipped_reason')) issue
              FROM capture_sessions c JOIN capture_segments s ON s.capture_session_key=c.session_key
             WHERE (coalesce(c.ended_at,c.planned_end_at)>=? OR c.status='capturing')
               AND c.planned_start_at<? AND json_extract(c.metadata,'$.capture_mode')='live'
             ORDER BY c.id,s.segment_index
        """, (lo, hi)).fetchall()
        jobs = db.execute("""
            SELECT j.id,c.id sid,j.capture_segment_id,j.norad_id,j.decoder_name,j.status,
                   j.attempt_count,j.last_error,j.next_retry_at,j.started_at,j.completed_at,
                   j.created_at,json_extract(j.decode_context,'$.context') ctx,
                   j.frame_counts,j.fallback_engine fallback
              FROM decode_jobs j JOIN capture_sessions c ON c.session_key=j.capture_session_key
             WHERE json_extract(c.metadata,'$.capture_mode')='live'
               AND (j.status IN ('pending','processing') OR j.next_retry_at IS NOT NULL
                    OR coalesce(j.completed_at,j.created_at)>=?)
             ORDER BY j.created_at,j.id
        """, (lo,)).fetchall()
        messages = db.execute("""
            SELECT m.id,m.satellite_name,m.norad_id,m.captured_at,m.created_at,m.frequency_hz,
                   m.modulation,m.protocol,m.decoder,m.decoder_version,m.metadata,
                   m.capture_segment_id,c.id sid,q.message_id,b.confirmed_at,b.attempts
              FROM messages m JOIN capture_sessions c ON c.session_key=m.capture_session_key
              LEFT JOIN public_publish_queue q ON q.message_id=m.id
              LEFT JOIN public_publish_batches b ON b.id=q.batch_id
             WHERE m.created_at>=? AND m.decode_status='decoded'
               AND json_extract(c.metadata,'$.capture_mode')='live'
             ORDER BY m.created_at DESC
        """, (lo,)).fetchall()
        tasks = db.execute("""
            SELECT norad_id,satellite_name,center_frequency_hz AS frequency_hz,rise_at,
                   set_at,max_elevation_deg,transmitters
              FROM listening_tasks
             WHERE status='pending' AND rise_at<? AND set_at>?
               AND (center_frequency_hz BETWEEN 130000000 AND 150000000
                    OR center_frequency_hz BETWEEN 430000000 AND 440000000)
             ORDER BY rise_at, max_elevation_deg DESC
        """, (hi, now.isoformat())).fetchall()

    by_session = defaultdict(list)
    for row in segments:
        by_session[row["sid"]].append(row)
    events, reserved, upcoming = [], set(), []
    for row in sessions:
        targets = [target(t) for t in json.loads(row["tasks"] or "[]") if t.get("norad_id")]
        parts = by_session[row["id"]]
        issues = Counter(reason(p["error_message"] or p["issue"]) for p in parts)
        issues.pop(None, None)
        event = dict(id=row["id"], status=row["status"], targets=targets,
                     start=stamp(row["planned_start_at"]), end=stamp(row["planned_end_at"]),
                     actual=stamp(row["started_at"]), finished=stamp(row["ended_at"]),
                     hz=number(row["center_frequency_hz"]), attempts=row["attempts"],
                     error=reason(row["error_message"]), issues=issues,
                     segments=Counter(p["status"] for p in parts),
                     dispatch=sum(bool(p["pending"]) for p in parts),
                     retained=sum(p["file_size_bytes"] or 0 for p in parts),
                     rate=next((p["sample_rate_hz"] for p in reversed(parts) if p["sample_rate_hz"]), None),
                     recording=[p["id"] for p in parts if p["status"] == "recording"])
        events.append(event)
        if row["status"] in ("waiting", "capturing"):
            for t in targets:
                reserved.add((t["norad"], t["hz"], t["set"]))
    planner = planner or live_planner()
    orbit_context = None
    visibility_cache = {}
    for row in tasks:
        window = live_window(dict(row))
        t = target(window)
        if "original_rise" in window:
            t["original_rise"] = stamp(window["original_rise"])
            if t["rise"] >= stamp(hi):
                continue
        if (t["norad"], t["hz"], t["set"]) in reserved:
            continue
        data = dict(row)
        data["transmitters"] = json.loads(row["transmitters"] or "[]")
        if not planner._has_compatible_decoder(data):
            continue
        t["peak"] = number(row["max_elevation_deg"])
        if orbit_context is None:
            try:
                orbit_context = journal_orbits(int(now.timestamp()) // 600)
            except Exception:
                orbit_context = (None, None)
        key = (t["norad"], window["rise_at"], window["set_at"])
        if key not in visibility_cache:
            visibility_cache[key] = candidate_visibility(window, now, *orbit_context)
        t.update(visibility_cache[key])
        upcoming.append(t)
    work = []
    for row in jobs:
        ctx = json.loads(row["ctx"] or "{}")
        counts = json.loads(row["frame_counts"] or "{}")
        safe_counts = {k:v for k,v in counts.items() if k in (
            "kiss","control","empty","ax25_rejected","direwolf","direwolf_rejected","accepted","samples","cadu_standard","cadu_80k","cadu_narrow"
        ) and type(v) is int and v >= 0}
        work.append(dict(counts=safe_counts,id=row["id"], session=row["sid"], segment=row["capture_segment_id"],
                         norad=row["norad_id"], name=str(ctx.get("satellite_name") or "Unidentified")[:80],
                         hz=number(ctx.get("frequency_hz")), baud=number(ctx.get("symbol_rate")),
                         protocol=str(ctx.get("protocol") or "")[:30],
                         modulation=str(ctx.get("modulation") or "")[:24],
                         decoder=row["decoder_name"] if row["decoder_name"] in ENGINES else "Other",
                         fallback=row["fallback"] if row["fallback"] in ("direwolf","multimon-ng") else None,
                         status=row["status"], attempts=row["attempt_count"], error=reason(row["last_error"]),
                         queued=stamp(row["created_at"]), started=stamp(row["started_at"]),
                         done=stamp(row["completed_at"]), retry=stamp(row["next_retry_at"])))
    results = []
    for row in messages:
        approved = public_telemetry(row)
        state = ("confirmed" if row["confirmed_at"] else "retrying" if row["attempts"]
                 else "queued" if row["message_id"] else "awaiting review" if approved else "not publishable")
        result = dict(id=row["id"], session=row["sid"], segment=row["capture_segment_id"],
                      name=row["satellite_name"], norad=row["norad_id"], hz=number(row["frequency_hz"]),
                      time=stamp(row["captured_at"]), decoded=stamp(row["created_at"]),
                      publication=state, confirmed=stamp(row["confirmed_at"]))
        if approved and row["message_id"]:
            result["summary"] = public_message(row, False)["decoded_message"]
        results.append(result)
    return dict(version=1, generated=int(now.timestamp()), receiver=receiver,
                decoders=decoder_metrics(work,int(now.timestamp())),
                sessions=events, jobs=work, results=results, candidates=upcoming)
