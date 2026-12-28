from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from file_manager import ARCHIVE_DIR, INTERNAL_DIR
from file_manager.agent.tool_gateway import PlanningSession
from file_manager.core.clock import last_week_range
from file_manager.core.errors import PlanValidationError, WorkspaceError
from file_manager.core.path_guard import (
    is_reparse_point,
    is_same_or_inside,
    relative_path_key,
    safe_archive_target,
    safe_quarantine_target,
    validate_course_name,
    windows_path_length_ok,
)
from file_manager.core.schemas import (
    FileRecord,
    PlanDraft,
    PlanOperation,
    PlanUnhandled,
    PlanVersionCandidate,
    ValidatedPlan,
)
from file_manager.storage.repositories import FileRepository


class PlanValidator:
    def __init__(self, files: FileRepository, duplicates, suggestions=None):
        self.files = files
        self.duplicates = duplicates
        # 可选：把模型提出的“工具箱动作建议”单独落库（不进入 plan_digest，
        # 因此完全不影响既有审批与执行链路）。
        self.suggestions = suggestions

    def validate(
        self,
        draft: PlanDraft,
        *,
        task_id: str,
        workspace_root: Path,
        candidate_revision: int,
        expected_revision: int,
        session: PlanningSession,
        now: datetime,
    ) -> ValidatedPlan:
        errors: list[str] = []
        if draft.revision != expected_revision:
            errors.append(
                f"revision 必须为当前期望的 {expected_revision}，收到 {draft.revision}"
            )
        if candidate_revision != expected_revision:
            errors.append("当前规划上下文版本与任务期望修订不一致")
        if draft.questions:
            errors.append("计划中仍有未解决问题；请先调用 ask_user，得到回答后再重新提交计划")
        if len(draft.operations) > 50:
            errors.append("单次计划最多 50 个 operations")

        all_records = {record.id: record for record in self.files.list_all(session.workspace_id)}
        exposed = session.exposed_file_ids

        exact_by_file: dict[str, dict[str, Any]] = {}
        for group in session.exact_evidence:
            for item in group.get("files", []):
                exact_by_file[item["file_id"]] = group

        def validate_exposed(file_id: str, label: str) -> FileRecord | None:
            if file_id not in exposed:
                errors.append(f"{label}: file_id {file_id} 尚未由当前任务的 search_files 返回")
                return None
            record = all_records.get(file_id)
            if record is None:
                errors.append(f"{label}: file_id {file_id} 不属于当前工作区")
                return None
            return record

        operations: list[PlanOperation] = []
        reserved_targets: dict[str, str | None] = {}
        operation_files: set[str] = set()
        group_archive_courses: dict[str, set[str]] = {}

        for index, draft_op in enumerate(draft.operations, start=1):
            label = f"operations[{index - 1}]"
            if draft_op.file_id in operation_files:
                errors.append(f"{label}: 同一 file_id 不能被安排多个动作")
                continue
            operation_files.add(draft_op.file_id)
            record = validate_exposed(draft_op.file_id, label)
            if record is None:
                continue
            if record.presence != "present":
                errors.append(f"{label}: 文件已不在工作区，不能进入计划")
                continue
            group = exact_by_file.get(record.id)
            expected_sha: str | None = None

            if draft_op.action == "archive_move":
                if record.is_archived:
                    errors.append(f"{label}: 已在课程归档中的文件不能再次 archive_move")
                    continue
                try:
                    course_name = validate_course_name(draft_op.course_name or "")
                except WorkspaceError as exc:
                    errors.append(f"{label}: {exc.message}")
                    continue
                if group is not None:
                    if group.get("course_conflict"):
                        errors.append(f"{label}: 该重复组存在多个归档课程归属，不能直接归档")
                        continue
                    if group.get("keep_file_id") != record.id:
                        errors.append(
                            f"{label}: 完全重复组必须保留代码指定的 keep_file_id={group.get('keep_file_id')}；其他副本不能再次归档"
                        )
                        continue
                    group_archive_courses.setdefault(group["sha256"], set()).add(course_name)
                hash_info = self.duplicates.ensure_hash(record, workspace_root)
                if not hash_info.sha256:
                    errors.append(
                        f"{label}: 无法验证完整哈希（{hash_info.error}），不能安排归档"
                    )
                    continue
                expected_sha = hash_info.sha256
                if group is not None and expected_sha != group.get("sha256"):
                    errors.append(f"{label}: 文件内容在重复分析后发生变化，请重新调查")
                    continue
                try:
                    base_target = safe_archive_target(
                        workspace_root, course_name, Path(record.rel_path).name
                    )
                except WorkspaceError as exc:
                    errors.append(f"{label}: {exc.message}")
                    continue
                target, adjusted, target_error = self._choose_archive_target(
                    workspace_root=workspace_root,
                    base_target=base_target,
                    source_sha256=expected_sha,
                    reserved_targets=reserved_targets,
                )
                if target_error:
                    errors.append(f"{label}: {target_error}")
                    continue
                assert target is not None
                if not windows_path_length_ok(target):
                    errors.append(f"{label}: 目标路径过长，无法安全处理")
                    continue
                root_resolved = Path(workspace_root).resolve(strict=True)
                relative_target = target.relative_to(root_resolved).as_posix()
                reserved_targets[relative_path_key(relative_target)] = expected_sha
                operations.append(
                    PlanOperation(
                        id=f"op_{uuid.uuid4().hex}",
                        sequence_no=index,
                        file_id=record.id,
                        action="archive_move",
                        source_rel_path=record.rel_path,
                        target_rel_path=relative_target,
                        course_name=course_name,
                        expected_sha256=expected_sha,
                        expected_size_bytes=hash_info.size_bytes,
                        expected_mtime_ns=hash_info.mtime_ns,
                        reason=draft_op.reason.strip(),
                        target_adjusted=adjusted,
                    )
                )
            elif draft_op.action == "delete_to_quarantine":
                # 可恢复的删除：不永久删除，只移入隔离区（与重复隔离同一目录与撤销链路）。
                normalized_source = record.rel_path.replace("\\", "/")
                if normalized_source.startswith(INTERNAL_DIR + "/") or normalized_source == INTERNAL_DIR:
                    errors.append(f"{label}: 不能删除应用内部目录 {INTERNAL_DIR} 中的文件")
                    continue
                hash_info = self.duplicates.ensure_hash(record, workspace_root)
                if not hash_info.sha256:
                    errors.append(f"{label}: 无法验证完整哈希（{hash_info.error}），不能安排删除")
                    continue
                expected_sha = hash_info.sha256
                try:
                    target = safe_quarantine_target(workspace_root, task_id, record.rel_path)
                except WorkspaceError as exc:
                    errors.append(f"{label}: {exc.message}")
                    continue
                if not windows_path_length_ok(target):
                    errors.append(f"{label}: 隔离目标路径过长，无法安全处理")
                    continue
                relative_target = (
                    Path(INTERNAL_DIR) / "quarantine" / task_id / Path(record.rel_path)
                ).as_posix()
                operations.append(
                    PlanOperation(
                        id=f"op_{uuid.uuid4().hex}",
                        sequence_no=index,
                        file_id=record.id,
                        action="delete_to_quarantine",
                        source_rel_path=record.rel_path,
                        target_rel_path=relative_target,
                        expected_sha256=expected_sha,
                        expected_size_bytes=hash_info.size_bytes,
                        expected_mtime_ns=hash_info.mtime_ns,
                        reason=draft_op.reason.strip(),
                    )
                )
            else:
                if group is None:
                    errors.append(
                        f"{label}: quarantine_duplicate 缺少 find_exact_duplicates 的完整 SHA-256 同组证据"
                    )
                    continue
                if group.get("course_conflict"):
                    errors.append(
                        f"{label}: 重复组存在课程归属冲突，必须先向用户澄清，不能自动隔离"
                    )
                    continue
                if not group.get("quarantine_allowed", False):
                    errors.append(f"{label}: 该重复组不允许自动隔离")
                    continue
                keep_id = draft_op.keep_file_id
                if keep_id == record.id:
                    errors.append(f"{label}: 不能把文件自身作为保留项并隔离")
                    continue
                group_ids = {item["file_id"] for item in group.get("files", [])}
                if keep_id not in group_ids:
                    errors.append(f"{label}: keep_file_id 不在同一 SHA-256 重复组")
                    continue
                if keep_id != group.get("keep_file_id"):
                    errors.append(
                        f"{label}: 保留项必须是代码按确定规则选出的 keep_file_id={group.get('keep_file_id')}"
                    )
                    continue
                keep_record = all_records.get(keep_id or "")
                if keep_record is None or keep_record.presence != "present":
                    errors.append(f"{label}: 保留项不存在或已不在当前工作区")
                    continue
                hash_info = self.duplicates.ensure_hash(record, workspace_root)
                keep_hash = self.duplicates.ensure_hash(keep_record, workspace_root)
                if not hash_info.sha256 or not keep_hash.sha256:
                    errors.append(f"{label}: 哈希复验失败，不能判定为完全重复")
                    continue
                if (
                    hash_info.sha256 != group.get("sha256")
                    or keep_hash.sha256 != group.get("sha256")
                ):
                    errors.append(f"{label}: 文件内容在重复分析后发生变化，请重新调查")
                    continue
                expected_sha = hash_info.sha256
                try:
                    target = safe_quarantine_target(workspace_root, task_id, record.rel_path)
                except WorkspaceError as exc:
                    errors.append(f"{label}: {exc.message}")
                    continue
                if not windows_path_length_ok(target):
                    errors.append(f"{label}: 隔离目标路径过长，无法安全处理")
                    continue
                relative_target = (
                    Path(INTERNAL_DIR) / "quarantine" / task_id / Path(record.rel_path)
                ).as_posix()
                operations.append(
                    PlanOperation(
                        id=f"op_{uuid.uuid4().hex}",
                        sequence_no=index,
                        file_id=record.id,
                        action="quarantine_duplicate",
                        source_rel_path=record.rel_path,
                        target_rel_path=relative_target,
                        keep_file_id=keep_record.id,
                        keep_rel_path=keep_record.rel_path,
                        expected_sha256=expected_sha,
                        expected_size_bytes=hash_info.size_bytes,
                        expected_mtime_ns=hash_info.mtime_ns,
                        reason=draft_op.reason.strip(),
                    )
                )

        for digest, courses in group_archive_courses.items():
            if len(courses) > 1:
                errors.append(
                    f"同一 SHA-256 重复组被安排到多个课程 {sorted(courses)}，必须先询问用户归属"
                )
            group = next((g for g in session.exact_evidence if g.get("sha256") == digest), None)
            archived_courses = set((group or {}).get("archived_courses", []))
            if archived_courses and any(course not in archived_courses for course in courses):
                errors.append(
                    f"重复组已归档在课程 {sorted(archived_courses)}，不能同时归入其他课程"
                )

        version_candidates: list[PlanVersionCandidate] = []
        evidence_version_keys: set[frozenset[str]] = set()
        for group in session.version_evidence:
            ids = [item["file_id"] for item in group.get("files", [])]
            key = frozenset(ids)
            evidence_version_keys.add(key)
            version_candidates.append(
                PlanVersionCandidate(
                    file_ids=ids,
                    rel_paths=[item["rel_path"] for item in group.get("files", [])],
                    normalized_name=group["normalized_name"],
                    extension=group["extension"],
                    reason=group["reason"],
                )
            )
        for index, draft_group in enumerate(draft.version_candidates):
            label = f"version_candidates[{index}]"
            key = frozenset(dict.fromkeys(draft_group.file_ids))
            if key not in evidence_version_keys:
                errors.append(f"{label}: 没有 find_version_candidates 的同组证据")

        unhandled: list[PlanUnhandled] = []
        unhandled_ids: set[str] = set()
        for index, draft_item in enumerate(draft.unhandled):
            label = f"unhandled[{index}]"
            if draft_item.file_id in operation_files:
                errors.append(f"{label}: 已进入 operations 的 file_id 不能重复列为 unhandled")
                continue
            record = validate_exposed(draft_item.file_id, label)
            if record is None:
                continue
            if draft_item.file_id in unhandled_ids:
                continue
            unhandled_ids.add(draft_item.file_id)
            unhandled.append(
                PlanUnhandled(
                    file_id=record.id,
                    rel_path=record.rel_path,
                    reason=draft_item.reason.strip(),
                )
            )

        for file_id, failure in session.hash_failures.items():
            if file_id in operation_files or file_id in unhandled_ids:
                continue
            record = all_records.get(file_id)
            if record is None:
                continue
            unhandled.append(
                PlanUnhandled(
                    file_id=file_id,
                    rel_path=record.rel_path,
                    reason=f"完整哈希读取失败（{failure.get('error', 'HASH_FAILED')}），不判为重复，不自动隔离。",
                )
            )
            unhandled_ids.add(file_id)
        for group in session.exact_evidence:
            if not group.get("course_conflict"):
                continue
            for item in group.get("files", []):
                file_id = item["file_id"]
                if file_id in operation_files:
                    errors.append("存在课程归属冲突的重复文件被放入了自动操作")
                    continue
                if file_id in unhandled_ids:
                    continue
                record = all_records.get(file_id)
                if record is None:
                    continue
                unhandled.append(
                    PlanUnhandled(
                        file_id=file_id,
                        rel_path=record.rel_path,
                        reason=group.get("conflict_reason") or "重复组课程归属冲突，未自动处理。",
                    )
                )
                unhandled_ids.add(file_id)

        if errors:
            raise PlanValidationError(list(dict.fromkeys(errors)))

        local_now = now.astimezone()
        week = last_week_range(local_now)
        warnings: list[str] = []
        if any(op.target_adjusted for op in operations):
            warnings.append(
                "有归档目标存在同名文件，已按规则选择不冲突的新名称；预览和后续执行都不会覆盖已有文件。"
            )
        if version_candidates:
            warnings.append(
                f"发现 {len(version_candidates)} 组疑似不同版本：只作提醒，不进入自动隔离或移动。"
            )
        if any("课程归属冲突" in item.reason for item in unhandled):
            warnings.append("存在课程归属冲突的同内容文件已列为未处理，请先向用户确认课程。")
        delete_count = sum(1 for op in operations if op.action == "delete_to_quarantine")
        if delete_count:
            warnings.append(
                f"包含 {delete_count} 个删除动作：文件只会移入隔离区（可恢复），不会永久删除；请逐项核对后再勾选确认。"
            )

        self._persist_action_suggestions(draft, task_id=task_id, revision=expected_revision)

        return ValidatedPlan.with_digest(
            schema_version="1.0",
            task_id=task_id,
            plan_revision=expected_revision,
            requirement_summary=draft.requirement_summary.strip(),
            date_basis="mtime",
            generated_at=local_now.isoformat(timespec="seconds"),
            local_time=local_now.isoformat(timespec="seconds"),
            last_week_start=week.start.isoformat(timespec="seconds"),
            last_week_end=week.end.isoformat(timespec="seconds"),
            timezone_name=local_now.tzname() or "本地时区",
            operations=[
                op.model_copy(update={"sequence_no": pos})
                for pos, op in enumerate(operations, start=1)
            ],
            version_candidates=version_candidates,
            unhandled=unhandled,
            warnings=warnings,
        )

    def _persist_action_suggestions(self, draft: PlanDraft, *, task_id: str, revision: int) -> None:
        if self.suggestions is None:
            return
        payload = [item.model_dump(mode="json") for item in (draft.action_suggestions or [])][:20]
        try:
            self.suggestions.replace_for_revision(task_id, revision, payload)
        except Exception:
            # 建议只是辅助信息，落库失败不能影响计划本身，但要留下可排查的日志
            get_logger(__name__).warning(
                "action_suggestions 落库失败 task=%s revision=%s", task_id, revision, exc_info=True
            )

    def _choose_archive_target(
        self,
        *,
        workspace_root: Path,
        base_target: Path,
        source_sha256: str,
        reserved_targets: dict[str, str | None],
    ) -> tuple[Path | None, bool, str | None]:
        root = Path(workspace_root).resolve(strict=True)
        key = relative_path_key(base_target.relative_to(root).as_posix())
        if key not in reserved_targets and not base_target.exists() and not base_target.is_symlink():
            return base_target, False, None

        if key not in reserved_targets and base_target.exists():
            existing_hash = self._hash_existing_regular_file(root, base_target)
            if existing_hash == source_sha256:
                return (
                    None,
                    False,
                    "课程归档目标已有字节完全相同的文件；应保留已有归档副本，并把来源作为待隔离重复项，不能再次归档",
                )

        stem = base_target.stem
        suffix = base_target.suffix
        parent = base_target.parent
        for number in range(1, 1000):
            candidate = parent / f"{stem} ({number}){suffix}"
            rel_key = relative_path_key(candidate.relative_to(root).as_posix())
            if rel_key in reserved_targets:
                continue
            if candidate.exists() or candidate.is_symlink():
                continue
            if not is_same_or_inside(root / ARCHIVE_DIR, candidate):
                return None, False, "冲突重命名后目标越出课程归档目录"
            if not windows_path_length_ok(candidate):
                return None, False, "冲突重命名后路径超过 Windows 安全长度"
            return candidate, True, None
        return None, False, "同名冲突已达到 (999) 上限，无法生成安全的新名称"

    @staticmethod
    def _hash_existing_regular_file(root: Path, target: Path) -> str | None:
        try:
            if is_reparse_point(target) or not target.is_file():
                return None
            resolved = target.resolve(strict=True)
            if not is_same_or_inside(root, resolved):
                return None
            digest = hashlib.sha256()
            with resolved.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
            return digest.hexdigest()
        except OSError:
            return None

