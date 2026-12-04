import logging

from datetime import datetime, timedelta, timezone

from app.database import get_connection


logger = logging.getLogger(__name__)

LISTENING_TASK_RETENTION_DAYS = 7
SATELLITE_PASS_RETENTION_DAYS = 7
CAPTURE_RETENTION_DAYS = 30


def _utc_now():
    return datetime.now(timezone.utc)


def _safe_sessions_cte():
    return """
        WITH safe_sessions AS (
            SELECT cs.session_key
            FROM capture_sessions cs
            WHERE julianday(
                COALESCE(
                    cs.ended_at,
                    cs.updated_at,
                    cs.created_at
                )
            ) < julianday(?)
            AND (
                cs.status IN ('completed', 'cancelled', 'expired')
                OR (
                    cs.status = 'failed'
                    AND cs.attempts >= cs.max_attempts
                    AND cs.next_retry_at IS NULL
                )
            )
            AND cs.iq_file_path IS NULL
            AND NOT EXISTS (
                SELECT 1
                FROM capture_segments seg
                WHERE seg.capture_session_key = cs.session_key
                  AND seg.iq_file_path IS NOT NULL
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

        row = connection.execute(
            cte
            + """
            SELECT
                (
                    SELECT COUNT(*)
                    FROM capture_sessions cs
                    WHERE julianday(
                        COALESCE(
                            cs.ended_at,
                            cs.updated_at,
                            cs.created_at
                        )
                    ) < julianday(?)
                    AND (
                        cs.status IN (
                            'completed',
                            'cancelled',
                            'expired'
                        )
                        OR (
                            cs.status = 'failed'
                            AND cs.attempts >= cs.max_attempts
                            AND cs.next_retry_at IS NULL
                        )
                    )
                ) AS old_terminal,

                (
                    SELECT COUNT(*)
                    FROM capture_sessions cs
                    JOIN (
                        SELECT cs2.session_key
                        FROM capture_sessions cs2
                        WHERE julianday(
                            COALESCE(
                                cs2.ended_at,
                                cs2.updated_at,
                                cs2.created_at
                            )
                        ) < julianday(?)
                        AND (
                            cs2.status IN (
                                'completed',
                                'cancelled',
                                'expired'
                            )
                            OR (
                                cs2.status = 'failed'
                                AND cs2.attempts >= cs2.max_attempts
                                AND cs2.next_retry_at IS NULL
                            )
                        )
                    ) old_sessions
                    ON old_sessions.session_key = cs.session_key
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM safe_sessions safe
                        WHERE safe.session_key = cs.session_key
                    )
                ) AS protected,

                (SELECT COUNT(*) FROM safe_sessions)
                    AS safe_candidates
            """,
            (capture_cutoff, capture_cutoff, capture_cutoff),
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
            (capture_cutoff,),
        ).fetchone()

        report["capture_segments"] = {
            "safe_candidates": row["total_segments"]
        }

        # ---------------------------------------------------------
        # OPTIONAL DELETION
        # ---------------------------------------------------------

        if delete:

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
                (capture_cutoff,),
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
                (capture_cutoff,),
            )

            deleted["capture_sessions"] = connection.execute(
                "SELECT changes()"
            ).fetchone()[0]

            report["deleted"] = deleted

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
