"""工具箱页：把能力层的“写操作”集中成可预览、可确认、可撤销的工具。

每个工具都遵循同一条安全约定：先出计划 → 用户勾选确认 → 执行 → 审计留痕；
清理与回滚都是移动到隔离目录或先建 pre-restore 快照，绝不永久删除。
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QStackedWidget,
    QDialog,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from file_manager.app_context import AppContext
from file_manager.capabilities.disk import human_size
from file_manager.core.errors import AppError
from file_manager.core.schemas import WorkspaceRecord
from file_manager.ui.widgets import Banner, SpinnerBar, make_button
from file_manager.ui.workers import FunctionWorker, start_worker

TOOLS = (
    ("空间分析", "占用最大的文件与文件夹、类型分布、磁盘剩余空间"),
    ("清理与去重", "临时/缓存/损坏文件、完全重复、重复下载：先出计划再确认"),
    ("相似图片", "感知哈希找出内容相近的图片，给出保留建议"),
    ("格式转换", "Word/Excel/PPT ↔ PDF、PDF → 文本、图片 → PDF 批量转换"),
    ("PDF 工具", "体检（损坏/加密）、剔除问题件后合并、按页拆分"),
    ("版本快照", "创建存档点、对比差异、文本级 diff、一键回滚"),
    ("标签与提取", "智能标签、规则标签、关键信息提取"),
    ("云同步", "本地目录 / WebDAV / 阿里云盘 / 百度网盘，增量 + 断点续传"),
    ("审计日志", "查询、导出与哈希链校验所有写操作记录"),
    ("系统信息", "系统、磁盘、内存、已安装程序与占用最高的进程"),
)


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


class ToolboxPage(QWidget):
    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.caps = context.capabilities
        self.workspace: WorkspaceRecord | None = None
        self._worker: FunctionWorker | None = None
        self._cleanup_plan: dict | None = None
        self._cleanup_moves: list[dict] = []
        self._cleanup_items: list[dict] = []
        self._snapshots: list[dict] = []
        self._cloud_targets: list[dict] = []
        self._last_undo_token: str | None = None
        self._convert_sources: list[str] = []
        self._pdf_sources: list[str] = []
        self._build_ui()

    # -- 骨架 ---------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        left = QVBoxLayout()
        left.setSpacing(6)
        title = QLabel("工具箱")
        title.setObjectName("PageTitle")
        left.addWidget(title)
        hint = QLabel("所有会改动文件的操作都先给计划，你确认后才执行；清理与回滚都可以撤销。")
        hint.setObjectName("Subtitle")
        hint.setWordWrap(True)
        left.addWidget(hint)
        self.tool_list = QListWidget()
        for name, description in TOOLS:
            item = QListWidgetItem(name)
            item.setToolTip(description)
            self.tool_list.addItem(item)
        self.tool_list.setCurrentRow(0)
        self.tool_list.currentRowChanged.connect(self._switch)
        left.addWidget(self.tool_list, 1)
        self.banner = Banner("", "info")
        left.addWidget(self.banner)
        self.progress = SpinnerBar()
        self.progress.setVisible(False)
        left.addWidget(self.progress)
        left_wrap = QWidget()
        left_wrap.setMaximumWidth(260)
        left_wrap.setLayout(left)
        root.addWidget(left_wrap)

        self.stack = QStackedWidget()
        self.panels = [
            self._panel_disk(),
            self._panel_cleanup(),
            self._panel_images(),
            self._panel_convert(),
            self._panel_pdf(),
            self._panel_snapshot(),
            self._panel_tags(),
            self._panel_cloud(),
            self._panel_audit(),
            self._panel_system(),
        ]
        for panel in self.panels:
            self.stack.addWidget(panel)
        root.addWidget(self.stack, 1)

    def _switch(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        loader = (
            self._load_disk, self._load_cleanup, self._load_images, self._load_convert,
            self._load_pdf, self._load_snapshot, self._load_tags, self._load_cloud,
            self._load_audit, self._load_system,
        )
        if 0 <= index < len(loader):
            loader[index]()

    def _page(self, title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        head = QLabel(title)
        head.setObjectName("PageTitle")
        sub = QLabel(subtitle)
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)
        layout.addWidget(head)
        layout.addWidget(sub)
        return page, layout

    def _output(self, layout: QVBoxLayout, height: int = 260) -> QPlainTextEdit:
        box = QPlainTextEdit()
        box.setReadOnly(True)
        box.setMinimumHeight(height)
        box.setPlaceholderText("结果会显示在这里。")
        layout.addWidget(box, 1)
        return box

    def _row(self, layout: QVBoxLayout, *widgets) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        for widget in widgets:
            row.addWidget(widget)
        row.addStretch(1)
        layout.addLayout(row)
        return row

    def _run(self, fn, on_done, *, busy_widgets=()) -> None:
        for widget in busy_widgets:
            widget.setEnabled(False)
        self.progress.start()

        def work(progress, cancel):
            del progress, cancel
            return fn()

        start_worker(self, work, on_success=lambda payload: self._finish(on_done, payload, busy_widgets),
                     on_error=lambda exc: self._error(exc, busy_widgets))

    def _finish(self, on_done, payload, busy_widgets) -> None:
        self.progress.stop()
        for widget in busy_widgets:
            widget.setEnabled(True)
        on_done(payload)

    def _error(self, exc: Exception, busy_widgets) -> None:
        self.progress.stop()
        for widget in busy_widgets:
            widget.setEnabled(True)
        message = str(exc)
        if isinstance(exc, AppError):
            message = exc.message if hasattr(exc, "message") else str(exc)
        self.banner.set_message(message, "error")

    def _root(self) -> str:
        """当前默认目录：索引目录 → 工作区 → 用户主目录。绝不隐式弹出选择框。"""
        roots = self.caps.configured_roots()
        if roots:
            return roots[0]
        if self.workspace is not None:
            return self.workspace.root_path
        return str(Path.home())

    def _ask_root(self) -> str:
        folder = QFileDialog.getExistingDirectory(self, "选择目录")
        return folder or self._root()

    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        self.refresh()

    def refresh(self) -> None:
        self._switch(self.tool_list.currentRow())

    # -- 空间分析 -----------------------------------------------------------
    def _panel_disk(self) -> QWidget:
        page, layout = self._page("空间分析", "扫描目录，列出最占空间的文件与文件夹、类型分布与磁盘剩余空间。只读，不改动任何文件。")
        self.disk_root = QLineEdit()
        self.disk_root.setPlaceholderText("留空表示使用当前索引目录")
        pick = make_button("选择目录…", "SecondaryButton")
        pick.clicked.connect(lambda: self.disk_root.setText(self._ask_root()))
        self.disk_button = make_button("开始分析", "PrimaryButton")
        self.disk_button.clicked.connect(self._load_disk_run)
        self._row(layout, QLabel("目录"), self.disk_root, pick, self.disk_button)
        self.disk_out = self._output(layout)
        return page

    def _load_disk(self) -> None:
        if not self.disk_root.text().strip():
            roots = self.caps.configured_roots()
            if roots:
                self.disk_root.setText(roots[0])
            elif self.workspace is not None:
                self.disk_root.setText(self.workspace.root_path)

    def _load_disk_run(self) -> None:
        root = self.disk_root.text().strip() or self._root()

        def done(payload):
            lines = [
                "目录：" + str(payload.get("root")),
                "文件数：" + str(payload.get("file_count")) + " · 总大小：" + human_size(int(payload.get("total_bytes") or 0)),
                "空目录：" + str(payload.get("empty_dirs")) + " · 耗时：" + str(payload.get("duration_ms")) + " ms",
                "",
                "== 最大的文件 ==",
            ]
            for item in payload.get("largest_files") or []:
                lines.append("  " + human_size(int(item.get("size_bytes") or 0)).rjust(10) + "  " + str(item.get("path")))
            lines.append("")
            lines.append("== 最占空间的文件夹 ==")
            for item in payload.get("largest_folders") or []:
                lines.append("  " + human_size(int(item.get("total_bytes") or 0)).rjust(10) + "  " + str(item.get("path"))
                             + "（" + str(item.get("file_count")) + " 个文件）")
            lines.append("")
            lines.append("== 类型分布 ==")
            for kind, value in (payload.get("by_kind") or {}).items():
                lines.append("  " + str(kind).ljust(12) + str(value.get("count")) + " 个 · " + human_size(int(value.get("bytes") or 0)))
            free = payload.get("free_space") or {}
            if free:
                lines.append("")
                lines.append("磁盘剩余：" + str(free.get("free_text")) + "（" + str(free.get("mount")) + "）")
            if payload.get("errors"):
                lines.append("")
                lines.append("无法读取：" + "；".join(payload["errors"][:10]))
            self.disk_out.setPlainText("\n".join(lines))

        self._run(lambda: {**self.caps.disk_report(root), "free_space": self.caps.free_space(root)}, done, busy_widgets=(self.disk_button,))

    # -- 清理与去重 ---------------------------------------------------------
    def _panel_cleanup(self) -> QWidget:
        page, layout = self._page(
            "清理与去重",
            "先扫描候选（临时/缓存/损坏/0 字节、完全重复副本、重复下载），生成计划后由你勾选确认；"
            "执行是移动到隔离目录，可一键撤销，不会永久删除。",
        )
        self._row(
            layout,
            self._mk("扫描候选", "PrimaryButton", self._scan_cleanup),
            self._mk("生成计划", "SecondaryButton", self._plan_cleanup),
            self._mk("执行选中项", "SecondaryButton", self._apply_cleanup),
            self._mk("撤销上次清理", "GhostButton", self._undo_cleanup),
        )
        self.cleanup_table = QTableWidget(0, 5)
        self.cleanup_table.setHorizontalHeaderLabels(["选择", "文件", "类型", "大小", "原因与风险"])
        self.cleanup_table.verticalHeader().setVisible(False)
        self.cleanup_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.cleanup_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.cleanup_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        layout.addWidget(self.cleanup_table, 1)
        self.cleanup_summary = QLabel("尚未扫描")
        self.cleanup_summary.setObjectName("Subtle")
        self.cleanup_summary.setWordWrap(True)
        layout.addWidget(self.cleanup_summary)
        return page

    def _mk(self, text: str, role: str, slot) -> QWidget:
        button = make_button(text, role)
        button.clicked.connect(slot)
        return button

    def _load_cleanup(self) -> None:
        return

    def _scan_cleanup(self) -> None:
        root = self._root()

        def collect():
            junk = self.caps.junk_candidates(root, limit=300)
            duplicates: list[dict] = []
            for group in self.caps.duplicate_groups(root, limit=60):
                keep = group.get("keep") or {}
                for item in group.get("files") or []:
                    if item.get("id") == keep.get("id"):
                        continue
                    duplicates.append({
                        "entry_id": item.get("id"), "root_path": item.get("root_path"),
                        "rel_path": item.get("rel_path"), "abs_path": str(Path(item.get("root_path")) / item.get("rel_path")),
                        "size_bytes": item.get("size_bytes"), "flags": ["duplicate"],
                        "reason": "与 " + str(keep.get("rel_path")) + " 内容完全相同（SHA-256 一致）", "risk": "medium",
                    })
            downloads: list[dict] = []
            for group in self.caps.duplicate_downloads(root):
                for item in group.get("candidates") or []:
                    downloads.append({
                        "entry_id": item.get("id"), "root_path": item.get("root_path"),
                        "rel_path": item.get("rel_path"), "abs_path": str(Path(item.get("root_path")) / item.get("rel_path")),
                        "size_bytes": item.get("size_bytes"), "flags": ["duplicate_download"],
                        "reason": "重复下载副本（同目录同名，仅带 (1)/副本 后缀）", "risk": "low",
                    })
            return {"junk": junk, "duplicates": duplicates, "downloads": downloads}

        def done(payload):
            self._cleanup_items = payload["junk"] + payload["duplicates"] + payload["downloads"]
            seen = set()
            unique = []
            for item in self._cleanup_items:
                key = item.get("abs_path") or item.get("rel_path")
                if key in seen:
                    continue
                seen.add(key)
                unique.append(item)
            self._cleanup_items = unique
            self.cleanup_table.setRowCount(len(unique))
            total = 0
            for row, item in enumerate(unique):
                check = QTableWidgetItem()
                check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                check.setCheckState(Qt.Checked if "corrupt" not in (item.get("flags") or []) else Qt.Unchecked)
                self.cleanup_table.setItem(row, 0, check)
                self.cleanup_table.setItem(row, 1, QTableWidgetItem(str(item.get("rel_path"))))
                self.cleanup_table.setItem(row, 2, QTableWidgetItem("、".join(item.get("flags") or [])))
                self.cleanup_table.setItem(row, 3, QTableWidgetItem(human_size(int(item.get("size_bytes") or 0))))
                self.cleanup_table.setItem(row, 4, QTableWidgetItem(str(item.get("reason")) + "（风险：" + str(item.get("risk")) + "）"))
                total += int(item.get("size_bytes") or 0)
            self.cleanup_summary.setText(
                "共 " + str(len(unique)) + " 个候选，合计 " + human_size(total)
                + "。勾选后点“生成计划”预览目标位置，再点“执行选中项”。"
            )
            self.banner.set_message("扫描完成，未改动任何文件。", "success")

        self._run(collect, done)

    def _plan_cleanup(self) -> None:
        selected = self._checked_items()
        if not selected:
            self.banner.set_message("请先在列表里勾选要处理的文件。", "warn")
            return
        plan = self.caps.plan_cleanup(selected, root=self._root(), batch_label="toolbox")
        self._cleanup_plan = plan
        lines = ["计划把 " + str(plan.get("planned")) + " 个文件移动到隔离目录：" + str(plan.get("quarantine_root")),
                 "可回收空间：" + str(plan.get("reclaimable_text")), ""]
        for action in (plan.get("actions") or [])[:80]:
            lines.append("  " + str(action.get("rel_path")) + "  →  " + str(action.get("target_path") or action.get("reason")))
        self.cleanup_summary.setText("\n".join(lines))
        self.banner.set_message("计划已生成；确认后点“执行选中项”。", "info")

    def _checked_items(self) -> list[dict]:
        out = []
        for row in range(self.cleanup_table.rowCount()):
            item = self.cleanup_table.item(row, 0)
            if item is not None and item.checkState() == Qt.Checked and row < len(self._cleanup_items):
                out.append(self._cleanup_items[row])
        return out

    def _apply_cleanup(self) -> None:
        if self._cleanup_plan is None:
            self._plan_cleanup()
        if self._cleanup_plan is None:
            return
        confirm = QMessageBox.question(
            self, "确认清理",
            "将把 " + str(self._cleanup_plan.get("planned")) + " 个文件移动到隔离目录（可撤销，不删除内容）。是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return
        outcome = self.caps.apply_cleanup(self._cleanup_plan, root=self._root())
        self._cleanup_moves = outcome.get("moves") or []
        self._last_undo_token = outcome.get("undo_token")
        self.banner.set_message(
            "已清理 " + str(outcome.get("executed")) + " 项，失败 " + str(len(outcome.get("failed") or []))
            + " 项，可回收 " + human_size(int(outcome.get("reclaimable_bytes") or 0)) + "。可随时撤销。",
            "success",
        )
        self._cleanup_plan = None
        self._scan_cleanup()

    def _undo_cleanup(self) -> None:
        token = getattr(self, "_last_undo_token", None)
        moves = self._cleanup_moves
        if token:
            stored = self.caps.load_undo(token)
            if stored:
                moves = stored.get("moves") or moves
        if not moves:
            self.banner.set_message("本次会话没有可撤销的清理记录。", "warn")
            return
        outcome = self.caps.undo_cleanup(moves)
        self.banner.set_message(
            "已撤销 " + str(outcome.get("restored")) + " 项；未完成 " + str(len(outcome.get("failed") or [])) + " 项（原位置被占用时不会覆盖）。",
            "info",
        )
        self._cleanup_moves = []

    # -- 相似图片 -----------------------------------------------------------
    def _panel_images(self) -> QWidget:
        page, layout = self._page(
            "相似图片",
            "用感知哈希（dHash/aHash）找出内容相近但分辨率或格式不同的图片；只给出保留建议，是否隔离由你决定。",
        )
        self.image_threshold = QComboBox()
        for text, value in (("严格（距离 ≤ 4）", 4), ("标准（距离 ≤ 8）", 8), ("宽松（距离 ≤ 14）", 14)):
            self.image_threshold.addItem(text, value)
        self.image_threshold.setCurrentIndex(1)
        self._row(layout, QLabel("相似度"), self.image_threshold,
                  self._mk("扫描图片", "PrimaryButton", self._scan_images))
        self.image_out = self._output(layout)
        return page

    def _load_images(self) -> None:
        return

    def _scan_images(self) -> None:
        root = self._root()
        threshold = int(self.image_threshold.currentData())

        def work():
            scan = self.caps.scan_images(root)
            return {"scan": scan, "groups": self.caps.similar_images(root, threshold=threshold)}

        def done(payload):
            scan = payload["scan"]
            lines = [
                "图片候选 " + str(scan.get("candidates")) + " 张；本次新计算指纹 " + str(scan.get("hashed"))
                + " 张，已存在 " + str(scan.get("already_indexed")) + " 张，无法读取 " + str(scan.get("failed")) + " 张。",
                "相似组：" + str(len(payload["groups"])),
                "",
            ]
            for index, group in enumerate(payload["groups"], start=1):
                lines.append("组 " + str(index) + "（最大距离 " + str(group.get("distance")) + "）保留：" + str(group.get("keep_id")))
                lines.append("  保留理由：" + str(group.get("keep_reason")))
                for item in group.get("files") or []:
                    mark = "★保留 " if item.get("entry_id") == group.get("keep_id") else "      "
                    lines.append("  " + mark + str(item.get("rel_path")) + "  " + human_size(int(item.get("size_bytes") or 0)))
                lines.append("")
            self.image_out.setPlainText("\n".join(lines))
            self.banner.set_message("相似图片扫描完成（只读）。", "success")

        self._run(work, done)

    # -- 格式转换 -----------------------------------------------------------
    def _panel_convert(self) -> QWidget:
        page, layout = self._page(
            "格式转换",
            "批量转换 Word/Excel/PPT 与 PDF、PDF → 文本/Word、图片 → PDF。优先使用本机 LibreOffice，"
            "其次是 Microsoft Office，最后是纯本地兜底；没有可用引擎时会如实说明。",
        )
        self.convert_target = QComboBox()
        for value in ("pdf", "docx", "txt", "md", "csv", "html", "png"):
            self.convert_target.addItem(value.upper(), value)
        self.convert_out = QLineEdit()
        self.convert_out.setPlaceholderText("输出目录（留空则用 源目录/converted）")
        self._row(layout, QLabel("目标格式"), self.convert_target, QLabel("输出目录"), self.convert_out)
        self._row(
            layout,
            self._mk("选择文件…", "SecondaryButton", self._pick_convert_files),
            self._mk("选择整个目录…", "SecondaryButton", self._pick_convert_dir),
            self._mk("开始转换", "PrimaryButton", self._run_convert),
            self._mk("检测可用引擎", "GhostButton", self._show_engines),
        )
        self.convert_files = QLabel("尚未选择文件")
        self.convert_files.setObjectName("Subtle")
        self.convert_files.setWordWrap(True)
        layout.addWidget(self.convert_files)
        self.convert_out_box = self._output(layout)
        return page

    def _load_convert(self) -> None:
        return

    def _pick_convert_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "选择要转换的文件")
        if files:
            self._convert_sources = list(files)
            self.convert_files.setText("已选 " + str(len(files)) + " 个文件：" + "、".join(Path(item).name for item in files[:8]) + ("…" if len(files) > 8 else ""))

    def _pick_convert_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择目录（转换其中所有可转换文件）")
        if not folder:
            return
        exts = {"doc", "docx", "ppt", "pptx", "xls", "xlsx", "odt", "odp", "rtf", "pdf", "html", "htm", "png", "jpg", "jpeg"}
        found = [str(path) for path in sorted(Path(folder).rglob("*")) if path.is_file() and path.suffix.lstrip(".").lower() in exts]
        self._convert_sources = found[:300]
        self.convert_files.setText("目录 " + folder + " 中找到 " + str(len(found)) + " 个可转换文件（最多处理 300 个）")

    def _show_engines(self) -> None:
        self.convert_out_box.setPlainText(_dump(self.caps.convert_engines()))

    def _run_convert(self) -> None:
        if not self._convert_sources:
            self.banner.set_message("请先选择文件或目录。", "warn")
            return
        target = self.convert_target.currentData()
        out_dir = self.convert_out.text().strip() or None

        def done(payload):
            lines = [
                "目标格式：" + str(payload.get("target_format")),
                "成功 " + str(payload.get("ok")) + " 个，失败 " + str(payload.get("failed")) + " 个",
                "使用引擎：" + "、".join(payload.get("engines") or []) or "无",
                "",
            ]
            for item in payload.get("results") or []:
                mark = "✓" if item.get("ok") else "✗"
                lines.append(mark + " " + str(Path(item.get("source") or "").name) + " → " + str(item.get("output") or item.get("error")))
                if item.get("warning"):
                    lines.append("    提示：" + str(item["warning"]))
            self.convert_out_box.setPlainText("\n".join(lines))
            self.banner.set_message("转换结束。", "success" if payload.get("failed") == 0 else "warn")

        self._run(lambda: self.caps.convert(self._convert_sources, out_dir, target), done)

    # -- PDF 工具 -----------------------------------------------------------
    def _panel_pdf(self) -> QWidget:
        page, layout = self._page(
            "PDF 工具",
            "批量体检（损坏、加密、无文本层），剔除问题件后合并，或按页拆分。合并不会覆盖已存在的目标文件。",
        )
        self._row(
            layout,
            self._mk("选择 PDF…", "SecondaryButton", self._pick_pdfs),
            self._mk("体检", "PrimaryButton", self._pdf_health),
            self._mk("合并有效件…", "SecondaryButton", self._pdf_merge),
            self._mk("按页拆分…", "SecondaryButton", self._pdf_split),
        )
        self.pdf_files = QLabel("尚未选择 PDF")
        self.pdf_files.setObjectName("Subtle")
        self.pdf_files.setWordWrap(True)
        layout.addWidget(self.pdf_files)
        self.pdf_out = self._output(layout)
        return page

    def _load_pdf(self) -> None:
        return

    def _pick_pdfs(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "选择 PDF 文件", "", "PDF 文件 (*.pdf)")
        if files:
            self._pdf_sources = list(files)
            self.pdf_files.setText("已选 " + str(len(files)) + " 个 PDF")

    def _pdf_health(self) -> None:
        if not self._pdf_sources:
            self.banner.set_message("请先选择 PDF。", "warn")
            return

        def done(payload):
            lines = [
                "共 " + str(payload.get("total")) + " 个；有效 " + str(len(payload.get("valid") or []))
                + "，加密 " + str(len(payload.get("encrypted") or [])) + "，损坏 " + str(len(payload.get("corrupt") or [])),
                "",
            ]
            for item in payload.get("results") or []:
                mark = "✓" if item.get("ok") else ("🔒" if item.get("encrypted") else "✗")
                lines.append(mark + " " + str(item.get("name")) + "  " + str(item.get("pages")) + " 页  "
                             + human_size(int(item.get("size_bytes") or 0)) + "  " + str(item.get("error") or ""))
            self.pdf_out.setPlainText("\n".join(lines))

        self._run(lambda: self.caps.pdf_health(self._pdf_sources), done)

    def _pdf_merge(self) -> None:
        if len(self._pdf_sources) < 2:
            self.banner.set_message("合并至少需要 2 个 PDF。", "warn")
            return
        target, _ = QFileDialog.getSaveFileName(self, "合并后的 PDF", "merged.pdf", "PDF 文件 (*.pdf)")
        if not target:
            return

        def done(payload):
            if payload.get("ok"):
                self.pdf_out.setPlainText("已合并 " + str(payload.get("merged")) + " 个文件到\n" + str(payload.get("output"))
                                          + "\n共 " + str(payload.get("pages")) + " 页；跳过 " + str(len(payload.get("skipped") or [])) + " 个问题件。")
                self.banner.set_message("合并完成。", "success")
            else:
                self.pdf_out.setPlainText(_dump(payload))
                self.banner.set_message("合并失败：" + str(payload.get("error")), "error")

        self._run(lambda: self.caps.pdf_merge(self._pdf_sources, target), done)

    def _pdf_split(self) -> None:
        if not self._pdf_sources:
            self.banner.set_message("请先选择 PDF。", "warn")
            return
        source = self._pdf_sources[0]
        out_dir = QFileDialog.getExistingDirectory(self, "选择拆分输出目录")
        if not out_dir:
            return

        def done(payload):
            self.pdf_out.setPlainText("拆分完成，输出 " + str(len(payload.get("outputs") or [])) + " 个文件：\n"
                                      + "\n".join(payload.get("outputs") or []) if payload.get("ok")
                                      else "拆分失败：" + str(payload.get("error")))

        self._run(lambda: self.caps.pdf_split(source, out_dir), done)

    # -- 版本快照 -----------------------------------------------------------
    def _panel_snapshot(self) -> QWidget:
        page, layout = self._page(
            "版本快照",
            "内容寻址存储：同一份内容只存一次，快照之间自动增量。回滚前会自动创建一个 pre-restore 存档点，"
            "被覆盖的当前版本不会丢失；“删除多余文件”只会移到隔离目录。",
        )
        self.snapshot_root = QLineEdit()
        self.snapshot_root.setPlaceholderText("留空表示当前索引目录")
        self.snapshot_label = QLineEdit()
        self.snapshot_label.setPlaceholderText("存档点备注（例如：改预算表之前）")
        self._row(layout, QLabel("目录"), self.snapshot_root)
        self._row(layout, QLabel("备注"), self.snapshot_label,
                  self._mk("创建快照", "PrimaryButton", self._create_snapshot),
                  self._mk("刷新列表", "GhostButton", self._load_snapshot))
        self.snapshot_list = QListWidget()
        self.snapshot_list.setMaximumHeight(150)
        layout.addWidget(self.snapshot_list)
        self._row(layout,
                  self._mk("对比上一个快照", "SecondaryButton", self._diff_snapshot),
                  self._mk("查看文本差异", "SecondaryButton", self._text_diff),
                  self._mk("回滚到该快照…", "SecondaryButton", self._restore_snapshot),
                  self._mk("删除该快照", "GhostButton", self._delete_snapshot))
        self.snapshot_out = self._output(layout, 200)
        return page

    def _load_snapshot(self) -> None:
        root = self.snapshot_root.text().strip() or self._root()
        self.snapshot_root.setText(root)
        items = self.caps.list_snapshots(root)
        self.snapshot_list.clear()
        self._snapshots = items
        for item in items:
            QListWidgetItem(
                str(item.get("created_at"))[:19].replace("T", " ") + "  " + str(item.get("label") or "")
                + "  ·  " + str(item.get("file_count")) + " 个文件  ·  实际占用 " + str(item.get("stored_text"))
                + "  ·  " + str(item.get("kind")),
                self.snapshot_list,
            )
        stats = self.caps.snapshot_stats()
        self.snapshot_out.setPlainText(
            "快照总数 " + str(stats.get("snapshots")) + "；去重后内容块 " + str(stats.get("blobs"))
            + " 个，占用 " + str(stats.get("blob_bytes_text")) + "\n存储位置：" + str(stats.get("store_root"))
        )

    def _selected_snapshot(self) -> dict | None:
        row = self.snapshot_list.currentRow()
        if row < 0 or row >= len(getattr(self, "_snapshots", [])):
            return None
        return self._snapshots[row]

    def _create_snapshot(self) -> None:
        root = self.snapshot_root.text().strip() or self._root()
        if not Path(root).exists():
            self.banner.set_message("目录不存在：" + root, "error")
            return

        def done(payload):
            self.banner.set_message(
                "快照已创建：" + str(payload.get("file_count")) + " 个文件，逻辑大小 " + str(payload.get("total_text"))
                + "，实际新增存储 " + str(payload.get("stored_text")) + "。",
                "success",
            )
            self._load_snapshot()

        self._run(lambda: self.caps.create_snapshot(root, label=self.snapshot_label.text().strip() or "手动快照", note=self.snapshot_label.text().strip()), done)

    def _diff_snapshot(self) -> None:
        item = self._selected_snapshot()
        if item is None or len(getattr(self, "_snapshots", [])) < 2:
            self.banner.set_message("请选中一个快照（需要至少两个快照才能对比）。", "warn")
            return
        index = self._snapshots.index(item)
        other = self._snapshots[min(index + 1, len(self._snapshots) - 1)]
        if other["id"] == item["id"]:
            self.banner.set_message("没有更早的快照可以对比。", "warn")
            return

        def done(payload):
            counts = payload.get("counts") or {}
            lines = [
                "对比：" + str(other.get("label")) + " → " + str(item.get("label")),
                "新增 " + str(counts.get("added")) + " · 删除 " + str(counts.get("removed")) + " · 修改 " + str(counts.get("modified")),
                "",
            ]
            for key, caption in (("added", "新增"), ("removed", "删除"), ("modified", "修改")):
                for entry in (payload.get(key) or [])[:50]:
                    path = entry.get("rel_path") if key != "modified" else entry.get("rel_path")
                    lines.append(caption + "  " + str(path))
            self.snapshot_out.setPlainText("\n".join(lines))

        self._run(lambda: self.caps.diff_snapshots(other["id"], item["id"]), done)

    def _text_diff(self) -> None:
        item = self._selected_snapshot()
        if item is None:
            self.banner.set_message("请先选中一个快照。", "warn")
            return
        rel, ok = self._ask_text("要查看哪个文件的历史差异？", "输入快照内的相对路径，例如 课程/预算说明.md")
        if not ok or not rel:
            return
        payload = self.caps.diff_text(item["id"], rel, root=self.snapshot_root.text().strip() or None)
        if not payload.get("ok"):
            self.snapshot_out.setPlainText("无法比较：" + str(payload.get("error")))
            return
        if payload.get("identical"):
            self.snapshot_out.setPlainText("当前内容与该快照完全一致，没有差异。")
            return
        self.snapshot_out.setPlainText("\n".join(payload.get("lines") or []) or "（没有可显示的文本差异，可能是二进制文件）")

    def _ask_text(self, title: str, label: str) -> tuple[str, bool]:
        from PySide6.QtWidgets import QInputDialog

        return QInputDialog.getText(self, title, label)

    def _restore_snapshot(self) -> None:
        item = self._selected_snapshot()
        if item is None:
            self.banner.set_message("请先选中一个快照。", "warn")
            return
        root = self.snapshot_root.text().strip() or self._root()
        plan = self.caps.plan_restore(item["id"])
        counts = plan.get("counts") or {}
        confirm = QMessageBox.question(
            self, "确认回滚",
            "将回滚到快照「" + str(item.get("label")) + "」（" + str(item.get("created_at"))[:19].replace("T", " ") + "）：\n"
            + "恢复缺失 " + str(counts.get("restore")) + " 个\n覆盖已修改 " + str(counts.get("overwrite")) + " 个\n"
            + "跳过一致 " + str(counts.get("skipped")) + " 个\n\n"
            + "系统会先自动创建一个 pre-restore 存档点，覆盖前不会丢失当前内容。是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return

        def done(payload):
            self.banner.set_message(
                "回滚完成：执行 " + str(payload.get("executed")) + " 项，跳过 " + str(payload.get("skipped"))
                + " 项，失败 " + str(len(payload.get("failed") or [])) + " 项；保护快照 " + str(payload.get("guard_snapshot_id")) + "。",
                "success" if not payload.get("failed") else "warn",
            )
            self.snapshot_out.setPlainText(_dump(payload))
            self._load_snapshot()

        self._run(lambda: self.caps.apply_restore(item["id"], root=root), done)

    def _delete_snapshot(self) -> None:
        item = self._selected_snapshot()
        if item is None:
            return
        confirm = QMessageBox.question(self, "删除快照", "删除后该存档点不可恢复（其它快照共用的内容不会被删）。是否继续？",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if confirm != QMessageBox.Yes:
            return
        payload = self.caps.delete_snapshot(item["id"])
        self.banner.set_message("已删除快照，释放 " + str(payload.get("freed_text")) + "。", "info")
        self._load_snapshot()

    # -- 标签与提取 ---------------------------------------------------------
    def _panel_tags(self) -> QWidget:
        page, layout = self._page(
            "标签与关键信息",
            "智能标签由已配置的模型生成（离线时退化为按类型/目录/年份/状态的规则标签）；"
            "关键信息提取会给出条款、日期、金额、风险与缺失项，并把标签写回索引供检索使用。",
        )
        self.tag_limit = QComboBox()
        for value in (20, 50, 100, 200):
            self.tag_limit.addItem("最多 " + str(value) + " 个文件", value)
        self.tag_limit.setCurrentIndex(1)
        self._row(layout, QLabel("范围"), self.tag_limit,
                  self._mk("智能打标签", "PrimaryButton", self._auto_tag),
                  self._mk("离线规则标签", "SecondaryButton", self._rule_tags),
                  self._mk("提取关键信息", "SecondaryButton", self._extract_batch))
        self.tag_out = self._output(layout)
        return page

    def _load_tags(self) -> None:
        facets = self.caps.tag_facets()
        self.tag_out.setPlainText("当前标签（点击“智能打标签”可自动扩充）：\n"
                                  + ("\n".join("  " + str(item["tag"]) + " × " + str(item["count"]) for item in facets[:60]) or "  （无）"))

    def _auto_tag(self) -> None:
        limit = int(self.tag_limit.currentData())

        def done(payload):
            if not payload.get("ok"):
                self.tag_out.setPlainText(str(payload.get("reason") or "") + "\n\n已改用离线规则标签：\n" + _dump(payload.get("heuristic") or {}))
                self.banner.set_message(str(payload.get("reason") or "模型未配置"), "warn")
                return
            lines = ["已为 " + str(payload.get("tagged")) + " 个文件生成标签；高频标签：" + "、".join(payload.get("global_tags") or [])]
            for item in payload.get("items") or []:
                lines.append("  " + str(item.get("id")) + " → " + "、".join(item.get("tags") or [])
                             + ("（" + str(item.get("evidence")) + "）" if item.get("evidence") else ""))
            self.tag_out.setPlainText("\n".join(lines))
            self.banner.set_message("智能标签完成。", "success")

        self._run(lambda: self.caps.auto_tag(root=self._root(), limit=limit), done)

    def _rule_tags(self) -> None:
        entries = self.caps.catalog_repo.query(root_path=self._root(), limit=int(self.tag_limit.currentData()))
        payload = self.caps.heuristic_tags([entry.id for entry in entries])
        self.tag_out.setPlainText("已按规则为 " + str(len(payload)) + " 个文件打标签：\n"
                                  + "\n".join("  " + str(key) + " → " + "、".join(value) for key, value in list(payload.items())[:80]))
        self._load_tags()

    def _extract_batch(self) -> None:
        entries = self.caps.catalog_repo.query(root_path=self._root(), limit=min(int(self.tag_limit.currentData()), 30))
        if not entries:
            self.banner.set_message("当前目录还没有索引，请先在“智能检索”页重建索引。", "warn")
            return

        def work():
            return [self.caps.extract_key_info(entry.id) for entry in entries]

        def done(payload):
            lines = []
            for item in payload:
                source = item.get("source") or {}
                lines.append("■ " + str(source.get("name")))
                if not item.get("ok"):
                    lines.append("  " + str(item.get("reason") or "") + "；本地抽取：" + _dump(item.get("entities") or {}))
                    continue
                lines.append("  类型：" + str(item.get("doc_kind")) + " · 摘要：" + str(item.get("summary")))
                if item.get("key_points"):
                    lines.append("  要点：" + "；".join(str(point) for point in item["key_points"]))
                for key, caption in (("dates", "日期"), ("amounts", "金额"), ("deadlines", "截止"), ("risks", "风险")):
                    if item.get(key):
                        lines.append("  " + caption + "：" + "、".join(str(value) for value in item[key]))
                lines.append("")
            self.tag_out.setPlainText("\n".join(lines))

        self._run(work, done)

    # -- 云同步 -------------------------------------------------------------
    def _panel_cloud(self) -> QWidget:
        page, layout = self._page(
            "云同步",
            "整理完成后可自动同步到本地目录/NAS、WebDAV（坚果云、Nextcloud）、阿里云盘或百度网盘。"
            "增量：内容哈希未变直接跳过；断点续传：失败后从已上传字节继续。密钥只存 Windows 凭据管理器。",
        )
        self.cloud_list = QListWidget()
        self.cloud_list.setMaximumHeight(130)
        layout.addWidget(self.cloud_list)
        self._row(layout,
                  self._mk("添加同步目标…", "PrimaryButton", self._add_cloud_target),
                  self._mk("测试连接", "SecondaryButton", self._test_cloud),
                  self._mk("查看计划", "SecondaryButton", self._plan_cloud),
                  self._mk("开始同步", "SecondaryButton", self._run_cloud),
                  self._mk("删除目标", "GhostButton", self._remove_cloud))
        self.cloud_out = self._output(layout, 220)
        return page

    def _load_cloud(self) -> None:
        self._cloud_targets = self.caps.cloud_targets()
        self.cloud_list.clear()
        for item in self._cloud_targets:
            QListWidgetItem(
                str(item.get("label")) + "  [" + str(item.get("provider")) + "]  "
                + str(item.get("local_root")) + " → " + str(item.get("remote_root") or "/")
                + ("  · 上次同步 " + str(item.get("last_sync_at"))[:19].replace("T", " ") if item.get("last_sync_at") else ""),
                self.cloud_list,
            )

    def _selected_cloud(self) -> dict | None:
        row = self.cloud_list.currentRow()
        targets = getattr(self, "_cloud_targets", [])
        if row < 0 or row >= len(targets):
            return None
        return targets[row]

    def _add_cloud_target(self) -> None:
        dialog = CloudTargetDialog(self)
        if dialog.exec() != CloudTargetDialog.Accepted:
            return
        values = dialog.values()
        try:
            self.caps.cloud_add_target(
                provider=values["provider"], label=values["label"], config=values["config"],
                local_root=values["local_root"], remote_root=values["remote_root"], secret=values["secret"],
            )
        except AppError as exc:
            self.banner.set_message(str(exc), "error")
            return
        self.banner.set_message("已添加同步目标；密钥只保存在 Windows 凭据管理器。", "success")
        self._load_cloud()

    def _test_cloud(self) -> None:
        target = self._selected_cloud()
        if target is None:
            self.banner.set_message("请先选择一个同步目标。", "warn")
            return

        def done(payload):
            self.cloud_out.setPlainText(_dump(payload))
            self.banner.set_message("连接正常。" if payload.get("ok") else "连接失败：" + str(payload.get("error")),
                                    "success" if payload.get("ok") else "error")

        self._run(lambda: self.caps.cloud_test(target["id"]), done)

    def _plan_cloud(self) -> None:
        target = self._selected_cloud()
        if target is None:
            return

        def done(payload):
            counts = payload.get("counts") or {}
            self.cloud_out.setPlainText(
                "待上传 " + str(counts.get("upload")) + " · 续传 " + str(counts.get("resume"))
                + " · 跳过（内容未变）" + str(counts.get("skip_unchanged")) + "\n\n"
                + "\n".join(str(item.get("remote_path")) + "  [" + item.get("status") + "]  " + str(item.get("reason"))
                             for item in (payload.get("items") or [])[:60])
            )

        self._run(lambda: self.caps.cloud_plan(target["id"]), done)

    def _run_cloud(self) -> None:
        target = self._selected_cloud()
        if target is None:
            return
        confirm = QMessageBox.question(self, "确认同步", "将上传本地文件到「" + str(target.get("label")) + "」。是否继续？",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if confirm != QMessageBox.Yes:
            return

        def done(payload):
            self.cloud_out.setPlainText(
                "上传 " + str(payload.get("uploaded")) + " · 跳过 " + str(payload.get("skipped"))
                + " · 失败 " + str(payload.get("failed")) + " · 发送 " + human_size(int(payload.get("bytes_sent") or 0))
                + " · 耗时 " + str(payload.get("duration_ms")) + " ms\n\n"
                + "\n".join(str(item.get("remote_path")) + " → " + str(item.get("result")) + (" " + str(item.get("error") or "") if item.get("error") else "")
                             for item in (payload.get("items") or [])[:80])
            )
            self.banner.set_message("同步完成。", "success" if payload.get("failed") == 0 else "warn")
            self._load_cloud()

        self._run(lambda: self.caps.cloud_sync(target["id"]), done)

    def _remove_cloud(self) -> None:
        target = self._selected_cloud()
        if target is None:
            return
        self.caps.cloud_remove_target(target["id"])
        self.banner.set_message("已删除同步目标（云端文件不受影响）。", "info")
        self._load_cloud()

    # -- 审计日志 -----------------------------------------------------------
    def _panel_audit(self) -> QWidget:
        page, layout = self._page(
            "审计日志",
            "记录每一次移动、清理、转换、快照、回滚、同步与远程指令；可导出 JSON/CSV，并可用哈希链校验账本是否被篡改。",
        )
        self.audit_keyword = QLineEdit()
        self.audit_keyword.setPlaceholderText("按动作或关键词过滤，例如 cleanup_move")
        self.audit_keyword.returnPressed.connect(self._load_audit)
        self._row(layout, self.audit_keyword,
                  self._mk("查询", "PrimaryButton", self._load_audit),
                  self._mk("导出 JSON…", "SecondaryButton", self._export_audit_json),
                  self._mk("导出 CSV…", "SecondaryButton", self._export_audit_csv),
                  self._mk("校验账本完整性", "GhostButton", self._verify_audit))
        self.audit_out = self._output(layout)
        return page

    def _load_audit(self) -> None:
        keyword = self.audit_keyword.text().strip()
        summary = self.caps.audit_summary()
        rows = self.caps.audit_query(keyword=keyword or None, limit=200)
        lines = [
            "总计 " + str(summary.get("total")) + " 条记录；最近一次 " + str(summary.get("last_at") or "—"),
            "按动作：" + "、".join(str(key) + "×" + str(value) for key, value in list((summary.get("by_action") or {}).items())[:20]),
            "按风险：" + "、".join(str(key) + "×" + str(value) for key, value in (summary.get("by_risk") or {}).items()),
            "",
        ]
        for row in rows:
            lines.append(
                str(row.get("at"))[:19].replace("T", " ") + "  " + str(row.get("action")).ljust(20)
                + "  " + ("已确认" if row.get("approved") else "未确认") + "  风险:" + str(row.get("risk"))
                + "  " + str(row.get("target") or "")
            )
        self.audit_out.setPlainText("\n".join(lines))

    def _export_audit_json(self) -> None:
        self._export_audit("json")

    def _export_audit_csv(self) -> None:
        self._export_audit("csv")

    def _export_audit(self, fmt: str) -> None:
        target, _ = QFileDialog.getSaveFileName(self, "导出审计日志", "audit." + fmt,
                                                "JSON (*.json)" if fmt == "json" else "CSV (*.csv)")
        if not target:
            return
        payload = self.caps.audit_export(target, fmt=fmt)
        self.banner.set_message("已导出 " + str(payload.get("rows")) + " 条记录到 " + str(payload.get("output")), "success")

    def _verify_audit(self) -> None:
        payload = self.caps.audit_verify()
        self.banner.set_message(str(payload.get("message")) + "（校验 " + str(payload.get("checked")) + " 条）",
                                "success" if payload.get("ok") else "error")

    # -- 系统信息 -----------------------------------------------------------
    def _panel_system(self) -> QWidget:
        page, layout = self._page(
            "系统信息",
            "用于“查配置、清冗余”一类跨层操作：系统、磁盘、内存、已安装程序与占用最高的进程。全部只读。",
        )
        self._row(layout, self._mk("刷新", "PrimaryButton", self._refresh_system),
                  self._mk("只看磁盘与内存", "SecondaryButton", self._show_drives))
        self.system_out = self._output(layout)
        return page

    def _load_system(self) -> None:
        self.system_out.setPlainText("点击“刷新”读取系统、磁盘、内存、已安装程序与进程占用。")

    def _refresh_system(self) -> None:
        self.system_out.setPlainText("正在读取…")

        def work():
            return {
                "system": self.caps.system_info(),
                "programs": self.caps.installed_programs(limit=80),
                "processes": self.caps.top_processes(limit=12),
            }

        def done(payload):
            info = payload["system"]
            lines = [
                "系统：" + str(info.get("os")) + " " + str(info.get("os_release")) + "（" + str(info.get("machine")) + "）",
                "主机：" + str(info.get("node")) + " · 用户：" + str(info.get("user")) + " · CPU 核心：" + str(info.get("cpus")),
                "内存：" + str((info.get("memory") or {}).get("total_text")) + "，可用 " + str((info.get("memory") or {}).get("available_text"))
                + "（已用 " + str((info.get("memory") or {}).get("percent_used")) + "%）",
                "Python：" + str(info.get("python")) + " · 文件系统编码：" + str(info.get("locale_encoding")),
                "",
                "== 磁盘 ==",
            ]
            for drive in info.get("drives") or []:
                lines.append("  " + str(drive.get("mount")) + " 剩余 " + str(drive.get("free_text")) + " / 共 " + human_size(int(drive.get("total") or 0)))
            lines.append("")
            lines.append("== 占用内存最高的进程 ==")
            for item in payload["processes"]:
                lines.append("  " + str(item.get("name")).ljust(28) + str(item.get("memory_text")).rjust(10) + "  PID " + str(item.get("pid")))
            lines.append("")
            lines.append("== 已安装程序（前 80 个）==")
            for item in payload["programs"]:
                lines.append("  " + str(item.get("name")) + "  " + str(item.get("version")) + "  " + str(item.get("publisher")))
            self.system_out.setPlainText("\n".join(lines))

        self._run(work, done)

    def _show_drives(self) -> None:
        info = self.caps.system_info()
        self.system_out.setPlainText(_dump({"memory": info.get("memory"), "drives": info.get("drives")}))


class CloudTargetDialog(QDialog):
    """添加同步目标的轻量表单；密钥字段只交给凭据管理器，不写入数据库。"""

    SPECS = {
        "local": ("目标目录（留空则用“远端目录”）", "不需要", "不需要"),
        "webdav": ("服务地址，例如 https://dav.jianguoyun.com/dav/", "用户名 / 账号", "应用密码"),
        "aliyun": ("client_id", "folder_id（默认 root）", "refresh_token"),
        "baidu": ("不需要", "不需要", "access_token"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("添加同步目标")
        self.setWindowModality(Qt.WindowModal)
        self.resize(560, 430)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.provider = QComboBox()
        self.provider.addItem("本地目录 / NAS 挂载点（离线可用）", "local")
        self.provider.addItem("WebDAV（坚果云 / Nextcloud / 群晖）", "webdav")
        self.provider.addItem("阿里云盘开放平台", "aliyun")
        self.provider.addItem("百度网盘开放接口", "baidu")
        form.addRow("同步方式", self.provider)
        self.label = QLineEdit("我的同步目标")
        form.addRow("名称", self.label)
        self.local_root = QLineEdit()
        local_pick = make_button("选择…", "GhostButton")
        local_pick.clicked.connect(self._pick_local)
        local_row = QHBoxLayout()
        local_row.addWidget(self.local_root, 1)
        local_row.addWidget(local_pick)
        form.addRow("本地目录", local_row)
        self.remote_root = QLineEdit("/")
        form.addRow("远端目录", self.remote_root)
        self.field_a = QLineEdit()
        self.field_a_label = QLabel("参数")
        form.addRow(self.field_a_label, self.field_a)
        self.field_b = QLineEdit()
        self.field_b_label = QLabel("账号")
        form.addRow(self.field_b_label, self.field_b)
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.Password)
        self.secret_label = QLabel("密钥")
        form.addRow(self.secret_label, self.secret)
        layout.addLayout(form)
        note = QLabel("密钥只写入 Windows 凭据管理器，不进数据库、不进日志、不进截图；隐私模式开启时云同步会被拒绝。")
        note.setObjectName("Subtle")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = make_button("保存", "PrimaryButton")
        ok.clicked.connect(self._validate_and_accept)
        cancel = make_button("取消", "GhostButton")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        self.provider.currentIndexChanged.connect(self._sync_fields)
        self._sync_fields()

    def _pick_local(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择要同步的本地目录")
        if folder:
            self.local_root.setText(folder)

    def _sync_fields(self) -> None:
        spec = self.SPECS.get(self.provider.currentData(), ("参数", "参数", "密钥"))
        self.field_a_label.setText(spec[0])
        self.field_b_label.setText(spec[1])
        self.secret_label.setText(spec[2])
        self.field_a.setEnabled(spec[0] != "不需要")
        self.field_b.setEnabled(spec[1] != "不需要")
        self.secret.setEnabled(spec[2] != "不需要")

    def _validate_and_accept(self) -> None:
        values = self.values()
        if not values["local_root"]:
            QMessageBox.warning(self, "缺少本地目录", "请选择要同步的本地目录。")
            return
        if values["provider"] != "local" and not values["secret"]:
            QMessageBox.warning(self, "缺少凭据", "该同步方式需要填写密钥 / 令牌。")
            return
        self.accept()

    def values(self) -> dict:
        provider = self.provider.currentData()
        config: dict[str, str] = {}
        if provider == "local":
            config["root"] = self.field_a.text().strip() or self.remote_root.text().strip()
        elif provider == "webdav":
            config["base_url"] = self.field_a.text().strip()
            config["username"] = self.field_b.text().strip()
        elif provider == "aliyun":
            config["client_id"] = self.field_a.text().strip()
            config["folder_id"] = self.field_b.text().strip() or "root"
        return {
            "provider": provider,
            "label": self.label.text().strip() or "同步目标",
            "local_root": self.local_root.text().strip(),
            "remote_root": self.remote_root.text().strip(),
            "config": config,
            "secret": self.secret.text().strip() or None,
        }
