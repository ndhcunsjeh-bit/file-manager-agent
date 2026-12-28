from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from file_manager.app_context import AppContext
from file_manager.core.clock import format_local_datetime
from file_manager.core.schemas import FileRecord, WorkspaceRecord
from file_manager.services.file_service import LibraryFilters, archived_course, course_suggestion
from file_manager.services.workspace_service import ScanReport
from file_manager.ui.plan_view import ReadOnlyTable
from file_manager.ui.widgets import (
    Badge,
    Banner,
    Card,
    SpinnerBar,
    StatCard,
    clear_layout,
    make_button,
)


def format_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


PARSE_LABELS = {
    "none": "未解析",
    "parsed": "已解析",
    "empty": "空文本",
    "failed": "解析受限",
    "oversize": "文件过大",
}


class LibraryPage(QWidget):
    scan_requested = Signal()

    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self.records: list[FileRecord] = []
        self.selected_file_id: str | None = None
        self._scanning = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title = QLabel("文件库")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel("不配置模型也能查看当前工作区的真实索引")
        self.subtitle.setObjectName("Subtitle")
        title_col.addWidget(title)
        title_col.addWidget(self.subtitle)
        header.addLayout(title_col, 1)
        self.clear_button = make_button("清除筛选", "GhostButton")
        self.clear_button.clicked.connect(self._clear_filters)
        self.refresh_button = make_button("刷新索引", "PrimaryButton")
        self.refresh_button.clicked.connect(self.scan_requested)
        header.addWidget(self.clear_button)
        header.addWidget(self.refresh_button)
        root.addLayout(header)

        self.scan_bar = SpinnerBar()
        self.scan_bar.setVisible(False)
        root.addWidget(self.scan_bar)
        self.scan_banner = Banner("", "info")
        root.addWidget(self.scan_banner)
        self.issue_banner = Banner("", "warn")
        root.addWidget(self.issue_banner)

        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.total_stat = StatCard("索引文件", "0", "当前工作区受支持的 PDF / PPTX / DOCX")
        self.parsed_stat = StatCard("已解析摘要", "0", "仅保存本地受控摘要", tone="ink")
        self.archived_stat = StatCard("已归档参考", "0", "不会再次建议归档", tone="brand")
        self.missing_stat = StatCard("缺失文件", "0", "上次存在、本次未找到", tone="error")
        stats.addWidget(self.total_stat)
        stats.addWidget(self.parsed_stat)
        stats.addWidget(self.archived_stat)
        stats.addWidget(self.missing_stat)
        root.addLayout(stats)

        filter_card = Card(object_name="SubtleCard")
        filter_card.body.setContentsMargins(14, 12, 14, 12)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索文件名或课程")
        self.search_input.setToolTip("搜索文件名、文档标题或课程关键词")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._filters_changed)
        filters.addWidget(self.search_input, 3)
        self.course_combo = QComboBox()
        self.course_combo.setMinimumWidth(130)
        self.course_combo.currentIndexChanged.connect(self._filters_changed)
        filters.addWidget(self.course_combo, 1)
        self.presence_combo = self._combo([
            ("全部存在状态", "all"),
            ("仅存在", "present"),
            ("仅缺失", "missing"),
        ])
        filters.addWidget(self.presence_combo, 1)
        self.archive_combo = self._combo([
            ("全部归档状态", "all"),
            ("仅已归档", "archived"),
            ("仅未归档", "unarchived"),
        ])
        filters.addWidget(self.archive_combo, 1)
        self.parse_combo = self._combo([
            ("全部解析状态", "all"),
            ("已解析", "parsed"),
            ("未解析", "none"),
            ("空文本", "empty"),
            ("解析受限", "failed"),
            ("超限", "oversize"),
        ])
        filters.addWidget(self.parse_combo, 1)
        filter_card.body.addLayout(filters)
        root.addWidget(filter_card)

        splitter = QSplitter(Qt.Horizontal)
        self.splitter = splitter
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)
        root.addWidget(splitter, 1)

        self.table_stack = QStackedWidget()
        self.table = ReadOnlyTable(
            ["相对路径", "类型", "大小", "修改时间", "解析状态", "课程建议", "存在 / 归档"]
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.setMinimumWidth(520)
        self.table_stack.addWidget(self.table)
        self.empty_panel = QWidget()
        empty_layout = QVBoxLayout(self.empty_panel)
        empty_layout.setContentsMargins(20, 20, 20, 20)
        empty_layout.setAlignment(Qt.AlignCenter)
        self.empty_card = Card()
        self.empty_card.setMaximumWidth(480)
        self.empty_card.body.setAlignment(Qt.AlignCenter)
        self.empty_card.body.setContentsMargins(28, 32, 28, 32)
        self.empty_title = QLabel("当前工作区还没有索引文件")
        self.empty_title.setObjectName("CardTitle")
        self.empty_title.setAlignment(Qt.AlignCenter)
        self.empty_body = QLabel("点击右上角“刷新索引”，只扫描工作区内受支持的 PDF、PPTX、DOCX。")
        self.empty_body.setObjectName("Subtle")
        self.empty_body.setWordWrap(True)
        self.empty_body.setAlignment(Qt.AlignCenter)
        self.empty_action = make_button("开始扫描", "PrimaryButton")
        self.empty_action.clicked.connect(self.scan_requested.emit)
        self.empty_card.body.addWidget(self.empty_title)
        self.empty_card.body.addWidget(self.empty_body)
        self.empty_card.body.addWidget(self.empty_action, 0, Qt.AlignCenter)
        empty_layout.addWidget(self.empty_card)
        self.table_stack.addWidget(self.empty_panel)
        splitter.addWidget(self.table_stack)
        splitter.setStretchFactor(0, 7)

        detail_card = Card()
        detail_card.setMinimumWidth(300)
        detail_header = QHBoxLayout()
        detail_title = QLabel("文件详情")
        detail_title.setObjectName("SectionTitle")
        detail_header.addWidget(detail_title)
        detail_header.addStretch(1)
        self.detail_badge = Badge("只读", "neutral")
        detail_header.addWidget(self.detail_badge)
        detail_card.body.addLayout(detail_header)
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail_container = QWidget()
        self.detail_layout = QVBoxLayout(self.detail_container)
        self.detail_layout.setContentsMargins(0, 0, 6, 0)
        self.detail_layout.setSpacing(10)
        self.detail_scroll.setWidget(self.detail_container)
        detail_card.body.addWidget(self.detail_scroll, 1)
        splitter.addWidget(detail_card)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([760, 310])
        splitter.splitterMoved.connect(lambda *_: self._apply_responsive_columns())
        self._show_detail_empty()

    def _combo(self, items: list[tuple[str, str]]) -> QComboBox:
        combo = QComboBox()
        for label, value in items:
            combo.addItem(label, value)
        combo.currentIndexChanged.connect(self._filters_changed)
        return combo

    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        self.selected_file_id = None
        self.issue_banner.clear()
        if workspace is None:
            self.records = []
            self._populate_filters([])
            self._render_records()
            return
        self.refresh_data()

    def refresh_data(self, preserve_selection: bool = True) -> None:
        if self.workspace is None:
            return
        all_records = self.context.file_repo.list_all(self.workspace.id)
        current_workspace = self.context.workspace_repo.get_by_id(self.workspace.id) or self.workspace
        scanned = current_workspace.last_scan_at
        if scanned:
            try:
                from datetime import datetime

                local = datetime.fromisoformat(scanned).astimezone().strftime("%Y-%m-%d %H:%M")
            except Exception:
                local = scanned
            self.subtitle.setText(f"当前工作区真实索引 · 最近扫描 {local} · 仅读取受支持的课件")
        else:
            self.subtitle.setText("当前工作区尚未扫描 · 点击“刷新索引”开始")
        present = [r for r in all_records if r.presence == "present"]
        self.total_stat.set_value(str(len(present)))
        self.parsed_stat.set_value(str(sum(1 for r in present if r.extract_status == "parsed")))
        self.archived_stat.set_value(str(sum(1 for r in present if r.is_archived)))
        self.missing_stat.set_value(str(sum(1 for r in all_records if r.presence == "missing")))

        previous_course = self.course_combo.currentData()
        self._populate_filters(all_records, previous_course)
        filters = LibraryFilters(
            search=self.search_input.text(),
            course=str(self.course_combo.currentData() or "all"),
            presence=str(self.presence_combo.currentData() or "all"),
            archive=str(self.archive_combo.currentData() or "all"),
            parse_status=str(self.parse_combo.currentData() or "all"),
        )
        self.records = self.context.file_service.query(self.workspace.id, filters)
        if preserve_selection and self.selected_file_id:
            if not any(record.id == self.selected_file_id for record in self.records):
                self.selected_file_id = None
        self._render_records()

    def _populate_filters(self, records: list[FileRecord], selected_course: object = None) -> None:
        was_blocked = self.course_combo.blockSignals(True)
        self.course_combo.clear()
        self.course_combo.addItem("全部课程建议", "all")
        courses = sorted(
            {
                course_suggestion(record)
                for record in records
                if course_suggestion(record) != "未建议课程"
            },
            key=str.casefold,
        )
        for course in courses:
            self.course_combo.addItem(course, course)
        if selected_course:
            index = self.course_combo.findData(selected_course)
            if index >= 0:
                self.course_combo.setCurrentIndex(index)
        self.course_combo.blockSignals(was_blocked)

    def _render_records(self) -> None:
        self.table.setRowCount(0)
        for record in self.records:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setRowHeight(row, 44)
            state = "存在" if record.presence == "present" else "缺失"
            state += " · 已归档" if record.is_archived else " · 未归档"
            values = [
                record.rel_path,
                record.extension.upper(),
                format_bytes(record.size_bytes),
                format_local_datetime(record.mtime_ns)[:16],
                PARSE_LABELS.get(record.extract_status, record.extract_status),
                course_suggestion(record),
                state,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                item.setData(Qt.UserRole, record.id)
                self.table.setItem(row, column, item)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        if self.records:
            self.table_stack.setCurrentWidget(self.table)
            self._apply_responsive_columns()
            if self.selected_file_id:
                self._select_file_row(self.selected_file_id)
            else:
                self._show_detail_empty()
            return
        self.table_stack.setCurrentWidget(self.empty_panel)
        if self._scanning:
            self.empty_title.setText("正在扫描工作区")
            self.empty_body.setText("扫描在后台进行，当前窗口仍可操作。完成后会自动显示真实索引。")
            self.empty_action.setVisible(False)
        else:
            self.empty_action.setVisible(True)
            if self.workspace and self.context.file_repo.list_all(self.workspace.id):
                self.empty_title.setText("没有找到匹配的文件")
                self.empty_body.setText("当前筛选条件下没有真实索引记录。可以清除筛选或换个关键词试试。")
                self.empty_action.setText("清除筛选")
                self.empty_action.setVisible(True)
                try:
                    self.empty_action.clicked.disconnect()
                except Exception:
                    pass
                self.empty_action.clicked.connect(self._clear_filters)
            else:
                self.empty_title.setText("当前工作区还没有索引文件")
                self.empty_body.setText("点击“刷新索引”或开始扫描，只读取工作区内受支持的 PDF、PPTX、DOCX。")
                self.empty_action.setText("开始扫描")
                try:
                    self.empty_action.clicked.disconnect()
                except Exception:
                    pass
                self.empty_action.clicked.connect(self.scan_requested.emit)
        self._show_detail_empty()

    def _apply_responsive_columns(self) -> None:
        """Keep the most useful columns visible at the 1024px minimum width.

        Full metadata remains available in the detail card; wide tables still allow
        horizontal scrolling when the window is enlarged.
        """
        if not hasattr(self, "table"):
            return
        available = self.table.viewport().width()
        if available <= 0:
            return
        hidden: set[int] = set()
        if available < 460:
            hidden = {1, 2, 3, 4}
            widths = {0: max(170, available - 8 - 88 - 112), 5: 88, 6: 112}
        elif available < 600:
            hidden = {1, 2, 3}
            widths = {
                0: max(170, available - 8 - 72 - 88 - 116),
                4: 72,
                5: 88,
                6: 116,
            }
        elif available < 700:
            hidden = {1, 2}
            widths = {
                0: max(180, available - 8 - 130 - 76 - 92 - 116),
                3: 130,
                4: 76,
                5: 92,
                6: 116,
            }
        else:
            widths = {0: 210, 1: 68, 2: 78, 3: 154, 4: 84, 5: 100, 6: 122}
        for index in range(7):
            self.table.setColumnHidden(index, index in hidden)
        for index, width in widths.items():
            self.table.setColumnWidth(index, width)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "table"):
            self._apply_responsive_columns()

    def _select_file_row(self, file_id: str) -> None:
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.UserRole) == file_id:
                self.table.selectRow(row)
                self.table.scrollToItem(item)
                break
        self.table.blockSignals(False)
        record = next((item for item in self.records if item.id == file_id), None)
        if record:
            self._render_detail(record)
        else:
            self._show_detail_empty()

    def _selection_changed(self) -> None:
        items = self.table.selectedItems()
        if not items:
            self.selected_file_id = None
            self._show_detail_empty()
            return
        file_id = items[0].data(Qt.UserRole)
        self.selected_file_id = file_id
        record = next((item for item in self.records if item.id == file_id), None)
        if record:
            self._render_detail(record)

    def _show_detail_empty(self) -> None:
        clear_layout(self.detail_layout)
        label = QLabel("选择一个文件\n查看本地元数据与受控摘要")
        label.setObjectName("Subtle")
        label.setAlignment(Qt.AlignCenter)
        label.setWordWrap(True)
        self.detail_layout.addStretch(1)
        self.detail_layout.addWidget(label)
        self.detail_layout.addStretch(2)

    def _render_detail(self, record: FileRecord) -> None:
        clear_layout(self.detail_layout)
        self.detail_badge.setText("缺失" if record.presence == "missing" else "只读")
        self.detail_badge.set_tone("error" if record.presence == "missing" else "brand")
        filename = record.rel_path.rsplit("/", 1)[-1]
        name = QLabel(filename)
        name.setObjectName("CardTitle")
        name.setWordWrap(True)
        name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail_layout.addWidget(name)
        path = QLabel(record.rel_path)
        path.setObjectName("Mono")
        path.setWordWrap(True)
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail_layout.addWidget(path)
        badges = QHBoxLayout()
        badges.addWidget(Badge(record.extension.upper(), "neutral"))
        if record.is_archived:
            badges.addWidget(Badge("已归档参考", "brand"))
        if record.presence == "missing":
            badges.addWidget(Badge("文件缺失", "error"))
        badges.addStretch(1)
        self.detail_layout.addLayout(badges)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        rows = [
            ("大小", format_bytes(record.size_bytes)),
            ("修改时间", format_local_datetime(record.mtime_ns)),
            ("解析状态", PARSE_LABELS.get(record.extract_status, record.extract_status)),
            ("课程建议", course_suggestion(record)),
            ("归档课程", archived_course(record.rel_path) or "未归档"),
            ("完整哈希", (record.sha256[:16] + "…") if record.sha256 else "尚未按需计算"),
        ]
        for row, (key, value) in enumerate(rows):
            key_label = QLabel(key)
            key_label.setObjectName("Subtle")
            value_label = QLabel(value)
            value_label.setWordWrap(True)
            value_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(key_label, row, 0, Qt.AlignTop)
            grid.addWidget(value_label, row, 1)
        grid.setColumnStretch(1, 1)
        self.detail_layout.addLayout(grid)

        divider = QFrame()
        divider.setFrameShape(QFrame.HLine)
        divider.setStyleSheet("color: #2E2E2E;")
        self.detail_layout.addWidget(divider)
        title_caption = QLabel("文档标题")
        title_caption.setObjectName("Subtle")
        self.detail_layout.addWidget(title_caption)
        doc_title = QLabel(record.doc_title or "尚未解析")
        doc_title.setWordWrap(True)
        doc_title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail_layout.addWidget(doc_title)
        excerpt_caption = QLabel("受控正文摘要（最多 1200 字）")
        excerpt_caption.setObjectName("Subtle")
        self.detail_layout.addWidget(excerpt_caption)
        if record.extract_status == "parsed" and record.text_excerpt:
            excerpt = QLabel(record.text_excerpt)
            excerpt.setWordWrap(True)
            excerpt.setTextFormat(Qt.PlainText)
            excerpt.setTextInteractionFlags(Qt.TextSelectableByMouse)
            excerpt.setStyleSheet(
                "background: #262626; border: 1px solid #333333; border-radius: 8px; "
                "padding: 10px; color: #C9C9C9;"
            )
            self.detail_layout.addWidget(excerpt)
        else:
            message = {
                "none": "该文件尚未按需解析。发送整理任务后，Agent 才会在需要判断课程时读取受控摘要。",
                "empty": "没有提取到可用正文，可能是扫描件、空白页或纯图片 PDF。",
                "failed": f"解析受限（{record.extract_error or '读取失败'}）；不会编造正文。",
                "oversize": "文件超过 100 MB 解析上限，未提取正文。",
            }.get(record.extract_status, "暂无摘要")
            hint = QLabel(message)
            hint.setObjectName("Subtle")
            hint.setWordWrap(True)
            self.detail_layout.addWidget(hint)
        self.detail_layout.addStretch(1)

    def _filters_changed(self, *args) -> None:
        del args
        if self.workspace is not None:
            self.refresh_data()

    def _clear_filters(self) -> None:
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        for combo in (self.course_combo, self.presence_combo, self.archive_combo, self.parse_combo):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.selected_file_id = None
        self.refresh_data()

    def set_scanning(self, scanning: bool, message: str = "") -> None:
        self._scanning = scanning
        self.refresh_button.setEnabled(not scanning)
        self.refresh_button.setText("扫描中…" if scanning else "刷新索引")
        self.scan_bar.setVisible(scanning)
        if scanning:
            self.scan_banner.set_message(message or "正在后台扫描工作区…", "info")
        else:
            self.scan_banner.clear()
        if self.workspace is not None:
            self.refresh_data(preserve_selection=True)

    def update_scan_progress(self, message: str) -> None:
        if self._scanning:
            self.scan_banner.set_message(message, "info")

    def apply_scan_report(self, report: ScanReport) -> None:
        self._scanning = False
        self.scan_bar.setVisible(False)
        self.scan_banner.clear()
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText("刷新索引")
        if report.issues:
            first = report.issues[0]
            self.issue_banner.set_message(
                f"已继续扫描其余位置，但有 {len(report.issues)} 个子目录/文件无法读取；索引可能不完整。"
                f"首个问题：{first.rel_path}（{first.code}）",
                "warn",
            )
        else:
            self.issue_banner.clear()
        self.refresh_data(preserve_selection=False)

