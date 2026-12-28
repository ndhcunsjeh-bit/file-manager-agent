from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from file_manager.app_context import AppContext
from file_manager.core.errors import user_error
from file_manager.core.schemas import AgentMessage, TaskRecord, ValidatedPlan, WorkspaceRecord
from file_manager.ui.organize_page import TraceView
from file_manager.ui.report_view import ReportView
from file_manager.ui.widgets import Badge, Banner, Card, clear_layout

STATUS_LABELS = {
    "created": ("已创建", "neutral"),
    "planning": ("调查中", "amber"),
    "needs_input": ("等待回答", "amber"),
    "plan_ready": ("计划就绪", "brand"),
    "failed": ("已安全停止", "error"),
    "cancelled": ("已停止", "neutral"),
    "executing": ("执行中", "amber"),
    "completed": ("已完成", "brand"),
    "partially_completed": ("部分完成", "amber"),
}


def _local_time(iso_text: str | None, include_date: bool = True) -> str:
    if not iso_text:
        return "—"
    try:
        value = datetime.fromisoformat(iso_text).astimezone()
        return value.strftime("%Y-%m-%d %H:%M" if include_date else "%H:%M")
    except Exception:
        return iso_text


def _break_mono(value: str, width: int = 32) -> str:
    """Break long identifiers at display boundaries so narrow panels never overflow."""
    text = str(value or "")
    return "\n".join(text[index : index + width] for index in range(0, len(text), width)) or "—"


