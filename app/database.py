import hashlib
import json
import sqlite3

from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from app.signal_identity import build_signal_key

DATABASE_PATH = Path(
    "/var/lib/ground-station/database/groundstation.db"
)

DATABASE_MAX_BYTES = None


def configure_database(database_path, max_bytes=None):
    global DATABASE_PATH, DATABASE_MAX_BYTES

    if not database_path:
        raise ValueError("Database path is required")

    if max_bytes is not None and int(max_bytes) < 64 * 1024:
        raise ValueError("Database budget must be at least 64 KiB")
    DATABASE_PATH = Path(database_path)
    DATABASE_MAX_BYTES = int(max_bytes) if max_bytes is not None else None


@contextmanager
def get_connection(database_path=None):
    connection = sqlite3.connect(
        DATABASE_PATH if database_path is None else database_path,
        timeout=30,
    )
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if DATABASE_MAX_BYTES is not None:
            page_size = connection.execute("PRAGMA page_size").fetchone()[0]
            pages = DATABASE_MAX_BYTES // page_size
            connection.execute(f"PRAGMA max_page_count = {pages}").fetchone()
        with connection:
            yield connection
    finally:
        connection.close()

def _task_key(task):
    identity = [
        int(task["norad_id"]),
        str(task["rise_at"]),
        str(task["set_at"]),
        format(float(task["low_hz"]), ".12g"),
        format(float(task["high_hz"]), ".12g"),
    ]

    encoded = json.dumps(
        identity,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def _normalize_timestamp(value):
    if value is None:
        return datetime.now(timezone.utc).isoformat()

    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value))

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc).isoformat()

def _migrate_capture_sessions_expired(connection):
    table = connection.execute("""
        SELECT sql
        FROM sqlite_master
        WHERE type = 'table'
          AND name = 'capture_sessions'
    """).fetchone()

    if table is None:
        return

    if "'expired'" in (table["sql"] or ""):
        return

    connection.execute("""
        CREATE TABLE capture_sessions_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_key TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (
                    status IN (
                        'planned',
                        'waiting',
                        'capturing',
                        'completed',
                        'failed',
                        'cancelled',
                        'expired'
                    )
                ),
            started_at TEXT,
            ended_at TEXT,
            planned_start_at TEXT NOT NULL,
            planned_end_at TEXT NOT NULL,
            center_frequency_hz REAL NOT NULL,
            low_hz REAL NOT NULL,
            high_hz REAL NOT NULL,
            bandwidth_hz INTEGER NOT NULL,
            sample_rate_hz INTEGER,
            device_name TEXT,
            gain_db REAL,
            iq_file_path TEXT,
            file_size_bytes INTEGER,
            task_count INTEGER NOT NULL DEFAULT 0,
            satellite_count INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            next_retry_at TEXT,
            CHECK (planned_end_at > planned_start_at),
            CHECK (high_hz >= low_hz),
            CHECK (bandwidth_hz > 0)
        )
    """)

    columns = [
        row["name"]
        for row in connection.execute(
            "PRAGMA table_info(capture_sessions)"
        ).fetchall()
    ]

    required_columns = {
        "id",
        "session_key",
        "status",
        "started_at",
        "ended_at",
        "planned_start_at",
        "planned_end_at",
        "center_frequency_hz",
        "low_hz",
        "high_hz",
        "bandwidth_hz",
        "sample_rate_hz",
        "device_name",
        "gain_db",
        "iq_file_path",
        "file_size_bytes",
        "task_count",
        "satellite_count",
        "error_message",
        "metadata",
        "created_at",
        "updated_at",
        "attempts",
        "max_attempts",
        "next_retry_at",
    }

    missing = required_columns - set(columns)

    if missing:
        raise RuntimeError(
            "Cannot migrate capture_sessions; missing columns: "
            + ", ".join(sorted(missing))
        )

    column_sql = ", ".join(f'"{name}"' for name in columns)

    connection.execute(
        f"""
        INSERT INTO capture_sessions_new ({column_sql})
        SELECT {column_sql}
        FROM capture_sessions
        """
    )
    segments_table = connection.execute("""
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name = 'capture_segments'
    """).fetchone()

    decode_jobs_table = connection.execute("""
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name = 'decode_jobs'
    """).fetchone()

    if segments_table is not None:
        connection.execute("""
            CREATE TEMP TABLE capture_segments_migration_backup AS
            SELECT *
            FROM capture_segments
        """)

    if decode_jobs_table is not None:
        connection.execute("""
            CREATE TEMP TABLE decode_jobs_migration_backup AS
            SELECT *
            FROM decode_jobs
        """)

    connection.execute("DROP TABLE capture_sessions")

    connection.execute("""
        ALTER TABLE capture_sessions_new
        RENAME TO capture_sessions
    """)

    if segments_table is not None:
        connection.execute("""
            INSERT INTO capture_segments
            SELECT *
            FROM capture_segments_migration_backup
        """)

        connection.execute("""
            DROP TABLE capture_segments_migration_backup
        """)

    if decode_jobs_table is not None:
        connection.execute("""
            INSERT INTO decode_jobs
            SELECT *
            FROM decode_jobs_migration_backup
        """)

        connection.execute("""
            DROP TABLE decode_jobs_migration_backup
        """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_capture_sessions_status
        ON capture_sessions(status, planned_start_at)
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_capture_sessions_started
        ON capture_sessions(started_at)
    """)

def _migrate_decode_jobs_signal_key(connection):
    columns = [
        row["name"]
        for row in connection.execute(
            "PRAGMA table_info(decode_jobs)"
        ).fetchall()
    ]

    if "signal_key" in columns:
        return

    connection.execute(
        "SAVEPOINT decode_jobs_signal_migration"
    )

    try:
        table = connection.execute(
            """
            SELECT sql
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'decode_jobs'
            """
        ).fetchone()

        if table is None:
            raise RuntimeError("Decode jobs table is missing")

        sequence = connection.execute(
            """
            SELECT seq
            FROM sqlite_sequence
            WHERE name = 'decode_jobs'
            """
        ).fetchone()

        old_sequence = (
            int(sequence["seq"])
            if sequence is not None
            else 0
        )

        old_count = connection.execute(
            "SELECT COUNT(*) FROM decode_jobs"
        ).fetchone()[0]

        connection.execute("""
            CREATE TABLE decode_jobs_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                capture_segment_id INTEGER NOT NULL,
                capture_session_key TEXT NOT NULL,
                norad_id INTEGER NOT NULL,
                decoder_name TEXT NOT NULL,
                fallback_engine TEXT,
                frame_counts TEXT,
                decoder_version TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        status IN (
                            'pending',
                            'processing',
                            'decoded',
                            'partial',
                            'failed',
                            'unsupported'
                        )
                    ),
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                next_retry_at TEXT,
                started_at TEXT,
                completed_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                decode_context TEXT NOT NULL DEFAULT '{}',
                signal_key TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (capture_segment_id)
                    REFERENCES capture_segments(id)
                    ON DELETE CASCADE,
                FOREIGN KEY (capture_session_key)
                    REFERENCES capture_sessions(session_key)
                    ON DELETE CASCADE,
                UNIQUE (
                    capture_segment_id,
                    norad_id,
                    decoder_name,
                    decoder_version,
                    signal_key
                )
            )
        """)

        column_sql = ", ".join(
            f'"{name}"' for name in columns
        )

        placeholders = ", ".join(
            "?" for _ in range(len(columns) + 1)
        )

        rows = connection.execute(
            "SELECT * FROM decode_jobs ORDER BY id"
        )

        for row in rows:
            try:
                saved = json.loads(row["decode_context"])

                signal_key = build_signal_key(
                    saved["context"],
                    data_formats=saved.get("data_formats"),
                    symbol_rate=saved.get("symbol_rate"),
                )

            except (
                KeyError,
                TypeError,
                ValueError,
                OverflowError,
                AttributeError,
            ):
                signal_key = f"legacy:{row['id']}"

            connection.execute(
                f"""
                INSERT INTO decode_jobs_new (
                    {column_sql},
                    signal_key
                )
                VALUES ({placeholders})
                """,
                (
                    *(row[name] for name in columns),
                    signal_key,
                ),
            )

        new_count = connection.execute(
            "SELECT COUNT(*) FROM decode_jobs_new"
        ).fetchone()[0]

        if old_count != new_count:
            raise RuntimeError(
                "Decode job migration row count mismatch"
            )

        connection.execute("DROP TABLE decode_jobs")

        connection.execute("""
            ALTER TABLE decode_jobs_new
            RENAME TO decode_jobs
        """)

        current_sequence = connection.execute(
            """
            SELECT seq
            FROM sqlite_sequence
            WHERE name = 'decode_jobs'
            """
        ).fetchone()

        if current_sequence is None:
            connection.execute(
                """
                INSERT INTO sqlite_sequence (name, seq)
                VALUES ('decode_jobs', ?)
                """,
                (old_sequence,),
            )

        elif int(current_sequence["seq"]) < old_sequence:
            connection.execute(
                """
                UPDATE sqlite_sequence
                SET seq = ?
                WHERE name = 'decode_jobs'
                """,
                (old_sequence,),
            )

        violations = connection.execute(
            "PRAGMA foreign_key_check(decode_jobs)"
        ).fetchall()

        if violations:
            raise RuntimeError(
                "Decode job migration foreign key violation"
            )

        connection.execute(
            "RELEASE SAVEPOINT decode_jobs_signal_migration"
        )

    except Exception:
        connection.execute(
            "ROLLBACK TO SAVEPOINT decode_jobs_signal_migration"
        )

        connection.execute(
            "RELEASE SAVEPOINT decode_jobs_signal_migration"
        )

        raise

def initialize_database():
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        connection.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                satellite_name TEXT,
                norad_id INTEGER,
                captured_at TEXT NOT NULL,
                frequency_hz REAL,
                signal_strength_db REAL,
                decoder TEXT,
                message_type TEXT,
                message_content TEXT,
                raw_file_path TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_messages_captured_at
            ON messages(captured_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_messages_norad_id
            ON messages(norad_id)
        """)

        message_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(messages)"
            ).fetchall()
        }

        message_migrations = {
            "modulation": (
                "ALTER TABLE messages ADD COLUMN modulation TEXT"
            ),
            "protocol": (
                "ALTER TABLE messages ADD COLUMN protocol TEXT"
            ),
            "decoder_version": (
                "ALTER TABLE messages ADD COLUMN decoder_version TEXT"
            ),
            "payload_hex": (
                "ALTER TABLE messages ADD COLUMN payload_hex TEXT"
            ),
            "decode_status": (
                "ALTER TABLE messages ADD COLUMN decode_status TEXT"
            ),
            "capture_session_key": (
                "ALTER TABLE messages ADD COLUMN capture_session_key TEXT"
            ),
            "metadata": (
                "ALTER TABLE messages ADD COLUMN metadata TEXT"
            ),
            "dedupe_key": (
                "ALTER TABLE messages ADD COLUMN dedupe_key TEXT"
            ),
        }

        for column_name, migration_sql in message_migrations.items():
            if column_name not in message_columns:
                connection.execute(migration_sql)

        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_dedupe_key
            ON messages(dedupe_key)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_orbcomm_epoch
            ON messages(lower(substr(payload_hex,3,2)), lower(substr(payload_hex,35,10)))
            WHERE decoder='orbcomm' AND decode_status='decoded'
        """)

        if "capture_segment_id" not in message_columns:
            connection.execute("""
                ALTER TABLE messages
                ADD COLUMN capture_segment_id INTEGER
            """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_messages_capture_segment
            ON messages(capture_segment_id)
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS satellite_passes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norad_id INTEGER NOT NULL,
                satellite_name TEXT NOT NULL,
                rise_at TEXT NOT NULL,
                set_at TEXT NOT NULL,
                max_elevation_deg REAL NOT NULL,
                sources TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(norad_id, rise_at, set_at)
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_passes_rise_at
            ON satellite_passes(rise_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_passes_norad_id
            ON satellite_passes(norad_id)
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS radio_frequencies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norad_id INTEGER NOT NULL,
                description TEXT,
                low_hz REAL NOT NULL,
                high_hz REAL NOT NULL,
                source TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(
                    norad_id,
                    low_hz,
                    high_hz,
                    source,
                    mode,
                    status
                )
            )
        """)

        radio_frequency_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(radio_frequencies)"
            ).fetchall()
        }

        radio_frequency_migrations = {
            "modulation": (
                "ALTER TABLE radio_frequencies ADD COLUMN modulation TEXT"
            ),
            "baudrate": (
                "ALTER TABLE radio_frequencies ADD COLUMN baudrate INTEGER"
            ),
            "framing": (
                "ALTER TABLE radio_frequencies ADD COLUMN framing TEXT"
            ),
            "transmitter_name": (
                "ALTER TABLE radio_frequencies ADD COLUMN transmitter_name TEXT"
            ),
            "frequency_type": (
                "ALTER TABLE radio_frequencies ADD COLUMN frequency_type TEXT NOT NULL DEFAULT 'range'"
            ),
        }

        for column_name, migration_sql in radio_frequency_migrations.items():
            if column_name not in radio_frequency_columns:
                connection.execute(migration_sql)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_radio_norad_id
            ON radio_frequencies(norad_id)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_radio_frequency
            ON radio_frequencies(low_hz, high_hz)
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS listening_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_key TEXT NOT NULL UNIQUE,

                norad_id INTEGER NOT NULL,
                satellite_name TEXT NOT NULL,

                rise_at TEXT NOT NULL,
                set_at TEXT NOT NULL,

                low_hz REAL NOT NULL,
                high_hz REAL NOT NULL,
                center_frequency_hz REAL NOT NULL,

                max_elevation_deg REAL,

                modes TEXT NOT NULL DEFAULT '[]',
                mode_classification TEXT NOT NULL DEFAULT '{}',
                sources TEXT NOT NULL DEFAULT '[]',

                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        status IN (
                            'pending',
                            'active',
                            'completed',
                            'failed',
                            'skipped'
                        )
                    ),

                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,

                started_at TEXT,
                completed_at TEXT,

                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        listening_task_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(listening_tasks)"
            ).fetchall()
        }

        if "transmitters" not in listening_task_columns:
            connection.execute("""
                ALTER TABLE listening_tasks
                ADD COLUMN transmitters TEXT NOT NULL DEFAULT '[]'
            """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_listening_tasks_status_rise
            ON listening_tasks(status, rise_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_listening_tasks_norad
            ON listening_tasks(norad_id)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_listening_tasks_set_at
            ON listening_tasks(set_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_listening_tasks_pass_identity
            ON listening_tasks(
                norad_id, low_hz, high_hz,
                status, rise_at, set_at
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS capture_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                session_key TEXT NOT NULL UNIQUE,

                status TEXT NOT NULL DEFAULT 'planned'
                    CHECK (
                        status IN (
                            'planned',
                            'waiting',
                            'capturing',
                            'completed',
                            'failed',
                            'cancelled'
                        )
                    ),

                started_at TEXT,
                ended_at TEXT,

                planned_start_at TEXT NOT NULL,
                planned_end_at TEXT NOT NULL,

                center_frequency_hz REAL NOT NULL,
                low_hz REAL NOT NULL,
                high_hz REAL NOT NULL,
                bandwidth_hz INTEGER NOT NULL,

                sample_rate_hz INTEGER,
                device_name TEXT,
                gain_db REAL,

                iq_file_path TEXT,
                file_size_bytes INTEGER,

                task_count INTEGER NOT NULL DEFAULT 0,
                satellite_count INTEGER NOT NULL DEFAULT 0,

                error_message TEXT,
                metadata TEXT NOT NULL DEFAULT '{}',

                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,

                CHECK (planned_end_at > planned_start_at),
                CHECK (high_hz >= low_hz),
                CHECK (bandwidth_hz > 0)
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS capture_segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                capture_session_key TEXT NOT NULL,
                segment_index INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'planned'
                    CHECK (
                        status IN (
                            'planned',
                            'recording',
                            'completed',
                            'failed',
                            'cancelled'
                        )
                    ),
                started_at TEXT,
                ended_at TEXT,
                sample_rate_hz INTEGER,
                center_frequency_hz REAL,
                device_name TEXT,
                gain_db REAL,
                iq_file_path TEXT,
                file_size_bytes INTEGER,
                error_message TEXT,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (capture_session_key)
                    REFERENCES capture_sessions(session_key)
                    ON DELETE CASCADE,
                UNIQUE (capture_session_key, segment_index),
                CHECK (
                    ended_at IS NULL
                    OR started_at IS NULL
                    OR ended_at >= started_at
                )
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_capture_segments_session
            ON capture_segments(capture_session_key, segment_index)
        """)

        # READY checks for another reference for every retained file.
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_iq_path ON capture_segments(iq_file_path)
            WHERE iq_file_path IS NOT NULL
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_iq_active ON capture_segments(status, id)
            WHERE iq_file_path IS NOT NULL
        """)
        # Restore dispatches exhausted by lock contention in earlier releases.
        connection.execute("""
            UPDATE capture_segments SET metadata=json_set(metadata,
                '$.decode_dispatch_pending',1,'$.decode_dispatch_attempts',0)
            WHERE status='completed' AND iq_file_path IS NOT NULL
              AND json_extract(metadata,'$.decode_dispatch_pending')=0
              AND lower(json_extract(metadata,'$.decode_dispatch_error')) LIKE '%database%locked%'
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_capture_segments_status
            ON capture_segments(status, started_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_capture_sessions_status
            ON capture_sessions(status, planned_start_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_capture_sessions_started
            ON capture_sessions(started_at)
        """)

        capture_session_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(capture_sessions)"
            ).fetchall()
        }

        migrations = {
            "attempts": (
                "ALTER TABLE capture_sessions "
                "ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"
            ),
            "max_attempts": (
                "ALTER TABLE capture_sessions "
                "ADD COLUMN max_attempts INTEGER NOT NULL DEFAULT 3"
            ),
            "next_retry_at": (
                "ALTER TABLE capture_sessions "
                "ADD COLUMN next_retry_at TEXT"
            ),
        }

        for column_name, migration_sql in migrations.items():
            if column_name not in capture_session_columns:
                connection.execute(migration_sql)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS decode_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                capture_segment_id INTEGER NOT NULL,
                capture_session_key TEXT NOT NULL,
                norad_id INTEGER NOT NULL,
                decoder_name TEXT NOT NULL,
                fallback_engine TEXT,
                frame_counts TEXT,
                decoder_version TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        status IN (
                            'pending',
                            'processing',
                            'decoded',
                            'partial',
                            'failed',
                            'unsupported'
                        )
                    ),
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                next_retry_at TEXT,
                started_at TEXT,
                completed_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                decode_context TEXT NOT NULL DEFAULT '{}',
                FOREIGN KEY (capture_segment_id)
                    REFERENCES capture_segments(id)
                    ON DELETE CASCADE,
                FOREIGN KEY (capture_session_key)
                    REFERENCES capture_sessions(session_key)
                    ON DELETE CASCADE,
                UNIQUE (
                    capture_segment_id,
                    norad_id,
                    decoder_name,
                    decoder_version
                )
            )
        """)
        decode_job_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(decode_jobs)"
            ).fetchall()
        }

        if "decode_context" not in decode_job_columns:
            connection.execute(
                "ALTER TABLE decode_jobs "
                "ADD COLUMN decode_context "
                "TEXT NOT NULL DEFAULT '{}'"
            )
        _migrate_decode_jobs_signal_key(connection)
        if not any(row["name"] == "frame_counts" for row in
                   connection.execute("PRAGMA table_info(decode_jobs)")):
            connection.execute("ALTER TABLE decode_jobs ADD COLUMN frame_counts TEXT")
        if not any(row["name"] == "fallback_engine" for row in
                   connection.execute("PRAGMA table_info(decode_jobs)")):
            connection.execute("ALTER TABLE decode_jobs ADD COLUMN fallback_engine TEXT")

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_decode_jobs_status_retry
            ON decode_jobs(status, next_retry_at)
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_decode_jobs_segment
            ON decode_jobs(capture_segment_id)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS
                idx_listening_tasks_pass_reconcile
            ON listening_tasks(
                norad_id, rise_at, set_at, status
            )
        """)

        _migrate_capture_sessions_expired(connection)
        from app.observations import migrate
        migrate(connection)

        connection.commit()

