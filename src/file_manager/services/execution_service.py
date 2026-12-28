from __future__ import annotations

import errno
import hashlib
import os
import stat as stat_module
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from file_manager import ARCHIVE_DIR, INTERNAL_DIR
from file_manager.config import SUPPORTED_EXTENSIONS
from file_manager.core.errors import AppError, WorkspaceError
from file_manager.core.path_guard import (
    check_no_reparse_chain,
    is_reparse_point,
    is_same_or_inside,
    normalize_relative_path,
    relative_path_key,
    resolve_workspace_relative,
    safe_archive_target,
    safe_quarantine_target,
    split_relative_path,
    validate_course_name,
    windows_path_length_ok,
)
from file_manager.core.schemas import (
    ApprovalRecord,
    FileOperationRecord,
    TaskRecord,
    ValidatedPlan,
    compute_approval_digest,
)
from file_manager.logging_config import get_logger
from file_manager.storage.database import utc_now_iso
from file_manager.storage.repositories import (
    ApprovalRepository,
    FileOperationRepository,
    FileRepository,
    TaskRepository,
    WorkspaceRepository,
)

ProgressCallback = Callable[[str, str, dict[str, Any] | None], None]


def _noop_progress(stage: str, detail: str, info: dict[str, Any] | None = None) -> None:
    del stage, detail, info


class InjectedCrash(BaseException):
    """测试专用：模拟进程在写文件系统前后立即消失。"""


@dataclass
class ExecutionHooks:
    after_executing_logged: Callable[[FileOperationRecord], None] | None = None
    after_move_before_finalize: Callable[[FileOperationRecord], None] | None = None
    after_undo_logged: Callable[[FileOperationRecord], None] | None = None
    after_undo_move_before_finalize: Callable[[FileOperationRecord], None] | None = None


@dataclass
class FileProbe:
    ok: bool
    exists: bool = False
    regular: bool = False
    reparse: bool = False
    size_bytes: int | None = None
    mtime_ns: int | None = None
    sha256: str | None = None
    error: str | None = None


class FileChangedDuringHash(Exception):
    pass


class RealFileSystem:
    """封装执行器最小需要的文件系统操作，便于故障注入与审计。"""

    def root_status(self, root: Path) -> tuple[bool, str | None]:
        try:
            info = os.lstat(root)
            if is_reparse_point(root):
                return False, "工作区根目录是链接或目录联接"
            if not stat_module.S_ISDIR(info.st_mode):
                return False, "工作区根目录不存在或不是文件夹"
            with os.scandir(root):
                pass
            if not os.access(root, os.W_OK):
                return False, "工作区根目录不再可写"
            return True, None
        except OSError as exc:
            return False, f"工作区位置不可访问：{exc}"

    def inspect(self, path: Path) -> FileProbe:
        if not os.path.lexists(path):
            return FileProbe(ok=True, exists=False)
        try:
            info = os.lstat(path)
        except OSError as exc:
            return FileProbe(ok=False, error=str(exc))
        reparse = is_reparse_point(path) or stat_module.S_ISLNK(info.st_mode)
        regular = stat_module.S_ISREG(info.st_mode) and not reparse
        return FileProbe(
            ok=True,
            exists=True,
            regular=regular,
            reparse=reparse,
            size_bytes=int(info.st_size),
            mtime_ns=int(info.st_mtime_ns),
        )

    def hash_file(self, path: Path) -> tuple[str, int, int]:
        before = os.lstat(path)
        if not stat_module.S_ISREG(before.st_mode) or is_reparse_point(path):
            raise OSError(errno.EINVAL, "不是普通文件")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        after = os.lstat(path)
        if (
            int(after.st_size) != int(before.st_size)
            or int(after.st_mtime_ns) != int(before.st_mtime_ns)
        ):
            raise FileChangedDuringHash()
        return digest.hexdigest(), int(before.st_size), int(before.st_mtime_ns)

    def ensure_directory(self, root: Path, directory: Path) -> None:
        root_path = Path(root).resolve(strict=True)
        try:
            relative = directory.relative_to(root_path)
        except ValueError as exc:
            raise WorkspaceError("PATH_ESCAPE", "目标目录越出工作区") from exc
        cursor = root_path
        for part in relative.parts:
            cursor = cursor / part
            if os.path.lexists(cursor):
                probe = self.inspect(cursor)
                if not probe.ok or not probe.exists or probe.reparse:
                    raise WorkspaceError("TARGET_INVALID", "目标路径经过链接、目录联接或异常占用")
                info = os.lstat(cursor)
                if not stat_module.S_ISDIR(info.st_mode):
                    raise WorkspaceError("TARGET_INVALID", "目标父路径被普通文件占用")
                continue
            os.mkdir(cursor)

    def move(self, source: Path, target: Path) -> None:
        if os.name == "nt":
            # Windows 上 os.rename 在目标已存在时原子失败，不会覆盖。
            os.rename(source, target)
            return
        # 非 Windows 测试平台：硬链接创建是原子的且目标存在必失败，再移除旧目录项完成移动。
        os.link(source, target)
        os.unlink(source)


@dataclass
class UndoOutcome:
    status: str
    report: dict[str, Any]
    edited_items: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""

    @property
    def requires_confirmation(self) -> bool:
        return self.status == "needs_confirmation"


