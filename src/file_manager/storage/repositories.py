from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from file_manager.core.errors import AppError
from file_manager.core.path_guard import relative_path_key
from file_manager.core.schemas import (
    AgentMessage,
    AgentStep,
    ApprovalRecord,
    FileRecord,
    FileOperationRecord,
    TaskRecord,
    ValidatedPlan,
    canonical_json,
    compute_approval_digest,
    WorkspaceRecord,
)
from file_manager.storage.database import Database, utc_now_iso


def _workspace_from_row(row: sqlite3.Row) -> WorkspaceRecord:
    return WorkspaceRecord(
        id=row["id"],
        display_name=row["display_name"],
        root_path=row["root_path"],
        is_active=bool(row["is_active"]),
        is_demo=bool(row["is_demo"]),
        created_at=row["created_at"],
        last_scan_at=row["last_scan_at"],
    )


def _file_from_row(row: sqlite3.Row) -> FileRecord:
    return FileRecord(**{key: row[key] for key in row.keys() if key in FileRecord.model_fields})


def _task_from_row(row: sqlite3.Row) -> TaskRecord:
    return TaskRecord(**{key: row[key] for key in row.keys() if key in TaskRecord.model_fields})


def _approval_from_row(row: sqlite3.Row) -> ApprovalRecord:
    try:
        selected = json.loads(row["approved_operation_ids"] or "[]")
    except json.JSONDecodeError:
        selected = []
    return ApprovalRecord(
        id=row["id"],
        task_id=row["task_id"],
        plan_revision=int(row["plan_revision"]),
        plan_digest=row["plan_digest"],
        approved_operation_ids=[str(item) for item in selected],
        approval_digest=row["approval_digest"],
        decision=row["decision"],
        decided_at=row["decided_at"],
    )


def _operation_from_row(row: sqlite3.Row) -> FileOperationRecord:
    return FileOperationRecord(
        id=row["id"],
        task_id=row["task_id"],
        approval_id=row["approval_id"],
        sequence_no=int(row["sequence_no"]),
        op_type=row["op_type"],
        reverses_operation_id=row["reverses_operation_id"],
        file_id=row["file_id"],
        from_rel_path=row["from_rel_path"],
        to_rel_path=row["to_rel_path"],
        expected_sha256=row["expected_sha256"] or "",
        observed_sha256=row["observed_sha256"],
        status=row["status"],
        error_code=row["error_code"],
        message=row["message"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        reverted_at=row["reverted_at"],
        expected_size_bytes=row["expected_size_bytes"],
        expected_mtime_ns=row["expected_mtime_ns"],
        target_adjusted=bool(row["target_adjusted"]),
        course_name=row["course_name"],
        keep_file_id=row["keep_file_id"],
        keep_rel_path=row["keep_rel_path"],
    )


class WorkspaceRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert_and_activate(
        self, root_path: str | Path, display_name: str, is_demo: bool = False
    ) -> WorkspaceRecord:
        root = str(Path(root_path).resolve())
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                row = conn.execute(
                    "SELECT * FROM workspace WHERE root_path = ? COLLATE NOCASE", (root,)
                ).fetchone()
                if row is None:
                    workspace_id = f"ws_{uuid.uuid4().hex}"
                    conn.execute("UPDATE workspace SET is_active = 0")
                    conn.execute(
                        """
                        INSERT INTO workspace
                            (id, display_name, root_path, is_active, is_demo, created_at)
                        VALUES (?, ?, ?, 1, ?, ?)
                        """,
                        (workspace_id, display_name, root, int(is_demo), now),
                    )
                else:
                    workspace_id = row["id"]
                    conn.execute("UPDATE workspace SET is_active = 0")
                    conn.execute(
                        """
                        UPDATE workspace
                        SET display_name = ?, is_active = 1, is_demo = CASE WHEN ? = 1 THEN 1 ELSE is_demo END
                        WHERE id = ?
                        """,
                        (display_name, int(is_demo), workspace_id),
                    )
            row = conn.execute("SELECT * FROM workspace WHERE id = ?", (workspace_id,)).fetchone()
        return _workspace_from_row(row)

    def activate(self, workspace_id: str) -> WorkspaceRecord | None:
        with self.db.connection() as conn:
            with conn:
                row = conn.execute("SELECT * FROM workspace WHERE id = ?", (workspace_id,)).fetchone()
                if row is None:
                    return None
                conn.execute("UPDATE workspace SET is_active = 0")
                conn.execute("UPDATE workspace SET is_active = 1 WHERE id = ?", (workspace_id,))
            row = conn.execute("SELECT * FROM workspace WHERE id = ?", (workspace_id,)).fetchone()
        return _workspace_from_row(row)

    def get_active(self) -> WorkspaceRecord | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM workspace WHERE is_active = 1 LIMIT 1").fetchone()
        return _workspace_from_row(row) if row else None

    def get_by_id(self, workspace_id: str) -> WorkspaceRecord | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM workspace WHERE id = ?", (workspace_id,)).fetchone()
        return _workspace_from_row(row) if row else None

    def list_recent(self, limit: int = 20) -> list[WorkspaceRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM workspace ORDER BY is_active DESC, created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_workspace_from_row(row) for row in rows]

    def update_scan_time(self, workspace_id: str, scanned_at: str | None = None) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE workspace SET last_scan_at = ? WHERE id = ?",
                    (scanned_at or utc_now_iso(), workspace_id),
                )


@dataclass(frozen=True)
class ScanEntry:
    rel_path: str
    path_key: str
    extension: str
    size_bytes: int
    mtime_ns: int


@dataclass
class ScanSyncStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    missing: int = 0
    preserved_ids: int = 0


