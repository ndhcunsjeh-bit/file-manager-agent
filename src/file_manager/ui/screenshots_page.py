"""截图库页面（v1.3.0）：语义检索、多维筛选、时间线、预览纠正、洞察清理与后台实时管理。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QScrollArea,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from file_manager.agent.model_adapter import OpenAICompatibleAdapter
from file_manager.app_context import AppContext
from file_manager.capabilities.screenshot_ai import ENTITY_LABELS, parse_screenshot_query
from file_manager.config import SHOT_FALLBACK_THEME, SHOT_THEMES
from file_manager.core.errors import AppError, SettingsError
from file_manager.ui.widgets import Badge, make_button
from file_manager.ui.workers import start_worker

STATUS_TEXT = {
    "ok": "已识别",
    "failed": "识别失败",
    "skipped": "未识别",
    "pending": "待识别",
}

VIEW_OPTIONS = (("网格视图", "grid"), ("时间线视图", "timeline"))
VISUAL_OPTIONS = (
    ("全部视觉特征", ""),
    ("深色背景", "dark"),
    ("浅色背景", "light"),
    ("横图", "landscape"),
    ("竖图", "portrait"),
    ("长图 / 滚动截图", "long"),
    ("含人脸", "face"),
    ("含图表", "chart"),
    ("彩色", "colorful"),
    ("单色", "monochrome"),
)


def _fmt_size(value: int | None) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return (str(int(size)) + " " + unit) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024
    return str(value)


def _fmt_time(record: dict) -> str:
    value = str(record.get("captured_at") or record.get("created_at") or "")
    return value[:19].replace("T", " ")


def _read_thumb_image(path: str, max_width: int = 148, max_height: int = 96):
    """在后台线程安全地读取缩略图 QImage（不创建 QPixmap/QIcon，GUI 对象只在主线程创建）。"""
    from PySide6.QtGui import QImage

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = None
    if reader.canRead():
        full = reader.size()
        if full.isValid() and full.width() > 0 and full.height() > 0:
            scale = min(max_width / full.width(), max_height / full.height())
            if scale < 1:
                reader.setScaledSize(
                    QSize(max(1, int(full.width() * scale)), max(1, int(full.height() * scale)))
                )
        image = reader.read()
    if image is None or image.isNull():
        image = QImage(str(path))
    if image is None or image.isNull():
        return None
    if image.width() > max_width or image.height() > max_height:
        image = image.scaled(max_width, max_height, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return image


class ScreenshotPreviewDialog(QDialog):
    """截图预览：语义命名、多标签、OCR、实体、视觉特征、场景；支持人工纠正与相似查找。"""

    def __init__(self, record: dict, path: Path, parent=None, service=None):
        super().__init__(parent)
        self.record = record
        self.path = path
        self.service = service
        self.changed = False
        self.setWindowTitle("截图详情 · " + str(record.get("display_name") or "截图"))
        self.resize(1040, 760)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(16)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        image_label = QLabel()
        image_label.setAlignment(Qt.AlignCenter)
        pixmap = QPixmap(str(path)) if path.exists() else QPixmap()
        if not pixmap.isNull():
            image_label.setPixmap(pixmap.scaledToWidth(560, Qt.SmoothTransformation))
        else:
            image_label.setText("图片已不在截图库中（可能已被移入隔离区）")
        scroll.setWidget(image_label)
        outer.addWidget(scroll, 1)

        side_widget = QWidget()
        side_widget.setMinimumWidth(400)
        side = QVBoxLayout(side_widget)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(8)
        title = QLabel(str(record.get("display_name") or record.get("title") or Path(record["source_path"]).name))
        title.setObjectName("SectionTitle")
        title.setWordWrap(True)
        side.addWidget(title)
        badges = QHBoxLayout()
        badges.addWidget(Badge(record.get("theme") or SHOT_FALLBACK_THEME, "brand"))
        badges.addWidget(
            Badge(
                STATUS_TEXT.get(record.get("recognize_status"), record.get("recognize_status") or ""),
                "success" if record.get("recognize_status") == "ok" else "amber",
            )
        )
        if record.get("scene"):
            badges.addWidget(Badge(str(record["scene"]), "brand"))
        badges.addStretch(1)
        side.addLayout(badges)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("语义名称"))
        self.name_edit = QLineEdit(str(record.get("semantic_name") or record.get("title") or ""))
        self.name_edit.setPlaceholderText("例如：2024Q3预算表-Excel截图")
        name_row.addWidget(self.name_edit, 1)
        save_name = make_button("保存名称", "SecondaryButton")
        save_name.clicked.connect(self._save_name)
        name_row.addWidget(save_name)
        side.addLayout(name_row)

        tags_row = QHBoxLayout()
        tags_row.addWidget(QLabel("标签"))
        self.tags_edit = QLineEdit(", ".join(record.get("tags") or []))
        self.tags_edit.setPlaceholderText("多标签用逗号分隔，如：表格, 发票, 报错信息")
        tags_row.addWidget(self.tags_edit, 1)
        save_tags = make_button("保存标签", "SecondaryButton")
        save_tags.clicked.connect(self._save_tags)
        tags_row.addWidget(save_tags)
        side.addLayout(tags_row)
        self.feedback_label = QLabel("")
        self.feedback_label.setObjectName("Subtle")
        self.feedback_label.setWordWrap(True)
        side.addWidget(self.feedback_label)

        meta_lines = [
            "展示名：" + str(record.get("display_name") or ""),
            "原始文件名：" + Path(str(record.get("source_path") or "")).name,
            "来源应用：" + str(record.get("source_app") or "未知来源") + " · 主题：" + str(record.get("theme") or ""),
            "采集时间：" + _fmt_time(record),
            "尺寸：" + str(record.get("width") or "?") + " × " + str(record.get("height") or "?")
            + " · 版式：" + str(record.get("orientation") or "—") + " · 主色：" + str(record.get("dominant_color") or "—")
            + " · 明暗：" + str(record.get("brightness") or "—") + " · " + str(record.get("color_style") or ""),
            "场景推断：" + (str(record.get("scene") or "—") + ("（" + str(record.get("scene_evidence") or "") + "）" if record.get("scene_evidence") else "")),
            "视觉标签：人脸=" + str(record.get("has_face")) + " · 图表=" + str(record.get("has_chart")) + " · 二维码=" + str(record.get("has_qr")),
            "OCR 引擎：" + str(record.get("ocr_engine") or "无") + " · 识别模型：" + str(record.get("model_name") or "—"),
        ]
        if record.get("ephemeral"):
            meta_lines.append("时效性：" + str((record.get("ephemeral") or {}).get("reason") or "临时性截图"))
        meta = QLabel("\n".join(meta_lines))
        meta.setObjectName("Mono")
        meta.setWordWrap(True)
        meta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        side.addWidget(meta)

        entity_box = QTextBrowser()
        entity_box.setMaximumHeight(96)
        entities = record.get("entities") or []
        if entities:
            entity_box.setPlainText(
                "；".join(
                    ENTITY_LABELS.get(str(item.get("kind")), str(item.get("kind")))
                    + "：" + str(item.get("value"))
                    + ("（" + str(item.get("normalized")) + "）" if item.get("normalized") and item.get("normalized") != item.get("value") else "")
                    for item in entities[:16]
                )
            )
        else:
            entity_box.setPlaceholderText("没有识别到结构化实体（日期、金额、人名、公司、订单号、URL 等）")
        side.addWidget(QLabel("识别实体"))
        side.addWidget(entity_box)

        side.addWidget(QLabel("OCR 文字"))
        text_view = QTextBrowser()
        text_view.setPlaceholderText("没有识别到文字内容")
        text_view.setPlainText(str(record.get("ocr_text") or ""))
        side.addWidget(text_view, 1)

        row1 = QHBoxLayout()
        similar_button = make_button("查找相似截图", "SecondaryButton")
        similar_button.clicked.connect(self._find_similar)
        open_file = make_button("打开图片", "SecondaryButton")
        open_folder = make_button("打开所在文件夹", "SecondaryButton")
        open_file.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))) if path.exists() else None)
        open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))) if path.exists() else None)
        row1.addWidget(similar_button)
        row1.addWidget(open_file)
        row1.addWidget(open_folder)
        row1.addStretch(1)
        side.addLayout(row1)
        close_button = make_button("关闭", "GhostButton")
        close_button.clicked.connect(self.accept)
        row2 = QHBoxLayout()
        row2.addStretch(1)
        row2.addWidget(close_button)
        side.addLayout(row2)
        outer.addWidget(side_widget, 0)

    def _save_name(self) -> None:
        if self.service is None:
            return
        try:
            updated = self.service.rename_screenshot(str(self.record["id"]), self.name_edit.text().strip())
        except AppError as exc:
            self.feedback_label.setText("保存失败：" + str(exc))
            return
        self.changed = True
        self.record.update(updated)
        self.feedback_label.setText("已保存语义名称；你的纠正会作为后续命名的参考。")

    def _save_tags(self) -> None:
        if self.service is None:
            return
        tags = [tag.strip() for tag in self.tags_edit.text().replace("，", ",").split(",") if tag.strip()]
        try:
            saved = self.service.set_tags(str(self.record["id"]), tags)
        except AppError as exc:
            self.feedback_label.setText("保存失败：" + str(exc))
            return
        self.changed = True
        self.record["tags"] = saved
        self.tags_edit.setText(", ".join(saved))
        self.feedback_label.setText("已保存 " + str(len(saved)) + " 个标签；新增与删除都会记录为纠正反馈。")

    def _find_similar(self) -> None:
        if self.service is None:
            return
        similar = self.service.search_similar(str(self.record["id"]), limit=30)
        if not similar:
            QMessageBox.information(self, "相似截图", "没有找到感知哈希相近的其他截图。")
            return
        lines = [
            str(item.get("display_name") or "") + " · 距离 " + str(item.get("distance")) + " · " + _fmt_time(item)
            for item in similar[:20]
        ]
        QMessageBox.information(self, "相似截图（按感知哈希距离排序）", "\n".join(lines))


class SourcesDialog(QDialog):
    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("截图来源文件夹")
        self.resize(520, 380)
        layout = QVBoxLayout(self)
        hint = QLabel("会自动扫描以下文件夹中的截图（默认包含系统截图文件夹）：")
        hint.setObjectName("Subtle")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.list = QListWidget()
        for source in service.sources():
            self.list.addItem(str(source))
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        add = make_button("添加文件夹…", "SecondaryButton")
        remove = make_button("移除所选", "GhostButton")
        add.clicked.connect(self._add)
        remove.clicked.connect(self._remove)
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        layout.addLayout(row)
        box = QDialogButtonBox(QDialogButtonBox.Ok)
        box.accepted.connect(self.accept)
        layout.addWidget(box)

    def _add(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择截图来源文件夹")
        if chosen:
            self.list.addItem(str(Path(chosen)))

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def accept(self) -> None:
        paths = [Path(self.list.item(i).text()) for i in range(self.list.count())]
        self.service.set_sources(paths)
        super().accept()


class ScreenshotInsightsDialog(QDialog):
    """截图洞察与清理：近似/精确重复、连拍滚动合并、时效性清理、大体积分析与隔离区恢复。"""

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.changed = False
        self.setWindowTitle("截图洞察与清理")
        self.resize(940, 700)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_near(), "近似重复")
        self.tabs.addTab(self._build_exact(), "精确重复")
        self.tabs.addTab(self._build_burst(), "连拍 / 滚动")
        self.tabs.addTab(self._build_ephemeral(), "时效性清理")
        self.tabs.addTab(self._build_large(), "大体积")
        self.tabs.addTab(self._build_quarantine(), "隔离区")
        layout.addWidget(self.tabs, 1)
        bottom = QHBoxLayout()
        note = QLabel("所有清理动作只会把文件移入隔离目录，可在“隔离区”按批次一键恢复；不会永久删除。")
        note.setObjectName("Subtle")
        note.setWordWrap(True)
        bottom.addWidget(note, 1)
        close_button = make_button("关闭", "GhostButton")
        close_button.clicked.connect(self.accept)
        bottom.addWidget(close_button)
        layout.addLayout(bottom)
        self.tabs.currentChanged.connect(self._reload_current)
        self._reload_current()

    # ----------------------------------------------------------- tab builders
    def _tab(self, hint: str, buttons: list[tuple[str, str, object]]) -> tuple[QWidget, QListWidget, QLabel]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        label = QLabel(hint)
        label.setObjectName("Subtle")
        label.setWordWrap(True)
        layout.addWidget(label)
        listing = QListWidget()
        listing.setWordWrap(True)
        layout.addWidget(listing, 1)
        row = QHBoxLayout()
        for text, role, slot in buttons:
            button = make_button(text, role)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        return page, listing, label

    def _build_near(self) -> QWidget:
        page, self.near_list, _label = self._tab(
            "近似重复：用感知哈希（dHash / aHash）识别同一内容不同尺寸、格式或轻微裁剪的截图；自动建议保留分辨率最高、体积更大、时间更早的一张。",
            [
                ("刷新", "GhostButton", self._reload_current),
                ("隔离近似重复中的非最佳版本…", "PrimaryButton", lambda: self._cleanup("near_duplicates")),
            ],
        )
        return page

    def _build_exact(self) -> QWidget:
        page, self.exact_list, _label = self._tab(
            "精确重复：基于 SHA-256 找出完全相同的截图：截图库里重复保存的记录，以及来源目录里被多次保存/转发的副本。",
            [
                ("刷新", "GhostButton", self._reload_current),
                ("隔离精确重复副本…", "PrimaryButton", lambda: self._cleanup("exact_duplicates")),
            ],
        )
        return page

    def _build_burst(self) -> QWidget:
        page, self.burst_list, _label = self._tab(
            "连拍 / 滚动截图：时间上连续且内容相似的截图组。滚动长图可以合并为一张长图（自动裁剪重叠区域），也可以只保留最佳一张。",
            [
                ("刷新", "GhostButton", self._reload_current),
                ("合并选中组为长图", "PrimaryButton", self._merge_selected_burst),
                ("只保留选中组最佳一张…", "SecondaryButton", self._keep_best_burst),
            ],
        )
        return page

    def _build_ephemeral(self) -> QWidget:
        page, self.ephemeral_list, _label = self._tab(
            "时效性清理建议：一次性验证码、临时弹窗、可能过期的二维码。验证码超过 10 分钟、二维码/弹窗超过 24 小时后标为“建议清理”。",
            [
                ("刷新", "GhostButton", self._reload_current),
                ("隔离已过期的临时截图…", "PrimaryButton", lambda: self._cleanup("ephemeral")),
            ],
        )
        return page

    def _build_large(self) -> QWidget:
        page, self.large_list, _label = self._tab(
            "大体积截图：占用空间最大的截图、分辨率与长图判断、压缩后体积估算与处理建议（仅分析，不会自动处理）。",
            [("刷新", "GhostButton", self._reload_current)],
        )
        return page

    def _build_quarantine(self) -> QWidget:
        page, self.quarantine_list, _label = self._tab(
            "隔离区：所有被清理的截图都在这里，按批次记录来源与原因；原位置空闲时可以一键恢复整个批次，原位置被占用时不会覆盖。",
            [
                ("刷新", "GhostButton", self._reload_current),
                ("一键恢复选中批次", "PrimaryButton", self._restore_selected),
                ("恢复全部批次", "SecondaryButton", self._restore_all),
            ],
        )
        return page

    # ------------------------------------------------------------- refresh
    def _reload_current(self, *_args) -> None:
        index = self.tabs.currentIndex()
        loaders = (
            self._load_near, self._load_exact, self._load_burst,
            self._load_ephemeral, self._load_large, self._load_quarantine,
        )
        if 0 <= index < len(loaders):
            loaders[index]()

    def _fill(self, listing: QListWidget, entries: list[tuple[str, object]]) -> None:
        listing.clear()
        for text, data in entries:
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, data)
            listing.addItem(item)

    def _load_near(self) -> None:
        groups = self.service.near_duplicate_groups()
        entries = []
        for index, group in enumerate(groups, start=1):
            keep = group["keep"]
            lines = [
                "组 " + str(index) + " · 感知距离 ≤ " + str(group.get("threshold")) + " · 可回收 " + _fmt_size(group.get("wasted_bytes")),
                "  ★ 保留：" + str(keep.get("display_name")) + "  " + str(keep.get("width") or "?") + "×" + str(keep.get("height") or "?")
                + "  " + _fmt_size(keep.get("size_bytes")),
            ]
            for other in group["others"]:
                lines.append("  → 建议隔离：" + str(other.get("display_name")) + "  " + str(other.get("width") or "?") + "×" + str(other.get("height") or "?")
                             + "  " + _fmt_size(other.get("size_bytes")))
            entries.append(("\n".join(lines), group))
        if not entries:
            entries.append(("没有发现近似重复的截图。", None))
        self._fill(self.near_list, entries)

    def _load_exact(self) -> None:
        groups = self.service.exact_duplicate_groups()
        entries = []
        for index, group in enumerate(groups, start=1):
            keep = group["keep"]
            lines = [
                "组 " + str(index) + " · " + ("截图库内重复" if group["kind"] == "library" else "来源目录重复副本")
                + " · 共 " + str(group["count"]) + " 份 · 可回收 " + _fmt_size(group.get("wasted_bytes")),
                "  ★ 保留：" + str(keep.get("display_name")) + "  " + _fmt_size(keep.get("size_bytes")),
            ]
            for other in group["others"]:
                lines.append("  → 建议隔离：" + str(other.get("display_name")) + "  " + str(other.get("origin_path")))
            entries.append(("\n".join(lines), group))
        if not entries:
            entries.append(("没有发现精确重复的截图。", None))
        self._fill(self.exact_list, entries)

    def _load_burst(self) -> None:
        groups = self.service.burst_groups()
        entries = []
        for index, group in enumerate(groups, start=1):
            label = "滚动截图（可合并长图）" if group["scroll_like"] else "连拍/连续截图"
            lines = [
                "组 " + str(index) + " · " + label + " · " + str(len(group["items"])) + " 张 · 最小感知距离 " + str(group.get("min_distance"))
                + " · 建议：" + ("合并为一张长图" if group["scroll_like"] else "只保留最佳一张"),
                "  ★ 最佳：" + str(group["keep"].get("display_name")) + "  " + str(group["keep"].get("width") or "?") + "×" + str(group["keep"].get("height") or "?"),
            ]
            for item in group["items"]:
                lines.append("  · " + str(item.get("display_name")) + "  " + str(item.get("width") or "?") + "×" + str(item.get("height") or "?")
                             + "  " + _fmt_size(item.get("size_bytes")) + "  " + _fmt_time(item))
            entries.append(("\n".join(lines), group))
        if not entries:
            entries.append(("没有发现连拍或滚动截图。", None))
        self._fill(self.burst_list, entries)

    def _load_ephemeral(self) -> None:
        report = self.service.ephemeral_suggestions()
        entries = []
        for item in report["items"]:
            record = item["record"]
            lines = [
                ("⏰ 建议清理" if item["ready_to_clean"] else "🕒 暂未到期") + " · " + item["label"]
                + " · " + item["age_text"] + " · 置信度 " + str(item.get("confidence")),
                "  " + str(record.get("display_name")) + "  " + _fmt_time(record) + "  " + _fmt_size(record.get("size_bytes")),
                "  原因：" + str(item.get("reason") or ""),
            ]
            entries.append(("\n".join(lines), item))
        if not entries:
            entries.append(("没有识别到一次性验证码、临时弹窗或可能过期的二维码截图。", None))
        self._fill(self.ephemeral_list, entries)

    def _load_large(self) -> None:
        report = self.service.large_screenshots()
        entries = []
        for record in report["items"]:
            lines = [
                str(record.get("display_name")) + "  " + _fmt_size(record.get("size_bytes"))
                + "  " + str(record.get("width") or "?") + "×" + str(record.get("height") or "?")
                + "  " + str(record.get("megapixels")) + " MP" + ("  · 长图" if record.get("is_long") else ""),
                "  " + str(record.get("advice") or "")
                + ("；压缩为 JPG 估计约 " + _fmt_size(record.get("compressed_estimate")) + "，可省 " + _fmt_size(record.get("saving_estimate")) if record.get("compressed_estimate") else ""),
            ]
            entries.append(("\n".join(lines), record))
        if not entries:
            entries.append(("还没有截图。", None))
        self._fill(self.large_list, entries)

    def _load_quarantine(self) -> None:
        batches = self.service.list_quarantine()
        entries = []
        for batch in batches:
            lines = [
                "批次 " + str(batch["id"]) + " · " + str(batch.get("label")) + " · " + str(batch.get("item_count")) + " 项 · "
                + _fmt_size(batch.get("total_bytes")) + " · " + str(batch.get("created_at") or "")[:19].replace("T", " "),
            ]
            for item in (batch.get("items") or [])[:8]:
                lines.append("  · " + str(item.get("display_name") or Path(item["origin_path"]).name) + "  [" + str(item.get("status")) + "]  " + str(item.get("reason") or ""))
            entries.append(("\n".join(lines), batch))
        if not entries:
            entries.append(("隔离区是空的。", None))
        self._fill(self.quarantine_list, entries)

    # ------------------------------------------------------------- actions
    def _cleanup(self, kind: str) -> None:
        try:
            plan = self.service.plan_cleanup(kind)
        except AppError as exc:
            QMessageBox.warning(self, "无法生成计划", str(exc))
            return
        if not plan.get("count"):
            QMessageBox.information(self, "没有可清理项", "当前没有符合条件的截图。")
            return
        answer = QMessageBox.question(
            self, "确认清理",
            plan.get("summary", "") + "\n\n文件只会移动到隔离目录，可随时在“隔离区”按批次恢复。是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        outcome = self.service.apply_cleanup(plan)
        self.changed = True
        QMessageBox.information(
            self, "清理完成",
            "已移入隔离区 " + str(outcome.get("moved")) + " 项（" + _fmt_size(outcome.get("total_bytes")) + "）。\n隔离批次："
            + str(outcome.get("batch_id")) + "\n失败 " + str(len(outcome.get("failed") or [])) + " 项，跳过 " + str(len(outcome.get("skipped") or [])) + " 项。",
        )
        self._reload_current()

    def _selected(self, listing: QListWidget) -> object | None:
        item = listing.currentItem()
        if item is None:
            return None
        return item.data(Qt.UserRole)

    def _merge_selected_burst(self) -> None:
        group = self._selected(self.burst_list)
        if not isinstance(group, dict):
            QMessageBox.information(self, "请选择一组", "请先在列表里选中一组连拍/滚动截图。")
            return
        confirm = QMessageBox.question(
            self, "合并为长图",
            "将把选中的 " + str(len(group["ids"])) + " 张截图按时间顺序纵向拼接，并自动裁剪重叠区域；合并结果会作为一张新截图加入截图库，原截图保持不变。是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return
        try:
            result = self.service.merge_scroll_group(list(group["ids"]))
        except (AppError, OSError, ValueError) as exc:
            QMessageBox.warning(self, "合并失败", str(exc))
            return
        self.changed = True
        QMessageBox.information(
            self, "合并完成",
            "已生成 " + str(result.get("width")) + "×" + str(result.get("height")) + " 长图：\n" + str(result.get("output"))
            + "\n重叠裁剪（像素）：" + str(result.get("overlaps")),
        )
        self._reload_current()

    def _keep_best_burst(self) -> None:
        group = self._selected(self.burst_list)
        if not isinstance(group, dict):
            QMessageBox.information(self, "请选择一组", "请先在列表里选中一组连拍/滚动截图。")
            return
        plan = self.service.plan_cleanup("burst", ids=list(group["ids"]))
        if not plan.get("count"):
            QMessageBox.information(self, "无需清理", "这一组已经只有一张。")
            return
        answer = QMessageBox.question(
            self, "只保留最佳一张",
            plan.get("summary", "") + "\n保留：" + str(group["keep"].get("display_name")) + "\n文件只会移动到隔离目录，可随时恢复。是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        outcome = self.service.apply_cleanup(plan)
        self.changed = True
        QMessageBox.information(self, "清理完成", "已移入隔离区 " + str(outcome.get("moved")) + " 项，批次 " + str(outcome.get("batch_id")) + "。")
        self._reload_current()

    def _restore_selected(self) -> None:
        batch = self._selected(self.quarantine_list)
        if not isinstance(batch, dict):
            QMessageBox.information(self, "请先选择批次", "请先在列表里选中一个隔离批次。")
            return
        try:
            outcome = self.service.restore_batch(str(batch["id"]))
        except AppError as exc:
            QMessageBox.warning(self, "恢复失败", str(exc))
            return
        if outcome.get("restored"):
            self.changed = True
        QMessageBox.information(
            self, "恢复完成",
            "已恢复 " + str(outcome.get("restored")) + " 项；失败/冲突 " + str(len(outcome.get("failed") or [])) + " 项"
            + ("（原位置被占用时不会覆盖）" if outcome.get("failed") else "") + "。",
        )
        self._reload_current()

    def _restore_all(self) -> None:
        batches = self.service.list_quarantine()
        if not batches:
            QMessageBox.information(self, "隔离区为空", "没有需要恢复的隔离批次。")
            return
        restored = 0
        failed = 0
        for batch in batches:
            outcome = self.service.restore_batch(str(batch["id"]))
            restored += int(outcome.get("restored") or 0)
            failed += len(outcome.get("failed") or [])
        if restored:
            self.changed = True
        QMessageBox.information(self, "恢复完成", "共恢复 " + str(restored) + " 项；失败/冲突 " + str(failed) + " 项。")
        self._reload_current()


class ScreenshotsPage(QWidget):
    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.service = context.screenshot_service
        self._worker = None
        self._records: dict[str, dict] = {}
        self._row_by_id: dict[str, int] = {}
        self._displayed: list[dict] = []
        self._last_bg_cycle = -1

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("截图库")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        header.addSpacing(12)
        subtitle = QLabel("自动收集截图 → 语义命名 → 多标签 / OCR / 实体 / 视觉特征 → 智能检索、去重清理与时间线浏览")
        subtitle.setObjectName("Subtitle")
        header.addWidget(subtitle, 1)
        self.stats_badge = Badge("共 0 张", "neutral")
        header.addWidget(self.stats_badge)
        layout.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.collect_button = make_button("立即收集并识别", "PrimaryButton")
        self.collect_button.clicked.connect(lambda: self.run_pipeline(auto=False))
        controls.addWidget(self.collect_button)
        self.background_check = QCheckBox("后台实时管理")
        self.background_check.setToolTip("开启后应用挂在后台时会定时自动收集新截图、语义命名、打标签、分组，并按需自动隔离近似重复")
        self.background_check.setChecked(self.service.background_enabled())
        self.background_check.toggled.connect(self._background_toggled)
        controls.addWidget(self.background_check)
        self.auto_quarantine_check = QCheckBox("自动隔离近似重复")
        self.auto_quarantine_check.setToolTip("仅在后台实时管理开启时生效：近似重复自动保留最佳版本，其余移入隔离区（可恢复）")
        self.auto_quarantine_check.setChecked(self.service.auto_quarantine_enabled())
        self.auto_quarantine_check.toggled.connect(self.service.set_auto_quarantine)
        controls.addWidget(self.auto_quarantine_check)
        self.auto_check = QCheckBox("启动时自动收集")
        self.auto_check.setChecked(self.service.auto_collect_enabled())
        self.auto_check.toggled.connect(self.service.set_auto_collect)
        controls.addWidget(self.auto_check)
        self.recognize_check = QCheckBox("启用模型识别")
        self.recognize_check.setChecked(self.service.recognize_enabled())
        self.recognize_check.toggled.connect(self.service.set_recognize)
        controls.addWidget(self.recognize_check)
        self.insights_button = make_button("洞察与清理…", "SecondaryButton")
        self.insights_button.clicked.connect(self._open_insights)
        controls.addWidget(self.insights_button)
        self.sources_button = make_button("管理来源文件夹", "GhostButton")
        self.sources_button.clicked.connect(self._manage_sources)
        controls.addWidget(self.sources_button)
        self.refresh_button = make_button("刷新", "GhostButton")
        self.refresh_button.clicked.connect(self.reload)
        controls.addWidget(self.refresh_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.status_label = QLabel("")
        self.status_label.setObjectName("Subtle")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("用一句话描述：找一下上周那个显示报错弹窗的截图 / 那张有发票金额的图 / 深色的长图…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.returnPressed.connect(self.reload)
        self.search_button = make_button("语义检索", "PrimaryButton")
        self.search_button.clicked.connect(self.reload)
        self.view_combo = QComboBox()
        for text, value in VIEW_OPTIONS:
            self.view_combo.addItem(text, value)
        self.view_combo.currentIndexChanged.connect(lambda *_: self.reload())
        self.count_label = QLabel("")
        self.count_label.setObjectName("Subtle")
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.search_button)
        search_row.addWidget(QLabel("视图"))
        search_row.addWidget(self.view_combo)
        search_row.addWidget(self.count_label)
        layout.addLayout(search_row)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.theme_combo = self._filter_combo(filters, "主题")
        self.theme_combo.addItem("全部主题", "")
        for theme in (*SHOT_THEMES, SHOT_FALLBACK_THEME):
            self.theme_combo.addItem(theme, theme)
        self.tag_combo = self._filter_combo(filters, "标签")
        self.entity_combo = self._filter_combo(filters, "实体")
        self.scene_combo = self._filter_combo(filters, "场景")
        self.visual_combo = self._filter_combo(filters, "视觉")
        for text, value in VISUAL_OPTIONS:
            self.visual_combo.addItem(text, value)
        filters.addStretch(1)
        self.insight_badge = Badge("", "neutral")
        self.insight_badge.setVisible(False)
        filters.addWidget(self.insight_badge)
        layout.addLayout(filters)

        self.query_hint = QLabel("")
        self.query_hint.setObjectName("Subtle")
        self.query_hint.setWordWrap(True)
        layout.addWidget(self.query_hint)

        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(148, 96))
        self.grid.setGridSize(QSize(178, 190))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setSpacing(10)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setWordWrap(True)
        self.grid.itemDoubleClicked.connect(self._preview_item)
        layout.addWidget(self.grid, 1)
        self._grid_loaded = False
        self._thumb_generation = 0
        self._thumb_worker = None

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(2000)
        self._status_timer.timeout.connect(self._poll_background)
        self._status_timer.start()
        self._poll_background()

    def _filter_combo(self, layout: QHBoxLayout, caption: str) -> QComboBox:
        label = QLabel(caption)
        label.setObjectName("Subtle")
        combo = QComboBox()
        combo.setMinimumWidth(110)
        combo.currentIndexChanged.connect(lambda *_: self.reload())
        layout.addWidget(label)
        layout.addWidget(combo)
        return combo

    # ------------------------------------------------------------------ worker
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._grid_loaded:
            self._grid_loaded = True
            self.reload()

    def stop_worker(self) -> None:
        thumb = getattr(self, "_thumb_worker", None)
        if thumb is not None:
            thumb.cancel()
            thumb.wait(2000)
            self._thumb_worker = None
        worker = self._worker
        if worker is None:
            return
        worker.cancel()
        if not worker.wait(5000):
            self._logger_warning()
        self._worker = None

    def _logger_warning(self) -> None:
        from file_manager.logging_config import get_logger

        get_logger(__name__).warning("screenshot worker did not finish within 5s")

    # ----------------------------------------------------------- background
    def _background_toggled(self, checked: bool) -> None:
        try:
            running = self.service.set_background_enabled(checked)
        except Exception as exc:
            self.status_label.setText("后台实时管理启动失败：" + str(exc))
            return
        if checked and running:
            self.status_label.setText("后台实时管理已开启：应用挂在后台时会自动收集、命名、打标签、分组。")
        elif checked:
            self.status_label.setText("后台实时管理已开启（等待启动）。")
        else:
            self.status_label.setText("后台实时管理已关闭。")
        self._poll_background()

    def _poll_background(self) -> None:
        prune_notice = ""
        # 用户可能在资源管理器里直接删除/新增了截图：页面可见时定时核对源文件夹真实状态
        if self.isVisible() and self._worker is None:
            try:
                pruned = self.service.prune_missing_sources()
            except Exception:
                pruned = {"removed": 0}
            if pruned.get("removed"):
                self.reload()
                prune_notice = (
                    f"已同步源文件夹：{pruned.get('removed')} 张源截图已被删除，已从截图库移除"
                    "（库内副本备份到 screenshots_orphaned）。"
                )
        try:
            status = self.service.background_status()
        except Exception:
            return
        enabled = bool(status.get("enabled"))
        running = bool(status.get("running"))
        if self.background_check.isChecked() != enabled:
            self.background_check.blockSignals(True)
            self.background_check.setChecked(enabled)
            self.background_check.blockSignals(False)
        cycles = int(status.get("cycles") or 0)
        if running:
            report = status.get("last_report") or {}
            self.status_label.setText(
                "后台实时管理运行中 · 每 " + str(status.get("interval_seconds")) + " 秒巡检 · 已巡检 " + str(cycles)
                + " 轮 · 最近 " + str(status.get("last_run_at") or "—")[11:19]
                + (" · 本轮新收集 " + str(report.get("collected", 0)) + " / 命名 " + str(report.get("named", 0))
                   + " / 标签 " + str(report.get("tagged", 0)) + " / 自动隔离 " + str(report.get("quarantined", 0)) if report else "")
                + (" · 上次错误：" + str(status.get("last_error")) if status.get("last_error") else "")
                + (" · " + prune_notice if prune_notice else "")
            )
        elif enabled:
            self.status_label.setText(
                "后台实时管理已开启但未运行（将在下次启动应用时自动开始）。" + (" " + prune_notice if prune_notice else "")
            )
        elif prune_notice:
            self.status_label.setText(prune_notice)
        if running and cycles != self._last_bg_cycle:
            self._last_bg_cycle = cycles
            if self.isVisible() and self._worker is None:
                self.reload()

    def _open_insights(self) -> None:
        dialog = ScreenshotInsightsDialog(self.service, self)
        dialog.exec()
        if dialog.changed:
            self.reload()

    # ------------------------------------------------------------- pipeline
    def run_pipeline(self, auto: bool = False) -> None:
        if self._worker is not None:
            return
        del auto

        def task(progress, cancel):
            collected = self.service.collect(progress, cancel)
            adapter = None
            if self.service.recognize_enabled():
                try:
                    config = self.context.settings_service.resolve_ready_config()
                    adapter = OpenAICompatibleAdapter(config)
                except SettingsError:
                    adapter = None
            try:
                recognized = self.service.recognize_and_archive(adapter, progress, cancel, include_skipped=adapter is not None)
            finally:
                if adapter is not None:
                    adapter.close()
            local = self.service.analyze_pending_local(limit=80)
            self.service.auto_group()
            return collected, recognized, local

        self.status_label.setText("正在收集、识别、语义命名、打标签并自动分组…")
        self.collect_button.setEnabled(False)
        self._worker = start_worker(self, task, on_success=self._pipeline_done, on_error=self._pipeline_failed)

    def _pipeline_done(self, result) -> None:
        self._worker = None
        self.collect_button.setEnabled(True)
        collected, recognized, local = result
        self.status_label.setText(
            f"本次新收集 {collected.new_count} 张（扫描 {collected.scanned}，重复副本 {collected.duplicates}），"
            f"识别归档 {recognized.processed} 张（成功 {recognized.ok}／失败 {recognized.failed}／跳过 {recognized.skipped}），"
            f"语义命名 {recognized.named} 张，多标签 {recognized.tagged} 张，本地补分析 {local.get('analyzed', 0)} 张"
        )
        self.reload()

    def _pipeline_failed(self, exc: Exception) -> None:
        self._worker = None
        self.collect_button.setEnabled(True)
        self.status_label.setText(f"截图流水线失败：{exc}")
        self.reload()

    # -------------------------------------------------------------------- view
    def _manage_sources(self) -> None:
        dialog = SourcesDialog(self.service, self)
        if dialog.exec() == QDialog.Accepted:
            self.status_label.setText("来源文件夹已更新，下次收集生效")

    def _refresh_facets(self) -> None:
        tag_data = self.tag_combo.currentData()
        entity_data = self.entity_combo.currentData()
        scene_data = self.scene_combo.currentData()
        self.tag_combo.blockSignals(True)
        self.tag_combo.clear()
        self.tag_combo.addItem("全部标签", "")
        for item in self.service.all_tags()[:40]:
            self.tag_combo.addItem(str(item["tag"]) + " (" + str(item["count"]) + ")", item["tag"])
        index = self.tag_combo.findData(tag_data)
        self.tag_combo.setCurrentIndex(index if index >= 0 else 0)
        self.tag_combo.blockSignals(False)

        self.entity_combo.blockSignals(True)
        self.entity_combo.clear()
        self.entity_combo.addItem("全部实体", "")
        for item in self.service.entity_facets():
            self.entity_combo.addItem(str(item["label"]) + " (" + str(item["count"]) + ")", item["kind"])
        index = self.entity_combo.findData(entity_data)
        self.entity_combo.setCurrentIndex(index if index >= 0 else 0)
        self.entity_combo.blockSignals(False)

        self.scene_combo.blockSignals(True)
        self.scene_combo.clear()
        self.scene_combo.addItem("全部场景", "")
        for item in self.service.scene_facets()[:30]:
            self.scene_combo.addItem(str(item["scene"]) + " (" + str(item["count"]) + ")", item["scene"])
        index = self.scene_combo.findData(scene_data)
        self.scene_combo.setCurrentIndex(index if index >= 0 else 0)
        self.scene_combo.blockSignals(False)

    def set_workspace(self, workspace) -> None:
        # 截图库不依赖工作区；保留该方法以兼容主窗口统一调用
        del workspace

    def reload(self) -> None:
        if not hasattr(self, "grid") or not hasattr(self, "tag_combo"):
            return
        stats = self.service.stats()
        self.stats_badge.setText(
            f"共 {stats['total']} 张 · 待识别 {stats['pending']} · 已命名 {stats.get('named', 0)} · 已隔离 {stats.get('quarantined', 0)}"
        )
        self._refresh_facets()
        view = str(self.view_combo.currentData() or "grid")
        query = self.search_edit.text().strip()
        self.grid.clear()
        self._records = {}
        self._row_by_id = {}
        if view == "timeline":
            self.grid.setViewMode(QListWidget.ListMode)
            self.grid.setIconSize(QSize(96, 64))
            self.grid.setGridSize(QSize())
            if not query and not self._has_filters():
                self._reload_timeline()
                return
            # 时间线视图下带搜索/筛选：仍按列表展示过滤后的结果，不切回网格
            records = self._run_filtered_search(query)
            self._displayed = records
            self._records = {record["id"]: record for record in records}
            for record in records:
                time_text = str(record.get("captured_at") or "")[11:16]
                tags = record.get("tags") or []
                label = (time_text + "  " if time_text else "") + str(record.get("display_name") or "") \
                    + "\n      " + " · ".join(tags[:4]) + (" · " + str(record["scene"]) if record.get("scene") else "")
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, record["id"])
                item.setSizeHint(QSize(0, 56))
                row_index = self.grid.count()
                self.grid.addItem(item)
                self._row_by_id[record["id"]] = row_index
            self.count_label.setText(f"时间线 · {len(records)} 条结果")
            self._update_insight_badge()
            self._update_query_hint(query)
            self._start_thumb_worker(records)
            return
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(148, 96))
        self.grid.setGridSize(QSize(178, 190))
        records = self._run_filtered_search(query)
        self._displayed = records
        self._records = {record["id"]: record for record in records}
        for record in records:
            tags = record.get("tags") or []
            second = " · ".join(tags[:3]) if tags else str(record.get("theme") or "")
            if record.get("scene"):
                second += (" · " + str(record["scene"])) if second else str(record["scene"])
            label = str(record.get("display_name") or "") + "\n" + second
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, record["id"])
            item.setSizeHint(QSize(178, 190))
            item.setToolTip(
                str(record.get("source_path") or "") + "\n场景：" + str(record.get("scene") or "—")
                + "\n标签：" + "、".join(tags) + "\nOCR：" + (record.get("ocr_text") or "")[:160]
            )
            row_index = self.grid.count()
            self.grid.addItem(item)
            self._row_by_id[record["id"]] = row_index
        self.count_label.setText(f"{len(records)} 条结果")
        self._update_insight_badge()
        self._update_query_hint(query)
        self._start_thumb_worker(records)

    def _has_filters(self) -> bool:
        return any(
            bool(combo.currentData())
            for combo in (self.theme_combo, self.tag_combo, self.entity_combo, self.scene_combo, self.visual_combo)
        )

    def _run_filtered_search(self, query: str) -> list[dict]:
        visual = str(self.visual_combo.currentData() or "")
        kwargs: dict = {}
        post_filter = None
        if visual == "dark":
            kwargs["brightness"] = "dark"
        elif visual == "light":
            kwargs["brightness"] = "light"
        elif visual in {"landscape", "portrait"}:
            kwargs["orientation"] = visual
        elif visual == "long":
            kwargs["is_long"] = True
        elif visual == "face":
            kwargs["has_face"] = True
        elif visual == "chart":
            kwargs["has_chart"] = True
        elif visual in {"colorful", "monochrome"}:
            post_filter = "彩色" if visual == "colorful" else "单色"
        theme = self.theme_combo.currentData() or None
        tag = self.tag_combo.currentData() or None
        entity_kind = self.entity_combo.currentData() or None
        scene = self.scene_combo.currentData() or None
        records = self.service.search(
            query,
            theme=theme,
            limit=300,
            tags=[tag] if tag else None,
            entity_kinds=[entity_kind] if entity_kind else None,
            scenes=[scene] if scene else None,
            **kwargs,
        )
        if post_filter:
            records = [record for record in records if (record.get("color_style") or "") == post_filter]
        return records

    def _reload_timeline(self) -> None:
        self.grid.setViewMode(QListWidget.ListMode)
        self.grid.setIconSize(QSize(96, 64))
        self.grid.setGridSize(QSize())
        self._row_by_id = {}
        buckets = self.service.timeline(limit=300)
        self._displayed = []
        for bucket in buckets:
            header = QListWidgetItem(str(bucket["label"]) + "  ·  " + str(bucket["count"]) + " 张")
            header.setFlags(Qt.ItemIsEnabled)
            header.setSizeHint(QSize(0, 32))
            self.grid.addItem(header)
            for record in bucket["items"]:
                self._records[record["id"]] = record
                self._displayed.append(record)
                time_text = str(record.get("captured_at") or "")[11:16]
                tags = record.get("tags") or []
                label = (time_text + "  " if time_text else "") + str(record.get("display_name") or "")                     + "\n      " + " · ".join(tags[:4]) + (" · " + str(record["scene"]) if record.get("scene") else "")
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, record["id"])
                item.setSizeHint(QSize(0, 56))
                row_index = self.grid.count()
                self.grid.addItem(item)
                self._row_by_id[record["id"]] = row_index
        self.count_label.setText(f"时间线 · {len(self._displayed)} 张")
        self.query_hint.setText("时间线视图：按天分组浏览，配合缩略图、标签与场景快速定位；输入搜索词会回到网格结果。")
        self._update_insight_badge()
        self._start_thumb_worker(self._displayed)

    def _update_query_hint(self, query: str) -> None:
        if not query:
            self.query_hint.setText("支持自然语言：时间（上周/上个月/今天）、内容类型（报错弹窗/发票/聊天记录）、实体（有金额/有订单号）、视觉（深色/横图/长图/含人脸/含图表）。")
            return
        parsed = parse_screenshot_query(query)
        explain = parsed.explain or []
        if parsed.keywords:
            explain = [*explain, "关键词：" + "、".join(parsed.keywords)]
        self.query_hint.setText("已理解：" + "；".join(explain) if explain else "已按语义与关键词混合检索。")

    def _update_insight_badge(self) -> None:
        try:
            # 只基于已有分析行做轻量统计，不在 UI 线程触发全量补分析（避免几百张旧截图卡住界面）
            near = len(self.service.near_duplicate_groups(ensure=False))
            exact = len(self.service.exact_duplicate_groups(ensure=False))
            ephemeral = self.service.ephemeral_suggestions(ensure=False).get("ready_count", 0)
        except Exception:
            self.insight_badge.setVisible(False)
            return
        total = near + exact + ephemeral
        if total:
            self.insight_badge.setText(f"待处理：近似重复 {near} 组 · 精确重复 {exact} 组 · 过期临时截图 {ephemeral} 张")
            self.insight_badge.setTone("amber")
            self.insight_badge.setVisible(True)
        else:
            self.insight_badge.setVisible(False)

    def _start_thumb_worker(self, records) -> None:
        """可靠的缩略图加载：
        1) 先在主线程同步加载前 12 张，首屏立即出图；
        2) 其余在后台线程读取 QImage → 编码为 PNG 字节回传（不跨线程传递 QImage/QPixmap）；
        3) 主线程用 QPixmap.loadFromData 创建图标并立即回填，逐张流式显示。
        """
        if self._thumb_worker is not None:
            self._thumb_worker.cancel()
            self._thumb_worker = None
        self._thumb_generation += 1
        generation = self._thumb_generation
        jobs: list[tuple[str, str]] = []
        missing = 0
        for record in records:
            resolved = self.service.resolve_stored_path(record)
            if resolved is None:
                missing += 1
                continue
            jobs.append((str(record["id"]), str(resolved)))
        if missing:
            self.service._logger.warning("screenshots: %s records have no readable image file on disk", missing)
        if not jobs:
            return

        def set_icon(record_id: str, pixmap: QPixmap) -> None:
            row = self._row_by_id.get(str(record_id))
            if row is None or row >= self.grid.count():
                return
            item = self.grid.item(row)
            if item is not None and item.icon().isNull():
                item.setIcon(QIcon(pixmap))

        # 首屏同步加载（主线程，保证即使后台线程/信号异常也能显示缩略图）
        failed_paths: list[str] = []
        for record_id, path in jobs[:12]:
            image = _read_thumb_image(path)
            if image is None or image.isNull():
                failed_paths.append(path)
                continue
            set_icon(record_id, QPixmap.fromImage(image))
        if failed_paths:
            self.service._logger.warning("screenshots: unreadable thumbnail paths=%s", failed_paths[:5])
        remaining = jobs[12:]
        if not remaining:
            return

        def task(progress, event):
            decoded = 0
            failures: list[str] = []
            for index, (record_id, path) in enumerate(remaining):
                if event.is_set():
                    return None
                image = _read_thumb_image(path)
                if image is None or image.isNull():
                    failures.append(path)
                    continue
                buffer = QBuffer()
                buffer.open(QIODevice.WriteOnly)
                saved = image.save(buffer, "PNG")
                data = bytes(buffer.data()) if saved else b""
                buffer.close()
                if not data:
                    failures.append(path)
                    continue
                # 只传 bytes（线程安全）；QPixmap/QIcon 由主线程创建
                progress("thumb", record_id, data)
                decoded += 1
                if index % 8 == 0:
                    progress("thumb_progress", f"已解码 {index + 1}/{len(remaining)}", None)
            return generation, decoded, failures

        def apply_one(stage: str, detail: str, info) -> None:
            if stage != "thumb" or info is None or generation != self._thumb_generation:
                return
            pixmap = QPixmap()
            if not pixmap.loadFromData(bytes(info), "PNG"):
                self.service._logger.warning("screenshots: failed to decode thumbnail bytes id=%s", detail)
                return
            set_icon(str(detail), pixmap)

        def apply(result) -> None:
            if isinstance(result, tuple) and len(result) == 3:
                _gen, decoded, failures = result
                if failures:
                    self.service._logger.warning(
                        "screenshots: %s background thumbnails unreadable (decoded=%s)", len(failures), decoded
                    )
            if generation == self._thumb_generation:
                self._thumb_worker = None

        self._thumb_worker = start_worker(
            self, task, on_success=apply, on_error=lambda exc: None, on_progress=apply_one
        )

    def _preview_item(self, item: QListWidgetItem) -> None:
        record = self._records.get(str(item.data(Qt.UserRole) or ""))
        if not record:
            return
        path = self.service.resolve_stored_path(record) or self.service.stored_path(record)
        dialog = ScreenshotPreviewDialog(record, path, self, service=self.service)
        dialog.exec()
        if dialog.changed:
            self.reload()
