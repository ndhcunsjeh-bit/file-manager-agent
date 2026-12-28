"""智能检索页：自然语言 + 多维筛选 + 全文/语义检索 + 相关推荐 + 本地知识库问答。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from file_manager.app_context import AppContext
from file_manager.capabilities.disk import human_size
from file_manager.core.errors import AppError
from file_manager.core.schemas import WorkspaceRecord
from file_manager.ui.widgets import Badge, Banner, Card, SpinnerBar, make_button
from file_manager.ui.workers import FunctionWorker, start_worker

KIND_OPTIONS = (
    ("全部类型", ""),
    ("文档", "document"),
    ("表格", "spreadsheet"),
    ("演示", "slides"),
    ("PDF", "pdf"),
    ("图片", "image"),
    ("视频", "video"),
    ("音频", "audio"),
    ("压缩包", "archive"),
    ("文本", "text"),
    ("代码", "code"),
)
TIME_OPTIONS = (
    ("不限时间", ""),
    ("今天", "today"),
    ("最近 7 天", "7d"),
    ("最近 30 天", "30d"),
    ("上个月", "last_month"),
    ("今年", "this_year"),
)
SIZE_OPTIONS = (
    ("不限大小", ""),
    ("大于 100MB", "100m"),
    ("大于 1GB", "1g"),
    ("小于 1MB", "lt1m"),
)
FLAG_OPTIONS = (
    ("不限状态", ""),
    ("临时/缓存", "temp"),
    ("疑似损坏", "corrupt"),
    ("加密文件", "encrypted"),
    ("重复文件", "duplicate"),
    ("重复下载", "duplicate_download"),
    ("0 字节", "zero_byte"),
)


def _mtime_text(value: int | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromtimestamp(value / 1_000_000_000).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "—"


def _time_range(key: str) -> tuple[int | None, int | None]:
    now = datetime.now().astimezone()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if key == "today":
        return int(today.timestamp() * 1e9), None
    if key == "7d":
        return int((now.timestamp() - 7 * 86400) * 1e9), None
    if key == "30d":
        return int((now.timestamp() - 30 * 86400) * 1e9), None
    if key == "last_month":
        first = today.replace(day=1)
        previous = (first - timedelta(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return int(previous.timestamp() * 1e9), int(first.timestamp() * 1e9)
    if key == "this_year":
        start = today.replace(month=1, day=1)
        return int(start.timestamp() * 1e9), None
    return None, None


class SmartSearchPage(QWidget):
    roots_changed = Signal()

    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.caps = context.capabilities
        self.workspace: WorkspaceRecord | None = None
        self.results: list[dict] = []
        self._worker: FunctionWorker | None = None
        self._build_ui()

    # -- 构建 ---------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("智能检索")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "直接用一句话描述，例如“找一下上个月关于预算的表格”。可跨目录检索文件名、正文、PDF 文本层与图片 OCR 文字，"
            "并按类型、时间、大小、标签、状态多维筛选。"
        )
        subtitle.setObjectName("Subtitle")
        subtitle.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        self.index_badge = Badge("索引 0 条", "neutral")
        self.model_badge = Badge("模型未配置", "amber")
        header.addWidget(self.index_badge, 0, Qt.AlignTop)
        header.addWidget(self.model_badge, 0, Qt.AlignTop)
        root.addLayout(header)

        self.banner = Banner("", "info")
        root.addWidget(self.banner)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_search_tab(), "检索")
        self.tabs.addTab(self._build_kb_tab(), "知识库问答")
        root.addWidget(self.tabs, 1)

    def _build_search_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("用自然语言描述你要找的文件…（回车开始检索）")
        self.input.returnPressed.connect(self._search)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("混合（语义 + 关键词）", "hybrid")
        self.mode_combo.addItem("仅语义向量", "semantic")
        self.mode_combo.addItem("仅关键词", "keyword")
        self.search_button = make_button("检索", "PrimaryButton")
        self.search_button.clicked.connect(self._search)
        bar.addWidget(self.input, 1)
        bar.addWidget(self.mode_combo)
        bar.addWidget(self.search_button)
        layout.addLayout(bar)

        filters = QHBoxLayout()
        self.kind_combo = self._combo(KIND_OPTIONS, filters, "类型")
        self.time_combo = self._combo(TIME_OPTIONS, filters, "时间")
        self.size_combo = self._combo(SIZE_OPTIONS, filters, "大小")
        self.flag_combo = self._combo(FLAG_OPTIONS, filters, "状态")
        self.tag_combo = QComboBox()
        self.tag_combo.setMinimumWidth(140)
        self.tag_label = QLabel("标签")
        self.tag_label.setObjectName("Subtle")
        filters.addWidget(self.tag_label)
        filters.addWidget(self.tag_combo)
        filters.addStretch(1)
        self.root_button = make_button("管理索引目录", "GhostButton")
        self.root_button.clicked.connect(self._manage_roots)
        self.reindex_button = make_button("重建索引", "SecondaryButton")
        self.reindex_button.clicked.connect(self._reindex)
        filters.addWidget(self.root_button)
        filters.addWidget(self.reindex_button)
        layout.addLayout(filters)

        splitter = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["文件", "位置", "类型", "大小", "修改时间", "命中"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._show_detail)
        self.table.doubleClicked.connect(lambda *_: self._open_location())
        splitter.addWidget(self.table)

        self.detail_card = Card()
        self.detail_title = QLabel("选择一条结果查看详情")
        self.detail_title.setObjectName("SectionTitle")
        self.detail_title.setWordWrap(True)
        self.detail_body = QLabel("")
        self.detail_body.setObjectName("Subtle")
        self.detail_body.setWordWrap(True)
        self.detail_body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.tag_edit = QLineEdit()
        self.tag_edit.setPlaceholderText("标签用逗号分隔，回车保存")
        self.tag_edit.returnPressed.connect(self._save_tags)
        self.detail_card.body.addWidget(self.detail_title)
        self.detail_card.body.addWidget(self.detail_body)
        self.detail_card.body.addWidget(self.tag_edit)
        actions = QHBoxLayout()
        self.open_button = make_button("打开文件", "SecondaryButton")
        self.open_button.clicked.connect(self._open_file)
        self.reveal_button = make_button("打开所在位置", "SecondaryButton")
        self.reveal_button.clicked.connect(self._open_location)
        self.related_button = make_button("找相似/关联文件", "SecondaryButton")
        self.related_button.clicked.connect(self._show_related)
        self.extract_button = make_button("提取关键信息", "SecondaryButton")
        self.extract_button.clicked.connect(self._extract_key_info)
        for button in (self.open_button, self.reveal_button, self.related_button, self.extract_button):
            button.setEnabled(False)
            actions.addWidget(button)
        actions.addStretch(1)
        self.detail_card.body.addLayout(actions)
        self.progress = SpinnerBar()
        self.progress.setVisible(False)
        self.detail_card.body.addWidget(self.progress)
        splitter.addWidget(self.detail_card)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)
        return page

    def _build_kb_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)
        hint = QLabel(
            "把目录变成可问答的私有知识库：本地分块 + 向量召回，回答会标注引用文件。"
            "未配置模型时只做召回并展示原文片段，不会编造回答。"
        )
        hint.setObjectName("Subtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        bar = QHBoxLayout()
        self.kb_input = QLineEdit()
        self.kb_input.setPlaceholderText("例如：这学期的预算都花在哪些地方？")
        self.kb_input.returnPressed.connect(self._ask)
        self.ask_button = make_button("提问", "PrimaryButton")
        self.ask_button.clicked.connect(self._ask)
        self.build_kb_button = make_button("建立/更新知识库", "SecondaryButton")
        self.build_kb_button.clicked.connect(self._build_kb)
        self.report_button = make_button("生成本周报告", "SecondaryButton")
        self.report_button.clicked.connect(self._weekly_report)
        bar.addWidget(self.kb_input, 1)
        bar.addWidget(self.ask_button)
        bar.addWidget(self.build_kb_button)
        bar.addWidget(self.report_button)
        layout.addLayout(bar)
        self.kb_status = QLabel("")
        self.kb_status.setObjectName("Subtle")
        self.kb_status.setWordWrap(True)
        layout.addWidget(self.kb_status)
        self.kb_answer = QPlainTextEdit()
        self.kb_answer.setReadOnly(True)
        self.kb_answer.setPlaceholderText("回答会显示在这里，并列出引用来源。")
        layout.addWidget(self.kb_answer, 1)
        self.citation_list = QListWidget()
        self.citation_list.setMaximumHeight(150)
        self.citation_list.itemDoubleClicked.connect(self._open_citation)
        layout.addWidget(self.citation_list)
        self.kb_progress = SpinnerBar()
        self.kb_progress.setVisible(False)
        layout.addWidget(self.kb_progress)
        return page

    def _combo(self, options, layout, caption: str) -> QComboBox:
        label = QLabel(caption)
        label.setObjectName("Subtle")
        combo = QComboBox()
        for text, value in options:
            combo.addItem(text, value)
        combo.setMinimumWidth(120)
        combo.currentIndexChanged.connect(lambda *_: self._search())
        layout.addWidget(label)
        layout.addWidget(combo)
        return combo

    # -- 数据 ---------------------------------------------------------------
    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        self.refresh()

    def refresh(self) -> None:
        roots = self.caps.configured_roots()
        entries = self.caps.catalog_repo.count(roots[0] if roots else None)
        self.index_badge.setText("索引 " + str(entries) + " 条")
        self.index_badge.set_tone("brand" if entries else "neutral")
        status = self.caps.intel_status()
        if status.get("ready"):
            self.model_badge.setText("模型已就绪")
            self.model_badge.set_tone("success")
        else:
            self.model_badge.setText("模型未配置")
            self.model_badge.set_tone("amber")
        self.tag_combo.blockSignals(True)
        self.tag_combo.clear()
        self.tag_combo.addItem("不限标签", "")
        for item in self.caps.tag_facets()[:40]:
            self.tag_combo.addItem(item["tag"] + " (" + str(item["count"]) + ")", item["tag"])
        self.tag_combo.blockSignals(False)
        kb = self.caps.kb_status()
        self.kb_status.setText(
            "知识库：分块 " + str(kb.get("chunks", 0)) + " 个，向量 " + str(kb.get("embeddings", 0))
            + " 条；向量后端 " + str(((kb.get("backend") or {}).get("backend") or {}).get("name", "—"))
            + "；模型 " + ("已就绪" if (kb.get("intel") or {}).get("ready") else "未配置")
        )

    def _current_root(self) -> str | None:
        roots = self.caps.configured_roots()
        return roots[0] if roots else (self.workspace.root_path if self.workspace else None)

    def _filters(self) -> dict:
        kind = self.kind_combo.currentData()
        time_key = self.time_combo.currentData()
        size_key = self.size_combo.currentData()
        flag = self.flag_combo.currentData()
        tag = self.tag_combo.currentData()
        mtime_from, mtime_to = _time_range(time_key) if time_key else (None, None)
        min_size = {"100m": 100 * 1024 * 1024, "1g": 1024 * 1024 * 1024}.get(size_key)
        max_size = {"lt1m": 1024 * 1024}.get(size_key)
        return {
            "kinds": [kind] if kind else None,
            "flags": [flag] if flag else None,
            "tags": [tag] if tag else None,
            "mtime_from": mtime_from,
            "mtime_to": mtime_to,
            "min_size": min_size,
            "max_size": max_size,
        }

    # -- 动作 ---------------------------------------------------------------
    def _search(self) -> None:
        query = self.input.text().strip()
        if not query and not any(self._filters().values()):
            self.banner.set_message("请输入要查找的内容，或先用下方的类型/时间/状态筛选浏览。", "info")
            return
        filters = self._filters()
        root = self._current_root()
        mode = self.mode_combo.currentData()
        self._busy(True)

        def work(progress, cancel):
            del progress, cancel
            return self.caps.search(query, root=root, limit=50, mode=mode, **filters)

        start_worker(self, work, on_success=self._search_done, on_error=self._fail)

    def _search_done(self, payload) -> None:
        self._busy(False)
        self.results = payload.get("results") or []
        understanding = payload.get("query") or {}
        explains = understanding.get("explain") or []
        backend = ((payload.get("backend") or {}).get("backend") or {})
        note = (payload.get("backend") or {}).get("note") or ""
        self.banner.set_message(
            "命中 " + str(payload.get("total", 0)) + " 条，显示 " + str(len(self.results))
            + " 条；召回方式 " + str(payload.get("mode"))
            + ("；" + "；".join(explains) if explains else "")
            + ("；向量后端 " + str(backend.get("name")) + ("（远端）" if backend.get("remote") else "（本地离线）") if backend else "")
            + (("；" + note) if note and not backend.get("remote") else ""),
            "info",
        )
        self._fill_table()
        self.refresh()

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self.results))
        for row, item in enumerate(self.results):
            self.table.setItem(row, 0, QTableWidgetItem(str(item.get("name") or "")))
            self.table.setItem(row, 1, QTableWidgetItem(str(item.get("rel_path") or "")))
            self.table.setItem(row, 2, QTableWidgetItem(str(item.get("kind") or "")))
            self.table.setItem(row, 3, QTableWidgetItem(human_size(int(item.get("size_bytes") or 0))))
            self.table.setItem(row, 4, QTableWidgetItem(_mtime_text(item.get("mtime_ns"))))
            self.table.setItem(row, 5, QTableWidgetItem("、".join(item.get("matched_by") or []) + (" 标签:" + ",".join(item.get("tags") or []) if item.get("tags") else "")))

    def _selected(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.results):
            return None
        return self.results[row]

    def _show_detail(self) -> None:
        item = self._selected()
        if item is None:
            return
        self.detail_title.setText(str(item.get("name") or ""))
        body = [
            "位置：" + str(item.get("rel_path") or ""),
            "类型：" + str(item.get("kind") or "") + " · 扩展名 ." + str(item.get("extension") or ""),
            "大小：" + human_size(int(item.get("size_bytes") or 0)) + " · 修改时间：" + _mtime_text(item.get("mtime_ns")),
            "作者：" + str(item.get("author") or "—") + " · 年份：" + str(item.get("year") or "—"),
            "解析状态：" + str(item.get("parse_status") or "—") + ("（" + str(item.get("parse_error")) + "）" if item.get("parse_error") else ""),
            "标记：" + ("、".join(item.get("flags") or []) or "无"),
            "标签：" + ("、".join(item.get("tags") or []) or "无"),
        ]
        if item.get("snippet"):
            body.append("命中片段：" + str(item.get("snippet")))
        self.detail_body.setText("\n".join(body))
        self.tag_edit.setText(", ".join(item.get("tags") or []))
        for button in (self.open_button, self.reveal_button, self.related_button, self.extract_button):
            button.setEnabled(True)

    def _abs_path(self, item: dict) -> Path | None:
        root = item.get("root_path") or self._current_root()
        if not root:
            return None
        return Path(root) / str(item.get("rel_path") or "")

    def _open_file(self) -> None:
        item = self._selected()
        if item is None:
            return
        path = self._abs_path(item)
        if path is None or not path.exists():
            self.banner.set_message("文件已不在原位置。", "warn")
            return
        self.caps.open_file(path)

    def _open_location(self) -> None:
        item = self._selected()
        if item is None:
            return
        path = self._abs_path(item)
        if path is None:
            return
        self.caps.reveal(path)

    def _save_tags(self) -> None:
        item = self._selected()
        if item is None:
            return
        tags = [tag.strip() for tag in self.tag_edit.text().replace("，", ",").split(",") if tag.strip()]
        self.caps.set_tags(str(item.get("entry_id")), tags)
        self.banner.set_message("已保存 " + str(len(tags)) + " 个标签。", "success")
        self.refresh()
        self._search()

    def _show_related(self) -> None:
        item = self._selected()
        if item is None:
            return
        related = self.caps.related(str(item.get("entry_id")), limit=10)
        if not related:
            self.banner.set_message("没有找到相似或关联的文件。", "info")
            return
        lines = ["【" + str(entry["entry"].get("rel_path")) + "】 " + entry["reason"] for entry in related]
        QMessageBox.information(self, "相似/关联文件", "\n".join(lines))

    def _extract_key_info(self) -> None:
        item = self._selected()
        if item is None:
            return
        self._busy(True)

        def work(progress, cancel):
            del progress, cancel
            return self.caps.extract_key_info(str(item.get("entry_id")))

        start_worker(self, work, on_success=self._extract_done, on_error=self._fail)

    def _extract_done(self, payload) -> None:
        self._busy(False)
        if not payload.get("ok"):
            self.banner.set_message(str(payload.get("reason") or "提取失败"), "warn")
            QMessageBox.information(self, "关键信息", str(payload.get("reason") or "") + "\n\n本地兜底结果：\n" + str(payload.get("entities") or {}))
            return
        lines = [
            "类型：" + str(payload.get("doc_kind") or ""),
            "标题：" + str(payload.get("title") or ""),
            "摘要：" + str(payload.get("summary") or ""),
            "要点：" + "；".join(payload.get("key_points") or []),
            "相关方：" + "、".join(payload.get("parties") or []),
            "日期：" + "、".join(payload.get("dates") or []),
            "金额：" + "、".join(payload.get("amounts") or []),
            "截止：" + "、".join(payload.get("deadlines") or []),
            "风险：" + "；".join(payload.get("risks") or []),
            "标签：" + "、".join(payload.get("tags") or []),
            "缺失：" + "、".join(payload.get("missing") or []),
        ]
        QMessageBox.information(self, "关键信息提取", "\n".join(line for line in lines if line.split("：", 1)[-1]))
        self.refresh()

    def _manage_roots(self) -> None:
        roots = self.caps.configured_roots()
        choice = QMessageBox.question(
            self, "索引目录",
            "当前索引目录：\n" + ("\n".join(roots) if roots else "（无）") + "\n\n是否添加一个目录？",
            QMessageBox.Yes | QMessageBox.No,
        )
        if choice != QMessageBox.Yes:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择要索引的目录")
        if not folder:
            return
        try:
            self.caps.add_root(folder)
        except AppError as exc:
            self.banner.set_message(str(exc), "error")
            return
        self.banner.set_message("已添加索引目录，正在建立索引…", "info")
        self._reindex()

    def _reindex(self) -> None:
        self._busy(True)
        self.banner.set_message("正在建立目录索引（只读扫描，不会改动文件）…", "info")

        def work(progress, cancel):
            return self.caps.reindex(progress=lambda count, rel: progress("scan", str(count) + " " + rel),
                                     should_stop=cancel.is_set)

        start_worker(self, work, on_success=self._reindex_done, on_error=self._fail,
                     on_progress=lambda stage, detail, info: self.progress.setVisible(True))

    def _reindex_done(self, payload) -> None:
        self._busy(False)
        roots = payload.get("roots") or []
        total = sum(int(item.get("scanned") or 0) for item in roots)
        self.banner.set_message(
            "索引完成：扫描 " + str(total) + " 个文件，目录记录 " + str(payload.get("entries")) + " 条；"
            + "解析失败 " + str(sum(int(item.get("parse_failed") or 0) for item in roots)) + " 个。",
            "success",
        )
        self.refresh()

    # -- 知识库 -------------------------------------------------------------
    def _ask(self) -> None:
        question = self.kb_input.text().strip()
        if not question:
            return
        self.kb_progress.start()
        self.kb_answer.setPlainText("正在本地召回资料…")

        def work(progress, cancel):
            del progress, cancel
            return self.caps.kb_ask(question, root=self._current_root())

        start_worker(self, work, on_success=self._ask_done, on_error=self._kb_fail)

    def _ask_done(self, payload) -> None:
        self.kb_progress.stop()
        self.kb_answer.setPlainText(str(payload.get("answer") or "（没有回答）"))
        self.citation_list.clear()
        self._citations = payload.get("contexts") or []
        for item in self._citations[:12]:
            QListWidgetItem(
                str(item.get("rel_path") or "") + " · 相关度 " + str(item.get("score")),
                self.citation_list,
            )
        if payload.get("error"):
            self.banner.set_message(str(payload.get("error")), "warn")

    def _open_citation(self, item: QListWidgetItem) -> None:
        index = self.citation_list.row(item)
        if 0 <= index < len(getattr(self, "_citations", [])):
            data = self._citations[index]
            root = self._current_root()
            if root and data.get("rel_path"):
                self.caps.reveal(Path(root) / str(data["rel_path"]))

    def _build_kb(self) -> None:
        self.kb_progress.start()

        def work(progress, cancel):
            del cancel
            return self.caps.kb_build(self._current_root(), limit=300,
                                      progress=lambda count, rel: progress("kb", str(count) + " " + rel))

        start_worker(self, work, on_success=self._build_kb_done, on_error=self._kb_fail,
                     on_progress=lambda *_: None)

    def _build_kb_done(self, payload) -> None:
        self.kb_progress.stop()
        self.kb_answer.setPlainText(
            "知识库已更新：处理 " + str(payload.get("entries")) + " 个文件，生成 " + str(payload.get("chunks"))
            + " 个分块，向量化 " + str(payload.get("embedded")) + " 条（后端 " + str(payload.get("backend") or "本地离线") + "）。"
        )
        self.refresh()

    def _weekly_report(self) -> None:
        self.kb_progress.start()

        def work(progress, cancel):
            del progress, cancel
            return self.caps.weekly_report(self._current_root())

        start_worker(self, work, on_success=self._report_done, on_error=self._kb_fail)

    def _report_done(self, payload) -> None:
        self.kb_progress.stop()
        facts = payload.get("facts") or {}
        if not payload.get("ok"):
            self.kb_answer.setPlainText(
                str(payload.get("message") or payload.get("error") or "")
                + "\n\n本周统计事实：\n"
                + "最近 " + str(facts.get("range_days")) + " 天变更文件 " + str(facts.get("recent_file_count"))
                + " 个，共 " + human_size(int(facts.get("recent_total_bytes") or 0))
                + "\n重复组：" + str(facts.get("duplicate_groups"))
                + "\n索引条数：" + str(facts.get("indexed_entries"))
                + "\n类型分布：" + str(facts.get("kind_distribution"))
            )
            return
        report = payload.get("report") or {}
        lines = [str(report.get("title") or "本周文件报告")]
        for section in report.get("sections") or []:
            lines.append("\n## " + str(section.get("heading") or ""))
            lines.extend("- " + str(bullet) for bullet in section.get("bullets") or [])
        if report.get("next_actions"):
            lines.append("\n## 建议动作")
            lines.extend("- " + str(item) for item in report["next_actions"])
        self.kb_answer.setPlainText("\n".join(lines))

    # -- 公共 ---------------------------------------------------------------
    def _busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        self.search_button.setEnabled(not busy)
        self.reindex_button.setEnabled(not busy)

    def _fail(self, exc: Exception) -> None:
        self._busy(False)
        self.banner.set_message(str(exc), "error")

    def _kb_fail(self, exc: Exception) -> None:
        self.kb_progress.stop()
        self.banner.set_message(str(exc), "error")
