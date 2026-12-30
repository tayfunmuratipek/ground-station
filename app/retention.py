import logging

from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.database import get_connection


logger = logging.getLogger(__name__)

LISTENING_TASK_RETENTION_DAYS = 7
SATELLITE_PASS_RETENTION_DAYS = 7
CAPTURE_RETENTION_DAYS = 30
EXPIRED_CAPTURE_RETENTION_DAYS = 1
CANCELLED_CAPTURE_RETENTION_DAYS = 1
FAILED_CAPTURE_RETENTION_DAYS = 7

def _utc_now():
    return datetime.now(timezone.utc)


def _safe_sessions_cte():
    return """
        WITH old_sessions AS (
            SELECT cs.session_key
            FROM capture_sessions cs
            WHERE julianday(
                COALESCE(
                    cs.ended_at,
                    cs.updated_at,
                    cs.created_at
                )
            ) < julianday(
                CASE cs.status
                    WHEN 'expired' THEN ?
                    WHEN 'cancelled' THEN ?
                    WHEN 'failed' THEN ?
                    ELSE ?
                END
            )
            AND (
                cs.status IN (
                    'completed',
                    'cancelled',
                    'expired'
                )
                OR (
                    cs.status = 'failed'
                    AND cs.next_retry_at IS NULL
                    AND julianday(cs.planned_end_at)
                        < julianday(?)
                )
            )
        ),
        safe_sessions AS (
            SELECT cs.session_key
            FROM capture_sessions cs
            JOIN old_sessions old
              ON old.session_key = cs.session_key
            WHERE cs.iq_file_path IS NULL
            AND NOT EXISTS (
                SELECT 1
                FROM capture_segments seg
                WHERE seg.capture_session_key = cs.session_key
                  AND (
                      seg.status = 'recording'
                      OR json_extract(seg.metadata, '$.recovery_state') IS NOT NULL
                      OR (
                          seg.status = 'completed'
                          AND COALESCE(json_extract(seg.metadata, '$.capture_mode'), '') != 'dry_run'
                      )
                  )
            )
            AND NOT EXISTS (
                SELECT 1
                FROM decode_jobs dj
                WHERE dj.capture_session_key = cs.session_key
                   OR dj.capture_segment_id IN (
                       SELECT seg.id
                       FROM capture_segments seg
                       WHERE seg.capture_session_key = cs.session_key
                   )
            )
            AND NOT EXISTS (
                SELECT 1
                FROM capture_segments seg
                WHERE seg.capture_session_key = cs.session_key
                  AND (
                      seg.iq_file_path IS NOT NULL
                      OR json_array_length(
                          seg.metadata, '$.previous_iq_attempts'
                      ) > 0
                  )
            )
            AND NOT EXISTS (
                SELECT 1
                FROM messages m
                WHERE m.capture_session_key = cs.session_key
                   OR m.capture_segment_id IN (
                       SELECT seg.id
                       FROM capture_segments seg
                       WHERE seg.capture_session_key = cs.session_key
                   )
            )
        )
    """

def _reclaim_free_database_pages():
    minimum_free_bytes = 16 * 1024 * 1024
    maximum_pages = 4096

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        auto_vacuum = connection.execute(
            "PRAGMA auto_vacuum"
        ).fetchone()[0]

        if auto_vacuum != 2:
            return 0

        page_size = connection.execute(
            "PRAGMA page_size"
        ).fetchone()[0]

        free_pages = connection.execute(
            "PRAGMA freelist_count"
        ).fetchone()[0]

        if free_pages * page_size < minimum_free_bytes:
            return 0

        before_pages = connection.execute(
            "PRAGMA page_count"
        ).fetchone()[0]

        pages_to_reclaim = min(
            free_pages,
            maximum_pages,
        )

        connection.execute(
            f"PRAGMA incremental_vacuum({pages_to_reclaim})"
        ).fetchall()

        after_pages = connection.execute(
            "PRAGMA page_count"
        ).fetchone()[0]

        reclaimed_bytes = (
            before_pages - after_pages
        ) * page_size

    return reclaimed_bytes