class ExecutionService:
    """确定性执行器：只接受有效审批，按账本顺序归档/隔离，并支持重试、撤销与恢复。"""

    def __init__(
        self,
        *,
        tasks: TaskRepository,
        approvals: ApprovalRepository,
        operations: FileOperationRepository,
        files: FileRepository,
        workspaces: WorkspaceRepository,
        fs: RealFileSystem | None = None,
        hooks: ExecutionHooks | None = None,
        now_provider: Callable[[], str] | None = None,
    ):
        self.tasks = tasks
        self.approvals = approvals
        self.operations = operations
        self.files = files
        self.workspaces = workspaces
        self.fs = fs or RealFileSystem()
        self.hooks = hooks or ExecutionHooks()
        self.now_provider = now_provider or utc_now_iso
        self._lock = threading.RLock()
        self._active_execution: set[str] = set()
        self._active_undo: set[str] = set()
        self._stop_events: dict[str, threading.Event] = {}

    # ------------------------------------------------------------------
    # 对外状态查询
    # ------------------------------------------------------------------
    def has_execution(self, task_id: str) -> bool:
        return self.approvals.get_approved_for_task(task_id) is not None

    def request_stop(self, task_id: str) -> bool:
        with self._lock:
            event = self._stop_events.get(task_id)
        if event is None:
            return False
        event.set()
        return True

    def list_quarantined(self, workspace_id: str) -> list[dict[str, Any]]:
        return self.operations.list_quarantined(workspace_id)

    # ------------------------------------------------------------------
    # 审批后执行
    # ------------------------------------------------------------------
    def execute_approval(
        self,
        approval_id: str,
        *,
        progress: ProgressCallback | None = None,
        stop_event: threading.Event | None = None,
    ) -> TaskRecord:
        progress_cb = progress or _noop_progress
        approval = self.approvals.get(approval_id)
        if approval is None:
            raise AppError("APPROVAL_INVALID", "找不到对应的审批记录，无法执行")
        task_id = approval.task_id
        with self._lock:
            if task_id in self._active_execution:
                raise AppError("TASK_BUSY", "该任务正在执行，不能启动第二个执行批次")
            self._active_execution.add(task_id)
        event = stop_event or threading.Event()
        with self._lock:
            self._stop_events[task_id] = event
        try:
            task, approval, plan, workspace, root = self._validate_execution_context(
                task_id=task_id,
                approval_id=approval_id,
                require_status="executing",
            )
            originals = self.operations.list_originals(task_id)
            self._verify_ledger_against_plan(plan, approval, originals, require_initial=True)
            return self._run_batch(
                task=task,
                approval=approval,
                plan=plan,
                workspace=workspace,
                root=root,
                progress=progress_cb,
                stop_event=event,
            )
        finally:
            with self._lock:
                self._active_execution.discard(task_id)
                if self._stop_events.get(task_id) is event:
                    self._stop_events.pop(task_id, None)

    def retry_unfinished(
        self,
        task_id: str,
        *,
        progress: ProgressCallback | None = None,
        stop_event: threading.Event | None = None,
    ) -> TaskRecord:
        progress_cb = progress or _noop_progress
        with self._lock:
            if task_id in self._active_execution:
                raise AppError("TASK_BUSY", "该任务正在执行，请稍候再重试")
            self._active_execution.add(task_id)
        event = stop_event or threading.Event()
        with self._lock:
            self._stop_events[task_id] = event
        try:
            task = self.tasks.get(task_id)
            approval = self.approvals.get_approved_for_task(task_id)
            if approval is None or approval.decision != "approved":
                raise AppError("APPROVAL_INVALID", "找不到有效审批，不能重试执行")
            plan, workspace, root = self._validate_approval_against_task(task, approval)
            originals = self.operations.list_originals(task_id)
            self._verify_ledger_against_plan(plan, approval, originals, require_initial=False)
            retryable = [
                op
                for op in originals
                if op.status == "failed"
                or (
                    op.status == "skipped"
                    and op.error_code
                    in {
                        "USER_STOPPED",
                        "SYSTEM_STOPPED",
                        "RECOVERY_STOPPED",
                        "INTERRUPTED_NOT_STARTED",
                    }
                )
            ]
            if not retryable:
                raise AppError("NOTHING_TO_RETRY", "没有可重试的失败或未开始项")
            if not self.tasks.claim_for_retry(
                task_id, ("failed", "partially_completed", "cancelled")
            ):
                raise AppError(
                    "TASK_STATE_INVALID",
                    "当前任务状态不允许重试未完成项（已完成、待核对或正在执行的任务不能重试）",
                )
            self.operations.reset_for_retry([op.id for op in retryable], self.now_provider())
            task = self.tasks.get(task_id)
            return self._run_batch(
                task=task,
                approval=approval,
                plan=plan,
                workspace=workspace,
                root=root,
                progress=progress_cb,
                stop_event=event,
            )
        finally:
            with self._lock:
                self._active_execution.discard(task_id)
                if self._stop_events.get(task_id) is event:
                    self._stop_events.pop(task_id, None)

    def _run_batch(
        self,
        *,
        task: TaskRecord,
        approval: ApprovalRecord,
        plan: ValidatedPlan,
        workspace,
        root: Path,
        progress: ProgressCallback,
        stop_event: threading.Event,
    ) -> TaskRecord:
        logger = get_logger(__name__, task.id)
        plan_by_id = {op.id: op for op in plan.operations}
        approved_set = set(approval.approved_operation_ids)
        originals = self.operations.list_originals(task.id)
        selected_ops = [op for op in originals if op.id in approved_set]
        total = len(selected_ops)
        processed = 0
        system_error_code: str | None = None
        system_error_message: str | None = None
        logger.info(
            "execution batch started task=%s approval=%s selected=%s",
            task.id,
            approval.id,
            total,
        )
        for position, ledger_op in enumerate(selected_ops, start=1):
            fresh = self.operations.get(ledger_op.id)
            if fresh is None or fresh.status != "planned":
                continue
            if stop_event.is_set():
                self.operations.mark_skipped(
                    fresh.id,
                    "USER_STOPPED",
                    "用户选择停止后续；当前文件操作完成后不再开始新项。",
                    self.now_provider(),
                )
                continue
            current_snapshot = self.operations.list_originals(task.id)
            progress(
                "执行整理",
                f"正在执行第 {position} / {total} 项：{Path(fresh.from_rel_path).name}",
                {
                    "total": total,
                    "processed": processed,
                    "current": fresh.id,
                    "success": self._count_ever_executed(current_snapshot),
                    "failed": self._count_status(current_snapshot, "failed"),
                    "remaining": total - processed,
                },
            )
            system_error = self._execute_one(
                task=task,
                approval=approval,
                plan_op=plan_by_id.get(fresh.id),
                op=fresh,
                workspace=workspace,
                root=root,
            )
            processed += 1
            if system_error is not None:
                system_error_code, system_error_message = system_error
                logger.warning(
                    "system-level execution error task=%s code=%s",
                    task.id,
                    system_error_code,
                )
                for remaining in selected_ops[position:]:
                    still = self.operations.get(remaining.id)
                    if still is not None and still.status == "planned":
                        self.operations.mark_skipped(
                            still.id,
                            "SYSTEM_STOPPED",
                            f"发生系统级错误（{system_error_code}），已停止后续项：{system_error_message}",
                            self.now_provider(),
                        )
                break
            current_snapshot = self.operations.list_originals(task.id)
            progress(
                "执行整理",
                f"已完成第 {position} / {total} 项",
                {
                    "total": total,
                    "processed": processed,
                    "current": fresh.id,
                    "success": self._count_ever_executed(current_snapshot),
                    "failed": self._count_status(current_snapshot, "failed"),
                    "remaining": total - processed,
                },
            )
        return self._finalize_batch(
            task,
            approval,
            system_error_code=system_error_code,
            system_error_message=system_error_message,
        )

    @staticmethod
    def _count_status(operations: list[FileOperationRecord], status: str) -> int:
        return sum(1 for op in operations if op.status == status)

    @staticmethod
    def _count_ever_executed(operations: list[FileOperationRecord]) -> int:
        return sum(1 for op in operations if op.status in {"executed", "reverted"})

    def _finalize_batch(
        self,
        task: TaskRecord,
        approval: ApprovalRecord,
        *,
        system_error_code: str | None = None,
        system_error_message: str | None = None,
    ) -> TaskRecord:
        status, error_code, report = self._derive_outcome(
            task.id,
            approval,
            system_error_code=system_error_code,
            system_error_message=system_error_message,
        )
        result = {
            "report": report,
            "outcome": report["outcome"],
            "title": report["title"],
            "message": report["conclusion"],
            "file_changes": report["counts"]["executed_now"],
            "approval_id": approval.id,
        }
        updated = self.tasks.set_status(
            task.id,
            status,
            error_code=error_code,
            result=result,
            finished=True,
            clear_active=True,
        )
        self.tasks.add_message(
            task.id,
            "assistant",
            "report",
            f"{report['title']}：{report['conclusion']}",
            {
                "is_execution_report": True,
                "status": status,
                "outcome": report["outcome"],
                "counts": report["counts"],
            },
        )
        return updated

    def _execute_one(
        self,
        *,
        task: TaskRecord,
        approval: ApprovalRecord,
        plan_op,
        op: FileOperationRecord,
        workspace,
        root: Path,
        plan: ValidatedPlan | None = None,
    ) -> tuple[str, str] | None:
        del plan
        now = self.now_provider()
        logger = get_logger(__name__, task.id)

        root_ok, root_error = self.fs.root_status(root)
        if not root_ok:
            message = root_error or "工作区不可用"
            self.operations.mark_failed(op.id, "WORKSPACE_UNAVAILABLE", message, now)
            return ("WORKSPACE_UNAVAILABLE", message)

        # 预检：路径、常规文件、无重解析点、快照、大小、哈希与目标空闲。
        problem = self._precheck_operation(task, approval, plan_op, op, root)
        if problem is not None:
            code, message = problem
            self.operations.mark_failed(op.id, code, message, now)
            logger.info("precheck blocked task=%s op=%s code=%s", task.id, op.id, code)
            return None

        source_resolved = resolve_workspace_relative(root, op.from_rel_path, must_exist=True)
        target_resolved = self._resolve_relative(root, op.to_rel_path, must_exist=False)
        if not windows_path_length_ok(target_resolved):
            self.operations.mark_failed(
                op.id, "TARGET_PATH_TOO_LONG", "目标路径超过 Windows 安全长度，未移动。", now
            )
            return None

        # 写前日志：先持久化 executing 并提交，再触碰文件系统。
        started = self.now_provider()
        if not self.operations.mark_executing(op.id, started):
            logger.warning("operation state changed before executing op=%s", op.id)
            return None
        executing_op = self.operations.get(op.id) or op
        if self.hooks.after_executing_logged is not None:
            self.hooks.after_executing_logged(executing_op)

        try:
            self.fs.ensure_directory(root, target_resolved.parent)
        except AppError as exc:
            self.operations.mark_failed(op.id, exc.code, exc.message, self.now_provider())
            return None
        except OSError as exc:
            code, message, system = self._classify_os_error(exc, "创建目标目录")
            self.operations.mark_failed(op.id, code, message, self.now_provider())
            return (code, message) if system else None

        moved = False
        try:
            self.fs.move(source_resolved, target_resolved)
            moved = True
        except OSError as exc:
            source_probe = self._probe_absolute(root, source_resolved)
            target_probe = self._probe_absolute(root, target_resolved)
            if (
                not source_probe.exists
                and target_probe.exists
                and target_probe.regular
                and target_probe.sha256 == op.expected_sha256
            ):
                moved = True
            elif source_probe.exists and not target_probe.exists:
                code, message, system = self._classify_os_error(exc, "移动文件")
                self.operations.mark_failed(op.id, code, message, self.now_provider())
                return (code, message) if system else None
            else:
                message = f"移动结果无法确认：{exc}"
                self.operations.mark_needs_review(
                    op.id, "RECOVERY_AMBIGUOUS", message, self.now_provider()
                )
                return None

        if moved and self.hooks.after_move_before_finalize is not None:
            self.hooks.after_move_before_finalize(executing_op)

        if not moved:
            return None

        # 移动后复检：来源不存在、目标存在且哈希匹配。
        source_after = self._probe_absolute(root, source_resolved)
        target_after = self._probe_absolute(root, target_resolved)
        verified = (
            target_after.ok
            and target_after.exists
            and target_after.regular
            and not target_after.reparse
            and not source_after.exists
            and target_after.sha256 == op.expected_sha256
        )
        if not verified:
            message = "移动后复检未通过：来源/目标或目标哈希与预期不一致，需人工核对。"
            self.operations.mark_needs_review(
                op.id, "POSTCHECK_FAILED", message, self.now_provider()
            )
            logger.warning("postcheck failed task=%s op=%s", task.id, op.id)
            return None

        self._apply_index_for_original(
            workspace_id=task.workspace_id,
            root=root,
            op=executing_op,
            destination_rel=executing_op.to_rel_path,
        )
        if not self.operations.mark_executed(
            op.id, target_after.sha256 or op.expected_sha256, self.now_provider()
        ):
            logger.error("failed to finalize executed ledger row op=%s", op.id)
            self.operations.mark_needs_review(
                op.id,
                "LEDGER_FINALIZE_FAILED",
                "文件已移动但账本未能确认 executed，需人工核对。",
                self.now_provider(),
            )
        return None

    def _precheck_operation(
        self,
        task: TaskRecord,
        approval: ApprovalRecord,
        plan_op,
        op: FileOperationRecord,
        root: Path,
    ) -> tuple[str, str] | None:
        if op.approval_id != approval.id or op.id not in set(approval.approved_operation_ids):
            return ("APPROVAL_INVALID", "该账本项不在有效审批的选中集合中")
        if op.reverses_operation_id is not None:
            return ("APPROVAL_INVALID", "撤销记录不能由归档执行批次处理")
        if plan_op is None:
            return ("PLAN_STALE", "账本项无法在当前已校验计划中找到对应动作")
        if op.from_rel_path != plan_op.source_rel_path or op.to_rel_path != plan_op.target_rel_path:
            return ("PLAN_STALE", "账本路径与已批准计划不一致，需要重新规划")
        if op.expected_sha256 != (plan_op.expected_sha256 or ""):
            return ("PLAN_STALE", "账本哈希与已批准计划不一致，需要重新规划")
        if not op.expected_sha256:
            return ("PLAN_STALE", "计划缺少完整 SHA-256，不能执行移动")

        try:
            source_resolved = resolve_workspace_relative(root, op.from_rel_path, must_exist=True)
            target_resolved = self._resolve_relative(root, op.to_rel_path, must_exist=False)
        except WorkspaceError as exc:
            code = "SOURCE_MISSING" if exc.code == "FILE_MISSING" else exc.code
            return (code, f"来源路径复检失败：{exc.message}")
        except AppError as exc:
            return (exc.code, exc.message)

        # 目标必须留在规定的归档或隔离根内。
        try:
            if op.op_type == "archive_move":
                course = validate_course_name(op.course_name or "")
                parts = split_relative_path(op.to_rel_path)
                if (
                    len(parts) != 3
                    or parts[0].casefold() != ARCHIVE_DIR.casefold()
                    or parts[1].casefold() != course.casefold()
                ):
                    return ("TARGET_INVALID", "归档目标不在“课程归档/<课程名>”内")
                expected_target = safe_archive_target(root, course, parts[2])
                if not is_same_or_inside(root / ARCHIVE_DIR, target_resolved):
                    return ("TARGET_INVALID", "归档目标越出课程归档目录")
                if op.from_rel_path.replace("\\", "/").casefold().startswith(
                    ARCHIVE_DIR.casefold() + "/"
                ):
                    return ("SOURCE_INVALID", "已在课程归档中的文件不能再次归档")
            elif op.op_type == "quarantine":
                expected_target = safe_quarantine_target(
                    root, task.id, op.from_rel_path
                )
                if relative_path_key(op.to_rel_path) != relative_path_key(
                    expected_target.relative_to(root.resolve(strict=True)).as_posix()
                ):
                    return ("TARGET_INVALID", "隔离目标必须位于 .file_manager/quarantine/<task_id>/<原相对路径>")
                if not is_same_or_inside(root / INTERNAL_DIR / "quarantine" / task.id, target_resolved):
                    return ("TARGET_INVALID", "隔离目标越出本任务隔离目录")
                from_parts = split_relative_path(op.from_rel_path)
                if from_parts and from_parts[0].casefold() == INTERNAL_DIR.casefold():
                    return ("SOURCE_INVALID", "隔离区内部文件不能再次作为来源")
            else:
                return ("TARGET_INVALID", "执行批次只允许 archive_move 与 quarantine 动作")
            if relative_path_key(expected_target.as_posix()) != relative_path_key(target_resolved.as_posix()):
                # 大小写差异在 Windows 上等价；其余任何差异拒绝执行。
                if _norm_path(expected_target) != _norm_path(target_resolved):
                    return ("TARGET_INVALID", "目标路径与确定性规则计算出的安全目标不一致")
        except (WorkspaceError, AppError) as exc:
            return ("TARGET_INVALID", f"目标路径校验失败：{exc.message}")

        source_probe = self._probe_absolute(root, source_resolved)
        if not source_probe.ok:
            return ("SOURCE_INVALID", f"来源无法检查：{source_probe.error or '未知错误'}")
        if not source_probe.exists:
            return ("SOURCE_MISSING", "来源文件已不存在，可能被外部移动或删除；请重新规划")
        if not source_probe.regular or source_probe.reparse:
            return ("SOURCE_INVALID", "来源不是普通文件或经过链接/目录联接")
        extension = source_resolved.suffix.lstrip(".").casefold()
        if extension not in SUPPORTED_EXTENSIONS:
            return ("SOURCE_INVALID", "来源不是受支持的课件类型")
        if op.expected_size_bytes is not None and source_probe.size_bytes != op.expected_size_bytes:
            return ("SOURCE_CHANGED", "来源文件大小在确认后发生变化；该项未执行，请重新规划")
        if op.expected_mtime_ns is not None and source_probe.mtime_ns != op.expected_mtime_ns:
            return ("SOURCE_CHANGED", "来源文件修改时间在确认后发生变化；该项未执行，请重新规划")
        if source_probe.sha256 is None:
            if source_probe.error in {"FILE_LOCKED", "ACCESS_DENIED"}:
                return (
                    source_probe.error,
                    "来源文件被其他程序占用或当前不可读；该项未执行，其他独立项会继续，可稍后重试。",
                )
            return ("HASH_FAILED", f"来源完整哈希复验失败：{source_probe.error or '无法读取'}")
        if source_probe.sha256 != op.expected_sha256:
            return ("SOURCE_CHANGED", "来源文件内容哈希已变化；该项未执行，请重新规划")

        # 目标必须不存在；即使出现同哈希文件也不在审批后覆盖。
        target_probe = self.fs.inspect(target_resolved)
        if not target_probe.ok:
            return ("TARGET_INVALID", f"无法检查目标位置：{target_probe.error or '未知错误'}")
        if target_probe.exists or os.path.lexists(target_resolved):
            return ("TARGET_OCCUPIED", "目标位置在确认后被占用；该项未执行，原目标未被覆盖，请重新规划")
        # 检查已存在的父级目录，允许后续创建缺失目录。
        try:
            self._check_existing_parent_chain(root, target_resolved.parent)
        except AppError as exc:
            return ("TARGET_INVALID", exc.message)
        return None

    def _validate_execution_context(
        self,
        *,
        task_id: str,
        approval_id: str,
        require_status: str | None = None,
    ) -> tuple[TaskRecord, ApprovalRecord, ValidatedPlan, Any, Path]:
        task = self.tasks.get(task_id)
        approval = self.approvals.get(approval_id)
        if approval is None or approval.task_id != task_id:
            raise AppError("APPROVAL_INVALID", "审批记录不存在或不属于该任务")
        if approval.decision != "approved":
            raise AppError("APPROVAL_INVALID", "该审批不是有效批准，不能执行文件操作")
        if require_status and task.status != require_status:
            raise AppError(
                "APPROVAL_STALE",
                "该审批已使用、已作废或任务不在执行状态，不能重放。",
            )
        plan, workspace, root = self._validate_approval_against_task(task, approval)
        return task, approval, plan, workspace, root

    def _validate_approval_against_task(
        self, task: TaskRecord, approval: ApprovalRecord
    ) -> tuple[ValidatedPlan, Any, Path]:
        if not approval.computes_to_digest():
            raise AppError("APPROVAL_INVALID", "审批摘要校验失败：选中集合或计划摘要被改写")
        if task.plan_revision != approval.plan_revision:
            raise AppError("PLAN_STALE", "审批绑定的计划修订与当前任务不一致，已失效")
        plan = self.tasks.get_validated_plan(task.id, revision=approval.plan_revision)
        if plan is None or not plan.computes_to_digest():
            raise AppError("PLAN_STALE", "找不到审批绑定的计划或计划摘要无效")
        if plan.plan_digest != approval.plan_digest:
            raise AppError("APPROVAL_INVALID", "计划摘要与审批不一致，不能执行")
        if compute_approval_digest(plan.plan_digest, approval.approved_operation_ids) != approval.approval_digest:
            raise AppError("APPROVAL_INVALID", "审批摘要与选中集合不一致，不能执行")
        plan_ids = {op.id for op in plan.operations}
        if not approval.approved_operation_ids or not set(approval.approved_operation_ids) <= plan_ids:
            raise AppError("APPROVAL_INVALID", "审批选中集合为空或包含不属于该计划的动作")
        workspace = self.workspaces.get_by_id(task.workspace_id)
        if workspace is None:
            raise AppError("WORKSPACE_INVALID", "工作区记录不存在")
        try:
            root = Path(workspace.root_path).resolve(strict=True)
        except OSError as exc:
            raise AppError("WORKSPACE_INVALID", "工作区位置不可访问") from exc
        return plan, workspace, root

    def _verify_ledger_against_plan(
        self,
        plan: ValidatedPlan,
        approval: ApprovalRecord,
        originals: list[FileOperationRecord],
        *,
        require_initial: bool,
    ) -> None:
        plan_by_id = {op.id: op for op in plan.operations}
        if len(originals) != len(plan.operations):
            raise AppError("APPROVAL_INVALID", "操作账本与已批准计划数量不一致")
        selected = set(approval.approved_operation_ids)
        for ledger_op in originals:
            plan_op = plan_by_id.get(ledger_op.id)
            if plan_op is None:
                raise AppError("APPROVAL_INVALID", "操作账本包含不属于已批准计划的动作")
            expected_type = "archive_move" if plan_op.action == "archive_move" else "quarantine"
            if (
                ledger_op.approval_id != approval.id
                or ledger_op.op_type != expected_type
                or ledger_op.from_rel_path != plan_op.source_rel_path
                or ledger_op.to_rel_path != plan_op.target_rel_path
                or ledger_op.expected_sha256 != (plan_op.expected_sha256 or "")
                or ledger_op.sequence_no != plan_op.sequence_no
            ):
                raise AppError("APPROVAL_INVALID", "操作账本与已批准计划不一致，拒绝执行")
            if ledger_op.id in selected:
                allowed = (
                    {"planned", "executing", "executed", "failed", "needs_review"}
                    if require_initial
                    else {
                        "planned",
                        "executing",
                        "executed",
                        "reverted",
                        "failed",
                        "skipped",
                        "needs_review",
                    }
                )
                if ledger_op.status not in allowed:
                    raise AppError("APPROVAL_INVALID", "已批准动作的账本状态异常，拒绝执行")
                if require_initial and ledger_op.status not in {"planned", "skipped"}:
                    raise AppError("APPROVAL_STALE", "该审批已经执行或正在执行，不能重复运行")
            else:
                if ledger_op.status != "skipped" or ledger_op.error_code != "NOT_SELECTED":
                    raise AppError("APPROVAL_INVALID", "未批准项不得进入执行集合")

    # ------------------------------------------------------------------
    # 撤销与单项恢复
    # ------------------------------------------------------------------
    def undo_task(
        self,
        task_id: str,
        *,
        confirm_modified: bool = False,
        progress: ProgressCallback | None = None,
    ) -> UndoOutcome:
        task = self.tasks.get(task_id)
        approval = self.approvals.get_approved_for_task(task_id)
        if approval is None:
            raise AppError("NOTHING_TO_UNDO", "该任务没有可撤销的执行记录")
        originals = [
            op
            for op in self.operations.list_originals(task_id)
            if op.status == "executed" and op.reverted_at is None
        ]
        originals.sort(key=lambda op: op.sequence_no, reverse=True)
        if not originals:
            return UndoOutcome(
                status="nothing_to_undo",
                report=self.build_report(task_id) or {},
                message="没有可撤销的已执行动作。",
            )
        return self._undo_operations(
            task=task,
            approval=approval,
            originals=originals,
            confirm_modified=confirm_modified,
            progress=progress or _noop_progress,
        )

    def restore_quarantined(
        self,
        operation_id: str,
        *,
        confirm_modified: bool = False,
        progress: ProgressCallback | None = None,
    ) -> UndoOutcome:
        original = self.operations.get(operation_id)
        if (
            original is None
            or original.op_type != "quarantine"
            or original.reverses_operation_id is not None
            or original.status != "executed"
            or original.reverted_at is not None
        ):
            raise AppError("NOTHING_TO_UNDO", "该隔离项已恢复或不在可恢复状态")
        task = self.tasks.get(original.task_id)
        approval = self.approvals.get_approved_for_task(task.id)
        if approval is None:
            raise AppError("APPROVAL_INVALID", "找不到隔离项所属的有效审批记录")
        return self._undo_operations(
            task=task,
            approval=approval,
            originals=[original],
            confirm_modified=confirm_modified,
            progress=progress or _noop_progress,
        )

    def _undo_operations(
        self,
        *,
        task: TaskRecord,
        approval: ApprovalRecord,
        originals: list[FileOperationRecord],
        confirm_modified: bool,
        progress: ProgressCallback,
    ) -> UndoOutcome:
        task_id = task.id
        with self._lock:
            if task_id in self._active_undo:
                raise AppError("UNDO_IN_PROGRESS", "该任务正在撤销，请稍候；不会重复生成撤销记录")
            self._active_undo.add(task_id)
        try:
            plan, workspace, root = self._validate_approval_against_task(task, approval)
            self._verify_ledger_against_plan(
                plan, approval, self.operations.list_originals(task_id), require_initial=False
            )
            now = self.now_provider()
            root_ok, root_error = self.fs.root_status(root)
            if not root_ok:
                raise AppError("WORKSPACE_UNAVAILABLE", root_error or "工作区不可用，无法撤销")
            edited: list[dict[str, Any]] = []
            for original in originals:
                expected = original.observed_sha256 or original.expected_sha256
                try:
                    current_path = self._resolve_relative(root, original.to_rel_path, must_exist=False)
                except AppError:
                    continue
                probe = self._probe_absolute(root, current_path)
                if probe.ok and probe.exists and probe.regular and probe.sha256:
                    if probe.sha256 != expected:
                        edited.append(
                            {
                                "operation_id": original.id,
                                "from_rel_path": original.from_rel_path,
                                "current_rel_path": original.to_rel_path,
                                "expected_sha256": expected,
                                "actual_sha256": probe.sha256,
                            }
                        )
            if edited and not confirm_modified:
                return UndoOutcome(
                    status="needs_confirmation",
                    report=self.build_report(task_id) or {},
                    edited_items=edited,
                    message="检测到整理后文件被编辑，需再次确认后才会恢复到原位置。",
                )

            undo_rows = self.operations.create_undo_rows(task_id, originals, now)
            by_original = {original.id: original for original in originals}
            total = len(undo_rows)
            succeeded = 0
            failed = 0
            review = 0
            system_stop: tuple[str, str] | None = None
            for position, undo_row in enumerate(undo_rows, start=1):
                if system_stop is not None:
                    self.operations.mark_undo_failed(
                        undo_row.id,
                        system_stop[0],
                        f"系统级错误停止后续撤销：{system_stop[1]}",
                        self.now_provider(),
                    )
                    failed += 1
                    continue
                original = by_original[undo_row.reverses_operation_id or ""]
                fresh = self.operations.get(original.id)
                if fresh is None or fresh.status != "executed":
                    self.operations.mark_undo_failed(
                        undo_row.id,
                        "UNDO_STATE_CHANGED",
                        "原操作状态已变化，未自动恢复。",
                        self.now_provider(),
                    )
                    failed += 1
                    continue
                progress(
                    "撤销整理",
                    f"正在恢复第 {position} / {total} 项：{Path(original.from_rel_path).name}",
                    {"total": total, "processed": position - 1, "succeeded": succeeded, "failed": failed},
                )
                outcome, error = self._undo_one(
                    task=task,
                    workspace=workspace,
                    root=root,
                    undo_row=undo_row,
                    original=fresh,
                    confirm_modified=confirm_modified,
                )
                if outcome == "executed":
                    succeeded += 1
                elif outcome == "needs_review":
                    review += 1
                else:
                    failed += 1
                if error is not None and error[2]:
                    system_stop = (error[0], error[1])

            report = self.build_report(task_id) or {}
            self.tasks.set_result(
                task_id,
                {
                    "report": report,
                    "outcome": report.get("outcome"),
                    "title": report.get("title"),
                    "message": report.get("conclusion"),
                },
            )
            if succeeded + failed + review > 0:
                self.tasks.add_message(
                    task_id,
                    "assistant",
                    "report",
                    f"撤销本次整理：成功恢复 {succeeded} 项，失败 {failed} 项，待人工核对 {review} 项。",
                    {
                        "is_undo_summary": True,
                        "undo_succeeded": succeeded,
                        "undo_failed": failed,
                        "undo_needs_review": review,
                    },
                )
            if succeeded == total:
                status = "completed"
                message = f"已按逆序恢复 {succeeded} 项，原执行记录保留为“已恢复”。"
            elif succeeded > 0:
                status = "partial"
                message = f"已恢复 {succeeded} 项，{failed} 项失败，{review} 项待人工核对。"
            else:
                status = "failed"
                message = f"没有文件被恢复：{failed} 项失败，{review} 项待人工核对。"
            return UndoOutcome(
                status=status,
                report=report,
                edited_items=edited,
                message=message,
            )
        finally:
            with self._lock:
                self._active_undo.discard(task_id)

    def _undo_one(
        self,
        *,
        task: TaskRecord,
        workspace,
        root: Path,
        undo_row: FileOperationRecord,
        original: FileOperationRecord,
        confirm_modified: bool,
    ) -> tuple[str, tuple[str, str, bool] | None]:
        now = self.now_provider()
        logger = get_logger(__name__, task.id)
        current_rel = original.to_rel_path
        destination_rel = original.from_rel_path
        expected = original.observed_sha256 or original.expected_sha256
        try:
            current_path = self._resolve_relative(root, current_rel, must_exist=False)
            destination_path = self._resolve_relative(root, destination_rel, must_exist=False)
        except AppError as exc:
            self.operations.mark_undo_failed(
                undo_row.id, "UNDO_PATH_INVALID", exc.message, self.now_provider()
            )
            return "failed", None

        dest_probe = self.fs.inspect(destination_path)
        if not dest_probe.ok:
            self.operations.mark_undo_failed(
                undo_row.id, "UNDO_PATH_INVALID", "无法检查原位置", self.now_provider()
            )
            return "failed", None
        if dest_probe.exists or os.path.lexists(destination_path):
            self.operations.mark_undo_failed(
                undo_row.id,
                "DESTINATION_OCCUPIED",
                "原位置已被占用，未覆盖任何新文件；当前文件保留在整理后的位置。",
                self.now_provider(),
            )
            return "failed", None

        current_probe = self._probe_absolute(root, current_path)
        if not current_probe.ok:
            self.operations.mark_undo_failed(
                undo_row.id, "CURRENT_INVALID", "无法检查当前文件位置", self.now_provider()
            )
            return "failed", None
        if not current_probe.exists:
            self.operations.mark_undo_failed(
                undo_row.id,
                "CURRENT_MISSING",
                "当前整理位置找不到该文件，可能已被外部移动或删除，未执行撤销。",
                self.now_provider(),
            )
            return "failed", None
        if not current_probe.regular or current_probe.reparse:
            self.operations.mark_undo_failed(
                undo_row.id,
                "CURRENT_INVALID",
                "当前整理位置不是普通文件或经过链接，未执行撤销。",
                self.now_provider(),
            )
            return "failed", None
        actual_hash = current_probe.sha256
        if actual_hash is None:
            self.operations.mark_undo_failed(
                undo_row.id,
                "HASH_FAILED",
                f"无法读取当前文件完整哈希：{current_probe.error or '读取失败'}",
                self.now_provider(),
            )
            return "failed", None
        if actual_hash != expected and not confirm_modified:
            self.operations.mark_undo_failed(
                undo_row.id,
                "FILE_MODIFIED_NOT_CONFIRMED",
                "文件整理后被编辑，未获得二次确认。",
                self.now_provider(),
            )
            return "failed", None
        if actual_hash != expected and confirm_modified:
            logger.info("undo restoring edited file task=%s op=%s", task.id, original.id)

        if not self.operations.mark_undoing(undo_row.id, self.now_provider()):
            return "failed", None
        undoing = self.operations.get(undo_row.id) or undo_row
        if self.hooks.after_undo_logged is not None:
            self.hooks.after_undo_logged(undoing)
        try:
            self.fs.ensure_directory(root, destination_path.parent)
        except AppError as exc:
            self.operations.mark_undo_failed(undo_row.id, exc.code, exc.message, self.now_provider())
            return "failed", None
        except OSError as exc:
            code, message, system = self._classify_os_error(exc, "恢复原目录")
            self.operations.mark_undo_failed(undo_row.id, code, message, self.now_provider())
            return "failed", (code, message, system)

        moved = False
        try:
            self.fs.move(current_path, destination_path)
            moved = True
        except OSError as exc:
            current_after = self._probe_absolute(root, current_path)
            dest_after = self._probe_absolute(root, destination_path)
            if (
                not current_after.exists
                and dest_after.exists
                and dest_after.regular
                and dest_after.sha256 == actual_hash
            ):
                moved = True
            elif current_after.exists and not dest_after.exists:
                code, message, system = self._classify_os_error(exc, "撤销恢复")
                self.operations.mark_undo_failed(
                    undo_row.id, code, message, self.now_provider()
                )
                return "failed", (code, message, system)
            else:
                self.operations.mark_undo_needs_review(
                    undo_row.id,
                    original.id,
                    "RECOVERY_AMBIGUOUS",
                    "撤销移动结果无法确认，来源/目标状态不明确；不会覆盖或自动重试。",
                    self.now_provider(),
                )
                return "needs_review", None
        if moved and self.hooks.after_undo_move_before_finalize is not None:
            self.hooks.after_undo_move_before_finalize(undoing)
        if not moved:
            return "failed", None

        current_after = self._probe_absolute(root, current_path)
        dest_after = self._probe_absolute(root, destination_path)
        verified = (
            not current_after.exists
            and dest_after.ok
            and dest_after.exists
            and dest_after.regular
            and not dest_after.reparse
            and dest_after.sha256 == actual_hash
        )
        if not verified:
            self.operations.mark_undo_needs_review(
                undo_row.id,
                original.id,
                "POSTCHECK_FAILED",
                "恢复后复检未通过，需人工核对文件位置与哈希。",
                self.now_provider(),
            )
            return "needs_review", None

        self._apply_index_for_undo(
            workspace_id=task.workspace_id,
            root=root,
            original=original,
            destination_rel=destination_rel,
        )
        self.operations.finalize_undo_success(
            undo_row.id, original.id, actual_hash, self.now_provider()
        )
        return "executed", None

    # ------------------------------------------------------------------
    # 报告（所有计数只来自账本）
    # ------------------------------------------------------------------
    def build_report(self, task_id: str) -> dict[str, Any] | None:
        try:
            task = self.tasks.get(task_id)
        except KeyError:
            return None
        approval = self.approvals.get_approved_for_task(task_id)
        if approval is None:
            return None
        all_ops = self.operations.list_for_task(task_id)
        originals = [op for op in all_ops if op.reverses_operation_id is None]
        undo_ops = [op for op in all_ops if op.reverses_operation_id is not None]
        approved_set = set(approval.approved_operation_ids)
        selected = [op for op in originals if op.id in approved_set]
        skipped_unapproved = sum(
            1
            for op in originals
            if op.id not in approved_set
            and op.status == "skipped"
            and op.error_code == "NOT_SELECTED"
        )
        executed_now = sum(1 for op in originals if op.status == "executed")
        reverted = sum(1 for op in originals if op.status == "reverted")
        succeeded = executed_now + reverted
        failed = sum(1 for op in selected if op.status == "failed")
        needs_review = sum(1 for op in selected if op.status == "needs_review")
        in_progress = sum(1 for op in selected if op.status in {"executing", "planned"} and task.status == "executing")
        not_run = sum(
            1
            for op in selected
            if (
                op.status == "planned"
                or (
                    op.status == "skipped"
                    and op.error_code
                    in {
                        "USER_STOPPED",
                        "SYSTEM_STOPPED",
                        "RECOVERY_STOPPED",
                        "INTERRUPTED_NOT_STARTED",
                    }
                )
            )
        )
        if task.status == "executing":
            not_run = max(0, not_run - in_progress)
        user_stopped = any(
            op.status == "skipped" and op.error_code == "USER_STOPPED" for op in selected
        )
        undo_executed = sum(1 for op in undo_ops if op.status == "executed")
        undo_failed = sum(1 for op in undo_ops if op.status == "undo_failed")
        undo_review = sum(1 for op in undo_ops if op.status == "needs_review")
        if task.status == "completed":
            outcome = "completed"
            title = "全部完成" if reverted == 0 else f"全部完成 · 已恢复 {reverted} 项"
        elif task.status == "partially_completed":
            outcome = "partially_completed"
            title = "部分完成 · 已停止后续" if user_stopped else "部分完成"
        elif task.status == "cancelled":
            outcome = "stopped"
            title = "已停止后续" if user_stopped else "已取消"
        elif task.status == "failed":
            outcome = "failed"
            title = "执行失败"
        else:
            outcome = "running"
            title = "正在执行"
        if undo_review > 0:
            title = f"{title} · 撤销待核对"
        if unseen_review := sum(
            1
            for op in originals
            if op.id not in approved_set and op.status == "needs_review"
        ):
            del unseen_review

        plan = self.tasks.get_validated_plan(task_id, revision=approval.plan_revision)
        plan_ops = {op.id: op for op in plan.operations} if plan else {}
        items: list[dict[str, Any]] = []
        for op in originals:
            plan_op = plan_ops.get(op.id)
            if op.status == "reverted":
                current_path = op.from_rel_path
            elif op.status in {"executed"}:
                current_path = op.to_rel_path
            elif op.status == "needs_review":
                current_path = "待人工核对"
            elif op.status == "skipped" and op.error_code == "NOT_SELECTED":
                current_path = op.from_rel_path
            elif op.status in {"failed", "skipped", "planned"}:
                current_path = op.from_rel_path
            else:
                current_path = op.to_rel_path if op.started_at else op.from_rel_path
            error_text = op.message or ""
            if not error_text and op.error_code:
                error_text = _operation_error_text(op.error_code)
            items.append(
                {
                    "id": op.id,
                    "sequence_no": op.sequence_no,
                    "action": "archive_move" if op.op_type == "archive_move" else (
                        "delete_to_quarantine" if plan_op is not None and plan_op.action == "delete_to_quarantine" else "quarantine"
                    ),
                    "action_label": "归档移动" if op.op_type == "archive_move" else (
                        "删除（移入隔离区）" if plan_op is not None and plan_op.action == "delete_to_quarantine" else "隔离重复副本"
                    ),
                    "status": op.status,
                    "status_label": _operation_status_label(op.status, op.error_code),
                    "from_rel_path": op.from_rel_path,
                    "to_rel_path": op.to_rel_path,
                    "current_rel_path": current_path,
                    "reason": plan_op.reason if plan_op else "",
                    "keep_rel_path": op.keep_rel_path,
                    "target_adjusted": op.target_adjusted,
                    "error_code": op.error_code,
                    "error_message": error_text,
                    "sha256": op.observed_sha256 or op.expected_sha256,
                    "approved": op.id in approved_set,
                    "reverted": op.status == "reverted",
                }
            )
        undo_items = [
            {
                "id": op.id,
                "sequence_no": op.sequence_no,
                "reverses_operation_id": op.reverses_operation_id,
                "action": "undo_archive" if op.op_type == "undo_archive" else "undo_quarantine",
                "action_label": "撤销归档" if op.op_type == "undo_archive" else "恢复隔离副本",
                "status": op.status,
                "status_label": _operation_status_label(op.status, op.error_code),
                "from_rel_path": op.from_rel_path,
                "to_rel_path": op.to_rel_path,
                "error_code": op.error_code,
                "error_message": op.message or _operation_error_text(op.error_code or ""),
                "sha256": op.observed_sha256 or op.expected_sha256,
            }
            for op in undo_ops
        ]
        retryable = any(
            op.status == "failed"
            or (
                op.status == "skipped"
                and op.error_code
                in {
                    "USER_STOPPED",
                    "SYSTEM_STOPPED",
                    "RECOVERY_STOPPED",
                    "INTERRUPTED_NOT_STARTED",
                }
            )
            for op in selected
        )
        can_retry = task.status in {"failed", "partially_completed", "cancelled"} and retryable
        can_undo = executed_now > 0 and task.status in {
            "completed",
            "partially_completed",
            "failed",
            "cancelled",
        }
        conclusion = (
            f"共批准 {len(selected)} 项：成功 {succeeded} 项"
            f"（当前留在整理位置 {executed_now} 项，已恢复 {reverted} 项），"
            f"失败 {failed} 项，待人工核对 {needs_review} 项，未运行 {not_run} 项；"
            f"另有 {skipped_unapproved} 项未勾选跳过（不计入失败）。"
        )
        if undo_ops:
            conclusion += (
                f" 撤销记录：成功恢复 {undo_executed} 项，失败 {undo_failed} 项，"
                f"待人工核对 {undo_review} 项。"
            )
        system_codes = {
            "DISK_FULL",
            "READ_ONLY_FS",
            "WORKSPACE_DISCONNECTED",
            "WORKSPACE_UNAVAILABLE",
        }
        system_op = next(
            (op for op in selected if op.error_code in system_codes),
            None,
        ) or next(
            (
                op
                for op in selected
                if op.status == "skipped" and op.error_code == "SYSTEM_STOPPED"
            ),
            None,
        )
        report_payload: dict[str, Any] = {
            "task_id": task_id,
            "user_command": task.user_command,
            "task_status": task.status,
            "outcome": outcome,
            "title": title,
            "conclusion": conclusion,
            "approval_id": approval.id,
            "plan_revision": approval.plan_revision,
            "plan_digest": approval.plan_digest,
            "approval_digest": approval.approval_digest,
            "approved_operation_ids": approval.approved_operation_ids,
            "requirement_summary": plan.requirement_summary if plan else "",
            "counts": {
                "planned_total": len(originals),
                "selected": len(selected),
                "succeeded": succeeded,
                "executed_now": executed_now,
                "reverted": reverted,
                "failed": failed,
                "needs_review": needs_review,
                "not_run": not_run,
                "in_progress": in_progress,
                "skipped_unapproved": skipped_unapproved,
                "undo_executed": undo_executed,
                "undo_failed": undo_failed,
                "undo_needs_review": undo_review,
            },
            "items": items,
            "undo_items": undo_items,
            "user_stopped": user_stopped,
            "can_undo": can_undo,
            "can_retry": can_retry,
        }
        if system_op is not None and system_op.error_code in system_codes:
            report_payload["system_error_code"] = system_op.error_code
            report_payload["system_error_message"] = system_op.message or _operation_error_text(
                system_op.error_code or ""
            )
        return report_payload

    def _derive_outcome(
        self,
        task_id: str,
        approval: ApprovalRecord,
        *,
        system_error_code: str | None = None,
        system_error_message: str | None = None,
        recovery: bool = False,
    ) -> tuple[str, str | None, dict[str, Any]]:
        originals = self.operations.list_originals(task_id)
        approved_set = set(approval.approved_operation_ids)
        selected = [op for op in originals if op.id in approved_set]
        executed = sum(1 for op in selected if op.status in {"executed", "reverted"})
        failed_ops = [op for op in selected if op.status == "failed"]
        review_ops = [op for op in selected if op.status == "needs_review"]
        skipped = [op for op in selected if op.status == "skipped"]
        not_started = [op for op in selected if op.status in {"planned", "executing"}]
        user_stopped = any(op.error_code == "USER_STOPPED" for op in skipped)
        total = len(selected)
        status: str
        error_code: str | None = None
        if total > 0 and executed == total:
            status = "completed"
        elif executed > 0:
            status = "partially_completed"
            error_code = system_error_code
        elif user_stopped and not failed_ops and not review_ops and not not_started:
            status = "cancelled"
        elif skipped and all(op.error_code == "USER_STOPPED" for op in skipped) and not failed_ops and not review_ops:
            status = "cancelled"
        elif recovery and not failed_ops and not review_ops and not_started == [] and executed == 0:
            status = "failed"
            error_code = "EXECUTION_INTERRUPTED"
        else:
            status = "failed"
            error_code = (
                system_error_code
                or (failed_ops[0].error_code if failed_ops else None)
                or ("EXECUTION_NEEDS_REVIEW" if review_ops else None)
                or ("EXECUTION_INTERRUPTED" if recovery else "EXECUTION_FAILED")
            )
        # 用临时状态计算报告标题；最终报告仍从数据库实时构建。
        self.tasks.set_status(
            task_id,
            status,
            error_code=error_code,
            result={"provisional": True, "system_error": system_error_code},
            finished=True,
            clear_active=True,
        )
        report = self.build_report(task_id) or {}
        if system_error_code and system_error_message:
            report["system_error_code"] = system_error_code
            report["system_error_message"] = system_error_message
        return status, error_code, report

    # ------------------------------------------------------------------
    # 启动恢复
    # ------------------------------------------------------------------
    def recover_interrupted_operations(self) -> int:
        reconciled = 0
        now = self.now_provider()
        logger = get_logger(__name__, "recovery")
        with self._lock:
            active_exec = set(self._active_execution)
            active_undo = set(self._active_undo)
        # 1) 原始执行动作处于 executing 的任务
        with self.db_connection() as conn:
            executing_task_ids = [
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM task WHERE status = 'executing' ORDER BY created_at"
                ).fetchall()
            ]
            undo_row_ids = [
                row["id"]
                for row in conn.execute(
                    """
                    SELECT id FROM file_operation
                    WHERE reverses_operation_id IS NOT NULL
                      AND status IN ('planned', 'undoing')
                    ORDER BY task_id, sequence_no
                    """
                ).fetchall()
            ]
        affected_recover_tasks: set[str] = set()
        for task_id in executing_task_ids:
            if task_id in active_exec:
                continue
            task = self.tasks.get(task_id)
            workspace = self.workspaces.get_by_id(task.workspace_id)
            root = Path(workspace.root_path) if workspace else None
            ops = self.operations.list_originals(task_id)
            approval = self.approvals.get_approved_for_task(task_id)
            # 先核对处于 executing 的行
            with self.db_connection() as conn:
                executing_ids = [
                    row["id"]
                    for row in conn.execute(
                        "SELECT id FROM file_operation WHERE task_id = ? AND status = 'executing' "
                        "AND reverses_operation_id IS NULL ORDER BY sequence_no",
                        (task_id,),
                    ).fetchall()
                ]
            if executing_ids:
                affected_recover_tasks.add(task_id)
            for op_id in executing_ids:
                op = self.operations.get(op_id)
                if op is None:
                    continue
                if root is None or not root.exists():
                    self.operations.mark_needs_review(
                        op.id,
                        "WORKSPACE_UNAVAILABLE",
                        "应用中断后工作区不可用，无法确认文件位置，需人工核对。",
                        now,
                    )
                    reconciled += 1
                    continue
                root_resolved = root.resolve(strict=True)
                source = self._probe_relative(root_resolved, op.from_rel_path)
                target = self._probe_relative(root_resolved, op.to_rel_path)
                if not source.ok or not target.ok:
                    self.operations.mark_needs_review(
                        op.id,
                        "RECOVERY_AMBIGUOUS",
                        "应用中断后来源或目标路径无法安全检查（可能经过链接或越界），需人工核对。",
                        now,
                    )
                    reconciled += 1
                    continue
                if source.exists and not target.exists:
                    self.operations.mark_failed(
                        op.id,
                        "INTERRUPTED_BEFORE_MOVE",
                        "应用在执行前中断，来源仍在原位置，未移动文件；该项可重新核对后重试。",
                        now,
                    )
                    reconciled += 1
                elif not source.exists and target.exists:
                    if (
                        target.regular
                        and not target.reparse
                        and target.sha256 == op.expected_sha256
                    ):
                        self._apply_index_for_original(
                            workspace_id=task.workspace_id,
                            root=root_resolved,
                            op=op,
                            destination_rel=op.to_rel_path,
                        )
                        self.operations.mark_executed(
                            op.id, target.sha256 or op.expected_sha256, now
                        )
                        reconciled += 1
                    else:
                        self.operations.mark_needs_review(
                            op.id,
                            "RECOVERY_AMBIGUOUS",
                            "目标存在但身份或完整哈希与预期不一致，无法确认移动成功，需人工核对。",
                            now,
                        )
                        reconciled += 1
                else:
                    reason = (
                        "来源与目标同时存在，无法判断移动是否完成"
                        if source.exists and target.exists
                        else "来源与目标都不存在，无法判断文件去向"
                    )
                    self.operations.mark_needs_review(
                        op.id,
                        "RECOVERY_AMBIGUOUS",
                        f"{reason}，需人工核对；应用不会覆盖或盲目重跑。",
                        now,
                    )
                    reconciled += 1

            # 剩余未开始项标记为中断未执行，等待用户核对后重试。
            for op in ops:
                if op.status == "planned":
                    if self.operations.mark_skipped(
                        op.id,
                        "RECOVERY_STOPPED",
                        "应用意外中断后未自动继续执行该项；文件保持原位，可在查看报告后手动重试。",
                        now,
                    ):
                        reconciled += 1
            if approval is not None and (executing_ids or ops):
                status, error_code, report = self._derive_outcome(
                    task_id, approval, recovery=True
                )
                result = {
                    "report": report,
                    "outcome": report.get("outcome"),
                    "title": report.get("title") or "执行中断恢复",
                    "message": report.get("conclusion") or "",
                    "file_changes": report.get("counts", {}).get("executed_now", 0),
                    "recovered": True,
                    "approval_id": approval.id,
                }
                self.tasks.set_status(
                    task_id,
                    status,
                    error_code=error_code,
                    result=result,
                    finished=True,
                    clear_active=True,
                )
                self.tasks.add_message(
                    task_id,
                    "assistant",
                    "report",
                    f"应用重启恢复：{report.get('title', '')}。{report.get('conclusion', '')}",
                    {"is_recovery_report": True, "counts": report.get("counts", {})},
                )
                logger.warning(
                    "recovered interrupted task=%s status=%s executed=%s review=%s",
                    task_id,
                    status,
                    report.get("counts", {}).get("executed_now", 0),
                    report.get("counts", {}).get("needs_review", 0),
                )

        # 2) 撤销/恢复中断记录
        undo_affected_tasks: set[str] = set()
        for undo_row_id in undo_row_ids:
            undo_record = self.operations.get(undo_row_id)
            if undo_record is None or undo_record.reverses_operation_id is None:
                continue
            original = self.operations.get(undo_record.reverses_operation_id)
            if original is None:
                continue
            if undo_record.task_id in active_undo:
                continue
            undo_affected_tasks.add(undo_record.task_id)
            if undo_record.status == "planned":
                self.operations.mark_undo_failed(
                    undo_record.id,
                    "INTERRUPTED_NOT_STARTED",
                    "撤销在开始前被应用中断，未移动文件；文件仍在整理后的位置，原执行记录保持已执行。",
                    now,
                )
                reconciled += 1
                continue
            task = self.tasks.get(undo_record.task_id)
            workspace = self.workspaces.get_by_id(task.workspace_id)
            if workspace is None or not Path(workspace.root_path).exists():
                self.operations.mark_undo_needs_review(
                    undo_record.id,
                    original.id,
                    "WORKSPACE_UNAVAILABLE",
                    "撤销中断后工作区不可用，无法核对文件位置，需人工核对。",
                    now,
                )
                reconciled += 1
                continue
            root = Path(workspace.root_path).resolve(strict=True)
            current = self._probe_relative(root, undo_record.from_rel_path)
            destination = self._probe_relative(root, undo_record.to_rel_path)
            expected = undo_record.expected_sha256
            if not current.ok or not destination.ok:
                self.operations.mark_undo_needs_review(
                    undo_record.id,
                    original.id,
                    "RECOVERY_AMBIGUOUS",
                    "撤销中断后路径无法安全检查，需人工核对。",
                    now,
                )
                reconciled += 1
            elif not current.exists and destination.exists:
                if (
                    destination.regular
                    and not destination.reparse
                    and destination.sha256 == expected
                ):
                    self._apply_index_for_undo(
                        workspace_id=task.workspace_id,
                        root=root,
                        original=original,
                        destination_rel=undo_record.to_rel_path,
                    )
                    self.operations.finalize_undo_success(
                        undo_record.id, original.id, destination.sha256 or expected, now
                    )
                    reconciled += 1
                else:
                    self.operations.mark_undo_needs_review(
                        undo_record.id,
                        original.id,
                        "RECOVERY_AMBIGUOUS",
                        "撤销目标存在但身份或哈希不符，需人工核对。",
                        now,
                    )
                    reconciled += 1
            elif current.exists and not destination.exists:
                self.operations.mark_undo_failed(
                    undo_record.id,
                    "INTERRUPTED_BEFORE_UNDO",
                    "撤销在移动前中断，文件仍在整理后的位置，原执行记录保持有效。",
                    now,
                )
                reconciled += 1
            else:
                self.operations.mark_undo_needs_review(
                    undo_record.id,
                    original.id,
                    "RECOVERY_AMBIGUOUS",
                    "撤销中断后来源与目标位置不确定（同时存在或同时缺失），需人工核对，不会自动覆盖。",
                    now,
                )
                reconciled += 1
        for task_id in undo_affected_tasks:
            try:
                task = self.tasks.get(task_id)
            except KeyError:
                continue
            report = self.build_report(task_id)
            if report is None:
                continue
            self.tasks.set_result(
                task_id,
                {
                    "report": report,
                    "outcome": report.get("outcome"),
                    "title": report.get("title"),
                    "message": report.get("conclusion"),
                    "recovered_undo": True,
                },
            )
        return reconciled

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def db_connection(self):
        return self.tasks.db.connection()

    def _resolve_relative(self, root: Path, rel_path: str, *, must_exist: bool) -> Path:
        root_path = Path(root).resolve(strict=True)
        parts = split_relative_path(rel_path)
        candidate = root_path.joinpath(*parts)
        check_no_reparse_chain(root_path, candidate)
        resolved = candidate.resolve(strict=must_exist)
        if not is_same_or_inside(root_path, resolved):
            raise WorkspaceError("PATH_ESCAPE", "路径越出当前工作区")
        return resolved

    def _check_existing_parent_chain(self, root: Path, directory: Path) -> None:
        root_path = Path(root).resolve(strict=True)
        try:
            relative = directory.relative_to(root_path)
        except ValueError as exc:
            raise WorkspaceError("TARGET_INVALID", "目标父目录越出工作区") from exc
        cursor = root_path
        for part in relative.parts:
            cursor = cursor / part
            if not os.path.lexists(cursor):
                break
            probe = self.fs.inspect(cursor)
            if not probe.ok or probe.reparse:
                raise WorkspaceError("TARGET_INVALID", "目标父路径经过链接、目录联接或无法检查")
            info = os.lstat(cursor)
            if not stat_module.S_ISDIR(info.st_mode):
                raise WorkspaceError("TARGET_INVALID", "目标父路径被普通文件占用")

    def _probe_absolute(self, root: Path, path: Path) -> FileProbe:
        probe = self.fs.inspect(path)
        if not probe.ok or not probe.exists:
            return probe
        if not probe.regular or probe.reparse:
            return probe
        try:
            digest, size_bytes, mtime_ns = self.fs.hash_file(path)
            probe.sha256 = digest
            probe.size_bytes = size_bytes
            probe.mtime_ns = mtime_ns
        except FileChangedDuringHash:
            probe.error = "FILE_CHANGED_DURING_HASH"
        except OSError as exc:
            code, _message, _system = self._classify_os_error(exc, "读取文件")
            probe.error = code
        return probe

    def _probe_relative(self, root: Path, rel_path: str) -> FileProbe:
        try:
            path = self._resolve_relative(root, rel_path, must_exist=False)
        except (AppError, OSError) as exc:
            return FileProbe(ok=False, error=getattr(exc, "code", str(exc)))
        return self._probe_absolute(root, path)

    def _apply_index_for_original(
        self,
        *,
        workspace_id: str,
        root: Path,
        op: FileOperationRecord,
        destination_rel: str,
    ) -> None:
        if op.op_type == "quarantine":
            self.files.remove_from_index(workspace_id, rel_path=op.from_rel_path, file_id=op.file_id)
            return
        if op.op_type == "archive_move":
            self.files.apply_move_to_index(
                workspace_id,
                root,
                old_rel_path=op.from_rel_path,
                new_rel_path=destination_rel,
                preferred_file_id=op.file_id,
            )

    def _apply_index_for_undo(
        self,
        *,
        workspace_id: str,
        root: Path,
        original: FileOperationRecord,
        destination_rel: str,
    ) -> None:
        # 无论撤销归档还是恢复隔离副本，最终都回到原始相对路径。
        self.files.apply_move_to_index(
            workspace_id,
            root,
            old_rel_path=original.to_rel_path,
            new_rel_path=destination_rel,
            preferred_file_id=original.file_id,
        )

    @staticmethod
    def _classify_os_error(exc: OSError, action: str) -> tuple[str, str, bool]:
        winerror = getattr(exc, "winerror", None)
        err = getattr(exc, "errno", None)
        detail = getattr(exc, "strerror", None) or str(exc)
        if winerror in {112, 39} or err in {errno.ENOSPC, getattr(errno, "EDQUOT", -1)}:
            return (
                "DISK_FULL",
                f"{action}失败：磁盘空间或配额不足，已停止后续项。",
                True,
            )
        if winerror == 19 or err == getattr(errno, "EROFS", -1):
            return (
                "READ_ONLY_FS",
                f"{action}失败：工作区所在磁盘为只读，已停止后续项。",
                True,
            )
        if winerror in {21, 53, 55, 59, 64, 67, 1167} or err in {
            getattr(errno, "ENODEV", -1),
            getattr(errno, "ENXIO", -1),
        }:
            return (
                "WORKSPACE_DISCONNECTED",
                f"{action}失败：工作区位置已断开或不可用，已停止后续项。",
                True,
            )
        if winerror in {32, 33} or (
            isinstance(exc, PermissionError) and winerror not in {5}
        ):
            return (
                "FILE_LOCKED",
                f"{action}失败：文件被其他程序占用或锁定；该项未执行，其他独立项会继续。",
                False,
            )
        if winerror == 5 or isinstance(exc, PermissionError) or err in {errno.EACCES, errno.EPERM}:
            return (
                "ACCESS_DENIED",
                f"{action}失败：没有访问权限；该项未执行，其他独立项会继续。",
                False,
            )
        if winerror in {183, 80} or err == errno.EEXIST:
            return (
                "TARGET_OCCUPIED",
                f"{action}失败：目标位置已被占用，未覆盖任何文件。",
                False,
            )
        if err == errno.ENOENT:
            return (
                "SOURCE_MISSING",
                f"{action}失败：文件或目录不存在，可能已被外部移动。",
                False,
            )
        return ("MOVE_FAILED", f"{action}失败：{detail}", False)


