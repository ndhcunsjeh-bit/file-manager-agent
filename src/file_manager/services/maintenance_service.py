from __future__ import annotations

from file_manager.core.errors import AppError
from file_manager.storage.database import Database, utc_now_iso
from file_manager.storage.repositories import FileRepository, TaskRepository


class MaintenanceService:
    """独立的索引/历史清理；只改数据库，不删除工作区中的任何文件。"""

    def __init__(self, db: Database, files: FileRepository, tasks: TaskRepository):
        self.db = db
        self.files = files
        self.tasks = tasks

    def _ensure_idle(self, workspace_id: str) -> None:
        tasks = self.tasks.list_for_workspace(workspace_id, limit=1000)
        if any(task.status in {"planning", "executing"} for task in tasks):
            raise AppError(
                "TASK_BUSY",
                "当前工作区有任务正在规划或执行，请等待结束后再清理本地数据。",
            )
        with self.db.connection() as conn:
            active = conn.execute(
                """
                SELECT 1 FROM file_operation fo
                JOIN task t ON t.id = fo.task_id
                WHERE t.workspace_id = ? AND fo.status IN ('executing', 'undoing')
                LIMIT 1
                """,
                (workspace_id,),
            ).fetchone()
        if active is not None:
            raise AppError(
                "TASK_BUSY",
                "当前工作区仍有文件操作或撤销正在进行，请等待结束后再清理本地数据。",
            )

    def clear_index(self, workspace_id: str) -> int:
        self._ensure_idle(workspace_id)
        deleted = self.files.clear_index(workspace_id)
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE workspace SET last_scan_at = NULL WHERE id = ?", (workspace_id,)
                )
        return deleted

    def clear_history(self, workspace_id: str) -> int:
        self._ensure_idle(workspace_id)
        with self.db.connection() as conn:
            with conn:
                count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM task WHERE workspace_id = ?", (workspace_id,)
                    ).fetchone()[0]
                )
                conn.execute("DELETE FROM task WHERE workspace_id = ?", (workspace_id,))
                conn.execute(
                    "UPDATE workspace SET last_scan_at = last_scan_at WHERE id = ?",
                    (workspace_id,),
                )
        return count