def _update_active_session_references(
    connection,
    updates,
):
    if not updates:
        return

    updates_by_old_key = {
        update["old_task_key"]: update
        for update in updates
    }

    sessions = connection.execute("""
        SELECT session_key, metadata
        FROM capture_sessions
        WHERE status IN ('planned', 'waiting', 'capturing')
    """).fetchall()

    for session in sessions:
        try:
            metadata = json.loads(session["metadata"] or "{}")
        except (TypeError, ValueError):
            continue

        tasks = metadata.get("tasks", [])
        changed = False

        for session_task in tasks:
            visited_keys = set()

            while True:
                current_key = session_task.get("task_key")

                if current_key in visited_keys:
                    break

                update = updates_by_old_key.get(current_key)

                if update is None:
                    break

                visited_keys.add(current_key)

                session_task["task_key"] = update["new_task_key"]
                session_task["rise_at"] = update["rise_at"]
                session_task["set_at"] = update["set_at"]
                session_task["satellite_name"] = update["satellite_name"]
                session_task["max_elevation_deg"] = (
                    update["max_elevation_deg"]
                )
                changed = True

            if changed:
                continue

        if changed:
            connection.execute("""
                UPDATE capture_sessions
                SET metadata = ?
                WHERE session_key = ?
            """, (
                json.dumps(metadata),
                session["session_key"],
            ))

