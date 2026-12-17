from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspace (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    root_path TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_scan_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_workspace_root_active
    ON workspace(root_path COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS file_index (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    path_key TEXT NOT NULL,
    extension TEXT NOT NULL CHECK (extension IN ('pdf', 'pptx', 'docx')),
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT,
    hash_size_bytes INTEGER,
    hash_mtime_ns INTEGER,
    doc_title TEXT,
    text_excerpt TEXT,
    extract_status TEXT NOT NULL DEFAULT 'none'
        CHECK (extract_status IN ('none', 'parsed', 'empty', 'failed', 'oversize')),
    extract_error TEXT,
    course_guess TEXT,
    course_confidence REAL,
    presence TEXT NOT NULL DEFAULT 'present'
        CHECK (presence IN ('present', 'missing')),
    updated_at TEXT NOT NULL,
    UNIQUE (workspace_id, path_key)
);
CREATE INDEX IF NOT EXISTS idx_file_workspace_mtime
    ON file_index(workspace_id, mtime_ns);
CREATE INDEX IF NOT EXISTS idx_file_sha256 ON file_index(sha256);
CREATE INDEX IF NOT EXISTS idx_file_presence ON file_index(workspace_id, presence);

CREATE TABLE IF NOT EXISTS task (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspace(id) ON DELETE RESTRICT,
    user_command TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'created', 'planning', 'needs_input', 'plan_ready', 'executing',
            'completed', 'partially_completed', 'failed', 'cancelled'
        )
    ),
    plan_revision INTEGER NOT NULL DEFAULT 0,
    model_provider TEXT,
    model_name TEXT,
    result_json TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT,
    active_run_id TEXT,
    active_revision INTEGER
);
CREATE INDEX IF NOT EXISTS idx_task_workspace_created
    ON task(workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS agent_message (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    payload_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_message_task ON agent_message(task_id, id);

CREATE TABLE IF NOT EXISTS agent_step (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    run_id TEXT,
    plan_revision INTEGER,
    seq INTEGER NOT NULL,
    step_kind TEXT NOT NULL,
    tool_name TEXT,
    payload_json TEXT,
    status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'rejected')),
    created_at TEXT NOT NULL,
    UNIQUE (task_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_agent_step_task_run ON agent_step(task_id, run_id, seq);

CREATE TABLE IF NOT EXISTS approval (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    plan_revision INTEGER NOT NULL,
    plan_digest TEXT NOT NULL,
    approved_operation_ids TEXT NOT NULL,
    approval_digest TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'rejected', 'superseded')),
    decided_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approval_task ON approval(task_id, plan_revision);

CREATE TABLE IF NOT EXISTS file_operation (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    approval_id TEXT REFERENCES approval(id) ON DELETE SET NULL,
    sequence_no INTEGER NOT NULL,
    op_type TEXT NOT NULL CHECK (
        op_type IN ('archive_move', 'quarantine', 'undo_archive', 'undo_quarantine')
    ),
    reverses_operation_id TEXT REFERENCES file_operation(id),
    file_id TEXT REFERENCES file_index(id) ON DELETE SET NULL,
    from_rel_path TEXT NOT NULL,
    to_rel_path TEXT NOT NULL,
    expected_sha256 TEXT NOT NULL,
    observed_sha256 TEXT,
    status TEXT NOT NULL CHECK (
        status IN (
            'planned', 'executing', 'executed', 'failed', 'skipped',
            'undoing', 'reverted', 'undo_failed', 'needs_review'
        )
    ),
    error_code TEXT,
    message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    reverted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_file_operation_task
    ON file_operation(task_id, sequence_no);
CREATE INDEX IF NOT EXISTS idx_file_operation_status ON file_operation(status);

CREATE TABLE IF NOT EXISTS app_setting (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

SCHEMA_V2 = """
ALTER TABLE file_operation ADD COLUMN expected_size_bytes INTEGER;
ALTER TABLE file_operation ADD COLUMN expected_mtime_ns INTEGER;
ALTER TABLE file_operation ADD COLUMN target_adjusted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE file_operation ADD COLUMN course_name TEXT;
ALTER TABLE file_operation ADD COLUMN keep_file_id TEXT;
ALTER TABLE file_operation ADD COLUMN keep_rel_path TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_approval_one_approved_per_task
    ON approval(task_id) WHERE decision = 'approved';
CREATE UNIQUE INDEX IF NOT EXISTS idx_file_operation_one_active_undo
    ON file_operation(reverses_operation_id)
    WHERE reverses_operation_id IS NOT NULL
      AND status IN ('planned', 'undoing', 'executed', 'needs_review');
CREATE INDEX IF NOT EXISTS idx_file_operation_reverses
    ON file_operation(reverses_operation_id);
CREATE INDEX IF NOT EXISTS idx_file_operation_approval
    ON file_operation(approval_id, sequence_no);
"""


class Database:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)

    def connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def migrate(self) -> None:
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            version = self._current_version(conn)
            if version < 1:
                with conn:
                    conn.executescript(SCHEMA_V1)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (1, ?)",
                        (utc_now_iso(),),
                    )
            version = self._current_version(conn)
            if version < 2:
                with conn:
                    conn.executescript(SCHEMA_V2)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (2, ?)",
                        (utc_now_iso(),),
                    )

    @staticmethod
    def _current_version(conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if row is None:
            return 0
        value = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
        return int(value[0]) if value else 0

    def table_names(self) -> list[str]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        return sorted(row["name"] for row in rows)

