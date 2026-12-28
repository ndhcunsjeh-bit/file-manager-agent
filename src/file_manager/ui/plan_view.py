from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from file_manager.core.schemas import PlanOperation, ValidatedPlan
from file_manager.ui.widgets import Banner, Badge, Card, StatCard, clear_layout


def _friendly_time(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return value


def _label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


class ReadOnlyTable(QTableWidget):
    def __init__(self, headers: list[str], parent=None):
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(headers)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setFocusPolicy(Qt.StrongFocus)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)

    def append_row(
        self,
        values: list[str],
        tooltips: list[str] | None = None,
        *,
        checkable: bool = False,
        user_data: str | None = None,
        checked: bool = True,
    ) -> int:
        row = self.rowCount()
        self.insertRow(row)
        self.setRowHeight(row, 44)
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip((tooltips[column] if tooltips else None) or value)
            if column == 0 and checkable:
                item.setFlags(
                    Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable
                )
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                if user_data is not None:
                    item.setData(Qt.UserRole, user_data)
            self.setItem(row, column, item)
        return row

    def fit_columns(self, widths: list[int], stretch_last: bool = True) -> None:
        for index, width in enumerate(widths):
            self.setColumnWidth(index, width)
        self.horizontalHeader().setStretchLastSection(stretch_last)
        height = min(360, 42 + self.rowCount() * 44 + 4)
        self.setMinimumHeight(height)
        self.setMaximumHeight(height)