class FileRepository:
    def __init__(self, db: Database):
        self.db = db

    def sync_scan(
        self, workspace_id: str, entries: Iterable[ScanEntry]
    ) -> ScanSyncStats:
        found = {entry.path_key: entry for entry in entries}
        stats = ScanSyncStats()
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                rows = conn.execute(
                    "SELECT * FROM file_index WHERE workspace_id = ?", (workspace_id,)
                ).fetchall()
                existing = {row["path_key"]: row for row in rows}

                # 外部位移且元数据唯一匹配时，沿用原 file_id。
                unseen_existing = [
                    row
                    for key, row in existing.items()
                    if key not in found and row["presence"] == "present"
                ]
                new_entries = [entry for key, entry in found.items() if key not in existing]
                existing_buckets: dict[tuple[int, int, str], list[sqlite3.Row]] = {}
                for row in unseen_existing:
                    bucket = (row["size_bytes"], row["mtime_ns"], row["extension"])
                    existing_buckets.setdefault(bucket, []).append(row)
                new_buckets: dict[tuple[int, int, str], list[ScanEntry]] = {}
                for entry in new_entries:
                    bucket = (entry.size_bytes, entry.mtime_ns, entry.extension)
                    new_buckets.setdefault(bucket, []).append(entry)
                relocated_old_keys: set[str] = set()
                relocated_new_keys: set[str] = set()
                for bucket, old_rows in existing_buckets.items():
                    candidate_entries = new_buckets.get(bucket, [])
                    if len(old_rows) == 1 and len(candidate_entries) == 1:
                        old_row = old_rows[0]
                        entry = candidate_entries[0]
                        conn.execute(
                            """
                            UPDATE file_index
                            SET rel_path = ?, path_key = ?, presence = 'present', updated_at = ?
                            WHERE id = ?
                            """,
                            (entry.rel_path, entry.path_key, now, old_row["id"]),
                        )
                        relocated_old_keys.add(old_row["path_key"])
                        relocated_new_keys.add(entry.path_key)
                        stats.preserved_ids += 1

                for key, row in existing.items():
                    if key in relocated_old_keys:
                        continue
                    entry = found.get(key)
                    if entry is not None:
                        changed = (
                            int(row["size_bytes"]) != entry.size_bytes
                            or int(row["mtime_ns"]) != entry.mtime_ns
                            or row["extension"] != entry.extension
                            or row["rel_path"] != entry.rel_path
                        )
                        if changed:
                            conn.execute(
                                """
                                UPDATE file_index
                                SET rel_path = ?, extension = ?, size_bytes = ?, mtime_ns = ?,
                                    presence = 'present', sha256 = NULL, hash_size_bytes = NULL,
                                    hash_mtime_ns = NULL, doc_title = NULL, text_excerpt = NULL,
                                    extract_status = 'none', extract_error = NULL,
                                    course_guess = NULL, course_confidence = NULL, updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    entry.rel_path,
                                    entry.extension,
                                    entry.size_bytes,
                                    entry.mtime_ns,
                                    now,
                                    row["id"],
                                ),
                            )
                            stats.updated += 1
                        else:
                            if row["presence"] != "present":
                                conn.execute(
                                    "UPDATE file_index SET presence = 'present', updated_at = ? WHERE id = ?",
                                    (now, row["id"]),
                                )
                            else:
                                conn.execute(
                                    "UPDATE file_index SET updated_at = ? WHERE id = ?",
                                    (now, row["id"]),
                                )
                            stats.unchanged += 1
                    else:
                        if row["presence"] != "missing":
                            conn.execute(
                                "UPDATE file_index SET presence = 'missing', updated_at = ? WHERE id = ?",
                                (now, row["id"]),
                            )
                            stats.missing += 1

                for key, entry in found.items():
                    if key in existing or key in relocated_new_keys:
                        continue
                    conn.execute(
                        """
                        INSERT INTO file_index
                            (id, workspace_id, rel_path, path_key, extension, size_bytes,
                             mtime_ns, extract_status, presence, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'none', 'present', ?)
                        """,
                        (
                            f"file_{uuid.uuid4().hex}",
                            workspace_id,
                            entry.rel_path,
                            entry.path_key,
                            entry.extension,
                            entry.size_bytes,
                            entry.mtime_ns,
                            now,
                        ),
                    )
                    stats.inserted += 1
        return stats

    def get(self, file_id: str, workspace_id: str | None = None) -> FileRecord | None:
        with self.db.connection() as conn:
            if workspace_id:
                row = conn.execute(
                    "SELECT * FROM file_index WHERE id = ? AND workspace_id = ?",
                    (file_id, workspace_id),
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM file_index WHERE id = ?", (file_id,)).fetchone()
        return _file_from_row(row) if row else None

    def get_many(self, file_ids: Iterable[str], workspace_id: str | None = None) -> list[FileRecord]:
        ids = list(dict.fromkeys(file_ids))
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self.db.connection() as conn:
            if workspace_id:
                rows = conn.execute(
                    f"SELECT * FROM file_index WHERE workspace_id = ? AND id IN ({placeholders})",
                    [workspace_id, *ids],
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM file_index WHERE id IN ({placeholders})", ids
                ).fetchall()
        by_id = {row["id"]: _file_from_row(row) for row in rows}
        return [by_id[item] for item in ids if item in by_id]

    def list_all(self, workspace_id: str) -> list[FileRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM file_index WHERE workspace_id = ? ORDER BY rel_path COLLATE NOCASE",
                (workspace_id,),
            ).fetchall()
        return [_file_from_row(row) for row in rows]

    def update_hash_cache(self, file_id: str, sha256: str, size_bytes: int, mtime_ns: int) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE file_index
                    SET sha256 = ?, hash_size_bytes = ?, hash_mtime_ns = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (sha256, size_bytes, mtime_ns, utc_now_iso(), file_id),
                )

    def update_extract(
        self,
        file_id: str,
        *,
        status: str,
        title: str | None,
        excerpt: str | None,
        error: str | None,
    ) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE file_index
                    SET extract_status = ?, doc_title = ?, text_excerpt = ?,
                        extract_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, title, excerpt, error, utc_now_iso(), file_id),
                )

    def update_course_suggestion(
        self, file_id: str, course_name: str, confidence: float | None = None
    ) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE file_index
                    SET course_guess = ?, course_confidence = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (course_name, confidence, utc_now_iso(), file_id),
                )

    def count_for_workspace(self, workspace_id: str) -> int:
        with self.db.connection() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM file_index WHERE workspace_id = ?", (workspace_id,)
                ).fetchone()[0]
            )

    def clear_index(self, workspace_id: str) -> int:
        """只清理当前工作区的索引；历史和磁盘文件保持不变。"""

        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    "DELETE FROM file_index WHERE workspace_id = ?", (workspace_id,)
                )
                return int(cursor.rowcount or 0)

    def apply_move_to_index(
        self,
        workspace_id: str,
        root: str | Path,
        *,
        old_rel_path: str,
        new_rel_path: str,
        preferred_file_id: str | None = None,
    ) -> str | None:
        """在文件移动/恢复后同步索引路径；隔离文件从索引移除。"""

        root_path = Path(root)
        path = root_path.joinpath(*new_rel_path.replace("\\", "/").split("/"))
        try:
            info = path.stat()
        except OSError:
            return None
        extension = path.suffix.lstrip(".").casefold()
        if extension not in {"pdf", "pptx", "docx"}:
            return None
        size_bytes = int(info.st_size)
        mtime_ns = int(info.st_mtime_ns)
        now = utc_now_iso()
        old_key = relative_path_key(old_rel_path)
        new_key = relative_path_key(new_rel_path)
        with self.db.connection() as conn:
            with conn:
                row = None
                if preferred_file_id:
                    row = conn.execute(
                        "SELECT * FROM file_index WHERE id = ? AND workspace_id = ?",
                        (preferred_file_id, workspace_id),
                    ).fetchone()
                if row is None:
                    row = conn.execute(
                        "SELECT * FROM file_index WHERE workspace_id = ? AND path_key = ?",
                        (workspace_id, old_key),
                    ).fetchone()
                if row is not None:
                    unchanged_meta = (
                        int(row["size_bytes"]) == size_bytes
                        and int(row["mtime_ns"]) == mtime_ns
                    )
                    if unchanged_meta:
                        conn.execute(
                            """
                            UPDATE file_index
                            SET rel_path = ?, path_key = ?, presence = 'present', updated_at = ?
                            WHERE id = ?
                            """,
                            (new_rel_path, new_key, now, row["id"]),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE file_index
                            SET rel_path = ?, path_key = ?, extension = ?, size_bytes = ?,
                                mtime_ns = ?, presence = 'present', sha256 = NULL,
                                hash_size_bytes = NULL, hash_mtime_ns = NULL,
                                doc_title = NULL, text_excerpt = NULL,
                                extract_status = 'none', extract_error = NULL, updated_at = ?
                            WHERE id = ?
                            """,
                            (new_rel_path, new_key, extension, size_bytes, mtime_ns, now, row["id"]),
                        )
                    return str(row["id"])
                existing_new = conn.execute(
                    "SELECT id FROM file_index WHERE workspace_id = ? AND path_key = ?",
                    (workspace_id, new_key),
                ).fetchone()
                if existing_new is not None:
                    conn.execute(
                        """
                        UPDATE file_index
                        SET rel_path = ?, extension = ?, size_bytes = ?, mtime_ns = ?,
                            presence = 'present', updated_at = ?
                        WHERE id = ?
                        """,
                        (new_rel_path, extension, size_bytes, mtime_ns, now, existing_new["id"]),
                    )
                    return str(existing_new["id"])
                new_id = preferred_file_id or f"file_{uuid.uuid4().hex}"
                collision = conn.execute(
                    "SELECT 1 FROM file_index WHERE id = ?", (new_id,)
                ).fetchone()
                if collision is not None:
                    new_id = f"file_{uuid.uuid4().hex}"
                conn.execute(
                    """
                    INSERT INTO file_index
                        (id, workspace_id, rel_path, path_key, extension, size_bytes,
                         mtime_ns, extract_status, presence, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'none', 'present', ?)
                    """,
                    (
                        new_id,
                        workspace_id,
                        new_rel_path,
                        new_key,
                        extension,
                        size_bytes,
                        mtime_ns,
                        now,
                    ),
                )
                return new_id

    def remove_from_index(
        self,
        workspace_id: str,
        *,
        rel_path: str | None = None,
        file_id: str | None = None,
    ) -> None:
        clauses = ["workspace_id = ?"]
        params: list[Any] = [workspace_id]
        if file_id:
            clauses.append("id = ?")
            params.append(file_id)
        elif rel_path:
            clauses.append("path_key = ?")
            params.append(relative_path_key(rel_path))
        else:
            return
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    f"DELETE FROM file_index WHERE {' AND '.join(clauses)}", params
                )