def _reconcile_pending_tasks_for_pass(
    connection,
    norad_id,
    old_rise_at,
    old_set_at,
    new_rise_at,
    new_set_at,
    satellite_name,
    max_elevation,
    session_reference_updates,
):
    pending_tasks = connection.execute("""
        SELECT *
        FROM listening_tasks
        WHERE norad_id = ?
          AND rise_at = ?
          AND set_at = ?
          AND status = 'pending'
    """, (
        norad_id,
        old_rise_at,
        old_set_at,
    )).fetchall()

    updated = 0
    skipped = 0

    for task in pending_tasks:
        task_data = dict(task)
        task_data["rise_at"] = new_rise_at
        task_data["set_at"] = new_set_at
        task_data["satellite_name"] = satellite_name
        task_data["max_elevation_deg"] = max_elevation

        old_task_key = str(task["task_key"])
        new_task_key = _task_key(task_data)

        existing = connection.execute("""
            SELECT id
            FROM listening_tasks
            WHERE task_key = ?
              AND id != ?
        """, (
            new_task_key,
            task["id"],
        )).fetchone()

        if existing:
            connection.execute("""
                UPDATE listening_tasks
                SET
                    status = 'skipped',
                    last_error = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (
                "Superseded by an updated satellite pass",
                task["id"],
            ))

            session_reference_updates.append({
                "old_task_key": old_task_key,
                "new_task_key": new_task_key,
                "rise_at": new_rise_at,
                "set_at": new_set_at,
                "satellite_name": satellite_name,
                "max_elevation_deg": max_elevation,
            })

            skipped += 1
            continue

        result = connection.execute("""
            UPDATE listening_tasks
            SET
                task_key = ?,
                rise_at = ?,
                set_at = ?,
                satellite_name = ?,
                max_elevation_deg = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND status = 'pending'
        """, (
            new_task_key,
            new_rise_at,
            new_set_at,
            satellite_name,
            max_elevation,
            task["id"],
        ))

        if result.rowcount == 1:
            session_reference_updates.append({
                "old_task_key": old_task_key,
                "new_task_key": new_task_key,
                "rise_at": new_rise_at,
                "set_at": new_set_at,
                "satellite_name": satellite_name,
                "max_elevation_deg": max_elevation,
            })
            updated += 1

    return {
        "updated": updated,
        "skipped": skipped,
    }


def save_satellite_passes(passes):
    inserted = 0
    session_reference_updates = []

    with get_connection() as connection:
        for batch_index, satellite_pass in enumerate(passes):
            if batch_index and batch_index % 100 == 0:
                _update_active_session_references(
                    connection,
                    session_reference_updates,
                )
                connection.commit()
                session_reference_updates.clear()

            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")

            norad_id = int(satellite_pass["norad_id"])
            rise_at = satellite_pass["rise"]
            set_at = satellite_pass["set"]
            satellite_name = satellite_pass["satellite"]
            max_elevation = float(
                satellite_pass["max_elevation_deg"]
            )
            sources = satellite_pass.get("sources", [])

            incoming_rise = datetime.fromisoformat(rise_at)
            incoming_set = datetime.fromisoformat(set_at)
            incoming_duration = (
                incoming_set - incoming_rise
            ).total_seconds()

            if incoming_duration <= 0:
                continue

            candidates = connection.execute("""
                SELECT
                    id,
                    rise_at,
                    set_at,
                    max_elevation_deg,
                    sources
                FROM satellite_passes
                WHERE norad_id = ?
                  AND rise_at < ?
                  AND set_at > ?
            """, (
                norad_id,
                set_at,
                rise_at,
            )).fetchall()

            best_match = None
            best_overlap_ratio = 0.0

            for candidate in candidates:
                existing_rise = datetime.fromisoformat(
                    candidate["rise_at"]
                )
                existing_set = datetime.fromisoformat(
                    candidate["set_at"]
                )

                overlap_start = max(
                    incoming_rise,
                    existing_rise,
                )
                overlap_end = min(
                    incoming_set,
                    existing_set,
                )

                overlap_seconds = (
                    overlap_end - overlap_start
                ).total_seconds()

                existing_duration = (
                    existing_set - existing_rise
                ).total_seconds()

                shorter_duration = min(
                    incoming_duration,
                    existing_duration,
                )

                if shorter_duration <= 0:
                    continue

                overlap_ratio = (
                    overlap_seconds / shorter_duration
                )

                if overlap_ratio > best_overlap_ratio:
                    best_overlap_ratio = overlap_ratio
                    best_match = candidate

            if (
                best_match is not None
                and best_overlap_ratio >= 0.5
            ):
                try:
                    existing_sources = json.loads(
                        best_match["sources"] or "[]"
                    )
                except (TypeError, ValueError):
                    existing_sources = []

                merged_sources = sorted(
                    set(existing_sources) | set(sources)
                )

                connection.execute("""
                    UPDATE satellite_passes
                    SET
                        satellite_name = ?,
                        rise_at = ?,
                        set_at = ?,
                        max_elevation_deg = ?,
                        sources = ?
                    WHERE id = ?
                      AND (
                          satellite_name IS NOT ?
                          OR rise_at IS NOT ?
                          OR set_at IS NOT ?
                          OR max_elevation_deg IS NOT ?
                          OR sources IS NOT ?
                      )
                """, (
                    satellite_name,
                    rise_at,
                    set_at,
                    max_elevation,
                    json.dumps(merged_sources),
                    best_match["id"],
                    satellite_name,
                    rise_at,
                    set_at,
                    max_elevation,
                    json.dumps(merged_sources),
                ))

                _reconcile_pending_tasks_for_pass(
                    connection=connection,
                    norad_id=norad_id,
                    old_rise_at=best_match["rise_at"],
                    old_set_at=best_match["set_at"],
                    new_rise_at=rise_at,
                    new_set_at=set_at,
                    satellite_name=satellite_name,
                    max_elevation=max_elevation,
                    session_reference_updates=session_reference_updates,
                )

                continue

            connection.execute("""
                INSERT INTO satellite_passes (
                    norad_id,
                    satellite_name,
                    rise_at,
                    set_at,
                    max_elevation_deg,
                    sources
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                norad_id,
                satellite_name,
                rise_at,
                set_at,
                max_elevation,
                json.dumps(sources),
            ))

            inserted += 1

        _update_active_session_references(
            connection,
            session_reference_updates,
        )

        connection.commit()

    return inserted

def save_radio_frequencies(
    frequency_details,
    reconcile_sources=None,
):
    inserted = 0
    incoming_by_source = {}

    with get_connection() as connection:
        for norad_id, frequencies in frequency_details.items():
            for frequency in frequencies:
                source = frequency["source"]

                identity_values = (
                    int(norad_id),
                    float(frequency["low_hz"]),
                    float(frequency["high_hz"]),
                    source,
                    frequency.get("mode") or "",
                    frequency.get("status") or "",
                )

                incoming_by_source.setdefault(
                    source,
                    set(),
                ).add(identity_values)

                values = (
                    int(norad_id),
                    frequency.get("description") or "",
                    float(frequency["low_hz"]),
                    float(frequency["high_hz"]),
                    source,
                    frequency.get("mode") or "",
                    frequency.get("status") or "",
                    frequency.get("frequency_type") or "range",
                )

                existing = connection.execute("""
                    SELECT id
                    FROM radio_frequencies
                    WHERE norad_id = ?
                      AND low_hz = ?
                      AND high_hz = ?
                      AND source = ?
                      AND mode = ?
                      AND status = ?
                """, identity_values).fetchone()

                connection.execute("""
                    INSERT INTO radio_frequencies (
                        norad_id,
                        description,
                        low_hz,
                        high_hz,
                        source,
                        mode,
                        status,
                        frequency_type,
                        modulation,
                        baudrate,
                        framing,
                        transmitter_name
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

                    ON CONFLICT(
                        norad_id,
                        low_hz,
                        high_hz,
                        source,
                        mode,
                        status
                    )
                    DO UPDATE SET
                        frequency_type = excluded.frequency_type,
                        description = COALESCE(
                            NULLIF(excluded.description, ''),
                            radio_frequencies.description
                        ),
                        modulation = COALESCE(
                            excluded.modulation,
                            radio_frequencies.modulation
                        ),
                        baudrate = COALESCE(
                            excluded.baudrate,
                            radio_frequencies.baudrate
                        ),
                        framing = COALESCE(
                            excluded.framing,
                            radio_frequencies.framing
                        ),
                        transmitter_name = COALESCE(
                            excluded.transmitter_name,
                            radio_frequencies.transmitter_name
                        )
                """, values + (
                    frequency.get("modulation") or None,
                    (
                        int(frequency["baudrate"])
                        if frequency.get("baudrate") is not None
                        else None
                    ),
                    frequency.get("framing") or None,
                    frequency.get("transmitter_name") or None,
                ))

                if existing is None:
                    inserted += 1

        # Remove stale rows only for sources whose snapshots
        # were successfully loaded and explicitly reconciled.
        for source in reconcile_sources or ():
            existing_rows = connection.execute("""
                SELECT
                    id,
                    norad_id,
                    low_hz,
                    high_hz,
                    source,
                    mode,
                    status
                FROM radio_frequencies
                WHERE source = ?
            """, (source,)).fetchall()

            current_identities = incoming_by_source.get(
                source,
                set(),
            )

            for row in existing_rows:
                identity = (
                    int(row["norad_id"]),
                    float(row["low_hz"]),
                    float(row["high_hz"]),
                    row["source"],
                    row["mode"] or "",
                    row["status"] or "",
                )

                if identity not in current_identities:
                    connection.execute("""
                        DELETE FROM radio_frequencies
                        WHERE id = ?
                    """, (row["id"],))

        connection.commit()

    return inserted

