"""Reclaim completed live IQ after decoder and publication acknowledgement."""
import json
import logging
import shutil
from pathlib import Path
from app import database
from app.science_priority import EQSL_IDS, protected_science_norad_ids


log = logging.getLogger(__name__)

_missing_iq_reported = set()


def outstanding():
    with database.get_connection() as db:
        return db.execute("""
            SELECT count(*) FROM capture_segments s JOIN capture_sessions c
            ON c.session_key=s.capture_session_key
            WHERE s.status='completed' AND s.iq_file_path IS NOT NULL
              AND json_extract(c.metadata,'$.capture_mode')='live'
        """).fetchone()[0]


# Messages and receipts are the archive. Keep the samples while any consumer
# still needs them, including the interval before the publisher enrolls a row.
# Check both before detaching a path and on replay of the durable unlink queue.
LEGACY_PROTECTED_NORAD_IDS = frozenset({
    57166, 59051, 55012, 39430, 44530, 40012, 46494,
})

PROTECTED_NORAD_IDS = (
    LEGACY_PROTECTED_NORAD_IDS | protected_science_norad_ids() | EQSL_IDS
)

PROTECTED_NORAD_SQL = ",".join(
    str(norad) for norad in sorted(PROTECTED_NORAD_IDS)
)

SCIENCE_AGE_GUARD = f"""
      AND (julianday(CASE
          WHEN json_extract(s.metadata,'$.recovery_state')='finalized'
          THEN coalesce(s.ended_at,s.started_at)
          ELSE s.ended_at END) <= julianday('now','-24 hours')
           OR (NOT EXISTS (SELECT 1 FROM decode_jobs j WHERE j.capture_segment_id=s.id
                           AND (lower(j.decoder_name)='satdump' OR j.norad_id IN ({PROTECTED_NORAD_SQL})))
               AND NOT EXISTS (SELECT 1 FROM json_each(s.metadata,'$.tasks') task
                               WHERE cast(json_extract(task.value,'$.norad_id') AS INTEGER) IN ({PROTECTED_NORAD_SQL}))
               AND coalesce(json_extract(s.metadata,'$.continuous_lrpt'),0)=0))
"""

OPEN_JOBS_GUARD = """
      AND NOT EXISTS (SELECT 1 FROM decode_jobs j WHERE j.capture_segment_id=s.id
          AND (j.status IN ('pending','processing') OR j.next_retry_at IS NOT NULL
               OR lower(coalesce(j.last_error,'')) LIKE '%locked%'))
"""
SAFE_JOBS = SCIENCE_AGE_GUARD + OPEN_JOBS_GUARD
# Emergency cleanup may reclaim young science IQ, but not unfinished work.
SAFE_JOBS_LOW_SPACE = OPEN_JOBS_GUARD

# A disabled audio job may be retired without an attempt. Never use
# an empty job list, a pending dispatch or a database lock as evidence.
TERMINAL_UNSUPPORTED = """
    (EXISTS (SELECT 1 FROM decode_jobs u WHERE u.capture_segment_id=s.id)
     AND NOT EXISTS (SELECT 1 FROM decode_jobs u WHERE u.capture_segment_id=s.id
          AND (u.status IS NOT 'unsupported' OR u.completed_at IS NULL
               OR u.next_retry_at IS NOT NULL OR lower(coalesce(u.last_error,'')) LIKE '%locked%'))
     AND NOT EXISTS (SELECT 1 FROM messages m LEFT JOIN public_publish_queue q ON q.message_id=m.id
          LEFT JOIN public_publish_batches b ON b.id=q.batch_id
          WHERE m.capture_segment_id=s.id AND m.decode_status='decoded' AND b.confirmed_at IS NULL))
"""