class TaskRepository:
    def __init__(self, db: Database):
        self.db = db

    def create_task(
        self,
        workspace_id: str,
        user_command: str,
        *,
        model_provider: str | None = None,
        model_name: str | None = None,
        status: str = "created",
    ) -> TaskRecord:
        task_id = f"task_{uuid.uuid4().hex}"
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO task
                        (id, workspace_id, user_command, status, plan_revision,
                         model_provider, model_name, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        workspace_id,
                        user_command,
                        status,
                        model_provider,
                        model_name,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO agent_message(task_id, role, kind, content, created_at)
                    VALUES (?, 'user', 'text', ?, ?)
                    """,
                    (task_id, user_command, now),
                )
        return self.get(task_id)

    def get(self, task_id: str) -> TaskRecord:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return _task_from_row(row)

    def list_for_workspace(self, workspace_id: str, limit: int = 200) -> list[TaskRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM task WHERE workspace_id = ? ORDER BY created_at DESC LIMIT ?",
                (workspace_id, limit),
            ).fetchall()
        return [_task_from_row(row) for row in rows]

    def begin_planning(
        self,
        task_id: str,
        *,
        run_id: str,
        revision: int,
        model_provider: str,
        model_name: str,
        supersede_approvals: bool = False,
    ) -> TaskRecord:
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE task
                    SET status = 'planning', active_run_id = ?, active_revision = ?,
                        model_provider = ?, model_name = ?, error_code = NULL,
                        finished_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (run_id, revision, model_provider, model_name, now, task_id),
                )
                if supersede_approvals:
                    conn.execute(
                        "UPDATE approval SET decision = 'superseded' WHERE task_id = ? AND decision = 'approved'",
                        (task_id,),
                    )
        return self.get(task_id)

    def add_message(
        self,
        task_id: str,
        role: str,
        kind: str,
        content: str,
        payload: Any | None = None,
    ) -> AgentMessage:
        now = utc_now_iso()
        payload_json = canonical_json(payload) if payload is not None else None
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT INTO agent_message(task_id, role, kind, content, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (task_id, role, kind, content, payload_json, now),
                )
                message_id = int(cursor.lastrowid)
            row = conn.execute("SELECT * FROM agent_message WHERE id = ?", (message_id,)).fetchone()
        return AgentMessage(**dict(row))

    def list_messages(self, task_id: str) -> list[AgentMessage]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_message WHERE task_id = ? ORDER BY id", (task_id,)
            ).fetchall()
        return [AgentMessage(**dict(row)) for row in rows]

    def add_step(
        self,
        task_id: str,
        *,
        run_id: str | None,
        plan_revision: int | None,
        step_kind: str,
        tool_name: str | None,
        payload: Any,
        status: str,
    ) -> AgentStep:
        now = utc_now_iso()
        payload_json = canonical_json(payload)
        with self.db.connection() as conn:
            with conn:
                seq = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM agent_step WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()[0]
                )
                cursor = conn.execute(
                    """
                    INSERT INTO agent_step
                        (task_id, run_id, plan_revision, seq, step_kind, tool_name,
                         payload_json, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        run_id,
                        plan_revision,
                        seq,
                        step_kind,
                        tool_name,
                        payload_json,
                        status,
                        now,
                    ),
                )
                step_id = int(cursor.lastrowid)
            row = conn.execute("SELECT * FROM agent_step WHERE id = ?", (step_id,)).fetchone()
        return AgentStep(**dict(row))

    def list_steps(
        self, task_id: str, *, run_id: str | None = None, step_kind: str | None = None
    ) -> list[AgentStep]:
        clauses = ["task_id = ?"]
        params: list[Any] = [task_id]
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if step_kind is not None:
            clauses.append("step_kind = ?")
            params.append(step_kind)
        with self.db.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM agent_step WHERE {' AND '.join(clauses)} ORDER BY seq", params
            ).fetchall()
        return [AgentStep(**dict(row)) for row in rows]

    def count_steps(
        self, task_id: str, run_id: str, *, step_kind: str | None = None, tool_only: bool = False
    ) -> int:
        clauses = ["task_id = ?", "run_id = ?"]
        params: list[Any] = [task_id, run_id]
        if step_kind:
            clauses.append("step_kind = ?")
            params.append(step_kind)
        if tool_only:
            clauses.append("step_kind = 'tool_call'")
            clauses.append("status IN ('ok', 'rejected', 'error')")
        with self.db.connection() as conn:
            value = conn.execute(
                f"SELECT COUNT(*) FROM agent_step WHERE {' AND '.join(clauses)}", params
            ).fetchone()[0]
        return int(value)

    def set_status(
        self,
        task_id: str,
        status: str,
        *,
        error_code: str | None = None,
        result: Any | None = None,
        finished: bool = False,
        clear_active: bool = False,
    ) -> TaskRecord:
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE task
                    SET status = ?, error_code = ?, result_json = ?,
                        updated_at = ?, finished_at = ?,
                        active_run_id = CASE WHEN ? = 1 THEN NULL ELSE active_run_id END,
                        active_revision = CASE WHEN ? = 1 THEN NULL ELSE active_revision END
                    WHERE id = ?
                    """,
                    (
                        status,
                        error_code,
                        canonical_json(result) if result is not None else None,
                        now,
                        now if finished else None,
                        int(clear_active),
                        int(clear_active),
                        task_id,
                    ),
                )
        return self.get(task_id)

    def set_result(self, task_id: str, result: Any) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE task SET result_json = ?, updated_at = ? WHERE id = ?",
                    (canonical_json(result), utc_now_iso(), task_id),
                )

    def claim_for_retry(self, task_id: str, allowed_statuses: tuple[str, ...]) -> bool:
        placeholders = ",".join("?" for _ in allowed_statuses)
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    f"""
                    UPDATE task
                    SET status = 'executing', error_code = NULL, finished_at = NULL,
                        updated_at = ?
                    WHERE id = ? AND status IN ({placeholders})
                    """,
                    (now, task_id, *allowed_statuses),
                )
                return bool(cursor.rowcount)

    def add_user_followup(
        self, task_id: str, content: str, *, kind: str = "text", payload: Any | None = None
    ) -> AgentMessage:
        return self.add_message(task_id, "user", kind, content, payload)

    def begin_adjustment(
        self,
        task_id: str,
        adjustment: str,
        *,
        run_id: str,
        next_revision: int,
        model_provider: str,
        model_name: str,
    ) -> TaskRecord:
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO agent_message(task_id, role, kind, content, created_at)
                    VALUES (?, 'user', 'adjustment', ?, ?)
                    """,
                    (task_id, adjustment, now),
                )
                conn.execute(
                    "UPDATE approval SET decision = 'superseded' WHERE task_id = ? AND decision = 'approved'",
                    (task_id,),
                )
                conn.execute(
                    """
                    UPDATE task
                    SET status = 'planning', active_run_id = ?, active_revision = ?,
                        model_provider = ?, model_name = ?, error_code = NULL,
                        finished_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (run_id, next_revision, model_provider, model_name, now, task_id),
                )
        return self.get(task_id)

    def begin_chat_turn(
        self,
        task_id: str,
        message: str,
        *,
        run_id: str,
        next_revision: int,
        model_provider: str,
        model_name: str,
    ) -> TaskRecord:
        """在已结束的对话任务里追加一条用户消息并开启新一轮调查（不触碰既有审批/账本）。"""
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO agent_message(task_id, role, kind, content, created_at)
                    VALUES (?, 'user', 'chat_followup', ?, ?)
                    """,
                    (task_id, message, now),
                )
                conn.execute(
                    """
                    UPDATE task
                    SET status = 'planning', active_run_id = ?, active_revision = ?,
                        model_provider = ?, model_name = ?, error_code = NULL,
                        finished_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (run_id, next_revision, model_provider, model_name, now, task_id),
                )
        return self.get(task_id)

    def save_validated_plan(
        self,
        task_id: str,
        *,
        run_id: str,
        plan: ValidatedPlan,
        result: Any | None = None,
    ) -> AgentStep:
        now = utc_now_iso()
        payload = plan.model_dump(mode="json")
        with self.db.connection() as conn:
            with conn:
                seq = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM agent_step WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()[0]
                )
                cursor = conn.execute(
                    """
                    INSERT INTO agent_step
                        (task_id, run_id, plan_revision, seq, step_kind, tool_name,
                         payload_json, status, created_at)
                    VALUES (?, ?, ?, ?, 'validation', 'submit_plan', ?, 'ok', ?)
                    """,
                    (
                        task_id,
                        run_id,
                        plan.plan_revision,
                        seq,
                        canonical_json(payload),
                        now,
                    ),
                )
                step_id = int(cursor.lastrowid)
                conn.execute(
                    "UPDATE approval SET decision = 'superseded' WHERE task_id = ? AND decision = 'approved' AND plan_revision <> ?",
                    (task_id, plan.plan_revision),
                )
                conn.execute(
                    """
                    UPDATE task
                    SET status = 'plan_ready', plan_revision = ?, error_code = NULL,
                        result_json = ?, active_revision = ?, updated_at = ?, finished_at = NULL
                    WHERE id = ?
                    """,
                    (
                        plan.plan_revision,
                        canonical_json(result) if result is not None else None,
                        plan.plan_revision,
                        now,
                        task_id,
                    ),
                )
            row = conn.execute("SELECT * FROM agent_step WHERE id = ?", (step_id,)).fetchone()
        return AgentStep(**dict(row))

    def get_validated_plan(
        self, task_id: str, *, revision: int | None = None, current_only: bool = False
    ) -> ValidatedPlan | None:
        task = self.get(task_id)
        target_revision = revision if revision is not None else task.plan_revision
        if target_revision <= 0:
            return None
        if current_only and task.status != "plan_ready":
            return None
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT payload_json FROM agent_step
                WHERE task_id = ? AND plan_revision = ? AND step_kind = 'validation'
                  AND tool_name = 'submit_plan' AND status = 'ok'
                ORDER BY seq DESC LIMIT 1
                """,
                (task_id, target_revision),
            ).fetchone()
        if row is None:
            return None
        return ValidatedPlan.model_validate_json(row["payload_json"])

    def list_validated_plan_revisions(self, task_id: str) -> list[ValidatedPlan]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM agent_step
                WHERE task_id = ? AND step_kind = 'validation'
                  AND tool_name = 'submit_plan' AND status = 'ok'
                ORDER BY plan_revision, seq
                """,
                (task_id,),
            ).fetchall()
        latest: dict[int, ValidatedPlan] = {}
        for row in rows:
            plan = ValidatedPlan.model_validate_json(row["payload_json"])
            latest[plan.plan_revision] = plan
        return [latest[key] for key in sorted(latest)]

class ApprovalRepository:
    def __init__(self, db: Database):
        self.db = db

    def get(self, approval_id: str) -> ApprovalRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM approval WHERE id = ?", (approval_id,)
            ).fetchone()
        return _approval_from_row(row) if row else None

    def get_approved_for_task(self, task_id: str) -> ApprovalRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM approval WHERE task_id = ? AND decision = 'approved' "
                "ORDER BY decided_at DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return _approval_from_row(row) if row else None

    def list_for_task(self, task_id: str) -> list[ApprovalRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM approval WHERE task_id = ? ORDER BY decided_at, rowid",
                (task_id,),
            ).fetchall()
        return [_approval_from_row(row) for row in rows]

    def record_rejected(self, task_id: str) -> ApprovalRecord | None:
        conn = self.db.connect()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
            if (
                task is None
                or task["status"] != "plan_ready"
                or int(task["plan_revision"]) <= 0
            ):
                conn.execute("ROLLBACK")
                return None
            existing = conn.execute(
                "SELECT * FROM approval WHERE task_id = ? AND plan_revision = ? "
                "ORDER BY decided_at DESC LIMIT 1",
                (task_id, int(task["plan_revision"])),
            ).fetchone()
            if existing is not None:
                conn.execute("ROLLBACK")
                return _approval_from_row(existing)
            step = conn.execute(
                """
                SELECT payload_json FROM agent_step
                WHERE task_id = ? AND plan_revision = ? AND step_kind = 'validation'
                  AND tool_name = 'submit_plan' AND status = 'ok'
                ORDER BY seq DESC LIMIT 1
                """,
                (task_id, int(task["plan_revision"])),
            ).fetchone()
            if step is None:
                conn.execute("ROLLBACK")
                return None
            try:
                plan_digest = json.loads(step["payload_json"]).get("plan_digest", "")
            except (TypeError, json.JSONDecodeError):
                plan_digest = ""
            approval_id = f"apr_{uuid.uuid4().hex}"
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO approval
                    (id, task_id, plan_revision, plan_digest, approved_operation_ids,
                     approval_digest, decision, decided_at)
                VALUES (?, ?, ?, ?, '[]', ?, 'rejected', ?)
                """,
                (
                    approval_id,
                    task_id,
                    int(task["plan_revision"]),
                    plan_digest,
                    compute_approval_digest(plan_digest, []),
                    now,
                ),
            )
            conn.execute("COMMIT")
            return self.get(approval_id)
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def create_plan_approval_and_ledger(
        self,
        task_id: str,
        plan: ValidatedPlan,
        selected_operation_ids: Iterable[str],
    ) -> tuple[ApprovalRecord, list[FileOperationRecord]]:
        requested = list(dict.fromkeys(selected_operation_ids))
        valid_ids = {op.id for op in plan.operations}
        if any(item not in valid_ids for item in requested):
            raise AppError("APPROVAL_SELECTION_INVALID", "选中的动作不属于当前计划版本")
        requested_set = set(requested)
        ordered_selected = [op.id for op in plan.operations if op.id in requested_set]
        if not ordered_selected:
            raise AppError("NO_OPERATION_SELECTED", "请至少勾选一项要执行的动作")
        if plan.task_id != task_id or not plan.computes_to_digest():
            raise AppError("PLAN_STALE", "计划内容已变化或摘要不匹配，请重新规划")

        conn = self.db.connect()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
            if task is None:
                raise AppError("TASK_NOT_FOUND", "找不到当前任务")
            if task["status"] != "plan_ready":
                raise AppError(
                    "APPROVAL_STALE",
                    "当前计划已不在待确认状态，可能已执行、已取消或已失效；未产生新的执行批次。",
                )
            if int(task["plan_revision"]) != plan.plan_revision:
                raise AppError("PLAN_STALE", "当前任务计划修订已变化，请重新核对最新计划")
            existing = conn.execute(
                "SELECT 1 FROM approval WHERE task_id = ? AND decision = 'approved' LIMIT 1",
                (task_id,),
            ).fetchone()
            if existing is not None:
                raise AppError("APPROVAL_STALE", "该任务已经确认并生成过执行批次")
            stored_step = conn.execute(
                """
                SELECT payload_json FROM agent_step
                WHERE task_id = ? AND plan_revision = ? AND step_kind = 'validation'
                  AND tool_name = 'submit_plan' AND status = 'ok'
                ORDER BY seq DESC LIMIT 1
                """,
                (task_id, plan.plan_revision),
            ).fetchone()
            if stored_step is None or stored_step["payload_json"] is None:
                raise AppError("PLAN_STALE", "找不到当前校验通过的计划记录")
            stored_plan = ValidatedPlan.model_validate_json(stored_step["payload_json"])
            if (
                stored_plan.plan_digest != plan.plan_digest
                or not stored_plan.computes_to_digest()
            ):
                raise AppError("PLAN_STALE", "保存的计划与当前预览摘要不一致，请重新规划")

            approval_id = f"apr_{uuid.uuid4().hex}"
            now = utc_now_iso()
            approval_digest = compute_approval_digest(plan.plan_digest, ordered_selected)
            conn.execute(
                "UPDATE approval SET decision = 'superseded' "
                "WHERE task_id = ? AND decision = 'approved'",
                (task_id,),
            )
            conn.execute(
                """
                INSERT INTO approval
                    (id, task_id, plan_revision, plan_digest, approved_operation_ids,
                     approval_digest, decision, decided_at)
                VALUES (?, ?, ?, ?, ?, ?, 'approved', ?)
                """,
                (
                    approval_id,
                    task_id,
                    plan.plan_revision,
                    plan.plan_digest,
                    canonical_json(ordered_selected),
                    approval_digest,
                    now,
                ),
            )
            for op in plan.operations:
                selected = op.id in requested_set
                db_op_type = "archive_move" if op.action == "archive_move" else "quarantine"
                conn.execute(
                    """
                    INSERT INTO file_operation
                        (id, task_id, approval_id, sequence_no, op_type,
                         reverses_operation_id, file_id, from_rel_path, to_rel_path,
                         expected_sha256, observed_sha256, status, error_code, message,
                         created_at, started_at, finished_at, reverted_at,
                         expected_size_bytes, expected_mtime_ns, target_adjusted,
                         course_name, keep_file_id, keep_rel_path)
                    VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, NULL, ?, ?, ?, ?, NULL, NULL, NULL,
                            ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        op.id,
                        task_id,
                        approval_id,
                        op.sequence_no,
                        db_op_type,
                        op.file_id,
                        op.source_rel_path,
                        op.target_rel_path,
                        op.expected_sha256 or "",
                        "planned" if selected else "skipped",
                        None if selected else "NOT_SELECTED",
                        None if selected else "用户未勾选此动作，文件保持原位。",
                        now,
                        op.expected_size_bytes,
                        op.expected_mtime_ns,
                        int(op.target_adjusted),
                        op.course_name,
                        op.keep_file_id,
                        op.keep_rel_path,
                    ),
                )
            conn.execute(
                """
                UPDATE task
                SET status = 'executing', error_code = NULL, updated_at = ?, finished_at = NULL
                WHERE id = ? AND status = 'plan_ready'
                """,
                (now, task_id),
            )
            conn.execute("COMMIT")
        except AppError:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        except sqlite3.IntegrityError as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise AppError(
                "PLAN_STALE",
                "计划引用的文件或审批状态已发生变化，请重新规划",
            ) from exc
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
        approval = self.get(approval_id)
        assert approval is not None
        operations = FileOperationRepository(self.db).list_for_task(task_id)
        return approval, operations


class FileOperationRepository:
    def __init__(self, db: Database):
        self.db = db

    def get(self, operation_id: str) -> FileOperationRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM file_operation WHERE id = ?", (operation_id,)
            ).fetchone()
        return _operation_from_row(row) if row else None

    def list_for_task(
        self, task_id: str, *, include_undo: bool = True
    ) -> list[FileOperationRecord]:
        clause = "" if include_undo else " AND reverses_operation_id IS NULL"
        with self.db.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM file_operation WHERE task_id = ?{clause} "
                "ORDER BY sequence_no, rowid",
                (task_id,),
            ).fetchall()
        return [_operation_from_row(row) for row in rows]

    def list_originals(self, task_id: str) -> list[FileOperationRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM file_operation WHERE task_id = ? "
                "AND reverses_operation_id IS NULL ORDER BY sequence_no, rowid",
                (task_id,),
            ).fetchall()
        return [_operation_from_row(row) for row in rows]

    def list_quarantined(self, workspace_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT fo.*, t.workspace_id AS workspace_id, t.user_command AS task_command
                FROM file_operation fo
                JOIN task t ON t.id = fo.task_id
                WHERE t.workspace_id = ?
                  AND fo.op_type = 'quarantine'
                  AND fo.status = 'executed'
                  AND fo.reverted_at IS NULL
                ORDER BY fo.finished_at DESC, fo.sequence_no DESC
                """,
                (workspace_id,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            op = _operation_from_row(row)
            result.append(
                {
                    "operation_id": op.id,
                    "task_id": op.task_id,
                    "task_command": row["task_command"],
                    "original_rel_path": op.from_rel_path,
                    "quarantine_rel_path": op.to_rel_path,
                    "quarantined_at": op.finished_at or op.started_at or op.created_at,
                    "sha256": op.observed_sha256 or op.expected_sha256,
                    "keep_rel_path": op.keep_rel_path,
                    "message": op.message,
                }
            )
        return result

    def mark_executing(self, operation_id: str, started_at: str) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'executing', started_at = ?, finished_at = NULL,
                        error_code = NULL, message = NULL, observed_sha256 = NULL
                    WHERE id = ?
                      AND (
                        status IN ('planned', 'failed')
                        OR (
                            status = 'skipped'
                            AND error_code IN (
                                'USER_STOPPED', 'SYSTEM_STOPPED',
                                'RECOVERY_STOPPED', 'INTERRUPTED_NOT_STARTED'
                            )
                        )
                      )
                    """,
                    (started_at, operation_id),
                )
                return bool(cursor.rowcount)

    def mark_executed(self, operation_id: str, observed_sha256: str, finished_at: str) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'executed', observed_sha256 = ?, finished_at = ?,
                        error_code = NULL, message = NULL
                    WHERE id = ? AND status = 'executing'
                    """,
                    (observed_sha256, finished_at, operation_id),
                )
                return bool(cursor.rowcount)

    def mark_failed(
        self,
        operation_id: str,
        error_code: str,
        message: str,
        finished_at: str,
    ) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'failed', error_code = ?, message = ?, finished_at = ?
                    WHERE id = ? AND status IN ('planned', 'executing')
                    """,
                    (error_code, message, finished_at, operation_id),
                )
                return bool(cursor.rowcount)

    def mark_needs_review(
        self,
        operation_id: str,
        error_code: str,
        message: str,
        finished_at: str,
    ) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'needs_review', error_code = ?, message = ?, finished_at = ?
                    WHERE id = ? AND status IN ('planned', 'executing', 'undoing')
                    """,
                    (error_code, message, finished_at, operation_id),
                )
                return bool(cursor.rowcount)

    def mark_skipped(
        self,
        operation_id: str,
        error_code: str,
        message: str,
        finished_at: str,
    ) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'skipped', error_code = ?, message = ?, finished_at = ?
                    WHERE id = ? AND status = 'planned'
                    """,
                    (error_code, message, finished_at, operation_id),
                )
                return bool(cursor.rowcount)

    def reset_for_retry(self, operation_ids: list[str], now: str) -> int:
        if not operation_ids:
            return 0
        updated = 0
        with self.db.connection() as conn:
            with conn:
                for operation_id in operation_ids:
                    cursor = conn.execute(
                        """
                        UPDATE file_operation
                        SET status = 'planned', error_code = NULL, message = NULL,
                            started_at = NULL, finished_at = NULL, observed_sha256 = NULL
                        WHERE id = ?
                          AND (
                            status = 'failed'
                            OR (
                                status = 'skipped'
                                AND error_code IN (
                                    'USER_STOPPED', 'SYSTEM_STOPPED',
                                    'RECOVERY_STOPPED', 'INTERRUPTED_NOT_STARTED'
                                )
                            )
                          )
                        """,
                        (operation_id,),
                    )
                    updated += int(cursor.rowcount or 0)
        return updated

    def create_undo_rows(
        self, task_id: str, originals: list[FileOperationRecord], now: str
    ) -> list[FileOperationRecord]:
        if not originals:
            return []
        conn = self.db.connect()
        conn.isolation_level = None
        created_ids: list[str] = []
        try:
            conn.execute("BEGIN IMMEDIATE")
            max_seq = int(
                conn.execute(
                    "SELECT COALESCE(MAX(sequence_no), 0) FROM file_operation WHERE task_id = ?",
                    (task_id,),
                ).fetchone()[0]
            )
            for original in originals:
                fresh = conn.execute(
                    "SELECT status, reverted_at FROM file_operation WHERE id = ?",
                    (original.id,),
                ).fetchone()
                if fresh is None or fresh["status"] != "executed":
                    raise AppError(
                        "UNDO_STATE_CHANGED",
                        "该操作已不在可撤销状态，可能已被恢复或正在处理",
                    )
                active = conn.execute(
                    """
                    SELECT 1 FROM file_operation
                    WHERE reverses_operation_id = ?
                      AND status IN ('planned', 'undoing', 'executed', 'needs_review')
                    LIMIT 1
                    """,
                    (original.id,),
                ).fetchone()
                if active is not None:
                    raise AppError("UNDO_IN_PROGRESS", "该文件已有撤销或恢复记录")
                max_seq += 1
                undo_id = f"undo_{uuid.uuid4().hex}"
                undo_type = (
                    "undo_archive" if original.op_type == "archive_move" else "undo_quarantine"
                )
                conn.execute(
                    """
                    INSERT INTO file_operation
                        (id, task_id, approval_id, sequence_no, op_type,
                         reverses_operation_id, file_id, from_rel_path, to_rel_path,
                         expected_sha256, observed_sha256, status, error_code, message,
                         created_at, started_at, finished_at, reverted_at,
                         expected_size_bytes, expected_mtime_ns, target_adjusted,
                         course_name, keep_file_id, keep_rel_path)
                    VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, NULL, 'planned', NULL, NULL,
                            ?, NULL, NULL, NULL, NULL, NULL, 0, NULL, NULL, NULL)
                    """,
                    (
                        undo_id,
                        task_id,
                        max_seq,
                        undo_type,
                        original.id,
                        original.file_id,
                        original.to_rel_path,
                        original.from_rel_path,
                        original.observed_sha256 or original.expected_sha256,
                        now,
                    ),
                )
                created_ids.append(undo_id)
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
        return [record for item in created_ids if (record := self.get(item)) is not None]

    def mark_undoing(self, undo_id: str, started_at: str) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'undoing', started_at = ?, finished_at = NULL,
                        error_code = NULL, message = NULL
                    WHERE id = ? AND status = 'planned'
                    """,
                    (started_at, undo_id),
                )
                return bool(cursor.rowcount)

    def finalize_undo_success(
        self,
        undo_id: str,
        original_id: str,
        observed_sha256: str,
        finished_at: str,
    ) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'executed', observed_sha256 = ?, finished_at = ?,
                        error_code = NULL, message = NULL
                    WHERE id = ? AND status = 'undoing'
                    """,
                    (observed_sha256, finished_at, undo_id),
                )
                if not cursor.rowcount:
                    return False
                conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'reverted', reverted_at = ?
                    WHERE id = ? AND status = 'executed'
                    """,
                    (finished_at, original_id),
                )
                return True

    def mark_undo_failed(
        self,
        undo_id: str,
        error_code: str,
        message: str,
        finished_at: str,
    ) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'undo_failed', error_code = ?, message = ?, finished_at = ?
                    WHERE id = ? AND status IN ('planned', 'undoing')
                    """,
                    (error_code, message, finished_at, undo_id),
                )
                return bool(cursor.rowcount)

    def mark_undo_needs_review(
        self,
        undo_id: str,
        original_id: str,
        error_code: str,
        message: str,
        finished_at: str,
    ) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'needs_review', error_code = ?, message = ?, finished_at = ?
                    WHERE id = ? AND status IN ('planned', 'undoing')
                    """,
                    (error_code, message, finished_at, undo_id),
                )
                conn.execute(
                    """
                    UPDATE file_operation
                    SET status = 'needs_review', error_code = ?, message = ?
                    WHERE id = ? AND status = 'executed'
                    """,
                    (error_code, message, original_id),
                )
                return bool(cursor.rowcount)