def save_listening_tasks(tasks, database_path=None, *, reconcile_at=None):
    inserted = 0
    updated = 0
    snapshot_keys = set()
    missing_reason = "Task is absent from the latest listening schedule."

    # Resolve keys and serialize the catalog before reserving SQLite's writer.
    prepared = []
    for task in tasks:
        key = _task_key(task)
        prepared.append((key, int(task["norad_id"]), task["satellite_name"],
                         task["rise_at"], task["set_at"], float(task["low_hz"]),
                         float(task["high_hz"]), float(task["center_frequency_hz"]),
                         float(task["max_elevation_deg"]), json.dumps(task.get("modes", [])),
                         json.dumps(task.get("mode_classification", {})), json.dumps(task.get("sources", [])),
                         json.dumps(task.get("transmitters", []))))
        snapshot_keys.add(key)

    with get_connection(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        for record in prepared:
            task_key = record[0]
            # Preserve historical task keys when a refreshed orbit describes
            # an already recorded or currently active physical pass.
            previous = connection.execute("""
                SELECT task_key FROM listening_tasks
                WHERE norad_id = ? AND low_hz = ? AND high_hz = ?
                  AND status IN ('completed', 'active')
                  AND rise_at < ? AND set_at > ?
                  AND (min(julianday(set_at), julianday(?)) -
                       max(julianday(rise_at), julianday(?))) >=
                      0.5 * min(julianday(set_at) - julianday(rise_at),
                                julianday(?) - julianday(?))
                ORDER BY CASE status WHEN 'completed' THEN 0 ELSE 1 END, id
                LIMIT 1
            """, (record[1], record[5], record[6], record[4], record[3],
                  record[4], record[3], record[4], record[3])).fetchone()
            if previous is not None and previous["task_key"] != task_key:
                snapshot_keys.discard(task_key)
                snapshot_keys.add(previous["task_key"])
                updated += 1
                continue
            existing = connection.execute("""
                SELECT id
                FROM listening_tasks
                WHERE task_key = ?
            """, (task_key,)).fetchone()

            connection.execute("""
                INSERT INTO listening_tasks (
                    task_key,
                    norad_id,
                    satellite_name,
                    rise_at,
                    set_at,
                    low_hz,
                    high_hz,
                    center_frequency_hz,
                    max_elevation_deg,
                    modes,
                    mode_classification,
                    sources,
                    transmitters
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_key) DO UPDATE SET
                    satellite_name = excluded.satellite_name,
                    max_elevation_deg = excluded.max_elevation_deg,
                    modes = excluded.modes,
                    mode_classification = excluded.mode_classification,
                    sources = excluded.sources,
                    transmitters = excluded.transmitters,
                    updated_at = CURRENT_TIMESTAMP
                WHERE listening_tasks.satellite_name IS NOT excluded.satellite_name
                   OR listening_tasks.max_elevation_deg IS NOT excluded.max_elevation_deg
                   OR listening_tasks.modes IS NOT excluded.modes
                   OR listening_tasks.mode_classification IS NOT excluded.mode_classification
                   OR listening_tasks.sources IS NOT excluded.sources
                   OR listening_tasks.transmitters IS NOT excluded.transmitters
            """, record)

            if reconcile_at is not None:
                connection.execute("""
                    UPDATE listening_tasks
                    SET status = 'pending', last_error = NULL
                    WHERE task_key = ? AND status = 'skipped' AND last_error = ?
                """, (task_key, missing_reason))

            if existing:
                updated += 1
            else:
                inserted += 1

        if reconcile_at is not None:
            protected = _active_capture_task_keys(connection, reconcile_at)
            pending = connection.execute("""
                SELECT task_key
                FROM listening_tasks
                WHERE status = 'pending' AND julianday(set_at) > julianday(?)
            """, (_normalize_timestamp(reconcile_at),))
            removed_keys = [
                (missing_reason, row["task_key"])
                for row in pending
                if row["task_key"] not in snapshot_keys
                and row["task_key"] not in protected
            ]
            connection.executemany("""
                UPDATE listening_tasks
                SET status = 'skipped', last_error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE task_key = ? AND status = 'pending'
            """, removed_keys)


    return {
        "inserted": inserted,
        "updated": updated,
        "total": inserted + updated,
    }

def get_listening_tasks_in_window(
    start_at,
    end_at,
    limit=500,
):
    start_text = _normalize_timestamp(start_at)
    end_text = _normalize_timestamp(end_at)

    if end_text <= start_text:
        raise ValueError("end_at must be later than start_at")

    with get_connection() as connection:
        rows = connection.execute("""
            SELECT *
            FROM listening_tasks
            WHERE status = 'pending'
              AND rise_at < ?
              AND set_at > ?
            ORDER BY rise_at ASC, max_elevation_deg DESC
            LIMIT ?
        """, (
            end_text,
            start_text,
            int(limit),
        )).fetchall()

    tasks = []

    for row in rows:
        task = dict(row)
        task["modes"] = json.loads(task["modes"])
        task["mode_classification"] = json.loads(
            task["mode_classification"]
        )
        task["sources"] = json.loads(task["sources"])
        task["transmitters"] = json.loads(
            task.get("transmitters") or "[]"
        )
        tasks.append(task)

    return tasks

def get_pending_listening_tasks(now=None, limit=100):
    now_text = _normalize_timestamp(now)

    with get_connection() as connection:
        rows = connection.execute("""
            SELECT *
            FROM listening_tasks
            WHERE status = 'pending'
              AND rise_at <= ?
              AND set_at > ?
            ORDER BY rise_at ASC
            LIMIT ?
        """, (now_text, now_text, int(limit))).fetchall()

    tasks = []

    for row in rows:
        task = dict(row)
        task["modes"] = json.loads(task["modes"])
        task["mode_classification"] = json.loads(
            task["mode_classification"]
        )
        task["sources"] = json.loads(task["sources"])
        task["transmitters"] = json.loads(task["transmitters"])
        tasks.append(task)

    return tasks

def skip_expired_listening_tasks(now=None, *, database_path=None):
    now_text = _normalize_timestamp(now)

    with get_connection(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        active_sessions = connection.execute("""
            SELECT metadata
            FROM capture_sessions
            WHERE status = 'capturing'
               OR (status IN ('planned', 'waiting') AND planned_end_at > ?)
        """, (now_text,)).fetchall()

        protected_task_keys = set()

        for session in active_sessions:
            try:
                metadata = json.loads(session["metadata"] or "{}")
            except (TypeError, ValueError):
                continue

            for task in metadata.get("tasks", []):
                task_key = task.get("task_key")
                if task_key:
                    protected_task_keys.add(str(task_key))

        expired_tasks = connection.execute("""
            SELECT id, task_key, status
            FROM listening_tasks
            WHERE status IN ('pending', 'active')
              AND set_at <= ?
        """, (now_text,)).fetchall()

        skipped = 0

        for task in expired_tasks:
            if str(task["task_key"]) in protected_task_keys:
                continue

            if task["status"] == "active":
                connection.execute("""
                    UPDATE listening_tasks
                    SET status = 'failed', last_error = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, ("Pass ended without a live capture session.", task["id"]))
            else:
                connection.execute("""
                    UPDATE listening_tasks
                    SET status = 'skipped', updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (task["id"],))
                skipped += 1

        connection.commit()
        return skipped

def update_listening_task_status(task_key, status, error=None):
    allowed_statuses = {
        "pending",
        "active",
        "completed",
        "failed",
        "skipped",
    }

    if status not in allowed_statuses:
        raise ValueError(f"Invalid listening task status: {status}")

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("""
            SELECT status
            FROM listening_tasks
            WHERE task_key = ?
        """, (task_key,)).fetchone()

        if row is None:
            raise KeyError(f"Listening task not found: {task_key}")

        current_status = row["status"]

        transitions = {
            "pending": {"active", "completed", "failed", "skipped"},
            "active": {"completed", "failed"},
            "failed": {"pending"},
            "completed": set(),
            "skipped": set(),
        }

        if status == current_status:
            return False

        if status not in transitions[current_status]:
            raise ValueError(
                f"Invalid task transition: "
                f"{current_status} -> {status}"
            )

        if status == "active":
            connection.execute("""
                UPDATE listening_tasks
                SET status = ?,
                    attempts = attempts + 1,
                    started_at = CURRENT_TIMESTAMP,
                    completed_at = NULL,
                    last_error = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE task_key = ?
            """, (status, task_key))

        elif status == "completed":
            connection.execute("""
                UPDATE listening_tasks
                SET status = ?,
                    completed_at = CURRENT_TIMESTAMP,
                    last_error = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE task_key = ?
            """, (status, task_key))

        elif status == "failed":
            connection.execute("""
                UPDATE listening_tasks
                SET status = ?,
                    last_error = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE task_key = ?
            """, (status, error, task_key))

        elif status == "pending":
            connection.execute("""
                UPDATE listening_tasks
                SET status = ?,
                    started_at = NULL,
                    completed_at = NULL,
                    last_error = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE task_key = ?
            """, (status, task_key))

        else:
            connection.execute("""
                UPDATE listening_tasks
                SET status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE task_key = ?
            """, (status, task_key))

    return True

def create_capture_session(session, session_key):
    required_fields = (
        "start_at",
        "end_at",
        "center_frequency_hz",
        "low_hz",
        "high_hz",
        "bandwidth_hz",
    )

    missing = [
        field for field in required_fields
        if field not in session
    ]

    if missing:
        raise ValueError(
            f"Missing capture session fields: {missing}"
        )

    start_at = _normalize_timestamp(session["start_at"])
    end_at = _normalize_timestamp(session["end_at"])

    if end_at <= start_at:
        raise ValueError("Capture session end must follow start")

    low_hz = float(session["low_hz"])
    high_hz = float(session["high_hz"])
    bandwidth_hz = int(session["bandwidth_hz"])

    if high_hz < low_hz:
        raise ValueError("high_hz must be >= low_hz")

    if bandwidth_hz <= 0:
        raise ValueError("bandwidth_hz must be positive")

    metadata = {
        "tasks": session.get("tasks", []),
        "score": session.get("score"),
    }
    if session.get("capture_mode") is not None:
        metadata["capture_mode"] = session["capture_mode"]
    if session.get("continuous_lrpt"):
        metadata["continuous_lrpt"] = True
    metadata["continuous_cw"] = bool(
        session.get("continuous_cw", False)
    )

    limit = session.get("continuous_capture_limit_seconds")

    if limit is not None:
        if type(limit) is not int or not 1 <= limit <= 1200:
            raise ValueError("Invalid continuous capture limit")

        metadata["continuous_capture_limit_seconds"] = limit
    if session.get("balance_live_segments"):
        metadata["balance_live_segments"] = True

    task_keys = {
        str(task["task_key"])
        for task in metadata["tasks"]
        if task.get("task_key")
    }

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        if task_keys and session.get("require_pending_tasks"):
            expected = {
                str(task["task_key"]): (
                    _normalize_timestamp(task["rise_at"]),
                    _normalize_timestamp(task["set_at"]),
                )
                for task in metadata["tasks"]
                if task.get("task_key")
            }
            placeholders = ",".join("?" for _ in task_keys)
            current = {
                row["task_key"]: (row["rise_at"], row["set_at"])
                for row in connection.execute(f"""
                    SELECT task_key, rise_at, set_at
                    FROM listening_tasks
                    WHERE status = 'pending' AND task_key IN ({placeholders})
                """, tuple(task_keys))
            }
            if current != expected:
                return False

        if task_keys:
            rows = connection.execute("""
                SELECT metadata
                FROM capture_sessions
                WHERE session_key != ?
                  AND (
                      (
                          julianday(planned_end_at)
                              > julianday('now')
                          AND (
                              status IN (
                                  'planned',
                                  'waiting',
                                  'capturing'
                              )
                              OR (
                                  status = 'failed'
                                  AND next_retry_at IS NOT NULL
                                  AND attempts < max_attempts
                                  AND julianday(next_retry_at)
                                      < julianday(planned_end_at)
                              )
                          )
                      )
                      OR (
                          status = 'failed'
                          AND attempts > 0
                      )
                  )
            """, (str(session_key),)).fetchall()

            for row in rows:
                existing_metadata = json.loads(
                    row["metadata"] or "{}"
                )

                existing_task_keys = {
                    str(task["task_key"])
                    for task in existing_metadata.get(
                        "tasks", []
                    )
                    if task.get("task_key")
                }

                if task_keys & existing_task_keys:
                    return False

        cursor = connection.execute("""
            INSERT INTO capture_sessions (
                session_key,
                status,
                planned_start_at,
                planned_end_at,
                center_frequency_hz,
                low_hz,
                high_hz,
                bandwidth_hz,
                task_count,
                satellite_count,
                metadata
            )
            VALUES (?, 'planned', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_key) DO NOTHING
        """, (
            str(session_key),
            start_at,
            end_at,
            float(session["center_frequency_hz"]),
            low_hz,
            high_hz,
            bandwidth_hz,
            int(session.get("task_count", 0)),
            int(session.get("satellite_count", 0)),
            json.dumps(metadata),
        ))

        connection.commit()
        return cursor.rowcount == 1


def get_capture_session(session_key):
    with get_connection() as connection:
        row = connection.execute("""
            SELECT *
            FROM capture_sessions
            WHERE session_key = ?
        """, (str(session_key),)).fetchone()

    if row is None:
        return None

    session = dict(row)
    session["metadata"] = json.loads(session["metadata"])
    return session

def expire_capture_sessions(now=None):
    now_iso = _normalize_timestamp(now)

    with get_connection() as connection:
        expired_session = connection.execute("""
            SELECT 1
            FROM capture_sessions
            WHERE status IN ('planned', 'waiting')
              AND julianday(planned_end_at) <= julianday(?)
            LIMIT 1
        """, (now_iso,)).fetchone()
        if expired_session is None:
            return {"sessions_expired": 0, "segments_cancelled": 0}

        connection.execute("BEGIN IMMEDIATE")

        segment_cursor = connection.execute("""
            UPDATE capture_segments
            SET status = 'cancelled',
                ended_at = ?,
                error_message = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE status = 'planned'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
              AND capture_session_key IN (
                  SELECT session_key
                  FROM capture_sessions
                  WHERE status IN ('planned', 'waiting')
                    AND julianday(planned_end_at) <= julianday(?)
              )
        """, (
            now_iso,
            "Capture session time window expired.",
            now_iso,
        ))

        session_cursor = connection.execute("""
            UPDATE capture_sessions
            SET status = 'expired',
                ended_at = ?,
                next_retry_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE status IN ('planned', 'waiting')
              AND julianday(planned_end_at) <= julianday(?)
        """, (
            now_iso,
            now_iso,
        ))

        return {
            "sessions_expired": session_cursor.rowcount,
            "segments_cancelled": segment_cursor.rowcount,
        }

def reconcile_capture_segments(now=None):
    now_iso = _normalize_timestamp(now)

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        retry_cursor = connection.execute("""
            UPDATE capture_sessions
            SET next_retry_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE status = 'failed'
              AND next_retry_at IS NOT NULL
              AND (
                  attempts >= max_attempts
                  OR julianday(planned_end_at)
                     <= julianday(?)
                  OR julianday(next_retry_at)
                     >= julianday(planned_end_at)
              )
        """, (now_iso,))

        planned_cursor = connection.execute("""
            UPDATE capture_segments
            SET status = 'cancelled',
                ended_at = ?,
                error_message = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE status = 'planned'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
              AND capture_session_key IN (
                  SELECT session_key
                  FROM capture_sessions
                  WHERE status IN ('cancelled', 'expired')
                     OR (
                         status = 'failed'
                         AND next_retry_at IS NULL
                     )
              )
        """, (
            now_iso,
            "Parent capture session has no remaining capture opportunity.",
        ))

        recording_cursor = connection.execute("""
            UPDATE capture_segments
            SET status = 'failed',
                ended_at = CASE
                    WHEN started_at IS NOT NULL
                     AND julianday(started_at) > julianday(?)
                    THEN started_at
                    ELSE ?
                END,
                error_message = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE status = 'recording'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
              AND capture_session_key IN (
                  SELECT session_key
                  FROM capture_sessions
                  WHERE status IN (
                      'failed',
                      'cancelled',
                      'expired'
                  )
              )
        """, (
            now_iso,
            now_iso,
            "Parent capture session is no longer capturing.",
        ))

        return {
            "retries_cleared": retry_cursor.rowcount,
            "segments_cancelled": planned_cursor.rowcount,
            "segments_failed": recording_cursor.rowcount,
        }

def get_active_capture_sessions(now=None, limit=20, *, capture_mode=None):
    if now is None:
        now = datetime.now(timezone.utc)

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    now_text = now.astimezone(timezone.utc).isoformat()

    limit = int(limit)
    if limit <= 0:
        raise ValueError("limit must be positive")

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM capture_sessions
            WHERE (
                status = 'capturing'
                OR (
                    status IN ('planned', 'waiting')
                    AND julianday(planned_end_at) > julianday(?)
                )
            )
            AND (? IS NULL OR COALESCE(json_extract(metadata, '$.capture_mode'), 'dry_run') = ?)
            ORDER BY
                CASE WHEN status = 'capturing' THEN 0 ELSE 1 END,
                planned_start_at ASC,
                id ASC
            LIMIT ?
            """,
            (now_text, capture_mode, capture_mode, limit),
        ).fetchall()

    sessions = []
    for row in rows:
        session = dict(row)
        session["metadata"] = json.loads(session["metadata"] or "{}")
        sessions.append(session)

    return sessions

def get_active_capture_task_keys(now=None):
    with get_connection() as connection:
        return _active_capture_task_keys(connection, now)


def _active_capture_task_keys(connection, now):
    now_text = _normalize_timestamp(now)
    rows = connection.execute("""
        SELECT metadata
        FROM capture_sessions
        WHERE (
            julianday(planned_end_at) > julianday(?)
            AND (
                status IN ('planned', 'waiting', 'capturing')
                OR (
                    status = 'failed'
                    AND next_retry_at IS NOT NULL
                    AND attempts < max_attempts
                    AND julianday(next_retry_at)
                        < julianday(planned_end_at)
                )
            )
        )
        OR (
            status = 'failed'
            AND attempts > 0
        )
    """, (now_text,)).fetchall()

    task_keys = set()

    for row in rows:
        metadata = json.loads(row["metadata"] or "{}")

        for task in metadata.get("tasks", []):
            task_key = task.get("task_key")

            if task_key:
                task_keys.add(str(task_key))

    return task_keys

def complete_capture_session_with_tasks(session_key, tasks):
    task_keys = []

    for task in tasks or []:
        task_key = task.get("task_key")
        if not task_key:
            continue
        task_keys.append(str(task_key))

    completed_at = datetime.now(timezone.utc).isoformat()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        session = connection.execute("""
            SELECT status
            FROM capture_sessions
            WHERE session_key = ?
        """, (str(session_key),)).fetchone()

        if session is None:
            raise KeyError(
                f"Capture session not found: {session_key}"
            )

        session_status = session["status"]

        if session_status not in {"capturing", "completed"}:
            raise ValueError(
                f"Cannot complete capture session from "
                f"status: {session_status}"
            )

        for task_key in task_keys:
            task = connection.execute("""
                SELECT status
                FROM listening_tasks
                WHERE task_key = ?
            """, (task_key,)).fetchone()

            if task is None:
                continue

            current_status = task["status"]

            if current_status not in {"pending", "active"}:
                continue

            connection.execute("""
                UPDATE listening_tasks
                SET status = 'completed',
                    completed_at = ?,
                    last_error = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE task_key = ?
            """, (completed_at, task_key))

        if session_status == "capturing":
            connection.execute("""
                UPDATE capture_sessions
                SET status = 'completed',
                    ended_at = ?,
                    error_message = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE session_key = ?
            """, (completed_at, str(session_key)))

    return True

def update_capture_session_status(
    session_key,
    status,
    error=None,
    device_name=None,
    sample_rate_hz=None,
    gain_db=None,
    iq_file_path=None,
    file_size_bytes=None,
):
    allowed_statuses = {
        "planned",
        "waiting",
        "capturing",
        "completed",
        "failed",
        "cancelled",
        "expired",
    }

    if status not in allowed_statuses:
        raise ValueError(f"Invalid capture session status: {status}")

    transitions = {
        "planned": {
            "waiting", "capturing", "failed", "cancelled", "expired"
        },
        "waiting": {
            "capturing", "failed", "cancelled", "expired"
        },
        "capturing": {"completed", "failed"},
        "completed": set(),
        "failed": set(),
        "cancelled": set(),
        "expired": set(),
    }

    with get_connection() as connection:
        row = connection.execute("""
            SELECT status
            FROM capture_sessions
            WHERE session_key = ?
        """, (str(session_key),)).fetchone()

        if row is None:
            raise KeyError(
                f"Capture session not found: {session_key}"
            )

        current_status = row["status"]

        if status == current_status:
            return False

        if status not in transitions[current_status]:
            raise ValueError(
                f"Invalid capture session transition: "
                f"{current_status} -> {status}"
            )

        connection.execute("""
            UPDATE capture_sessions
            SET status = ?,
                attempts = attempts + CASE
                    WHEN ? = 'capturing' THEN 1
                    ELSE 0
                END,
                started_at = CASE
                    WHEN ? = 'capturing'
                    THEN COALESCE(started_at, ?)
                    ELSE started_at
                END,
                ended_at = CASE
                    WHEN ? IN (
                        'completed',
                        'failed',
                        'cancelled',
                        'expired'
                    )
                    THEN ?
                    ELSE ended_at
                END,
                error_message = ?,
                device_name = COALESCE(?, device_name),
                sample_rate_hz = COALESCE(?, sample_rate_hz),
                gain_db = COALESCE(?, gain_db),
                iq_file_path = COALESCE(?, iq_file_path),
                file_size_bytes = COALESCE(?, file_size_bytes),
                updated_at = CURRENT_TIMESTAMP
            WHERE session_key = ?
        """, (
            status,
            status,
            status,
            datetime.now(timezone.utc).isoformat(),
            status,
            datetime.now(timezone.utc).isoformat(),
            error if status == "failed" else None,
            device_name,
            sample_rate_hz,
            gain_db,
            iq_file_path,
            file_size_bytes,
            str(session_key),
        ))

        connection.commit()

    return True


def get_recent_capture_sessions(limit=20):
    limit = int(limit)

    if limit <= 0:
        raise ValueError("limit must be positive")

    with get_connection() as connection:
        rows = connection.execute("""
            SELECT *
            FROM capture_sessions
            ORDER BY created_at DESC, id DESC
            LIMIT ?
        """, (limit,)).fetchall()

    sessions = []

    for row in rows:
        session = dict(row)
        session["metadata"] = json.loads(session["metadata"])
        sessions.append(session)

    return sessions

def schedule_capture_retry(session_key, now=None):
    from datetime import timedelta

    if now is None:
        now = datetime.now(timezone.utc)

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    now = now.astimezone(timezone.utc)
    now_iso = now.isoformat()

    with get_connection() as connection:
        row = connection.execute("""
            SELECT status, attempts, max_attempts,
                   next_retry_at, planned_end_at
            FROM capture_sessions
            WHERE session_key = ?
        """, (str(session_key),)).fetchone()

        if row is None:
            raise KeyError(
                f"Capture session not found: {session_key}"
            )

        if row["status"] != "failed":
            raise ValueError(
                "Only failed sessions can be scheduled for retry."
            )

        planned_end = datetime.fromisoformat(row["planned_end_at"])
        if planned_end.tzinfo is None:
            planned_end = planned_end.replace(tzinfo=timezone.utc)

        if planned_end <= now:
            return False

        if row["next_retry_at"] is not None:
            return False

        attempts = row["attempts"]
        max_attempts = row["max_attempts"]

        if attempts >= max_attempts:
            return False

        delays = {1: 30, 2: 120}
        delay_seconds = delays.get(attempts, 300)

        retry_at = now + timedelta(
            seconds=delay_seconds,
        )

        if retry_at >= planned_end:
            return False

        next_retry_at = retry_at.isoformat()

        connection.execute("""
            UPDATE capture_sessions
            SET next_retry_at = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE session_key = ?
              AND status = 'failed'
              AND next_retry_at IS NULL
              AND julianday(planned_end_at) > julianday(?)
        """, (next_retry_at, str(session_key), now_iso))

        connection.commit()
        return connection.total_changes > 0

def get_interrupted_iq_attempts():
    with get_connection() as connection:
        rows = connection.execute("""
            SELECT id, capture_session_key, metadata
            FROM capture_segments
            WHERE status = 'recording'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
              AND json_type(metadata, '$.recording_id') = 'text'
        """).fetchall()

    return [
        (row["id"], row["capture_session_key"],
         json.loads(row["metadata"])["recording_id"])
        for row in rows
    ]


def recover_interrupted_capture_sessions(now=None):
    from datetime import timedelta

    if now is None:
        now = datetime.now(timezone.utc)

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    now = now.astimezone(timezone.utc)
    now_iso = now.isoformat()

    recovered_count = 0

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        sessions = connection.execute("""
            SELECT
                session_key,
                planned_end_at,
                attempts,
                max_attempts
            FROM capture_sessions
            WHERE status = 'capturing'
            ORDER BY id ASC
        """).fetchall()

        for session in sessions:
            planned_end = datetime.fromisoformat(
                session["planned_end_at"]
            )

            if planned_end.tzinfo is None:
                planned_end = planned_end.replace(
                    tzinfo=timezone.utc
                )

            planned_end = planned_end.astimezone(timezone.utc)

            segment_error = (
                "Capture interrupted by application restart."
            )

            connection.execute("""
                UPDATE capture_segments
                SET status = 'failed',
                    ended_at = CASE
                        WHEN started_at IS NOT NULL
                         AND julianday(started_at) > julianday(?)
                        THEN started_at
                        ELSE ?
                    END,
                    error_message = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE capture_session_key = ?
                 AND status = 'recording'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
            """, (
                now_iso,
                now_iso,
                segment_error,
                session["session_key"],
            ))

            next_retry_at = None

            if (
                planned_end > now
                and session["attempts"] < session["max_attempts"]
            ):
                delays = {1: 30, 2: 120}
                delay_seconds = delays.get(
                    session["attempts"],
                    300,
                )

                retry_at = now + timedelta(
                    seconds=delay_seconds,
                )

                if retry_at < planned_end:
                    next_retry_at = retry_at.isoformat()

            if next_retry_at is None:
                connection.execute("""
                    UPDATE capture_segments
                    SET status = 'cancelled',
                        ended_at = ?,
                        error_message = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE capture_session_key = ?
                      AND status = 'planned'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
                """, (
                    now_iso,
                    "Capture interrupted by application restart; no retry available.",
                    session["session_key"],
                ))

            cursor = connection.execute("""
                UPDATE capture_sessions
                SET status = 'failed',
                    ended_at = ?,
                    error_message = ?,
                    next_retry_at = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE session_key = ?
                  AND status = 'capturing'
            """, (
                now_iso,
                "Capture interrupted by application restart.",
                next_retry_at,
                session["session_key"],
            ))

            recovered_count += cursor.rowcount

    return recovered_count

def get_retryable_capture_sessions(now=None, limit=20, *, capture_mode=None):
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    limit = int(limit)
    if limit <= 0:
        raise ValueError("limit must be positive")

    now_iso = now.isoformat()

    with get_connection() as connection:
        rows = connection.execute("""
            SELECT *
            FROM capture_sessions
            WHERE status = 'failed'
              AND next_retry_at IS NOT NULL
              AND next_retry_at <= ?
              AND attempts < max_attempts
              AND julianday(planned_end_at) > julianday(?)
              AND (? IS NULL OR COALESCE(json_extract(metadata, '$.capture_mode'), 'dry_run') = ?)
            ORDER BY next_retry_at ASC
            LIMIT ?
        """, (now_iso, now_iso, capture_mode, capture_mode, limit)).fetchall()

    sessions = []
    for row in rows:
        session = dict(row)
        session["metadata"] = json.loads(session["metadata"])
        sessions.append(session)

    return sessions

def claim_capture_retry(session_key, now=None):
    if now is None:
        now = datetime.now(timezone.utc)

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    now = now.astimezone(timezone.utc)
    now_iso = now.isoformat()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        failed_rows = connection.execute("""
            SELECT id, metadata
            FROM capture_segments
            WHERE capture_session_key = ?
              AND status = 'failed'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
            ORDER BY segment_index ASC
        """, (str(session_key),)).fetchall()

        retryable_segments = []
        expired_segments = []

        for row in failed_rows:
            metadata = json.loads(row["metadata"])
            planned_end = metadata.get("planned_end_at")

            if not planned_end:
                continue

            planned_end_at = datetime.fromisoformat(
                planned_end
            )

            if planned_end_at.tzinfo is None:
                planned_end_at = planned_end_at.replace(
                    tzinfo=timezone.utc
                )

            if planned_end_at.astimezone(timezone.utc) > now:
                retryable_segments.append(row["id"])
            else:
                expired_segments.append(row["id"])

        future_planned_segment = connection.execute("""
            SELECT 1
            FROM capture_segments
            WHERE capture_session_key = ?
              AND status = 'planned'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
              AND julianday(
                  json_extract(metadata, '$.planned_end_at')
              ) > julianday(?)
            LIMIT 1
        """, (
            str(session_key),
            now_iso,
        )).fetchone()

        if (
            failed_rows
            and not retryable_segments
            and future_planned_segment is None
        ):
            retry_is_due = connection.execute("""
                SELECT 1
                FROM capture_sessions
                WHERE session_key = ?
                  AND status = 'failed'
                  AND next_retry_at IS NOT NULL
                  AND next_retry_at <= ?
                  AND attempts < max_attempts
                  AND julianday(planned_end_at) > julianday(?)
            """, (
                str(session_key),
                now_iso,
                now_iso,
            )).fetchone()

            if retry_is_due:
                for segment_id in expired_segments:
                    connection.execute("""
                        UPDATE capture_segments
                        SET status = 'cancelled',
                            ended_at = ?,
                            error_message = ?,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                          AND status = 'failed'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
                    """, (
                        now_iso,
                        "Capture segment time window expired before retry could start.",
                        segment_id,
                    ))

                connection.execute("""
                    UPDATE capture_sessions
                    SET next_retry_at = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE session_key = ?
                      AND status = 'failed'
                """, (str(session_key),))

                connection.commit()

            return False

        cursor = connection.execute("""
            UPDATE capture_sessions
            SET status = 'planned',
                started_at = NULL,
                ended_at = NULL,
                error_message = NULL,
                next_retry_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE session_key = ?
              AND status = 'failed'
              AND next_retry_at IS NOT NULL
              AND next_retry_at <= ?
              AND attempts < max_attempts
              AND julianday(planned_end_at) > julianday(?)
        """, (str(session_key), now_iso, now_iso))

        if cursor.rowcount != 1:
            return False

        for segment_id in retryable_segments:
            connection.execute("""
                UPDATE capture_segments
                SET status = 'planned',
                    started_at = NULL,
                    ended_at = NULL,
                    metadata = json_remove(CASE
                        WHEN iq_file_path IS NULL
                             AND json_extract(metadata, '$.recording_id') IS NULL
                        THEN metadata
                        ELSE json_insert(
                            json_insert(metadata, '$.previous_iq_attempts', json('[]')),
                            '$.previous_iq_attempts[#]',
                            json_object(
                                'recording_id', json_extract(metadata, '$.recording_id'),
                                'iq_file_path', iq_file_path,
                                'file_size_bytes', file_size_bytes,
                                'started_at', started_at,
                                'ended_at', ended_at,
                                'sample_rate_hz', sample_rate_hz,
                                'center_frequency_hz', center_frequency_hz,
                                'device_name', device_name,
                                'gain_db', gain_db,
                                'error_message', error_message,
                                'iq_sha256', json_extract(metadata, '$.iq_sha256'),
                                'iq_metadata_file_path',
                                    json_extract(metadata, '$.iq_metadata_file_path'),
                                'iq_verified', json_extract(metadata, '$.iq_verified')
                            )
                        )
                    END,
                        '$.recording_id',
                        '$.iq_sha256',
                        '$.iq_metadata_file_path',
                        '$.iq_verified',
                        '$.decode_dispatch_pending'
                    ),
                    iq_file_path = NULL,
                    file_size_bytes = NULL,
                    error_message = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                  AND status = 'failed'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
            """, (segment_id,))

        for segment_id in expired_segments:
            connection.execute("""
                UPDATE capture_segments
                SET status = 'cancelled',
                    ended_at = ?,
                    error_message = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                  AND status = 'failed'
                  AND json_extract(
                      metadata, '$.recovery_state'
                  ) IS NULL
            """, (
                now_iso,
                "Capture segment time window expired before retry could start.",
                segment_id,
            ))

        connection.commit()

    return True

def create_capture_segment(
    session_key,
    segment_index=1,
    sample_rate_hz=None,
    center_frequency_hz=None,
    device_name=None,
    gain_db=None,
    metadata=None,
):
    if not session_key:
        raise ValueError("Capture session key is required")

    if segment_index is not None and int(segment_index) < 1:
        raise ValueError("Segment index must be greater than zero")

    metadata_json = json.dumps(metadata or {})

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        if segment_index is None:
            row = connection.execute("""
                SELECT COALESCE(MAX(segment_index), 0) + 1
                FROM capture_segments
                WHERE capture_session_key = ?
            """, (str(session_key),)).fetchone()

            segment_index = row[0]

        cursor = connection.execute("""
            INSERT INTO capture_segments (
                capture_session_key,
                segment_index,
                status,
                sample_rate_hz,
                center_frequency_hz,
                device_name,
                gain_db,
                metadata
            )
            SELECT ?, ?, 'planned', ?, ?, ?, ?, ?
            WHERE EXISTS (
                SELECT 1
                FROM capture_sessions
                WHERE session_key = ?
                  AND status IN (
                      'planned',
                      'waiting',
                      'capturing'
                  )
            )
        """, (
            str(session_key),
            int(segment_index),
            sample_rate_hz,
            center_frequency_hz,
            device_name,
            gain_db,
            metadata_json,
            str(session_key),
        ))

        if cursor.rowcount != 1:
            raise ValueError(
                "Capture session does not exist or "
                "is not accepting new segments"
            )

        return cursor.lastrowid


def get_capture_segment(segment_id):
    with get_connection() as connection:
        row = connection.execute("""
            SELECT *
            FROM capture_segments
            WHERE id = ?
        """, (int(segment_id),)).fetchone()

    if row is None:
        return None

    segment = dict(row)
    segment["metadata"] = json.loads(segment["metadata"])
    return segment


def get_pending_decode_dispatches(limit=20):
    with get_connection() as connection:
        rows = connection.execute("""
            SELECT id, capture_session_key, iq_file_path, metadata
            FROM capture_segments
            WHERE status = 'completed' AND iq_file_path IS NOT NULL
              AND json_extract(metadata, '$.decode_dispatch_pending') = 1
              AND (
                  json_extract(metadata, '$.decode_dispatch_retry_at') IS NULL
                  OR julianday(json_extract(metadata, '$.decode_dispatch_retry_at'))
                      <= julianday('now')
              )
            ORDER BY id
            LIMIT ?
        """, (int(limit),)).fetchall()

    return [dict(row) for row in rows]


def record_decode_dispatch_result(segment_id, error=None, *, skipped_reason=None):
    with get_connection() as connection:
        if error is None:
            connection.execute("""
                UPDATE capture_segments
                SET metadata = json_patch(json_remove(
                    metadata, '$.decode_dispatch_pending',
                    '$.decode_dispatch_retry_at', '$.decode_dispatch_error'
                ), json_object('decode_dispatch_skipped_reason', ?))
                WHERE id = ? AND status = 'completed'
            """, (skipped_reason, int(segment_id)))
        else:
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=60)
            connection.execute("""
                UPDATE capture_segments
                SET metadata = json_set(
                    metadata, '$.decode_dispatch_retry_at', ?,
                    '$.decode_dispatch_error', ?,
                    '$.decode_dispatch_attempts',CASE WHEN lower(?) LIKE '%database%locked%'
                        THEN coalesce(json_extract(metadata,'$.decode_dispatch_attempts'),0)
                        ELSE coalesce(json_extract(metadata,'$.decode_dispatch_attempts'),0)+1 END,
                    '$.decode_dispatch_pending',CASE
                        WHEN lower(?) LIKE '%database%locked%' THEN 1
                        WHEN coalesce(json_extract(metadata,'$.decode_dispatch_attempts'),0)>=2 THEN 0
                        ELSE 1 END
                )
                WHERE id = ? AND status = 'completed'
                  AND json_extract(metadata, '$.decode_dispatch_pending') = 1
            """, (retry_at.isoformat(), str(error), str(error), str(error), int(segment_id)))


def get_capture_segments(session_key):
    with get_connection() as connection:
        rows = connection.execute("""
            SELECT *
            FROM capture_segments
            WHERE capture_session_key = ?
            ORDER BY segment_index ASC
        """, (str(session_key),)).fetchall()

    segments = []

    for row in rows:
        segment = dict(row)
        segment["metadata"] = json.loads(segment["metadata"])
        segments.append(segment)

    return segments

def update_capture_segment_status(
    segment_id,
    status,
    error=None,
    started_at=None,
    ended_at=None,
    sample_rate_hz=None,
    center_frequency_hz=None,
    device_name=None,
    gain_db=None,
    iq_file_path=None,
    file_size_bytes=None,
    metadata=None,
    recording_id=None,
):
    allowed_statuses = {
        "planned",
        "recording",
        "completed",
        "failed",
        "cancelled",
    }
    if status not in allowed_statuses:
        raise ValueError(f"Invalid capture segment status: {status}")

    if metadata is not None and not isinstance(metadata, dict):
        raise TypeError("Segment metadata must be a dictionary")

    transitions = {
        "planned": {"recording", "failed", "cancelled"},
        "recording": {"completed", "failed", "cancelled"},
        "completed": set(),
        "failed": set(),
        "cancelled": set(),
    }

    with get_connection() as connection:
        row = connection.execute("""
            SELECT status, metadata
            FROM capture_segments
            WHERE id = ?
        """, (int(segment_id),)).fetchone()

        if row is None:
            return False

        current_status = row["status"]

        current_metadata = json.loads(row["metadata"] or "{}")

        if current_metadata.get("recovery_state") is not None:
            return False

        if recording_id is not None and status != "recording":
            owns_recording = (
                current_status == "recording"
                and current_metadata.get("recording_id") == recording_id
            )
            unclaimed_failure = (
                status == "failed"
                and current_status == "planned"
                and current_metadata.get("recording_id") is None
            )
            if not (owns_recording or unclaimed_failure):
                return False

        if status == current_status:
            return False

        if status not in transitions[current_status]:
            raise ValueError(
                f"Invalid capture segment transition: "
                f"{current_status} -> {status}"
            )

        if metadata is not None:
            current_metadata.update(metadata)

        if recording_id is not None and status == "recording":
            current_metadata.update({
                "recording_id": recording_id,
                "iq_verified": False,
            })
            current_metadata.pop("iq_sha256", None)
            current_metadata.pop("iq_metadata_file_path", None)

        now = datetime.now(timezone.utc).isoformat()

        if status == "recording" and started_at is None:
            started_at = now

        if status in {"completed", "failed", "cancelled"}:
            if ended_at is None:
                ended_at = now

        cursor = connection.execute("""
            UPDATE capture_segments
            SET
                status = ?,
                started_at = CASE WHEN ? IS NOT NULL AND ? = 'completed'
                    THEN ? ELSE COALESCE(started_at, ?) END,
                ended_at = COALESCE(?, ended_at),
                sample_rate_hz = COALESCE(?, sample_rate_hz),
                center_frequency_hz = COALESCE(
                    ?, center_frequency_hz
                ),
                device_name = COALESCE(?, device_name),
                gain_db = COALESCE(?, gain_db),
                iq_file_path = COALESCE(?, iq_file_path),
                file_size_bytes = COALESCE(?, file_size_bytes),
                metadata = ?,
                error_message = ?,
                updated_at = ?
            WHERE id = ?
              AND status = ?
              AND metadata = ?
        """, (
            status,
            started_at,
            status,
            started_at,
            started_at,
            ended_at,
            sample_rate_hz,
            center_frequency_hz,
            device_name,
            gain_db,
            iq_file_path,
            file_size_bytes,
            json.dumps(current_metadata, sort_keys=True),
            error,
            now,
            int(segment_id),
            current_status,
            row["metadata"],
        ))

        return cursor.rowcount == 1

def create_decode_job(
    capture_segment_id,
    capture_session_key,
    norad_id,
    decoder_name,
    decoder_version="",
    decode_context=None,
    signal_key="",
):
    if not capture_segment_id:
        raise ValueError("Capture segment ID is required")

    if not capture_session_key:
        raise ValueError("Capture session key is required")

    if not norad_id or int(norad_id) <= 0:
        raise ValueError("Valid NORAD ID is required")

    decoder_name = str(decoder_name or "").strip()
    decoder_version = str(decoder_version or "").strip()

    if not decoder_name:
        raise ValueError("Decoder name is required")

    if decode_context is None:
        decode_context = {}

    if not isinstance(decode_context, dict):
        raise ValueError("Decode context must be a dictionary")

    if not isinstance(signal_key, str):
        raise ValueError("Signal key must be a string")

    decode_context_json = json.dumps(
        decode_context,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
    )

    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        segment = connection.execute(
            """
            SELECT capture_session_key
            FROM capture_segments
            WHERE id = ?
            """,
            (int(capture_segment_id),),
        ).fetchone()

        if segment is None:
            raise ValueError("Capture segment does not exist")

        if segment["capture_session_key"] != str(capture_session_key):
            raise ValueError(
                "Capture session key does not match the segment"
            )

        if signal_key:
            existing = connection.execute(
                """
                SELECT id
                FROM decode_jobs
                WHERE capture_segment_id = ?
                  AND norad_id = ?
                  AND signal_key = ?
                ORDER BY id
                """,
                (
                    int(capture_segment_id),
                    int(norad_id),
                    signal_key,
                ),
            ).fetchall()

            if len(existing) > 1:
                raise RuntimeError(
                    "Multiple decode jobs exist for the same signal"
                )

            if existing:
                return existing[0]["id"]

        cursor = connection.execute(
            """
            INSERT INTO decode_jobs (
                capture_segment_id,
                capture_session_key,
                norad_id,
                decoder_name,
                decoder_version,
                status,
                attempt_count,
                created_at,
                updated_at,
                decode_context,
                signal_key
            )
            VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?)
            ON CONFLICT (
                capture_segment_id,
                norad_id,
                decoder_name,
                decoder_version,
                signal_key
            ) DO NOTHING
            """,
            (
                int(capture_segment_id),
                str(capture_session_key),
                int(norad_id),
                decoder_name,
                decoder_version,
                now,
                now,
                decode_context_json,
                signal_key,
            ),
        )

        if cursor.rowcount == 1:
            return cursor.lastrowid

        row = connection.execute(
            """
            SELECT id
            FROM decode_jobs
            WHERE capture_segment_id = ?
              AND norad_id = ?
              AND decoder_name = ?
              AND decoder_version = ?
              AND signal_key = ?
            """,
            (
                int(capture_segment_id),
                int(norad_id),
                decoder_name,
                decoder_version,
                signal_key,
            ),
        ).fetchone()

        if row is None:
            raise RuntimeError(
                "Decode job could not be created or retrieved"
            )

        return row["id"]

def get_decode_job(job_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM decode_jobs
            WHERE id = ?
            """,
            (int(job_id),),
        ).fetchone()

    return dict(row) if row is not None else None