READY = """
    SELECT s.id,s.iq_file_path,s.file_size_bytes,s.metadata
    FROM capture_segments s JOIN capture_sessions c ON c.session_key=s.capture_session_key
    WHERE s.status='completed'
      AND (
          json_extract(s.metadata,'$.recovery_state') IS NULL
          OR (
              json_extract(s.metadata,'$.recovery_state')='finalized'
              AND json_extract(s.metadata,'$.iq_verified')=1
              AND julianday(coalesce(s.ended_at,s.started_at))
                  <= julianday('now','-24 hours')
          )
      )
      AND json_extract(s.metadata,'$.decode_dispatch_error') IS NULL
      AND (EXISTS (SELECT 1 FROM decode_jobs j WHERE j.capture_segment_id=s.id
                   AND j.status IN ('decoded','partial','failed') AND j.attempt_count>0
                   AND j.completed_at IS NOT NULL AND lower(coalesce(j.last_error,'')) NOT LIKE '%locked%')
           OR """ + TERMINAL_UNSUPPORTED + """
           OR EXISTS (SELECT 1 FROM messages m WHERE m.capture_segment_id=s.id
                      AND m.decode_status='decoded'))
      AND s.iq_file_path IS NOT NULL
      AND json_extract(c.metadata,'$.capture_mode')='live'
      AND coalesce(json_extract(s.metadata,'$.decode_dispatch_pending'),0)=0
""" + SAFE_JOBS + """
      AND NOT EXISTS (SELECT 1 FROM messages m
          LEFT JOIN public_publish_queue q ON q.message_id=m.id
          LEFT JOIN public_publish_batches b ON b.id=q.batch_id
          WHERE m.capture_segment_id=s.id AND b.confirmed_at IS NULL
          AND (q.message_id IS NOT NULL OR (m.decode_status='decoded'
              AND m.id > coalesce((SELECT message_cursor FROM public_publish_auto WHERE singleton=1),0)
              AND (m.decoder='orbcomm' OR m.message_type IN ('aprs_telemetry','satellite_media',
                  'lora_frame','satellite_measurements')))))
      AND NOT EXISTS (SELECT 1 FROM capture_segments other
          WHERE other.id<>s.id AND other.iq_file_path=s.iq_file_path)
"""
READY_LOW_SPACE = READY.replace(SAFE_JOBS, SAFE_JOBS_LOW_SPACE)


def owned_pair(root, path):
    iq = Path(path)
    sidecar = iq.with_suffix('.json')
    if (not iq.is_absolute() or not iq.is_relative_to(root) or iq.resolve() != iq
            or not iq.match('capture_*.iq') or sidecar.is_symlink() or iq.is_symlink()):
        raise ValueError('Unsafe recording path')
    return iq, sidecar


def review_samples(db, budget=20 * 1024**3):
    """Retain unsuccessful IQ segments within age and byte limits."""
    rows = db.execute("""
        SELECT s.id, s.file_size_bytes,
               MAX(j.status='failed') AS failed,
               MAX(j.decoder_name='satdump') AS weather
        FROM decode_jobs j
        JOIN capture_segments s ON s.id=j.capture_segment_id
        JOIN capture_sessions c ON c.session_key=s.capture_session_key
        WHERE s.status='completed'
          AND s.iq_file_path IS NOT NULL
          AND s.file_size_bytes>0
          AND json_extract(c.metadata,'$.capture_mode')='live'
          AND j.next_retry_at IS NULL
          AND (
              (j.status='failed'
               AND datetime(j.completed_at)>=datetime('now','-24 hours'))
              OR
              (j.status='partial'
               AND datetime(j.completed_at)>=datetime('now','-24 hours'))
          )
        GROUP BY s.id,s.file_size_bytes
        ORDER BY failed DESC,weather DESC,s.id DESC
    """)
    keep = set()
    for sid, size, _, _ in rows:
        if size > budget:
            continue
        keep.add(sid)
        budget -= size
    return keep



