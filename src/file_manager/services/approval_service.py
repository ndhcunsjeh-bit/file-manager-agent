from __future__ import annotations

import threading
from typing import Iterable

from file_manager.core.errors import AppError
from file_manager.core.schemas import ApprovalRecord
from file_manager.storage.repositories import (
    ApprovalRepository,
    TaskRepository,
)


class ApprovalService:
    """把待确认计划转成一次性、可校验的审批记录与账本初始行。"""

    def __init__(self, tasks: TaskRepository, approvals: ApprovalRepository):
        self.tasks = tasks
        self.approvals = approvals
        self._lock = threading.Lock()

    def create_approval(
        self,
        task_id: str,
        selected_operation_ids: Iterable[str],
        *,
        expected_plan_revision: int | None = None,
        expected_plan_digest: str | None = None,
    ) -> ApprovalRecord:
        task = self.tasks.get(task_id)
        if task.status != "plan_ready":
            raise AppError(
                "APPROVAL_STALE",
                "这份计划已不在待确认状态，可能已经执行、取消或被新版本取代；未创建新的执行批次。",
            )
        plan = self.tasks.get_validated_plan(task_id, revision=task.plan_revision)
        if plan is None or not plan.computes_to_digest():
            raise AppError("PLAN_STALE", "当前计划不存在或摘要不匹配，请重新规划")
        if expected_plan_revision is not None and expected_plan_revision != plan.plan_revision:
            raise AppError(
                "PLAN_STALE",
                f"你正在确认的是旧版计划（第 {expected_plan_revision} 版），当前已是第 {plan.plan_revision} 版，请核对后重新确认。",
            )
        if expected_plan_digest is not None and expected_plan_digest != plan.plan_digest:
            raise AppError("PLAN_STALE", "计划摘要与预览时不一致，请重新核对最新计划")

        with self._lock:
            approval, _operations = self.approvals.create_plan_approval_and_ledger(
                task_id, plan, selected_operation_ids
            )
        return approval

    def reject_plan(self, task_id: str) -> ApprovalRecord | None:
        return self.approvals.record_rejected(task_id)