class PlanView(QWidget):
    confirm_requested = Signal(list)
    selection_changed = Signal(int, int)
    action_requested = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._plan: ValidatedPlan | None = None
        self._selectable = False
        self._op_items: dict[str, QTableWidgetItem] = {}
        self._tables: list[QTableWidget] = []
        self._updating = False
        self.confirm_button: QPushButton | None = None
        self.select_all_button: QPushButton | None = None
        self.selection_label: QLabel | None = None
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
        self._plan = None
        self._selectable = False
        self._op_items = {}
        self._tables = []
        self.confirm_button = None
        self.select_all_button = None
        self.selection_label = None
        clear_layout(self.content)
        card = Card()
        card.body.setAlignment(Qt.AlignCenter)
        card.body.setContentsMargins(32, 48, 32, 48)
        mark = Badge("计划预览", "brand")
        mark.setParent(card)
        title = _label("计划会显示在这里", "CardTitle")
        title.setAlignment(Qt.AlignCenter)
        body = _label(
            "发送整理要求后，Agent 会先调用只读工具调查真实文件。通过本地校验的计划会按课程、"
            "动作、去向和依据展示；只有你勾选并确认后才会执行，未通过校验的内容不会成为可读计划。",
            "Subtle",
        )
        body.setAlignment(Qt.AlignCenter)
        body.setMaximumWidth(520)
        badge_row = QHBoxLayout()
        badge_row.addStretch(1)
        badge_row.addWidget(mark)
        badge_row.addStretch(1)
        card.body.addLayout(badge_row)
        card.body.addWidget(title)
        card.body.addWidget(body, 0, Qt.AlignCenter)
        self.content.addWidget(card)
        self.content.addStretch(1)

    def render_plan(
        self,
        plan: ValidatedPlan,
        *,
        selectable: bool = False,
        suggestions: list[dict] | None = None,
        suggestion_labels: dict[str, str] | None = None,
    ) -> None:
        self._plan = plan
        self._selectable = selectable
        self._op_items = {}
        self._tables = []
        self.confirm_button = None
        self.select_all_button = None
        self.selection_label = None
        self._updating = True
        clear_layout(self.content)
        top = QHBoxLayout()
        heading_col = QVBoxLayout()
        heading_col.setSpacing(3)
        heading = QLabel(f"第 {plan.plan_revision} 版计划")
        heading.setObjectName("PageTitle")
        sub = QLabel(
            "请核对动作并勾选允许执行的项目；尚未执行任何文件操作"
            if selectable
            else "计划记录 · 仅供核对，不会从此视图再次执行"
        )
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)
        heading_col.addWidget(heading)
        heading_col.addWidget(sub)
        top.addLayout(heading_col, 1)
        top.addWidget(
            Badge("等待你确认" if selectable else "计划记录", "amber" if selectable else "neutral"),
            0,
            Qt.AlignTop,
        )
        self.content.addLayout(top)

        summary_card = Card()
        summary_card.body.addWidget(_label("需求理解", "SectionTitle"))
        summary_card.body.addWidget(_label(plan.requirement_summary))
        self.content.addWidget(summary_card)

        date_card = Card()
        date_card.body.setSpacing(6)
        date_title_row = QHBoxLayout()
        date_title_row.addWidget(_label("时间口径", "SectionTitle"))
        date_title_row.addStretch(1)
        date_title_row.addWidget(Badge("mtime · 文件最后修改时间", "neutral"))
        date_card.body.addLayout(date_title_row)
        date_range = (
            f"上周：{_friendly_time(plan.last_week_start)} 至 {_friendly_time(plan.last_week_end)}"
            f"（含起始、不含结束） · {plan.timezone_name}"
        )
        date_card.body.addWidget(_label(date_range))
        date_card.body.addWidget(
            _label(
                "日期边界由本地代码按当前系统时钟计算；模型只使用工具返回的候选和事实。",
                "Subtle",
            )
        )
        self.content.addWidget(date_card)

        stats = QHBoxLayout()
        stats.setSpacing(12)
        stats.addWidget(StatCard("整理动作", str(len(plan.operations)), "归档移动与重复隔离建议"))
        stats.addWidget(
            StatCard(
                "疑似不同版本",
                str(len(plan.version_candidates)),
                "只提醒，不进入自动操作",
                tone="amber",
            )
        )
        stats.addWidget(
            StatCard(
                "未处理",
                str(len(plan.unhandled)),
                "原因单独列出，不静默略过",
                tone="error" if plan.unhandled else "ink",
            )
        )
        self.content.addLayout(stats)

        for warning in plan.warnings:
            self.content.addWidget(Banner(warning, "warn"))

        self.content.addWidget(_label("整理动作", "PageTitle"))
        archive_ops = [op for op in plan.operations if op.action == "archive_move"]
        quarantine_ops = [op for op in plan.operations if op.action == "quarantine_duplicate"]
        delete_ops = [op for op in plan.operations if op.action == "delete_to_quarantine"]
        if not plan.operations:
            empty = Card()
            empty.body.addWidget(_label("这份计划没有需要移动或隔离的动作。", "CardTitle"))
            empty.body.addWidget(_label("请查看下方的未处理项、版本提醒，或调整要求后重新规划。", "Subtle"))
            self.content.addWidget(empty)

        if archive_ops:
            grouped: dict[str, list[PlanOperation]] = defaultdict(list)
            for op in archive_ops:
                grouped[op.course_name or "未命名课程"].append(op)
            for course_name, operations in grouped.items():
                self.content.addWidget(self._archive_group(course_name, operations))
        if quarantine_ops:
            self.content.addWidget(self._quarantine_group(quarantine_ops))
        if delete_ops:
            self.content.addWidget(self._delete_group(delete_ops))

        if plan.version_candidates:
            self.content.addWidget(_label("疑似不同版本提醒", "PageTitle"))
            for group in plan.version_candidates:
                card = Card(object_name="PlanCard")
                card.setStyleSheet("QFrame#PlanCard { background: #3A2F1B; border-color: #6B5636; }")
                title_row = QHBoxLayout()
                title_row.addWidget(_label(group.normalized_name, "CardTitle"), 1)
                title_row.addWidget(Badge(f".{group.extension} · 仅提醒", "amber"))
                card.body.addLayout(title_row)
                for path in group.rel_paths:
                    path_label = _label(f"• {path}", "Mono")
                    path_label.setToolTip(path)
                    card.body.addWidget(path_label)
                card.body.addWidget(_label(group.reason, "Subtle"))
                self.content.addWidget(card)

        if plan.unhandled:
            self.content.addWidget(_label("未处理项", "PageTitle"))
            card = Card()
            table = ReadOnlyTable(["文件", "原因"])
            for item in plan.unhandled:
                path = item.rel_path or item.file_id or "未知文件"
                table.append_row([path, item.reason])
            table.fit_columns([320], stretch_last=True)
            card.body.addWidget(table)
            self.content.addWidget(card)

        if suggestions:
            self.content.addWidget(_label("模型建议的工具箱动作", "PageTitle"))
            self.content.addWidget(
                Banner(
                    "这些动作不会随计划一起执行；模型只能建议，需要你在下面逐项确认后由本地执行，全程写入审计日志。",
                    "info",
                )
            )
            for item in suggestions:
                card = Card(object_name="PlanCard")
                head = QHBoxLayout()
                title = str((suggestion_labels or {}).get(item.get("kind"), item.get("kind")))
                head.addWidget(_label(title, "CardTitle"), 1)
                risk = str(item.get("risk") or "medium")
                head.addWidget(Badge({"low": "低风险", "medium": "中风险", "high": "高风险"}.get(risk, risk),
                                     {"low": "success", "medium": "amber", "high": "error"}.get(risk, "neutral")))
                card.body.addLayout(head)
                if item.get("reason"):
                    card.body.addWidget(_label(str(item["reason"]), "Subtle"))
                params = item.get("params") or {}
                if params:
                    params_label = _label("参数：" + ", ".join(str(key) + "=" + str(value) for key, value in list(params.items())[:8]), "Mono")
                    params_label.setWordWrap(True)
                    card.body.addWidget(params_label)
                button = QPushButton("预览并执行…")
                button.setObjectName("SecondaryButton")
                button.setCursor(Qt.PointingHandCursor)
                button.clicked.connect(lambda checked=False, payload=dict(item): self.action_requested.emit(payload))
                card.body.addWidget(button, 0, Qt.AlignLeft)
                self.content.addWidget(card)

        if selectable:
            self.content.addWidget(self._confirm_card(len(plan.operations)))
        else:
            self.content.addWidget(
                Banner(
                    "计划记录：此视图只用于核对已保存的计划，不会从这里再次执行或修改文件。",
                    "info",
                )
            )
        digest_card = Card(object_name="SubtleCard")
        digest_card.body.setSpacing(4)
        digest_card.body.addWidget(_label("计划完整性摘要", "Subtle"))
        digest = QLineEdit(plan.plan_digest)
        digest.setObjectName("Mono")
        digest.setReadOnly(True)
        digest.setFocusPolicy(Qt.StrongFocus)
        digest.setCursorPosition(0)
        digest.setToolTip(f"计划完整性摘要：{plan.plan_digest}（可聚焦后 Ctrl+A、Ctrl+C 复制）")
        digest.setAccessibleName("计划完整性摘要")
        digest_card.body.addWidget(digest)
        self.content.addWidget(digest_card)
        self.content.addStretch(1)
        self._updating = False
        self._refresh_selection_state(emit=False)

    def selected_operation_ids(self) -> list[str]:
        if not self._plan:
            return []
        selected = []
        for op in self._plan.operations:
            item = self._op_items.get(op.id)
            if item is not None and item.checkState() == Qt.Checked:
                selected.append(op.id)
        return selected

    def set_all_checked(self, checked: bool) -> None:
        self._updating = True
        state = Qt.Checked if checked else Qt.Unchecked
        for item in self._op_items.values():
            item.setCheckState(state)
        self._updating = False
        self._refresh_selection_state(emit=True)

    def _confirm_card(self, total: int) -> QWidget:
        card = Card(object_name="PlanCard")
        card.setStyleSheet(
            "QFrame#PlanCard { background: #3A2F1B; border: 1px solid #6B5636; }"
        )
        card.body.addWidget(_label("确认并执行", "SectionTitle"))
        self.selection_label = _label("")
        card.body.addWidget(self.selection_label)
        card.body.addWidget(
            Banner(
                "只有勾选并确认的动作会进入执行账本：归档移动到“课程归档”；完全重复副本移入隔离区。"
                "未勾选的记录为“已跳过”，文件保持原位；不会永久删除文件，疑似不同版本不在可执行列表。",
                "warn",
            )
        )
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.select_all_button = QPushButton("取消全选")
        self.select_all_button.setObjectName("SecondaryButton")
        self.select_all_button.setCursor(Qt.PointingHandCursor)
        self.select_all_button.clicked.connect(self._toggle_all)
        self.confirm_button = QPushButton("确认并执行选中项")
        self.confirm_button.setObjectName("PrimaryButton")
        self.confirm_button.setCursor(Qt.PointingHandCursor)
        self.confirm_button.clicked.connect(self._confirm_clicked)
        buttons.addWidget(self.select_all_button)
        buttons.addWidget(self.confirm_button)
        buttons.addStretch(1)
        card.body.addLayout(buttons)
        return card

    def _toggle_all(self) -> None:
        if not self._plan:
            return
        all_checked = len(self.selected_operation_ids()) == len(self._plan.operations)
        self.set_all_checked(not all_checked)

    def _confirm_clicked(self) -> None:
        selected = self.selected_operation_ids()
        if selected:
            self.confirm_requested.emit(selected)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating:
            return
        if item.column() == 0 and item.data(Qt.UserRole) in self._op_items:
            self._refresh_selection_state(emit=True)

    def _refresh_selection_state(self, *, emit: bool) -> None:
        if not self._plan:
            return
        total = len(self._plan.operations)
        selected = len(self.selected_operation_ids())
        skipped = total - selected
        if self.selection_label is not None:
            self.selection_label.setText(
                f"已选择 {selected} / {total} 项。未勾选的 {skipped} 项将记录为“已跳过”，文件保持原位。"
            )
        if self.confirm_button is not None:
            self.confirm_button.setEnabled(selected > 0)
            self.confirm_button.setText(f"确认并执行选中的 {selected} 项")
        if self.select_all_button is not None:
            self.select_all_button.setText("取消全选" if selected == total and total > 0 else "全选")
        if emit:
            self.selection_changed.emit(selected, total)

    def _archive_group(self, course_name: str, operations: list[PlanOperation]) -> QWidget:
        card = Card(object_name="PlanCard")
        row = QHBoxLayout()
        row.addWidget(_label(course_name, "CardTitle"), 1)
        row.addWidget(Badge(f"{len(operations)} 项归档", "brand"))
        card.body.addLayout(row)
        if self._selectable:
            table = ReadOnlyTable(["选择", "顺序", "动作", "文件", "原位置", "归档去向", "依据"])
        else:
            table = ReadOnlyTable(["顺序", "动作", "文件", "原位置", "归档去向", "依据"])
        for op in operations:
            filename = op.source_rel_path.rsplit("/", 1)[-1]
            target = op.target_rel_path + ("  （冲突重命名）" if op.target_adjusted else "")
            row_values = [
                    str(op.sequence_no),
                    "归档移动",
                    filename,
                    op.source_rel_path,
                    target,
                    op.reason,
                ]
            if self._selectable:
                row = table.append_row(
                    ["", *row_values], checkable=True, user_data=op.id, checked=True
                )
                self._op_items[op.id] = table.item(row, 0)
            else:
                table.append_row(row_values)
        table.fit_columns(
            [48, 52, 86, 190, 240, 280] if self._selectable else [52, 86, 190, 240, 280],
            stretch_last=True,
        )
        self._attach_table(table)
        card.body.addWidget(table)
        return card

    def _quarantine_group(self, operations: list[PlanOperation]) -> QWidget:
        card = Card(object_name="PlanCard")
        row = QHBoxLayout()
        row.addWidget(_label("重复副本隔离", "CardTitle"), 1)
        row.addWidget(Badge(f"{len(operations)} 项隔离", "amber"))
        card.body.addLayout(row)
        card.body.addWidget(
            _label(
                "仅当完整 SHA-256 字节一致时才进入本组；隔离是移动，不删除内容，保留项由代码按确定规则选出。",
                "Subtle",
            )
        )
        if self._selectable:
            table = ReadOnlyTable(["选择", "顺序", "动作", "文件", "原位置", "隔离去向", "保留项与依据"])
        else:
            table = ReadOnlyTable(["顺序", "动作", "文件", "原位置", "隔离去向", "保留项与依据"])
        for op in operations:
            filename = op.source_rel_path.rsplit("/", 1)[-1]
            keep = f"保留：{op.keep_rel_path or op.keep_file_id}\n{op.reason}"
            row_values = [
                    str(op.sequence_no),
                    "隔离副本",
                    filename,
                    op.source_rel_path,
                    op.target_rel_path,
                    keep,
                ]
            if self._selectable:
                row = table.append_row(
                    ["", *row_values], checkable=True, user_data=op.id, checked=True
                )
                self._op_items[op.id] = table.item(row, 0)
            else:
                table.append_row(row_values)
        table.fit_columns(
            [48, 52, 86, 190, 240, 280] if self._selectable else [52, 86, 190, 240, 280],
            stretch_last=True,
        )
        self._attach_table(table)
        card.body.addWidget(table)
        return card

    def _delete_group(self, operations: list[PlanOperation]) -> QWidget:
        card = Card(object_name="PlanCard")
        card.setStyleSheet("QFrame#PlanCard { background: #3A2224; border-color: #6B3A3D; }")
        row = QHBoxLayout()
        row.addWidget(_label("删除到隔离区（可恢复）", "CardTitle"), 1)
        row.addWidget(Badge(f"{len(operations)} 项删除", "error"))
        card.body.addLayout(row)
        card.body.addWidget(
            _label(
                "删除不会永久抹掉文件：勾选确认后，文件会被移入隔离区 .file_manager/quarantine/<任务>/<原路径>，"
                "可在“隔离区”页逐项恢复到原位置；不勾选的项不会改动。",
                "Subtle",
            )
        )
        if self._selectable:
            table = ReadOnlyTable(["选择", "顺序", "动作", "文件", "原位置", "隔离去向（可恢复）", "删除依据"])
        else:
            table = ReadOnlyTable(["顺序", "动作", "文件", "原位置", "隔离去向（可恢复）", "删除依据"])
        for op in operations:
            filename = op.source_rel_path.rsplit("/", 1)[-1]
            row_values = [
                str(op.sequence_no),
                "删除（移入隔离区）",
                filename,
                op.source_rel_path,
                op.target_rel_path,
                op.reason,
            ]
            if self._selectable:
                row = table.append_row(
                    ["", *row_values], checkable=True, user_data=op.id, checked=True
                )
                self._op_items[op.id] = table.item(row, 0)
            else:
                table.append_row(row_values)
        table.fit_columns(
            [48, 60, 118, 190, 240, 250] if self._selectable else [60, 118, 190, 240, 250],
            stretch_last=True,
        )
        self._attach_table(table)
        card.body.addWidget(table)
        return card

    def _attach_table(self, table: QTableWidget) -> None:
        self._tables.append(table)
        if self._selectable:
            table.itemChanged.connect(self._on_item_changed)