class HistoryPage(QWidget):
    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self.tasks: list[TaskRecord] = []
        self.current_task: TaskRecord | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title = QLabel("整理记录")
        title.setObjectName("PageTitle")
        subtitle = QLabel("查看原始要求、工具轨迹、计划修订、审批决定、操作账本与执行报告；关闭重开后仍然保留")
        subtitle.setObjectName("Subtitle")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        root.addLayout(title_col)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)
        root.addWidget(splitter, 1)

        left_card = Card()
        left_card.setMinimumWidth(300)
        left_card.setMaximumWidth(400)
        lh = QHBoxLayout()
        lh.addWidget(QLabel("任务历史"))
        lh.addStretch(1)
        self.count_badge = Badge("0 个任务", "neutral")
        lh.addWidget(self.count_badge)
        left_card.body.addLayout(lh)
        self.task_list = QListWidget()
        self.task_list.setWordWrap(True)
        self.task_list.setSpacing(3)
        self.task_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.task_list.currentItemChanged.connect(self._task_selected)
        left_card.body.addWidget(self.task_list, 1)
        splitter.addWidget(left_card)

        right = Card()
        right.body.setContentsMargins(18, 16, 18, 14)
        self.detail_header = QWidget()
        detail_header_layout = QHBoxLayout(self.detail_header)
        detail_header_layout.setContentsMargins(0, 0, 0, 0)
        header_text = QVBoxLayout()
        header_text.setSpacing(4)
        self.detail_title = QLabel("选择一条整理记录")
        self.detail_title.setObjectName("SectionTitle")
        self.detail_title.setWordWrap(True)
        self.detail_meta = QLabel("这里只展示可审计的消息、工具观察和校验结果，不展示隐藏思维链或密钥。")
        self.detail_meta.setObjectName("Subtle")
        self.detail_meta.setWordWrap(True)
        header_text.addWidget(self.detail_title)
        header_text.addWidget(self.detail_meta)
        detail_header_layout.addLayout(header_text, 1)
        self.detail_status = Badge("—", "neutral")
        detail_header_layout.addWidget(self.detail_status, 0, Qt.AlignTop)
        right.body.addWidget(self.detail_header)
        self.error_banner = Banner("", "error")
        right.body.addWidget(self.error_banner)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(False)
        self.conversation_scroll = self._make_scroll()
        self.plans_scroll = self._make_scroll()
        self.report_view = ReportView(interactive=False)
        self.ledger_scroll = self._make_scroll()
        self.trace_view = TraceView()
        self.tabs.addTab(self.conversation_scroll, "会话记录")
        self.tabs.addTab(self.plans_scroll, "计划版本")
        self.tabs.addTab(self.report_view, "执行报告")
        self.tabs.addTab(self.ledger_scroll, "审批与账本")
        self.tabs.addTab(self.trace_view, "调查轨迹")
        right.body.addWidget(self.tabs, 1)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 7)
        splitter.setSizes([330, 730])
        self._show_no_task()

    @staticmethod
    def _make_scroll() -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("Page")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(2, 8, 8, 8)
        layout.setSpacing(10)
        scroll.setWidget(container)
        return scroll

    @staticmethod
    def _scroll_layout(scroll: QScrollArea) -> QVBoxLayout:
        return scroll.widget().layout()

    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        self.current_task = None
        self.refresh()

    def refresh(self, select_task_id: str | None = None) -> None:
        self.task_list.blockSignals(True)
        self.task_list.clear()
        if self.workspace is None:
            self.tasks = []
            self.task_list.blockSignals(False)
            self.count_badge.setText("0 个任务")
            self._show_no_task()
            return
        self.tasks = self.context.task_repo.list_for_workspace(self.workspace.id)
        self.count_badge.setText(f"{len(self.tasks)} 个任务")
        target_row = 0
        for row, task in enumerate(self.tasks):
            status_text = self._status_for_task(task)[0]
            item = QListWidgetItem(
                f"{status_text} · {_local_time(task.created_at)}\n{task.user_command}"
            )
            item.setData(Qt.UserRole, task.id)
            item.setToolTip(task.user_command)
            self.task_list.addItem(item)
            if select_task_id and task.id == select_task_id:
                target_row = row
        self.task_list.blockSignals(False)
        if not self.tasks:
            self._show_no_task()
            return
        self.task_list.setCurrentRow(target_row)
        self._load_task(self.tasks[target_row])

    def _task_selected(self, current: QListWidgetItem | None, previous=None) -> None:
        del previous
        if current is None:
            self._show_no_task()
            return
        task_id = current.data(Qt.UserRole)
        task = next((item for item in self.tasks if item.id == task_id), None)
        if task:
            self._load_task(task)

    def _show_no_task(self) -> None:
        self.detail_title.setText("还没有整理记录")
        self.detail_meta.setText("完成一次规划或执行后，要求、追问、工具轨迹、计划修订、审批、账本与报告都会保留在这里。")
        self.detail_status.setText("暂无")
        self.detail_status.set_tone("neutral")
        self.error_banner.clear()
        clear_layout(self._scroll_layout(self.conversation_scroll))
        hint = QLabel("这里还没有记录。可以到“整理”页发起一次整理任务。")
        hint.setObjectName("Subtle")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignCenter)
        self._scroll_layout(self.conversation_scroll).addStretch(1)
        self._scroll_layout(self.conversation_scroll).addWidget(hint)
        self._scroll_layout(self.conversation_scroll).addStretch(2)
        clear_layout(self._scroll_layout(self.plans_scroll))
        clear_layout(self._scroll_layout(self.ledger_scroll))
        self.report_view.show_empty()
        self.trace_view.show_empty()

    def _status_for_task(self, task: TaskRecord) -> tuple[str, str]:
        has_execution = self.context.execution_service.has_execution(task.id)
        if has_execution and task.status == "cancelled":
            return ("已停止后续", "neutral")
        if has_execution and task.status == "failed":
            return ("执行失败", "error")
        if has_execution and task.status == "completed":
            return ("全部完成", "brand")
        if has_execution and task.status == "partially_completed":
            return ("部分完成", "amber")
        return STATUS_LABELS.get(task.status, (task.status, "neutral"))

    def _load_task(self, task: TaskRecord) -> None:
        self.current_task = task
        status_text, tone = self._status_for_task(task)
        self.detail_title.setText(task.user_command)
        meta = (
            f"任务 {task.id} · 创建于 {_local_time(task.created_at)} · "
            f"模型 {task.model_name or '未配置'} · 当前计划修订 {task.plan_revision}"
        )
        self.detail_meta.setText(meta)
        self.detail_status.setText(status_text)
        self.detail_status.set_tone(tone)
        payload = {}
        if task.result_json:
            import json

            try:
                payload = json.loads(task.result_json)
            except Exception:
                payload = {}
        report = (
            self.context.execution_service.build_report(task.id)
            if self.context.execution_service.has_execution(task.id)
            else None
        )
        if task.status == "failed" and report:
            self.error_banner.set_message(report.get("conclusion", "执行失败，详情见执行报告。"), "error")
        elif task.status == "failed":
            title, detail = user_error(task.error_code)
            self.error_banner.set_message(
                f"{payload.get('title', title)}：{payload.get('message', detail)}", "error"
            )
        elif task.status == "cancelled" and report:
            self.error_banner.set_message(report.get("conclusion", ""), "neutral")
        elif task.status == "cancelled" and not payload.get("out_of_scope"):
            self.error_banner.set_message("本次规划已停止，没有执行任何写操作。", "neutral")
        else:
            self.error_banner.clear()

        messages = self.context.task_repo.list_messages(task.id)
        steps = self.context.task_repo.list_steps(task.id)
        revisions = self.context.task_repo.list_validated_plan_revisions(task.id)
        self._render_messages(messages)
        self._render_plans(revisions, task)
        if report:
            self.report_view.render(report, interactive=False)
        else:
            self.report_view.show_empty()
        self._render_ledger(task.id)
        self.trace_view.render_steps(steps)
        self.tabs.setCurrentIndex(0)

    def _render_ledger(self, task_id: str) -> None:
        layout = self._scroll_layout(self.ledger_scroll)
        clear_layout(layout)
        approvals = self.context.approval_repo.list_for_task(task_id)
        operations = self.context.operation_repo.list_for_task(task_id)
        if not approvals and not operations:
            hint = QLabel(
                "该任务尚未提交审批，因此没有审批记录与文件操作账本。\n"
                "只有你在计划预览中勾选并确认后，才会产生文件操作记录。"
            )
            hint.setObjectName("Subtle")
            hint.setWordWrap(True)
            hint.setAlignment(Qt.AlignCenter)
            layout.addStretch(1)
            layout.addWidget(hint)
            layout.addStretch(2)
            return
        approval_labels = {
            "approved": ("已批准", "brand"),
            "rejected": ("已拒绝", "neutral"),
            "superseded": ("已作废", "amber"),
        }
        if approvals:
            card = Card(object_name="PlanCard")
            card.body.addWidget(self._section_label("审批决定"))
            for approval in approvals:
                label, tone = approval_labels.get(approval.decision, (approval.decision, "neutral"))
                row = QHBoxLayout()
                row.addWidget(QLabel(f"第 {approval.plan_revision} 版计划 · {_local_time(approval.decided_at)}"), 1)
                row.addWidget(Badge(label, tone))
                card.body.addLayout(row)
                detail = QLabel(
                    f"审批编号：{_break_mono(approval.id)}"
                    + (
                        "\n选中动作："
                        + "".join(
                            (
                                f"共 {len(approval.approved_operation_ids)} 项\n"
                                if index == 0
                                else ""
                            )
                            + f"  • {_break_mono(operation_id)}\n"
                            for index, operation_id in enumerate(approval.approved_operation_ids)
                        ).rstrip("\n")
                        if approval.approved_operation_ids
                        else "\n选中动作：0 项"
                    )
                    + f"\n计划摘要：\n{_break_mono(approval.plan_digest)}"
                    + f"\n审批摘要：\n{_break_mono(approval.approval_digest)}"
                )
                detail.setObjectName("Mono")
                detail.setWordWrap(True)
                detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
                card.body.addWidget(detail)
            layout.addWidget(card)
        card = Card()
        card.body.addWidget(self._section_label("文件操作账本"))
        ledger_note = QLabel(
            "账本同时保留未勾选跳过、失败、已恢复与撤销动作；状态和计数只由本地数据库与文件复检产生。"
        )
        ledger_note.setWordWrap(True)
        ledger_note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.body.addWidget(ledger_note)
        if operations:
            from file_manager.ui.plan_view import ReadOnlyTable

            table = ReadOnlyTable(["顺序", "阶段", "动作", "状态", "来源 / 原位置", "去向 / 当前", "错误 / 说明", "开始 / 完成"])
            stage_map = {"archive_move": "整理", "quarantine": "整理", "undo_archive": "撤销", "undo_quarantine": "撤销"}
            type_map = {
                "archive_move": "归档移动",
                "quarantine": "隔离重复副本",
                "undo_archive": "撤销归档",
                "undo_quarantine": "恢复隔离副本",
            }
            for op in operations:
                status_text = _operation_status_text(op.status, op.error_code)
                note = op.message or op.error_code or ""
                times = (
                    f"{_local_time(op.started_at, include_date=False) if op.started_at else '—'} / "
                    f"{_local_time(op.finished_at, include_date=False) if op.finished_at else '—'}"
                )
                table.append_row(
                    [
                        str(op.sequence_no),
                        stage_map.get(op.op_type, op.op_type),
                        type_map.get(op.op_type, op.op_type),
                        status_text,
                        op.from_rel_path,
                        op.to_rel_path,
                        note,
                        times,
                    ]
                )
            table.fit_columns([48, 52, 112, 112, 210, 210, 220], stretch_last=True)
            card.body.addWidget(table)
        else:
            card.body.addWidget(QLabel("尚无文件操作账本行。"))
        layout.addWidget(card)
        layout.addStretch(1)

    @staticmethod
    def _section_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("SectionTitle")
        return label
    def _render_messages(self, messages: list[AgentMessage]) -> None:
        layout = self._scroll_layout(self.conversation_scroll)
        clear_layout(layout)
        if not messages:
            label = QLabel("这次任务没有可见消息。")
            label.setObjectName("Subtle")
            layout.addWidget(label)
            layout.addStretch(1)
            return
        for message in messages:
            frame = Card(object_name="SubtleCard")
            frame.body.setContentsMargins(14, 10, 14, 10)
            frame.body.setSpacing(5)
            role = "你" if message.role == "user" else "助手"
            kind = {
                "question": "追问",
                "plan_summary": "计划摘要",
                "answer": "回答",
                "adjustment": "调整要求",
            }.get(message.kind, "消息")
            header = QHBoxLayout()
            header.addWidget(QLabel(f"{role} · {kind}"))
            header.addStretch(1)
            time_label = QLabel(_local_time(message.created_at, include_date=False))
            time_label.setObjectName("Subtle")
            header.addWidget(time_label)
            frame.body.addLayout(header)
            text = QLabel(message.content)
            text.setWordWrap(True)
            text.setTextFormat(Qt.PlainText)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            frame.body.addWidget(text)
            layout.addWidget(frame)
        layout.addStretch(1)

    def _render_plans(self, plans: list[ValidatedPlan], task: TaskRecord) -> None:
        layout = self._scroll_layout(self.plans_scroll)
        clear_layout(layout)
        if not plans:
            hint = QLabel("这次任务还没有通过校验的计划版本。")
            hint.setObjectName("Subtle")
            hint.setAlignment(Qt.AlignCenter)
            layout.addStretch(1)
            layout.addWidget(hint)
            layout.addStretch(2)
            return
        for plan in plans:
            card = Card(object_name="PlanCard")
            top = QHBoxLayout()
            heading = QLabel(f"第 {plan.plan_revision} 版计划")
            heading.setObjectName("CardTitle")
            top.addWidget(heading, 1)
            if plan.plan_revision == task.plan_revision:
                top.addWidget(Badge("最新修订", "brand"))
            else:
                top.addWidget(Badge("历史修订", "neutral"))
            card.body.addLayout(top)
            summary = QLabel(plan.requirement_summary)
            summary.setWordWrap(True)
            summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
            card.body.addWidget(summary)
            meta = QLabel(
                f"时间口径 mtime · 上周 {plan.last_week_start} 至 {plan.last_week_end} · "
                f"{len(plan.operations)} 项动作 / {len(plan.unhandled)} 项未处理 / "
                f"{len(plan.version_candidates)} 组版本提醒"
            )
            meta.setObjectName("Subtle")
            meta.setWordWrap(True)
            card.body.addWidget(meta)
            if plan.operations:
                for op in plan.operations:
                    action = "归档移动" if op.action == "archive_move" else "隔离重复副本"
                    extra = f"，保留 {op.keep_rel_path}" if op.keep_rel_path else ""
                    line = QLabel(
                        f"{op.sequence_no}. {action}：{op.source_rel_path} → {op.target_rel_path}{extra}\n"
                        f"   依据：{op.reason}"
                    )
                    line.setWordWrap(True)
                    line.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    line.setStyleSheet("color: #C9C9C9;")
                    card.body.addWidget(line)
            else:
                empty = QLabel("本版没有自动动作。")
                empty.setObjectName("Subtle")
                card.body.addWidget(empty)
            if plan.unhandled:
                title = QLabel("未处理")
                title.setStyleSheet("font-weight: 600;")
                card.body.addWidget(title)
                for item in plan.unhandled:
                    line = QLabel(f"• {item.rel_path or item.file_id}：{item.reason}")
                    line.setWordWrap(True)
                    line.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    card.body.addWidget(line)
            if plan.version_candidates:
                title = QLabel("疑似不同版本（仅提醒）")
                title.setStyleSheet("font-weight: 600; color: #E5C07B;")
                card.body.addWidget(title)
                for group in plan.version_candidates:
                    line = QLabel(f"• {' / '.join(group.rel_paths)}：{group.reason}")
                    line.setWordWrap(True)
                    line.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    card.body.addWidget(line)
            digest = QLabel(f"计划摘要：{plan.plan_digest}")
            digest.setObjectName("Mono")
            digest.setWordWrap(True)
            digest.setTextInteractionFlags(Qt.TextSelectableByMouse)
            card.body.addWidget(digest)
            layout.addWidget(card)
        layout.addStretch(1)


def _operation_status_text(status: str, error_code: str | None) -> str:
    if status == "skipped" and error_code == "NOT_SELECTED":
        return "未勾选 · 已跳过"
    if status == "skipped" and error_code == "USER_STOPPED":
        return "已停止后续"
    if status == "skipped":
        return "已跳过"
    return {
        "planned": "待执行",
        "executing": "执行中",
        "executed": "已执行",
        "failed": "失败",
        "undoing": "撤销中",
        "reverted": "已恢复",
        "undo_failed": "撤销失败",
        "needs_review": "待人工核对",
    }.get(status, status)