def get_decode_jobs_for_segment(capture_segment_id):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM decode_jobs
            WHERE capture_segment_id = ?
            ORDER BY norad_id, decoder_name, decoder_version
            """,
            (int(capture_segment_id),),
        ).fetchall()

    return [dict(row) for row in rows]

MAX_DECODE_ATTEMPTS = 3
DECODE_RETRY_DELAYS_SECONDS = {
    1: 60,
    2: 300,
}
class DecodeClaimLostError(RuntimeError):
    """The decode attempt no longer owns its job."""


_decode_claim = ContextVar("decode_claim", default=None)


@contextmanager
def decode_claim_scope(job_id, attempt_count):
    token = _decode_claim.set((int(job_id), int(attempt_count)))
    try:
        yield
    finally:
        _decode_claim.reset(token)


def start_decode_job(job_id):
    return claim_decode_job(job_id) is not None



def _meteor_frequency_policy(connection, now):
    """Finalize unnecessary M2-3 and M2-4 frequency hypotheses."""
    eligible = """
        WHERE norad_id IN (57166, 59051)
          AND decoder_name='satdump'
          AND status IN ('pending', 'failed')
          AND (
            json_extract(decode_context, '$.context.frequency_hz')=137912500
            OR (
                json_extract(decode_context, '$.context.frequency_hz')=137100000
                AND EXISTS (
                    SELECT 1 FROM decode_jobs AS primary_job
                    WHERE primary_job.capture_segment_id=decode_jobs.capture_segment_id
                      AND primary_job.norad_id=decode_jobs.norad_id
                      AND primary_job.decoder_name='satdump'
                      AND json_extract(primary_job.decode_context,
                          '$.context.frequency_hz')=137900000
                      AND primary_job.status NOT IN ('pending', 'processing')
                      AND (
                          primary_job.status='decoded'
                          OR COALESCE(json_extract(primary_job.frame_counts,
                              '$.cadu_valid'), 0)>0
                          OR COALESCE(json_extract(primary_job.frame_counts,
                              '$.cadu_merged'), 0)>0
                      )
                )
            )
          )
    """
    # This runs on every decoder poll. An UPDATE that matches no rows still
    # requests a SQLite writer lock and can stall unrelated capture writes.
    if connection.execute("SELECT 1 FROM decode_jobs " + eligible + " LIMIT 1").fetchone() is None:
        return
    connection.execute("""
        UPDATE decode_jobs
        SET status='unsupported',
            last_error='Meteor frequency policy: skipped',
            next_retry_at=NULL,
            completed_at=?,
            updated_at=?
    """ + eligible, (now, now))


_METEOR_FALLBACK_READY = """
    AND NOT (
        norad_id IN (57166, 59051)
        AND decoder_name='satdump'
        AND COALESCE(json_extract(decode_context,
            '$.context.frequency_hz'), 0)=137100000
        AND EXISTS (
            SELECT 1 FROM decode_jobs AS primary_job
            WHERE primary_job.capture_segment_id=decode_jobs.capture_segment_id
              AND primary_job.norad_id=decode_jobs.norad_id
              AND primary_job.decoder_name='satdump'
              AND json_extract(primary_job.decode_context,
                  '$.context.frequency_hz')=137900000
              AND (
                  primary_job.status IN ('pending', 'processing')
                  OR (
                      primary_job.status='failed'
                      AND primary_job.next_retry_at IS NOT NULL
                  )
              )
        )
    )