def run_retention_report(now=None, delete=False):
    """
    Generate a retention report.

    By default this function is read-only.
    Records are deleted only when delete=True is explicitly supplied.

    Messages, radio frequencies and IQ files are never deleted.
    """

    if now is None:
        now = _utc_now()

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    listening_cutoff = (
        now - timedelta(days=LISTENING_TASK_RETENTION_DAYS)
    ).isoformat()

    pass_cutoff = (
        now - timedelta(days=SATELLITE_PASS_RETENTION_DAYS)
    ).isoformat()

    capture_cutoff = (
        now - timedelta(days=CAPTURE_RETENTION_DAYS)
    ).isoformat()

    expired_capture_cutoff = (
        now - timedelta(days=EXPIRED_CAPTURE_RETENTION_DAYS)
    ).isoformat()

    cancelled_capture_cutoff = (
        now - timedelta(days=CANCELLED_CAPTURE_RETENTION_DAYS)
    ).isoformat()

    failed_capture_cutoff = (
        now - timedelta(days=FAILED_CAPTURE_RETENTION_DAYS)
    ).isoformat()

    report = {
        "generated_at": now.isoformat(),
        "mode": "DELETE" if delete else "DRY RUN - READ ONLY",
        "listening_tasks": {},
        "satellite_passes": {},
        "capture_sessions": {},
        "capture_segments": {},
        "deleted": {},
    }

    with get_connection() as connection:
        if not delete:
            connection.execute("BEGIN")
            connection.execute("PRAGMA query_only = ON")
        # ---------------------------------------------------------
        # LISTENING TASKS
        # ---------------------------------------------------------

        rows = connection.execute(
            """
            SELECT status, COUNT(*) AS count
            FROM listening_tasks
            WHERE status IN ('completed', 'failed', 'skipped')
              AND julianday(set_at) < julianday(?)
            GROUP BY status
            """,
            (listening_cutoff,),
        ).fetchall()

        report["listening_tasks"] = {
            row["status"]: row["count"]
            for row in rows
        }

        report["listening_tasks"]["total_candidates"] = sum(
            report["listening_tasks"].values()
        )

        # ---------------------------------------------------------
        # SATELLITE PASSES
        # ---------------------------------------------------------
        row = connection.execute(
            """
            SELECT
                COUNT(*) AS old_total,
                COALESCE(
                    SUM(
                        CASE WHEN EXISTS (
                            SELECT 1
                            FROM listening_tasks lt
                            WHERE lt.norad_id = satellite_passes.norad_id
                              AND lt.rise_at = satellite_passes.rise_at
                              AND lt.set_at = satellite_passes.set_at
                              AND lt.status IN ('pending', 'active')
                        )
                        THEN 1 ELSE 0 END
                    ), 0
                ) AS protected,
                COALESCE(
                    SUM(
                        CASE WHEN NOT EXISTS (
                            SELECT 1
                            FROM listening_tasks lt
                            WHERE lt.norad_id = satellite_passes.norad_id
                              AND lt.rise_at = satellite_passes.rise_at
                              AND lt.set_at = satellite_passes.set_at
                              AND lt.status IN ('pending', 'active')
                        )
                        THEN 1 ELSE 0 END
                    ), 0
                ) AS total_candidates
            FROM satellite_passes
            WHERE julianday(set_at) < julianday(?)
            """,
            (pass_cutoff,),
        ).fetchone()

        report["satellite_passes"] = {
            "old_total": row["old_total"],
            "protected": row["protected"],
            "total_candidates": row["total_candidates"],
        }

        # ---------------------------------------------------------
        # CAPTURE SESSIONS
        # ---------------------------------------------------------

        cte = _safe_sessions_cte()

        capture_params = (
            expired_capture_cutoff,
            cancelled_capture_cutoff,
            failed_capture_cutoff,
            capture_cutoff,
            now.isoformat(),
        )

        row = connection.execute(
            cte
            + """
            SELECT
                (SELECT COUNT(*) FROM old_sessions)
                    AS old_terminal,

                (
                    SELECT COUNT(*)
                    FROM old_sessions old
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM safe_sessions safe
                        WHERE safe.session_key = old.session_key
                    )
                ) AS protected,

                (SELECT COUNT(*) FROM safe_sessions)
                    AS safe_candidates
            """,
            capture_params,
        ).fetchone()

        report["capture_sessions"] = {
            "old_terminal": row["old_terminal"],
            "protected": row["protected"],
            "safe_candidates": row["safe_candidates"],
        }

        # ---------------------------------------------------------
        # CAPTURE SEGMENTS
        # ---------------------------------------------------------

        row = connection.execute(
            cte
            + """
            SELECT COUNT(*) AS total_segments
            FROM capture_segments seg
            JOIN safe_sessions safe
              ON safe.session_key = seg.capture_session_key
            WHERE seg.iq_file_path IS NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM messages m
                  WHERE m.capture_segment_id = seg.id
                     OR m.capture_session_key = seg.capture_session_key
              )
            """,
            capture_params,
        ).fetchone()

        report["capture_segments"] = {
            "safe_candidates": row["total_segments"]
        }

        # ---------------------------------------------------------
        # OPTIONAL DELETION
        # ---------------------------------------------------------

        if delete:
            # The report queries can take over a minute on a large live DB.
            # Acquire the writer lock only for the guarded deletions below;
            # each DELETE rechecks eligibility against current rows.
            connection.execute("BEGIN IMMEDIATE")
            deleted = {}

            # Delete eligible listening tasks.
            cursor = connection.execute(
                """
                DELETE FROM listening_tasks
                WHERE status IN ('completed', 'failed', 'skipped')
                  AND julianday(set_at) < julianday(?)
                """,
                (listening_cutoff,),
            )
            deleted["listening_tasks"] = cursor.rowcount

            # Delete old satellite passes without pending or active tasks.
            cursor = connection.execute(
                """
                DELETE FROM satellite_passes
                WHERE julianday(set_at) < julianday(?)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM listening_tasks lt
                      WHERE lt.norad_id = satellite_passes.norad_id
                        AND lt.rise_at = satellite_passes.rise_at
                        AND lt.set_at = satellite_passes.set_at
                        AND lt.status IN ('pending', 'active')
                  )
                """,
                (pass_cutoff,),
            )
            deleted["satellite_passes"] = cursor.rowcount

            # Delete safe segments first.
            cursor = connection.execute(
                cte
                + """
                DELETE FROM capture_segments
                WHERE capture_session_key IN (
                    SELECT session_key FROM safe_sessions
                )
                AND iq_file_path IS NULL
                AND NOT EXISTS (
                    SELECT 1
                    FROM messages m
                    WHERE m.capture_segment_id = capture_segments.id
                       OR m.capture_session_key =
                          capture_segments.capture_session_key
                )
                """,
                capture_params,
            )

            deleted["capture_segments"] = connection.execute(
                "SELECT changes()"
            ).fetchone()[0]

            # Delete eligible sessions after their segments.
            cursor = connection.execute(
                cte
                + """
                DELETE FROM capture_sessions
                WHERE session_key IN (
                    SELECT session_key FROM safe_sessions
                )
                """,
                capture_params,
            )

            deleted["capture_sessions"] = connection.execute(
                "SELECT changes()"
            ).fetchone()[0]

            report["deleted"] = deleted

        database_path = connection.execute("PRAGMA database_list").fetchone()["file"]
        database_files = {}
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                database_files[suffix or "main"] = Path(database_path + suffix).stat().st_size
            except FileNotFoundError:
                database_files[suffix or "main"] = 0
        report["database_bytes"] = database_files

    if delete:
        try:
            reclaimed_bytes = _reclaim_free_database_pages()

            if reclaimed_bytes > 0:
                logger.info(
                    "Incremental vacuum reclaimed %.2f MiB",
                    reclaimed_bytes / 1048576,
                )

        except Exception:
            logger.exception(
                "Incremental vacuum failed after retention"
            )

    logger.info("Retention report: %s", report)

    print("\n========== RETENTION REPORT ==========")
    print(f"Generated at: {report['generated_at']}")
    print(f"Mode: {report['mode']}")

    print("\nListening tasks:")
    print(f"  Candidates: {report['listening_tasks']}")

    print("\nSatellite passes:")
    print(f"  Old total: {report['satellite_passes']['old_total']}")
    print(f"  Protected: {report['satellite_passes']['protected']}")
    print(
        f"  Safe candidates: "
        f"{report['satellite_passes']['total_candidates']}"
    )

    print("\nCapture sessions:")
    print(f"  Old terminal: {report['capture_sessions']['old_terminal']}")
    print(f"  Protected: {report['capture_sessions']['protected']}")
    print(f"  Safe candidates: {report['capture_sessions']['safe_candidates']}")

    print("\nCapture segments:")
    print(f"  Safe candidates: {report['capture_segments']['safe_candidates']}")

    if delete:
        print("\nDeleted records:")
        for table, count in report["deleted"].items():
            print(f"  {table}: {count}")
    else:
        print("\nNo records were deleted.")

    print("\nMessages: NEVER automatically deleted")
    print("Radio frequencies: NEVER automatically deleted")
    print("IQ files: NEVER automatically deleted")
    print("======================================\n")

    return report