class SettingsRepository:
    def __init__(self, db: Database):
        self.db = db

    def get(self, key: str, default: Any = None) -> Any:
        with self.db.connection() as conn:
            row = conn.execute("SELECT value_json FROM app_setting WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except json.JSONDecodeError:
            return default

    def set(self, key: str, value: Any) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO app_setting(key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (key, canonical_json(value), utc_now_iso()),
                )

    def delete(self, key: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM app_setting WHERE key = ?", (key,))


class ScreenshotRepository:
    _UPDATE_COLUMNS = (
        "stored_rel_path",
        "theme",
        "title",
        "ocr_text",
        "recognize_status",
        "recognize_error",
        "model_name",
        "source_path",
        "source_path_key",
        "updated_at",
    )

    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        return {key: row[key] for key in row.keys()}

    def add(self, record: dict) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO screenshot(
                        id, source_path, source_path_key, source_mtime_ns, size_bytes,
                        sha256, stored_rel_path, theme, title, ocr_text, recognize_status,
                        recognize_error, model_name, captured_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["id"],
                        record["source_path"],
                        record["source_path_key"],
                        record["source_mtime_ns"],
                        record["size_bytes"],
                        record["sha256"],
                        record["stored_rel_path"],
                        record.get("theme", "未分类"),
                        record.get("title"),
                        record.get("ocr_text"),
                        record.get("recognize_status", "pending"),
                        record.get("recognize_error"),
                        record.get("model_name"),
                        record.get("captured_at"),
                        record["created_at"],
                        record["updated_at"],
                    ),
                )

    def find_by_source(self, path_key: str, mtime_ns: int) -> dict | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM screenshot WHERE source_path_key = ? AND source_mtime_ns = ?",
                (path_key, mtime_ns),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def sha_exists(self, sha256: str) -> bool:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM screenshot WHERE sha256 = ? LIMIT 1", (sha256,)
            ).fetchone()
        return row is not None

    def get(self, screenshot_id: str) -> dict | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM screenshot WHERE id = ?", (screenshot_id,)
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def pending(self, limit: int) -> list[dict]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM screenshot
                WHERE recognize_status IN ('pending', 'failed')
                ORDER BY created_at ASC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def update(self, screenshot_id: str, **fields) -> None:
        unknown = set(fields) - set(self._UPDATE_COLUMNS)
        if unknown:
            raise ValueError(f"unsupported screenshot columns: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = :{name}" for name in fields)
        payload = dict(fields)
        payload["id"] = screenshot_id
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    f"UPDATE screenshot SET {assignments} WHERE id = :id", payload
                )

    def search(
        self,
        query: str = "",
        theme: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list = []
        if theme:
            clauses.append("theme = ?")
            params.append(theme)
        needle = (query or "").strip()
        if needle:
            like = f"%{needle.casefold()}%"
            clauses.append(
                "(lower(COALESCE(title, '')) LIKE ?"
                " OR lower(COALESCE(ocr_text, '')) LIKE ?"
                " OR lower(COALESCE(theme, '')) LIKE ?"
                " OR lower(source_path) LIKE ?)"
            )
            params.extend([like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM screenshot {where}"
            " ORDER BY COALESCE(captured_at, created_at) DESC LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])
        with self.db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def stats(self) -> dict:
        with self.db.connection() as conn:
            total = conn.execute("SELECT COUNT(*) FROM screenshot").fetchone()[0]
            pending = conn.execute(
                "SELECT COUNT(*) FROM screenshot WHERE recognize_status IN ('pending', 'failed')"
            ).fetchone()[0]
            themes = conn.execute(
                "SELECT theme, COUNT(*) AS n FROM screenshot GROUP BY theme ORDER BY n DESC"
            ).fetchall()
        return {
            "total": total,
            "pending": pending,
            "themes": {row["theme"]: row["n"] for row in themes},
        }


@dataclass(frozen=True)
class UserRecord:
    id: str
    phone: str
    nickname: str
    password_hash: str
    salt: str
    created_at: str
    last_login_at: str | None


class UserRepository:
    """本地账号表：只存 PBKDF2 哈希与盐，不存明文口令。"""

    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _from_row(row: sqlite3.Row) -> UserRecord:
        return UserRecord(
            id=row["id"],
            phone=row["phone"],
            nickname=row["nickname"] or "",
            password_hash=row["password_hash"],
            salt=row["salt"],
            created_at=row["created_at"],
            last_login_at=row["last_login_at"],
        )

    def create(
        self,
        *,
        phone: str,
        nickname: str,
        password_hash: str,
        salt: str,
        created_at: str,
    ) -> UserRecord:
        user_id = str(uuid.uuid4())
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO user_account(id, phone, nickname, password_hash, salt, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, phone, nickname, password_hash, salt, created_at),
                )
        return UserRecord(
            id=user_id,
            phone=phone,
            nickname=nickname,
            password_hash=password_hash,
            salt=salt,
            created_at=created_at,
            last_login_at=None,
        )

    def get_by_phone(self, phone: str) -> UserRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM user_account WHERE phone = ?", (phone,)
            ).fetchone()
        return self._from_row(row) if row is not None else None

    def get_by_id(self, user_id: str) -> UserRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM user_account WHERE id = ?", (user_id,)
            ).fetchone()
        return self._from_row(row) if row is not None else None

    def touch_login(self, user_id: str, at: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE user_account SET last_login_at = ? WHERE id = ?",
                    (at, user_id),
                )
