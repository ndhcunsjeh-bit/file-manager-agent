from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from file_manager.core.errors import WorkspaceError
from file_manager.core.path_guard import initialize_workspace_directories, validate_workspace
from file_manager.core.schemas import WorkspaceRecord
from file_manager.indexing.demo import DemoWorkspaceResult, create_or_reuse_demo_workspace
from file_manager.indexing.scanner import (
    CancelCallback,
    ProgressCallback,
    ScanIssue,
    ScanOutput,
    scan_workspace,
)
from file_manager.storage.database import utc_now_iso
from file_manager.storage.repositories import (
    FileRepository,
    ScanSyncStats,
    WorkspaceRepository,
)


@dataclass(frozen=True)
class ScanReport:
    workspace_id: str
    scanned_at: str
    directories_seen: int
    files_seen: int
    supported_seen: int
    elapsed_ms: float
    stats: ScanSyncStats
    issues: list[ScanIssue]


class WorkspaceService:
    def __init__(
        self,
        workspaces: WorkspaceRepository,
        files: FileRepository,
    ):
        self.workspaces = workspaces
        self.files = files

    def open_workspace(self, path: str | Path, *, is_demo: bool = False) -> WorkspaceRecord:
        root = validate_workspace(path)
        initialize_workspace_directories(root)
        display_name = root.name or root.anchor.rstrip("\\/") or "工作区"
        return self.workspaces.upsert_and_activate(root, display_name, is_demo=is_demo)

    def create_demo_workspace(self) -> tuple[DemoWorkspaceResult, WorkspaceRecord]:
        try:
            result = create_or_reuse_demo_workspace()
        except OSError as exc:
            raise WorkspaceError("WORKSPACE_INVALID", f"无法生成示例工作区：{exc}") from exc
        workspace = self.open_workspace(result.root, is_demo=True)
        return result, workspace

    def activate(self, workspace_id: str) -> WorkspaceRecord:
        workspace = self.workspaces.activate(workspace_id)
        if workspace is None:
            raise WorkspaceError("WORKSPACE_INVALID", "找不到所选工作区记录")
        root = validate_workspace(workspace.root_path, require_writable=False)
        if str(root).casefold() != str(Path(workspace.root_path).resolve(strict=False)).casefold():
            raise WorkspaceError("WORKSPACE_INVALID", "工作区路径已经变化，请重新选择文件夹")
        return workspace

    def scan(
        self,
        workspace: WorkspaceRecord | str,
        *,
        progress: ProgressCallback | None = None,
        cancel_check: CancelCallback | None = None,
    ) -> ScanReport:
        if isinstance(workspace, str):
            record = self.workspaces.get_by_id(workspace)
            if record is None:
                raise WorkspaceError("WORKSPACE_INVALID", "工作区不存在")
            workspace = record
        root = validate_workspace(workspace.root_path, require_writable=False)
        initialize_workspace_directories(root)
        output: ScanOutput = scan_workspace(root, progress=progress, cancel_check=cancel_check)
        stats = self.files.sync_scan(workspace.id, output.entries)
        scanned_at = utc_now_iso()
        self.workspaces.update_scan_time(workspace.id, scanned_at)
        return ScanReport(
            workspace_id=workspace.id,
            scanned_at=scanned_at,
            directories_seen=output.directories_seen,
            files_seen=output.files_seen,
            supported_seen=len(output.entries),
            elapsed_ms=output.elapsed_ms,
            stats=stats,
            issues=output.issues,
        )

