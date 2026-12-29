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
from app.science_priority import load_catalog, load_vhf_trials
from app.system_health import snapshot as system_health_snapshot


def reason(error):
    """Only publish categories, never exception strings or subprocess output."""
    if not error:
        return None
    text = error.lower()
    for fragment, label in (
        ("audio review disabled by configuration", "Audio review disabled"),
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


def job_reason(row):
    label = reason(row["last_error"])
    if row["status"] == "partial" and label in (None, "No valid frame"):
        return {
            "cw": "No verified Morse text",
            "science_beacon": "No reliable beacon detected",
            "sstv": "No usable SSTV image",
            "lora": "No accepted LoRa packet",
            "direwolf": "No valid AX.25 packet",
            "gr-satellites": "No accepted packet or media",
            "orbcomm": "No verified ORBCOMM report",
            "satdump": "No accepted satellite image",
        }.get(row["decoder_name"], label)
    return label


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


@lru_cache(maxsize=2)
def pass_metadata(config_path, refresh_hour):
    from app.public_metadata import PublicMetadata
    return PublicMetadata(config_path)


@lru_cache(maxsize=2048)
def pass_bearings(config_path, refresh_hour, norad, rise, setting):
    from app.public_metadata import timestamp
    return pass_metadata(config_path, refresh_hour).pass_bearings(
        norad, timestamp(rise), timestamp(setting)
    )


def cardinal(azimuth):
    if azimuth is None:
        return None
    return ("North", "North East", "East", "South East", "South",
            "South West", "West", "North West")[int((azimuth % 360 + 22.5) // 45) % 8]


from app.pass_window import live_window


def journal_name(name, norad):
    label = str(name or "Unidentified")[:80]
    try:
        satellite_id = str(int(norad))
        candidate = load_vhf_trials().get(satellite_id, {})
        science = load_catalog().get(satellite_id, {})
    except (TypeError, ValueError):
        candidate = {}
        science = {}
    scientific_channel = science.get("enabled", True) and any(
        channel.get("enabled", True) and channel.get("category") != "space_messages"
        for channel in science.get("channels", [])
    )
    return label + " · SCIENCE" if candidate.get("science_candidate") or scientific_channel else label


def target(row):
    return {"name": journal_name(row.get("satellite_name"), row.get("norad_id")),
            "norad": int(row["norad_id"]), "hz": number(row.get("frequency_hz")),
            "rise": stamp(row.get("rise_at")), "set": stamp(row.get("set_at"))}


@lru_cache(maxsize=1)
def live_planner(*, audio_review_enabled=False):
    from app.decoder_registry import DecoderRegistry
    from app.gr_satellites_decoder import register_gr_satellites_decoder
    from app.orbcomm_decoder import register_orbcomm_decoder
    from app.runtime_planner import RuntimePlanner
    registry = DecoderRegistry()
    from app.special_decoders import register_special
    register_special(registry, audio_review_enabled=audio_review_enabled)
    register_orbcomm_decoder(registry, doppler_at=None)
    register_gr_satellites_decoder(
        registry,
        custom_profile_directory=str(
            Path(__file__).resolve().parents[1] / "config" / "satyaml"
        ),
    )
    return RuntimePlanner(decoder_registry=registry)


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
        if job.get("error") == "Audio review disabled":
            continue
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


def snapshot(path, now, receiver, planner=None, config_path=None):
    """Take a consistent short SQLite snapshot, then classify outside the lock."""
    now = now.astimezone(timezone.utc)
    lo, hi = [(now + timedelta(days=d)).isoformat() for d in (-1, 1)]
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True,
                                 timeout=4)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        rates = observation_rates(db, now)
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
        passes = db.execute("""
            SELECT norad_id,rise_at,set_at,max_elevation_deg
              FROM satellite_passes
             WHERE rise_at<? AND set_at>=?
             ORDER BY rise_at
        """, (hi, lo)).fetchall()
        tasks = db.execute("""
            SELECT norad_id,satellite_name,center_frequency_hz AS frequency_hz,rise_at,
                   set_at,max_elevation_deg,transmitters
              FROM listening_tasks
             WHERE status='pending' AND rise_at<? AND set_at>?
               AND (center_frequency_hz BETWEEN 130000000 AND 150000000
                    OR center_frequency_hz BETWEEN 430000000 AND 440000000
                     OR (norad_id = 55012
                         AND center_frequency_hz = 401525000))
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
        upcoming.append(t)
    work = []
    for row in jobs:
        ctx = json.loads(row["ctx"] or "{}")
        counts = json.loads(row["frame_counts"] or "{}")
        safe_counts = {k:v for k,v in counts.items() if k in (
            "rf_windows", "rf_checked_ms", "merged_strip_width", "tracked_failed", "rf_rail_ppm", "vcid5_gaps","tracked_added","timed_out","recovered_before_timeout","kiss","control","empty","ax25_rejected","direwolf","direwolf_rejected","accepted","samples","cadu_standard","cadu_80k","cadu_narrow","rail_ppm","peak_rail_ppm","gain_tenths_db","cadu_direct","direct_added","direct_rejected","cadu_merged",
            "plain_0_7","plain_750_9","plain_750_7","plain_1500_7","plain_375_7",
            "full_rows_1","full_rows_2","full_rows_3","full_rows_4","full_rows_5","full_rows_6",
            "notch_750_7","notch_1500_7","notch_tones","lrpt_trial_errors","lrpt_budget_reached",
            "baseline","recovery_trials","recovery_error","recovery_timeout","recovery_skipped","conflicts"
        ) and type(v) is int and v >= 0}
        for key in ("rf_median_db10", "rf_peak_db10"):
            if type(counts.get(key)) is int and abs(counts[key]) <= 3000:
                safe_counts[key] = counts[key]
        work.append(dict(counts=safe_counts,id=row["id"], session=row["sid"], segment=row["capture_segment_id"],
                         norad=row["norad_id"], name=journal_name(ctx.get("satellite_name"), row["norad_id"]),
                         hz=number(ctx.get("frequency_hz")), baud=number(ctx.get("symbol_rate")),
                         protocol=str(ctx.get("protocol") or "")[:30],
                         modulation=str(ctx.get("modulation") or "")[:24],
                         decoder=row["decoder_name"] if row["decoder_name"] in ENGINES else "Other",
                         fallback=row["fallback"] if row["fallback"] in ("direwolf","multimon-ng") else None,
                         status=row["status"], attempts=row["attempt_count"], error=job_reason(row),
                         queued=stamp(row["created_at"]), started=stamp(row["started_at"]),
                         done=stamp(row["completed_at"]), retry=stamp(row["next_retry_at"])))
    from app.science_audit import gaps
    by_segment = defaultdict(list)
    for job in work:
        by_segment[job["segment"]].append(job)
    for event in events:
        for part in by_session[event["id"]]:
            if part["status"] != "completed" or part["pending"] or not part["started_at"]:
                continue
            start = stamp(part["started_at"])
            end = stamp(part["ended_at"]) or start
            if start < stamp(lo):
                continue
            active = [t for t in event["targets"] if (not t["rise"] or t["rise"] < end)
                      and (not t["set"] or t["set"] > start)]
            event["issues"].update(gaps(active, by_segment[part["id"]],
                                        event["hz"], part["sample_rate_hz"]))
    passes_by_norad = defaultdict(list)
    for passage in passes:
        passes_by_norad[passage["norad_id"]].append(passage)
    results = []
    for row in messages:
        approved = public_telemetry(row)
        state = ("confirmed" if row["confirmed_at"] else "retrying" if row["attempts"]
                 else "queued" if row["message_id"] else "awaiting review" if approved else "not publishable")
        result = dict(id=row["id"], session=row["sid"], segment=row["capture_segment_id"],
                      name=journal_name(row["satellite_name"], row["norad_id"]), norad=row["norad_id"], hz=number(row["frequency_hz"]),
                      time=stamp(row["captured_at"]), decoded=stamp(row["created_at"]),
                      publication=state, confirmed=stamp(row["confirmed_at"]))
        received = stamp(row["captured_at"])
        passage = next((p for p in passes_by_norad[row["norad_id"]]
                        if stamp(p["rise_at"]) <= received <= stamp(p["set_at"])), None)
        if passage:
            details = {"arrival": passage["rise_at"],
                       "departure": passage["set_at"],
                       "peak": number(passage["max_elevation_deg"])}
            if config_path:
                try:
                    bearings = pass_bearings(str(config_path), int(now.timestamp()) // 3600,
                                             row["norad_id"], passage["rise_at"], passage["set_at"])
                    if bearings:
                        details["from"] = cardinal(bearings[0])
                        details["to"] = cardinal(bearings[1])
                except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
                    pass
            result["pass"] = details
        if approved and row["message_id"]:
            result["summary"] = public_message(row, False)["decoded_message"]
        results.append(result)
    return dict(version=1, system_health=system_health_snapshot(), observation_rates=rates, generated=int(now.timestamp()), receiver=receiver,
                decoders=decoder_metrics(work,int(now.timestamp())),
                sessions=events, jobs=work, results=results, candidates=upcoming)


def observation_rates(db, now):
    """Count terminal science sessions by target once across frequency and retry jobs."""
    from app.science_priority import protected_science_norad_ids
    targets=protected_science_norad_ids()
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='observation_index'").fetchone():
        return {}
    cutoff=(now-timedelta(days=30)).isoformat()
    rows=db.execute("""
        SELECT j.capture_session_key, j.norad_id, max(j.completed_at), max(o.message_id IS NOT NULL)
        FROM decode_jobs j JOIN capture_sessions c ON c.session_key=j.capture_session_key
        LEFT JOIN messages m ON m.capture_segment_id=j.capture_segment_id AND m.norad_id=j.norad_id
          AND m.decode_status='decoded' AND m.capture_session_key=j.capture_session_key
        LEFT JOIN observation_index o ON o.message_id=m.id AND o.content_class IN ('Image Recovered','Scientific Measurement')
        WHERE j.completed_at>=? AND j.next_retry_at IS NULL AND j.status IN ('decoded','partial','failed')
        AND json_extract(c.metadata,'$.capture_mode')='live'
        GROUP BY j.capture_session_key,j.norad_id
    """,(cutoff,))
    rates={str(days):dict(attempts=0,successful=0) for days in (1,7,30)}
    for _,norad,completed,ok in rows:
        if norad not in targets:
            continue
        for days,counts in rates.items():
            if stamp(completed) >= now.timestamp()-int(days)*86400:
                counts["attempts"]+=1
                counts["successful"]+=int(ok)
    return rates
