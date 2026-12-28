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


SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS screenshot (
    id TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    source_path_key TEXT NOT NULL,
    source_mtime_ns INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    stored_rel_path TEXT NOT NULL,
    theme TEXT NOT NULL DEFAULT '未分类',
    title TEXT,
    ocr_text TEXT,
    recognize_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (recognize_status IN ('pending', 'ok', 'failed', 'skipped')),
    recognize_error TEXT,
    model_name TEXT,
    captured_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (source_path_key, source_mtime_ns)
);
CREATE INDEX IF NOT EXISTS idx_screenshot_sha ON screenshot(sha256);
CREATE INDEX IF NOT EXISTS idx_screenshot_theme ON screenshot(theme, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_screenshot_status ON screenshot(recognize_status);
"""

SCHEMA_V4 = """
CREATE TABLE IF NOT EXISTS user_account (
    id TEXT PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    nickname TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);
"""


SCHEMA_V5 = """
-- v1.2.0 能力扩展：指针目录、全文/语义检索、标签、图片指纹、快照备份、
-- 目录监控、自动化规则、云同步、远程访问、审计日志、反馈学习、知识库、动作建议。

CREATE TABLE IF NOT EXISTS catalog_entry (
    id TEXT PRIMARY KEY,
    workspace_id TEXT,
    root_path TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    path_key TEXT NOT NULL,
    name TEXT NOT NULL,
    extension TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'other',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    ctime_ns INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    title TEXT,
    author TEXT,
    year INTEGER,
    excerpt TEXT,
    ocr_text TEXT,
    parse_status TEXT NOT NULL DEFAULT 'none',
    parse_error TEXT,
    flags TEXT NOT NULL DEFAULT '[]',
    present INTEGER NOT NULL DEFAULT 1,
    token_count INTEGER NOT NULL DEFAULT 0,
    indexed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (root_path, path_key)
);
CREATE INDEX IF NOT EXISTS idx_catalog_root_kind ON catalog_entry(root_path, kind);
CREATE INDEX IF NOT EXISTS idx_catalog_ext ON catalog_entry(extension);
CREATE INDEX IF NOT EXISTS idx_catalog_size ON catalog_entry(size_bytes DESC);
CREATE INDEX IF NOT EXISTS idx_catalog_mtime ON catalog_entry(mtime_ns DESC);
CREATE INDEX IF NOT EXISTS idx_catalog_sha ON catalog_entry(sha256);
CREATE INDEX IF NOT EXISTS idx_catalog_author ON catalog_entry(author);
CREATE INDEX IF NOT EXISTS idx_catalog_year ON catalog_entry(year);

CREATE TABLE IF NOT EXISTS catalog_token (
    token TEXT NOT NULL,
    entry_id TEXT NOT NULL REFERENCES catalog_entry(id) ON DELETE CASCADE,
    field TEXT NOT NULL,
    tf INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (token, entry_id, field)
);
CREATE INDEX IF NOT EXISTS idx_catalog_token_entry ON catalog_token(entry_id);

CREATE TABLE IF NOT EXISTS catalog_stat (
    field TEXT PRIMARY KEY,
    doc_count INTEGER NOT NULL DEFAULT 0,
    total_tf INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS catalog_tag (
    entry_id TEXT NOT NULL REFERENCES catalog_entry(id) ON DELETE CASCADE,
    tag TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    confidence REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (entry_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_catalog_tag_name ON catalog_tag(tag);

CREATE TABLE IF NOT EXISTS tag_dict (
    tag TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '通用',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS doc_chunk (
    id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL REFERENCES catalog_entry(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    UNIQUE (entry_id, seq)
);

CREATE TABLE IF NOT EXISTS doc_embedding (
    id TEXT PRIMARY KEY,
    owner_kind TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    preview TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_embedding_owner ON doc_embedding(owner_kind, owner_id);
CREATE INDEX IF NOT EXISTS idx_embedding_model ON doc_embedding(model);

CREATE TABLE IF NOT EXISTS image_fingerprint (
    entry_id TEXT PRIMARY KEY REFERENCES catalog_entry(id) ON DELETE CASCADE,
    dhash TEXT NOT NULL,
    ahash TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS blob_object (
    sha256 TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    ref_count INTEGER NOT NULL DEFAULT 0,
    stored_rel_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshot (
    id TEXT PRIMARY KEY,
    root_path TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'manual',
    file_count INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    stored_bytes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'building',
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_snapshot_root ON snapshot(root_path, created_at DESC);

CREATE TABLE IF NOT EXISTS snapshot_item (
    id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES snapshot(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    path_key TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    blob_sha256 TEXT,
    UNIQUE (snapshot_id, path_key)
);
CREATE INDEX IF NOT EXISTS idx_snapshot_item_path ON snapshot_item(path_key);

CREATE TABLE IF NOT EXISTS watch_folder (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    recursive INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watch_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id TEXT,
    path TEXT NOT NULL,
    event_type TEXT NOT NULL,
    size_bytes INTEGER,
    at_ns INTEGER NOT NULL,
    handled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_watch_event_pending ON watch_event(handled, id);

CREATE TABLE IF NOT EXISTS automation_rule (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    trigger_kind TEXT NOT NULL,
    trigger_json TEXT NOT NULL DEFAULT '{}',
    action_kind TEXT NOT NULL,
    action_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    needs_model INTEGER NOT NULL DEFAULT 0,
    needs_approval INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    run_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS automation_run (
    id TEXT PRIMARY KEY,
    rule_id TEXT,
    status TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_automation_run_rule ON automation_run(rule_id, started_at DESC);

CREATE TABLE IF NOT EXISTS sync_target (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    label TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    local_root TEXT NOT NULL DEFAULT '',
    remote_root TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_sync_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_item (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL,
    local_path TEXT NOT NULL,
    remote_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    uploaded_bytes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (target_id, local_path)
);
CREATE INDEX IF NOT EXISTS idx_sync_item_status ON sync_item(target_id, status);

CREATE TABLE IF NOT EXISTS remote_device (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    scopes TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS remote_command (
    id TEXT PRIMARY KEY,
    device_id TEXT,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    result_json TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_remote_command_status ON remote_command(status, id);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'app',
    action TEXT NOT NULL,
    target TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    risk TEXT NOT NULL DEFAULT 'low',
    approved INTEGER NOT NULL DEFAULT 0,
    task_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    accepted INTEGER NOT NULL,
    note TEXT,
    weight REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_kind ON feedback(kind, subject);

CREATE TABLE IF NOT EXISTS kb_question (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    citations_json TEXT NOT NULL DEFAULT '[]',
    model TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_suggestion (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    plan_revision INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_suggestion_task ON action_suggestion(task_id, plan_revision, seq);
"""


SCHEMA_V6 = """
-- v1.3.0 智能截图管理：衍生分析、标签、实体、分组、反馈、重复来源、隔离区。

CREATE TABLE IF NOT EXISTS screenshot_analysis (
    screenshot_id TEXT PRIMARY KEY REFERENCES screenshot(id) ON DELETE CASCADE,
    semantic_name TEXT,
    name_source TEXT NOT NULL DEFAULT 'rule',
    scene TEXT,
    scene_evidence TEXT,
    scene_confidence REAL,
    project TEXT,
    summary TEXT,
    source_app TEXT,
    ocr_engine TEXT,
    ephemeral_kind TEXT,
    ephemeral_reason TEXT,
    ephemeral_confidence REAL,
    width INTEGER,
    height INTEGER,
    orientation TEXT,
    aspect_ratio REAL,
    brightness TEXT,
    dominant_color TEXT,
    color_style TEXT,
    dhash TEXT,
    ahash TEXT,
    has_face INTEGER,
    has_chart INTEGER,
    has_qr INTEGER,
    is_long INTEGER NOT NULL DEFAULT 0,
    visual_json TEXT NOT NULL DEFAULT '{}',
    quarantined INTEGER NOT NULL DEFAULT 0,
    analyzed_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shot_analysis_quarantine ON screenshot_analysis(quarantined);
CREATE INDEX IF NOT EXISTS idx_shot_analysis_scene ON screenshot_analysis(scene);

CREATE TABLE IF NOT EXISTS screenshot_tag (
    screenshot_id TEXT NOT NULL REFERENCES screenshot(id) ON DELETE CASCADE,
    tag TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'rule',
    confidence REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (screenshot_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_screenshot_tag_name ON screenshot_tag(tag);

CREATE TABLE IF NOT EXISTS screenshot_entity (
    id TEXT PRIMARY KEY,
    screenshot_id TEXT NOT NULL REFERENCES screenshot(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    normalized TEXT,
    confidence REAL NOT NULL DEFAULT 0.8,
    source TEXT NOT NULL DEFAULT 'rule',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_screenshot_entity_kind ON screenshot_entity(kind, normalized);
CREATE INDEX IF NOT EXISTS idx_screenshot_entity_shot ON screenshot_entity(screenshot_id);

CREATE TABLE IF NOT EXISTS screenshot_token (
    token TEXT NOT NULL,
    screenshot_id TEXT NOT NULL REFERENCES screenshot(id) ON DELETE CASCADE,
    field TEXT NOT NULL,
    tf INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (token, screenshot_id, field)
);
CREATE INDEX IF NOT EXISTS idx_screenshot_token_shot ON screenshot_token(screenshot_id);

CREATE TABLE IF NOT EXISTS screenshot_group (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    key TEXT NOT NULL UNIQUE,
    start_at TEXT,
    end_at TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS screenshot_group_member (
    group_id TEXT NOT NULL REFERENCES screenshot_group(id) ON DELETE CASCADE,
    screenshot_id TEXT NOT NULL REFERENCES screenshot(id) ON DELETE CASCADE,
    score REAL NOT NULL DEFAULT 1.0,
    PRIMARY KEY (group_id, screenshot_id)
);
CREATE INDEX IF NOT EXISTS idx_screenshot_group_member_shot ON screenshot_group_member(screenshot_id);

CREATE TABLE IF NOT EXISTS screenshot_dup_source (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    source_path TEXT NOT NULL,
    source_path_key TEXT NOT NULL,
    existing_screenshot_id TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    source_mtime_ns INTEGER NOT NULL DEFAULT 0,
    captured_at TEXT,
    quarantined INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (source_path_key, source_mtime_ns)
);
CREATE INDEX IF NOT EXISTS idx_shot_dup_sha ON screenshot_dup_source(sha256);

CREATE TABLE IF NOT EXISTS screenshot_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    screenshot_id TEXT,
    kind TEXT NOT NULL,
    original TEXT,
    corrected TEXT,
    accepted INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_screenshot_feedback_kind ON screenshot_feedback(kind, created_at DESC);

CREATE TABLE IF NOT EXISTS screenshot_quarantine_batch (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    restored_at TEXT
);
CREATE TABLE IF NOT EXISTS screenshot_quarantine (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES screenshot_quarantine_batch(id) ON DELETE CASCADE,
    screenshot_id TEXT,
    dup_source_id TEXT,
    source_kind TEXT NOT NULL DEFAULT 'library',
    origin_path TEXT NOT NULL,
    quarantine_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'quarantined',
    created_at TEXT NOT NULL,
    restored_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_screenshot_quarantine_batch ON screenshot_quarantine(batch_id);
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
            version = self._current_version(conn)
            if version < 3:
                with conn:
                    conn.executescript(SCHEMA_V3)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (3, ?)",
                        (utc_now_iso(),),
                    )
            version = self._current_version(conn)
            if version < 4:
                with conn:
                    conn.executescript(SCHEMA_V4)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (4, ?)",
                        (utc_now_iso(),),
                    )
            version = self._current_version(conn)
            if version < 5:
                with conn:
                    conn.executescript(SCHEMA_V5)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (5, ?)",
                        (utc_now_iso(),),
                    )
            version = self._current_version(conn)
            if version < 6:
                with conn:
                    conn.executescript(SCHEMA_V6)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (6, ?)",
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