"""


def claim_decode_job(job_id):
    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _meteor_frequency_policy(connection, now)

        cursor = connection.execute(
            """
            UPDATE decode_jobs
            SET
                status = 'processing',
                attempt_count = attempt_count + 1,
                last_error = NULL,
                next_retry_at = NULL,
                started_at = ?,
                completed_at = NULL,
                updated_at = ?
            WHERE id = ?
              AND status IN ('pending', 'failed')
              AND attempt_count < ?
              AND (
                    status = 'pending'
                    OR (
                        status = 'failed'
                        AND next_retry_at IS NOT NULL
                        AND next_retry_at <= ?
                    )
              )
            """ + _METEOR_FALLBACK_READY + """
            RETURNING attempt_count
            """,
            (
                now,
                now,
                int(job_id),
                MAX_DECODE_ATTEMPTS,
                now,
            ),
        )

        row = cursor.fetchone()
        return row["attempt_count"] if row is not None else None

def finish_decode_job(
    job_id,
    status,
    error=None,
    next_retry_at=None,
    retryable=True,
    *,
    expected_attempt=None,
    fallback_engine=None,
    frame_counts=None,
):
    allowed_statuses = {
        "decoded",
        "partial",
        "failed",
        "unsupported",
    }

    if status not in allowed_statuses:
        raise ValueError(f"Invalid decode job status: {status}")

    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        job = connection.execute(
            """
            SELECT attempt_count
            FROM decode_jobs
            WHERE id = ?
              AND status = 'processing'
            """,
            (int(job_id),),
        ).fetchone()

        if job is None or (
            expected_attempt is not None and job["attempt_count"] != expected_attempt
        ):
            return False

        attempt_count = int(job["attempt_count"])

        if (
            status != "failed"
            or not retryable
            or attempt_count >= MAX_DECODE_ATTEMPTS
        ):
            next_retry_at = None

        elif next_retry_at is None:
            delay = DECODE_RETRY_DELAYS_SECONDS[
                attempt_count
            ]

            next_retry_at = (
                now_dt + timedelta(seconds=delay)
            ).isoformat()

        cursor = connection.execute(
            """
            UPDATE decode_jobs
            SET
                status = ?,
                last_error = ?,
                fallback_engine = ?, frame_counts = ?,
                next_retry_at = ?,
                completed_at = ?,
                updated_at = ?
            WHERE id = ?
              AND status = 'processing'
            """,
            (
                status,
                str(error) if error is not None else None,
                fallback_engine, json.dumps(frame_counts) if frame_counts else None,
                next_retry_at,
                now,
                now,
                int(job_id),
            ),
        )

        return cursor.rowcount == 1

def recover_interrupted_decode_jobs(now=None):
    if now is None:
        now_dt = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        now_dt = now
    else:
        now_dt = datetime.fromisoformat(str(now))

    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    now_dt = now_dt.astimezone(timezone.utc)
    now = now_dt.isoformat()

    recovered = 0

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        jobs = connection.execute(
            """
            SELECT id, attempt_count
            FROM decode_jobs
            WHERE status = 'processing'
            ORDER BY id ASC
            """
        ).fetchall()

        for job in jobs:
            attempt_count = int(job["attempt_count"])
            next_retry_at = None

            if attempt_count < MAX_DECODE_ATTEMPTS:
                delay = DECODE_RETRY_DELAYS_SECONDS.get(
                    attempt_count,
                    60,
                )

                next_retry_at = (
                    now_dt + timedelta(seconds=delay)
                ).isoformat()

            cursor = connection.execute(
                """
                UPDATE decode_jobs
                SET
                    status = 'failed',
                    last_error = ?,
                    next_retry_at = ?,
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ?
                  AND status = 'processing'
                """,
                (
                    "Decode interrupted by application restart.",
                    next_retry_at,
                    now,
                    now,
                    job["id"],
                ),
            )

            recovered += cursor.rowcount

    return recovered


def recover_pool_decode_jobs(job_ids, now=None):
    """Recover only jobs belonging to a stopped decoder pool."""
    job_ids = tuple(sorted({int(i) for i in job_ids}))
    if not job_ids:
        return 0
    placeholders = ','.join('?' for _ in job_ids)

    if now is None:
        now_dt = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        now_dt = now
    else:
        now_dt = datetime.fromisoformat(str(now))

    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    now_dt = now_dt.astimezone(timezone.utc)
    now = now_dt.isoformat()

    recovered = 0

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        jobs = connection.execute(
            """
            SELECT id, attempt_count
            FROM decode_jobs
            WHERE status = 'processing'
              AND id IN (""" + placeholders + """)
            ORDER BY id ASC
            """,
            job_ids,
        ).fetchall()

        for job in jobs:
            attempt_count = int(job["attempt_count"])
            next_retry_at = None

            if attempt_count < MAX_DECODE_ATTEMPTS:
                delay = DECODE_RETRY_DELAYS_SECONDS.get(
                    attempt_count,
                    60,
                )

                next_retry_at = (
                    now_dt + timedelta(seconds=delay)
                ).isoformat()

            cursor = connection.execute(
                """
                UPDATE decode_jobs
                SET
                    status = 'failed',
                    last_error = ?,
                    next_retry_at = ?,
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ?
                  AND status = 'processing'
                """,
                (
                    "Decode interrupted by decoder process pool failure.",
                    next_retry_at,
                    now,
                    now,
                    job["id"],
                ),
            )

            recovered += cursor.rowcount

    return recovered

def recover_stale_decode_jobs(
    now=None, timeout_seconds=1200, *, active_job_ids=(),
):
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    if now is None:
        now_dt = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        now_dt = now
    else:
        now_dt = datetime.fromisoformat(str(now))

    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    now_dt = now_dt.astimezone(timezone.utc)
    now = now_dt.isoformat()

    first_retry_at = (
        now_dt + timedelta(
            seconds=DECODE_RETRY_DELAYS_SECONDS[1]
        )
    ).isoformat()

    second_retry_at = (
        now_dt + timedelta(
            seconds=DECODE_RETRY_DELAYS_SECONDS[2]
        )
    ).isoformat()

    error = (
        "Decode job abandoned: processing timeout exceeded"
    )

    active_job_ids = tuple(sorted({int(i) for i in active_job_ids}))
    exclusion = (
        " AND id NOT IN (" + ",".join("?" for _ in active_job_ids) + ")"
        if active_job_ids else ""
    )

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        cursor = connection.execute(
            """
            UPDATE decode_jobs
            SET
                status = 'failed',
                last_error = ?,
                next_retry_at = CASE
                    WHEN attempt_count >= ? THEN NULL
                    WHEN attempt_count <= 1 THEN ?
                    ELSE ?
                END,
                completed_at = ?,
                updated_at = ?
            WHERE status = 'processing'
              AND started_at IS NOT NULL
              AND julianday(started_at) <=
                  julianday(?) - (? / 86400.0)
            """ + exclusion,
            (
                error,
                MAX_DECODE_ATTEMPTS,
                first_retry_at,
                second_retry_at,
                now,
                now,
                now,
                int(timeout_seconds),
            ) + active_job_ids,
        )

        return cursor.rowcount

def skip_live_audio_reviews():
    """Retire only unstarted or retryable live WAV jobs before starting workers."""
    now = datetime.now(timezone.utc).isoformat()
    with get_connection() as connection:
        return connection.execute("""
            UPDATE decode_jobs
               SET status='unsupported', next_retry_at=NULL, completed_at=?, updated_at=?,
                   last_error=CASE WHEN lower(coalesce(last_error,'')) LIKE '%locked%'
                                   THEN last_error ELSE 'Audio review disabled by configuration' END
             WHERE decoder_name='audio'
               AND (status='pending' OR (status='failed' AND next_retry_at IS NOT NULL))
               AND capture_session_key IN (
                   SELECT session_key FROM capture_sessions
                    WHERE json_extract(CASE WHEN json_valid(metadata) THEN metadata END,
                                       '$.capture_mode')='live')
        """, (now, now)).rowcount


def meteor_capture_guard(now=None):
    """Leave CPU and disk bandwidth to live LRPT, including USB startup."""
    now = now or datetime.now(timezone.utc)
    with get_connection() as connection:
        return bool(connection.execute("""
            SELECT EXISTS (
                SELECT 1 FROM listening_tasks
                WHERE norad_id IN (57166,59051) AND status='pending'
                  AND center_frequency_hz BETWEEN 137000000 AND 138000000
                  AND julianday(rise_at) <= julianday(?, '+180 seconds')
                  AND julianday(set_at) > julianday(?)
            ) OR EXISTS (
                SELECT 1 FROM capture_sessions
                WHERE status IN ('waiting','capturing')
                  AND julianday(planned_start_at) <= julianday(?, '+180 seconds')
                  AND julianday(planned_end_at) > julianday(?)
                  AND json_extract(CASE WHEN json_valid(metadata) THEN metadata END,
                                   '$.continuous_lrpt')=1
            )
        """, (now.isoformat(),) * 4).fetchone()[0])


def get_retryable_decode_jobs(
    now=None, limit=20, *,
    prefer_telemetry=False,
    prefer_science=False,
):
    if now is None:
        now = datetime.now(timezone.utc).isoformat()

    limit = max(1, int(limit))

    with get_connection() as connection:
        _meteor_frequency_policy(connection, str(now))
        rows = connection.execute(
            """
            SELECT *
            FROM decode_jobs
            WHERE status IN ('pending', 'failed')
              AND attempt_count < ?
              AND (
                    status = 'pending'
                    OR (
                        status = 'failed'
                        AND next_retry_at IS NOT NULL
                        AND next_retry_at <= ?
                    )
              )
            """ + _METEOR_FALLBACK_READY + """
            ORDER BY CASE
                WHEN status = 'pending'
                     AND decoder_name = 'satdump' THEN 0
                WHEN decoder_name = 'satdump' THEN 1
                WHEN decoder_name = 'orbcomm' THEN 3
                ELSE 2 END,
                created_at ASC, id ASC
            """ + ("" if prefer_science else " LIMIT ?"),
            (
                MAX_DECODE_ATTEMPTS,
                str(now),
            ) + (() if prefer_science else (limit,)),
        ).fetchall()

    jobs = [dict(row) for row in rows]

    if prefer_science:
        from app.science_priority import decode_job_priority

        # Stable sorting preserves existing ordering for equal scores.
        jobs.sort(key=decode_job_priority, reverse=True)

    return jobs[:limit]


_legacy_frame_keys = ContextVar("legacy_frame_keys", default=(frozenset(), None))


@contextmanager
def reconcile_legacy_frame_keys(keys, timestamp, kiss_identity=None):
    token = _legacy_frame_keys.set((keys, timestamp, kiss_identity))
    try:
        yield
    finally:
        _legacy_frame_keys.reset(token)


def _verified_legacy_kiss_frames(connection, message, identity):
    """Find old KISS frames with cryptographically verified signal ownership."""
    import hashlib

    def digest(parts):
        return hashlib.sha256(
            json.dumps(
                parts,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        ).hexdigest()

    rows = connection.execute("""
        SELECT id, dedupe_key, captured_at,
               json_extract(
                   metadata, '$.duplicate_reception.original_message_id'
               ) AS duplicate_of
        FROM messages
        WHERE capture_segment_id = ?
          AND norad_id = ?
          AND decoder = ?
          AND decoder_version IS ?
          AND capture_session_key IS ?
          AND message_type = 'kiss_frame'
          AND decode_status = 'decoded'
          AND payload_hex = ?
          AND json_extract(metadata, '$.decoder_output_format') = 'kiss'
        ORDER BY id
    """, (
        message["capture_segment_id"],
        message["norad_id"],
        message["decoder"],
        message["decoder_version"],
        message["capture_session_key"],
        message["payload_hex"],
    )).fetchall()

    verified = []

    for row in rows:
        if row["duplicate_of"] is not None:
            continue
        for timestamp in (row["captured_at"], None):
            for occurrence in range(len(rows)):
                expected = digest([
                    "frame-v2",
                    *identity,
                    message["message_type"],
                    message["payload_hex"],
                    None,
                    timestamp,
                    occurrence,
                ])
                if expected == row["dedupe_key"]:
                    verified.append(row["id"])
                    break
            else:
                continue
            break

    return verified


def _reuse_legacy_frame(connection, message, keys, timestamp):
    # The old hash proves signal/decoder ownership. Match the payload as well
    # because a different frame may now occupy the previous output position.
    candidates = connection.execute("""
        SELECT id, dedupe_key
        FROM messages
        WHERE capture_segment_id = ?
          AND message_type IS ?
          AND payload_hex IS ?
          AND (? IS NOT NULL OR message_content IS ?)
          AND (? IS NULL OR captured_at = ?)
          AND json_extract(
              metadata, '$.duplicate_reception.original_message_id'
          ) IS NULL
        ORDER BY id
    """, (
        message["capture_segment_id"], message["message_type"],
        message["payload_hex"], message["payload_hex"], message["message_content"],
        timestamp, timestamp,
    ))
    for row in candidates:
        if row["dedupe_key"] in keys:
            connection.execute(
                "UPDATE messages SET dedupe_key = ? WHERE id = ?",
                (message["dedupe_key"], row["id"]),
            )
            return row["id"]
    return None


def save_message(message):
    from app.message_archive import normalize_message

    normalized = normalize_message(message)
    from app.science_measurements import attach_science
    attach_science(normalized)
    from app.content import interpret
    interpret(normalized)
    payload = normalized["payload_hex"] or ""
    orbit = (normalized["decoder"] == "orbcomm" and normalized["decode_status"] == "decoded"
             and (len(payload) == 48 or normalized["message_type"] == "orbcomm_ephemeris"))
    if orbit:
        from app.orbcomm_decoder import orbit_fields
        fields = orbit_fields(bytes.fromhex(payload))
        if fields is None:
            raise ValueError("Invalid ORBCOMM ephemeris")
        payload = bytes.fromhex(payload).hex()
        normalized["metadata"] = {**normalized["metadata"], "orbcomm_ephemeris": fields}

    with get_connection() as connection:
        claim = _decode_claim.get()
        reconciliation = _legacy_frame_keys.get()
        legacy_keys, timestamp = reconciliation[:2]
        kiss_identity = (
            reconciliation[2] if len(reconciliation) > 2 else None
        )
        if claim is not None or legacy_keys or orbit or kiss_identity is not None:
            connection.execute("BEGIN IMMEDIATE")
        if claim is not None:
            owner = connection.execute("""
                SELECT 1 FROM decode_jobs
                WHERE id = ? AND attempt_count = ? AND status = 'processing'
            """, claim).fetchone()
            if owner is None:
                raise DecodeClaimLostError(f"Decode job {claim[0]} lost attempt {claim[1]}")

        if orbit:
            # RF byte and little-endian GPS time. The write lock also covers old
            # imports whose dedupe keys depend on recording and decoder version.
            existing_id = None
            for row in connection.execute("""
                SELECT id, payload_hex FROM messages
                WHERE decoder='orbcomm' AND decode_status='decoded'
                  AND lower(substr(payload_hex,3,2))=?
                  AND lower(substr(payload_hex,35,10))=?
                  AND length(payload_hex)=48
            """, (payload[2:4], payload[34:44])):
                if row["payload_hex"].lower() != payload:
                    raise ValueError("Conflicting ORBCOMM ephemeris")
                existing_id = row["id"]
            if existing_id is not None:
                return existing_id

        if kiss_identity is not None and normalized["dedupe_key"] is not None:
            existing = connection.execute(
                "SELECT id FROM messages WHERE dedupe_key = ?",
                (normalized["dedupe_key"],),
            ).fetchone()

            if existing is not None:
                return existing["id"]

            candidates = _verified_legacy_kiss_frames(
                connection, normalized, kiss_identity
            )

            if candidates:
                connection.execute(
                    "UPDATE messages SET dedupe_key = ? WHERE id = ?",
                    (normalized["dedupe_key"], candidates[0]),
                )
                connection.commit()
                return candidates[0]

        if legacy_keys and normalized["dedupe_key"] is not None:
            existing = connection.execute(
                "SELECT id FROM messages WHERE dedupe_key = ?",
                (normalized["dedupe_key"],),
            ).fetchone()
            if existing is not None:
                return existing["id"]

            legacy_id = _reuse_legacy_frame(connection, normalized, legacy_keys, timestamp)
            if legacy_id is not None:
                return legacy_id

        cursor = connection.execute("""
            INSERT INTO messages (
                satellite_name,
                norad_id,
                captured_at,
                frequency_hz,
                signal_strength_db,
                decoder,
                message_type,
                message_content,
                raw_file_path,
                modulation,
                protocol,
                decoder_version,
                payload_hex,
                decode_status,
                capture_session_key,
                capture_segment_id,
                metadata,
                dedupe_key
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dedupe_key) DO NOTHING
        """, (
            normalized["satellite_name"],
            normalized["norad_id"],
            normalized["captured_at"],
            normalized["frequency_hz"],
            normalized["signal_strength_db"],
            normalized["decoder"],
            normalized["message_type"],
            normalized["message_content"],
            normalized["raw_file_path"],
            normalized["modulation"],
            normalized["protocol"],
            normalized["decoder_version"],
            normalized["payload_hex"],
            normalized["decode_status"],
            normalized["capture_session_key"],
            normalized["capture_segment_id"],
            json.dumps(normalized["metadata"], allow_nan=False),
            normalized["dedupe_key"],
        ))

        if cursor.rowcount == 1:
            from app.observations import index_message
            index_message(connection, cursor.lastrowid, normalized)
        connection.commit()

        if normalized.get("norad_id") == 39444:
            try:
                from app.funcube_recovery import recover_saved_message

                recover_saved_message(connection, normalized)
                connection.commit()

            except Exception:
                connection.rollback()

                import logging

                logging.exception(
                    "FUNcube Whole Orbit recovery failed"
                )

        if normalized["dedupe_key"] is not None:
            existing = connection.execute(
                """
                SELECT id
                FROM messages
                WHERE dedupe_key = ?
                """,
                (normalized["dedupe_key"],),
            ).fetchone()

            return existing["id"]

        return cursor.lastrowid

def get_messages(norad_id=None, limit=100):
    limit = int(limit)

    if limit <= 0:
        raise ValueError("limit must be positive")

    query = """
        SELECT *
        FROM messages
    """
    parameters = []

    if norad_id is not None:
        query += " WHERE norad_id = ?"
        parameters.append(int(norad_id))

    query += " ORDER BY captured_at DESC, id DESC LIMIT ?"
    parameters.append(limit)

    with get_connection() as connection:
        rows = connection.execute(
            query,
            parameters,
        ).fetchall()

    messages = []

    for row in rows:
        message = dict(row)
        message["metadata"] = (
            json.loads(message["metadata"])
            if message["metadata"]
            else {}
        )
        messages.append(message)

    return messages

if __name__ == "__main__":
    initialize_database()
    print(f"Database initialized: {DATABASE_PATH}")