def reclaim(root, limit=32, *, review=False, min_free_bytes=15*1024**3,
            target_bytes=None, oldest_first=False, with_stats=False,
            allow_young_science=False):
    root = Path(root).resolve(strict=True)
    if target_bytes is not None and target_bytes <= 0:
        raise ValueError('target_bytes must be positive')
    ready = READY_LOW_SPACE if allow_young_science else READY
    safe_jobs = SAFE_JOBS_LOW_SPACE if allow_young_science else SAFE_JOBS
    with database.get_connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS iq_unlink_queue(
            segment_id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL)""")
        keep = set()
        if review and shutil.disk_usage(root).free > min_free_bytes + 3*1024**3:
            keep = review_samples(db)
        order = ('julianday(coalesce(s.started_at,s.ended_at)),s.id'
                 if oldest_first else 's.id')
        candidates = [row for row in db.execute(ready + ' ORDER BY ' + order + ' LIMIT ?',
                      (limit + len(keep),)) if row[0] not in keep][:limit]
    scheduled_bytes = 0
    for sid, path, size, metadata in candidates:
        if target_bytes is not None and scheduled_bytes >= target_bytes:
            break
        try:
            iq, sidecar = owned_pair(root, path)

            try:
                iq.lstat()
                iq_missing = False
            except FileNotFoundError:
                iq_missing = True

            try:
                sidecar.lstat()
                sidecar_missing = False
            except FileNotFoundError:
                sidecar_missing = True

            if sidecar_missing:
                missing_key = (
                    sid, path, iq_missing, sidecar_missing
                )

                if missing_key not in _missing_iq_reported:
                    log.warning(
                        "IQ retention deferred for segment %s: "
                        "IQ missing=%s, metadata missing=%s",
                        sid, iq_missing, sidecar_missing,
                    )

                    if len(_missing_iq_reported) >= 4096:
                        _missing_iq_reported.clear()

                    _missing_iq_reported.add(missing_key)

                continue

            info = json.loads(sidecar.read_text())
            if (info.get('capture_segment_id') != sid or info.get('file_path') != path
                    or info.get('sha256') != json.loads(metadata).get('iq_sha256')
                    or not info.get('sha256')
                    or (not iq_missing and iq.stat().st_size != size)):
                log.warning('IQ ownership mismatch for segment %s', sid)
                continue
        except (OSError, ValueError, AttributeError):
            log.exception('Unable to verify IQ for segment %s', sid)
            continue
        with database.get_connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(ready + ' AND s.id=? AND s.iq_file_path=?', (sid,path)).fetchone():
                continue
            if iq_missing:
                try:
                    iq.lstat()
                except FileNotFoundError:
                    pass
                else:
                    continue

                if not sidecar.is_file() or sidecar.is_symlink():
                    continue

                log.info(
                    "Reconciling missing IQ reference for segment %s", sid
                )

            db.execute("INSERT INTO iq_unlink_queue VALUES(?,?)", (sid,path))
            db.execute("""UPDATE capture_segments SET iq_file_path=NULL,file_size_bytes=NULL,
                metadata=json_set(json_remove(metadata,'$.iq_metadata_file_path'),
                '$.original_iq_bytes',file_size_bytes,'$.iq_reclaimed_at',CURRENT_TIMESTAMP),
                updated_at=CURRENT_TIMESTAMP
                WHERE id=?""", (sid,))
            db.execute("UPDATE capture_sessions SET iq_file_path=NULL,file_size_bytes=NULL WHERE iq_file_path=?", (path,))
            db.execute("UPDATE messages SET raw_file_path=NULL WHERE capture_segment_id=? AND raw_file_path=?", (sid,path))
            if not iq_missing:
                scheduled_bytes += size or 0
    # Crash safe: paths are durable before unlink and never reused by the writer.
    with database.get_connection() as db:
        pending = db.execute("""
            SELECT q.segment_id,q.path FROM iq_unlink_queue q
            JOIN capture_segments s ON s.id=q.segment_id
            WHERE s.status='completed' AND s.iq_file_path IS NULL
              AND json_extract(s.metadata,'$.iq_reclaimed_at') IS NOT NULL
              AND coalesce(json_extract(s.metadata,'$.decode_dispatch_pending'),0)=0
              AND (
          json_extract(s.metadata,'$.recovery_state') IS NULL
          OR (
              json_extract(s.metadata,'$.recovery_state')='finalized'
              AND json_extract(s.metadata,'$.iq_verified')=1
              AND julianday(coalesce(s.ended_at,s.started_at))
                  <= julianday('now','-24 hours')
          )
      )
              AND json_extract(s.metadata,'$.decode_dispatch_error') IS NULL
              AND NOT EXISTS (SELECT 1 FROM capture_segments other WHERE other.iq_file_path=q.path)
        """ + safe_jobs + """
              AND (EXISTS (SELECT 1 FROM decode_jobs j WHERE j.capture_segment_id=s.id
                           AND j.status IN ('decoded','partial','failed') AND j.attempt_count>0
                           AND j.completed_at IS NOT NULL AND lower(coalesce(j.last_error,'')) NOT LIKE '%locked%')
                   OR """ + TERMINAL_UNSUPPORTED + """
                   OR EXISTS (SELECT 1 FROM messages m WHERE m.capture_segment_id=s.id
                              AND m.decode_status='decoded'))
        """).fetchall()
    removed = 0
    removed_bytes = 0
    for sid,path in pending:
        try:
            iq, _ = owned_pair(root,path)
            size = iq.stat().st_size if iq.is_file() else 0
            for file in owned_pair(root,path):
                file.unlink(missing_ok=True)
        except (OSError,ValueError):
            log.exception('IQ unlink deferred for segment %s',sid)
            continue
        with database.get_connection() as db:
            db.execute('DELETE FROM iq_unlink_queue WHERE segment_id=? AND path=?',(sid,path))
        removed += 1
        removed_bytes += size
    if removed:
        log.info("Reclaimed %s finished live IQ segments", removed)
    return (removed, removed_bytes) if with_stats else removed


def reclaim_low_space(root, *, trigger_free_bytes=30*1024**3,
                      target_bytes=5*1024**3):
    """Free one oldest-first 5 GiB batch when the raw volume crosses 30 GiB."""
    root = Path(root).resolve(strict=True)
    if shutil.disk_usage(root).free >= trigger_free_bytes:
        return 0
    freed = 0
    for _ in range(3):
        removed, batch_bytes = reclaim(root, limit=10000, review=False,
                                       target_bytes=target_bytes-freed,
                                       oldest_first=True, with_stats=True,
                                       allow_young_science=True)
        freed += batch_bytes
        if freed >= target_bytes or removed == 0:
            break
    log.warning('Low-space IQ cleanup freed %.2f GiB of %.2f GiB requested',
                freed/1024**3, target_bytes/1024**3)
    return freed