def _norm_path(path: Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _operation_status_label(status: str, error_code: str | None = None) -> str:
    if status == "skipped" and error_code == "NOT_SELECTED":
        return "未勾选 · 已跳过"
    if status == "skipped" and error_code == "USER_STOPPED":
        return "已停止后续"
    if status == "skipped" and error_code == "SYSTEM_STOPPED":
        return "系统错误 · 未开始"
    if status == "skipped" and error_code == "RECOVERY_STOPPED":
        return "中断恢复 · 未开始"
    return {
        "planned": "待执行",
        "executing": "执行中",
        "executed": "已执行",
        "failed": "失败",
        "skipped": "已跳过",
        "undoing": "撤销中",
        "reverted": "已恢复",
        "undo_failed": "撤销失败",
        "needs_review": "待人工核对",
    }.get(status, status)


def _operation_error_text(code: str) -> str:
    return {
        "NOT_SELECTED": "未勾选，文件保持原位。",
        "USER_STOPPED": "用户停止后续，在当前项完成后生效。",
        "SYSTEM_STOPPED": "系统级错误，后续项未开始。",
        "RECOVERY_STOPPED": "应用重启恢复后未自动继续。",
        "DISK_FULL": "磁盘空间不足。",
        "WORKSPACE_UNAVAILABLE": "工作区不可用。",
        "DESTINATION_OCCUPIED": "原位置已被占用，未覆盖。",
        "FILE_LOCKED": "文件被其他程序占用。",
    }.get(code, code)

