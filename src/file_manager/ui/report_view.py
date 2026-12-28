from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from file_manager.ui.plan_view import ReadOnlyTable, _label
from file_manager.ui.widgets import Banner, Badge, Card, StatCard, clear_layout, make_button


OUTCOME_TONES = {
    "completed": "brand",
    "partially_completed": "amber",
    "failed": "error",
    "stopped": "neutral",
    "running": "amber",
}


class ReportView(QWidget):
    undo_requested = Signal()
    retry_requested = Signal()
    open_archive_requested = Signal()
    open_quarantine_requested = Signal()
    new_task_requested = Signal()

    def __init__(self, parent=None, *, interactive: bool = True):
        super().__init__(parent)
        self.interactive = interactive
        self.last_report: dict | None = None
        self.action_buttons: dict[str, object] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.container = QWidget()
        self.container.setObjectName("Page")
        self.content = QVBoxLayout(self.container)
        self.content.setContentsMargins(2, 2, 10, 12)
        self.content.setSpacing(16)
        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll)
        self.show_empty()

    def show_empty(self) -> None:
        self.last_report = None
        self.action_buttons = {}
        clear_layout(self.content)
        card = Card()
        card.body.setAlignment(Qt.AlignCenter)
        card.body.setContentsMargins(32, 48, 32, 48)
        title = _label("执行结果会显示在这里", "CardTitle")
        title.setAlignment(Qt.AlignCenter)
        body = _label(
            "只有你在计划预览中勾选并确认后，确定性执行器才会归档或隔离文件。"
            "执行结束后，这里会用本地账本的真实计数展示成功、失败、未运行与撤销情况。",
            "Subtle",
        )
        body.setAlignment(Qt.AlignCenter)
        body.setMaximumWidth(540)
        card.body.addWidget(title)
        card.body.addWidget(body, 0, Qt.AlignCenter)
        self.content.addWidget(card)
        self.content.addStretch(1)

    def render(self, report: dict, *, interactive: bool | None = None) -> None:
        self.last_report = dict(report)
        if interactive is not None:
            self.interactive = interactive
        self.action_buttons = {}
        clear_layout(self.content)
        counts = report.get("counts", {})
        outcome = report.get("outcome", "running")
        title_text = report.get("title") or "执行结果"

        top = QHBoxLayout()
        heading_col = QVBoxLayout()
        heading_col.setSpacing(3)
        heading = QLabel(title_text)
        heading.setObjectName("PageTitle")
        sub = QLabel("结果由本地操作账本计算 · 模型不参与计数，也不会改写事实")
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)
        heading_col.addWidget(heading)
        heading_col.addWidget(sub)
        top.addLayout(heading_col, 1)
        top.addWidget(
            Badge(_outcome_badge(outcome, counts), OUTCOME_TONES.get(outcome, "neutral")),
            0,
            Qt.AlignTop,
        )
        self.content.addLayout(top)

        if report.get("system_error_code"):
            self.content.addWidget(
                Banner(
                    f"系统级错误 {report.get('system_error_code')}："
                    f"{report.get('system_error_message') or '已停止后续项，请检查工作区后重试。'}",
                    "error",
                )
            )
        if counts.get("needs_review", 0) > 0:
            self.content.addWidget(
                Banner(
                    "存在待人工核对项：应用无法安全确认文件位置或内容，不会覆盖或自动重跑。"
                    "请先在工作区核对相关文件，再决定后续操作。",
                    "warn",
                )
            )
        if report.get("user_stopped"):
            self.content.addWidget(
                Banner(
                    "你已选择“停止后续”：当前文件操作完成后未再开始新项，已成功项仍可撤销。",
                    "warn",
                )
            )

        conclusion_card = Card()
        conclusion_card.body.addWidget(_label("结果结论", "SectionTitle"))
        conclusion = _label(report.get("conclusion", ""))
        conclusion.setWordWrap(True)
        conclusion_card.body.addWidget(conclusion)
        requirement = report.get("requirement_summary")
        if requirement:
            conclusion_card.body.addWidget(_label(f"原要求：{requirement}", "Subtle"))
        self.content.addWidget(conclusion_card)

        stats = QGridLayout()
        stats.setHorizontalSpacing(10)
        stats.setVerticalSpacing(10)
        stats.addWidget(
            StatCard(
                "成功执行",
                str(counts.get("succeeded", 0)),
                f"当前留在整理位置 {counts.get('executed_now', 0)} 项 · 已恢复 {counts.get('reverted', 0)} 项",
                tone="brand",
            ),
            0,
            0,
        )
        stats.addWidget(
            StatCard(
                "失败 / 待核对",
                str(counts.get("failed", 0) + counts.get("needs_review", 0)),
                f"失败 {counts.get('failed', 0)} 项 · 待人工核对 {counts.get('needs_review', 0)} 项",
                tone="error" if (counts.get("failed", 0) + counts.get("needs_review", 0)) else "ink",
            ),
            0,
            1,
        )
        stats.addWidget(
            StatCard(
                "未运行",
                str(counts.get("not_run", 0)),
                "已批准但被停止或中断，未触碰文件",
                tone="amber" if counts.get("not_run", 0) else "ink",
            ),
            1,
            0,
        )
        stats.addWidget(
            StatCard(
                "未勾选跳过",
                str(counts.get("skipped_unapproved", 0)),
                "未批准项保持原位，不计入失败",
                tone="ink",
            ),
            1,
            1,
        )
        self.content.addLayout(stats)

        if self.interactive:
            self.content.addWidget(self._actions_card(report))

        undo_rows = report.get("undo_items") or []
        if undo_rows:
            undo_card = Card(object_name="PlanCard")
            undo_card.body.addWidget(_label("撤销记录", "SectionTitle"))
            undo_summary = (
                f"成功恢复 {counts.get('undo_executed', 0)} 项 · "
                f"撤销失败 {counts.get('undo_failed', 0)} 项 · "
                f"待人工核对 {counts.get('undo_needs_review', 0)} 项。"
                "原执行记录仍然保留，状态标为“已恢复”。"
            )
            undo_card.body.addWidget(_label(undo_summary, "Subtle"))
            table = ReadOnlyTable(["顺序", "撤销动作", "当前位置（来源）", "恢复去向", "状态", "说明"])
            for item in undo_rows:
                status_text = item.get("status_label") or item.get("status")
                note = item.get("error_message") or ""
                if not note and item.get("status") == "executed":
                    note = "已按逆序恢复并复检目标哈希。"
                table.append_row(
                    [
                        str(item.get("sequence_no", "")),
                        item.get("action_label", ""),
                        item.get("from_rel_path", ""),
                        item.get("to_rel_path", ""),
                        status_text,
                        note,
                    ]
                )
            table.fit_columns([48, 110, 220, 220, 120], stretch_last=True)
            undo_card.body.addWidget(table)
            self.content.addWidget(undo_card)

        self.content.addWidget(_label("逐项去向与依据", "PageTitle"))
        table = ReadOnlyTable(["顺序", "动作", "状态", "原位置", "整理去向", "依据 / 错误"])
        for item in report.get("items", []):
            status_text = item.get("status_label") or item.get("status")
            status_note = status_text
            if status_text == "未勾选 · 已跳过":
                status_note = "未勾选（不计失败）"
            note = item.get("reason") or ""
            if item.get("error_message"):
                note = f"{note}\n说明：{item['error_message']}" if note else item["error_message"]
            target = item.get("to_rel_path", "")
            if item.get("reverted"):
                target = f"{target}\n（已恢复到原位置）"
            elif item.get("status") in {"failed", "skipped"} and item.get("approved"):
                target = f"{target}\n（未在该位置，文件保持原位）"
            table.append_row(
                [
                    str(item.get("sequence_no", "")),
                    item.get("action_label", ""),
                    status_note,
                    item.get("from_rel_path", ""),
                    target,
                    note,
                ]
            )
        table.fit_columns([48, 108, 130, 210, 240], stretch_last=True)
        self.content.addWidget(table)

        self.content.addWidget(
            Banner(
                "归档与隔离均为工作区内的移动，不提供永久删除，也不会自动清理隔离区；"
                "疑似不同版本从未进入自动动作。以上计数均来自本地账本，不依赖模型在线。",
                "info",
            )
        )
        self.content.addStretch(1)

    def _actions_card(self, report: dict) -> QWidget:
        card = Card(object_name="SubtleCard")
        card.body.addWidget(_label("接下来可以做什么", "SectionTitle"))
        counts = report.get("counts", {})
        if report.get("can_undo"):
            hint = _label(
                f"可撤销本次整理的 {counts.get('executed_now', 0)} 项已执行动作：按执行逆序恢复，"
                "原位置被占用时不会覆盖；若文件执行后被编辑会再次确认。",
                "Subtle",
            )
            card.body.addWidget(hint)
        row = QGridLayout()
        row.setHorizontalSpacing(8)
        row.setVerticalSpacing(8)
        self.undo_button = make_button("撤销本次整理", "SecondaryButton")
        self.undo_button.setEnabled(bool(report.get("can_undo")))
        self.undo_button.clicked.connect(self.undo_requested.emit)
        row.addWidget(self.undo_button, 0, 0)
        self.retry_button = make_button("重试未完成项", "SecondaryButton")
        self.retry_button.setEnabled(bool(report.get("can_retry")))
        self.retry_button.clicked.connect(self.retry_requested.emit)
        row.addWidget(self.retry_button, 0, 1)
        self.new_task_button = make_button("重新开始整理", "SecondaryButton")
        self.new_task_button.clicked.connect(self.new_task_requested.emit)
        row.addWidget(self.new_task_button, 0, 2)
        self.open_archive_button = make_button("打开归档目录", "GhostButton")
        self.open_archive_button.clicked.connect(self.open_archive_requested.emit)
        row.addWidget(self.open_archive_button, 1, 0, 1, 1)
        self.open_quarantine_button = make_button("打开隔离目录", "GhostButton")
        self.open_quarantine_button.clicked.connect(self.open_quarantine_requested.emit)
        row.addWidget(self.open_quarantine_button, 1, 1, 1, 1)
        row.setColumnStretch(0, 1)
        row.setColumnStretch(1, 1)
        row.setColumnStretch(2, 1)
        card.body.addLayout(row)
        self.action_buttons = {
            "undo": self.undo_button,
            "retry": self.retry_button,
            "open_archive": self.open_archive_button,
            "open_quarantine": self.open_quarantine_button,
            "new_task": self.new_task_button,
        }
        return card


def _outcome_badge(outcome: str, counts: dict | None = None) -> str:
    base = {
        "completed": "全部成功",
        "partially_completed": "部分完成",
        "failed": "执行失败",
        "stopped": "已停止",
        "running": "执行中",
    }.get(outcome, "执行结果")
    counts = counts or {}
    if counts.get("reverted", 0) > 0:
        if counts.get("executed_now", 0) == 0 and counts.get("undo_needs_review", 0) == 0:
            return "已全部恢复"
        return "部分已恢复"
    return base

