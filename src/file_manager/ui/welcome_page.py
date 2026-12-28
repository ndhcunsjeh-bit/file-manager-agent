from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from file_manager import __version__
from file_manager.ui import welcome_theme
from file_manager.ui.artwork import scaled_hero
from file_manager.ui.widgets import Banner, BrandMark, SpinnerBar, make_button

PROMPT_PLACEHOLDER = "说说你想让我做些什么，例如：找到上周的预算表、整理下载文件夹、清理重复文件"

PRESETS = (
    "帮我找到上周修改过的预算表和表格。",
    "整理下载文件夹，把重复的文件移入隔离区。",
    "看看工作区里有哪些重复或占空间的大文件。",
)

BOUNDARIES = (
    ("本地文件 · 授权范围扫描", "只访问你授权的工作区与索引目录。工作区课件索引解析 PDF/PPTX/DOCX，智能检索目录索引覆盖任意扩展名的全部文件（表格、图片、代码、压缩包等）。"),
    ("云端模型 · 最小发送", "只在发送任务或测试连接时访问你配置的服务；只发送必要相对路径、元数据、受控摘要与工具观察。"),
    ("你的决定权 · 逐项确认", "模型只提出计划，不能直接写入。你逐项勾选并确认后才会移动文件；结果可核对、可逆序撤销。"),
)


class ComposerEdit(QPlainTextEdit):
    """回车发送、Shift+回车换行的输入框。"""

    submitted = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ComposerEdit")
        self.setPlaceholderText(PROMPT_PLACEHOLDER)
        self.setFrameShape(QFrame.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setTabChangesFocus(True)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (
            event.modifiers() & Qt.ShiftModifier
        ):
            self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class SendButton(QWidget):
    """圆形发送按钮：自己画圆和箭头，避免 QSS 圆角在缩放/高 DPI 下失真。"""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(38, 38)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip("发送消息（Enter）")
        self._bg = QColor("#3A6AE0")
        self._hover = QColor("#2A54C4")
        self._fg = QColor("#FFFFFF")
        self._hovered = False
        self._pressed = False

    def set_colors(self, background: str, hover: str, foreground: str) -> None:
        self._bg = QColor(background)
        self._hover = QColor(hover)
        self._fg = QColor(foreground)
        self.update()

    def click(self) -> None:
        if self.isEnabled():
            self.clicked.emit()

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        if not self.isEnabled():
            color = QColor(self._bg)
            color.setAlpha(130)
            painter.setPen(QPen(QColor(self._bg), 1.0))
        else:
            color = self._hover if (self._hovered or self._pressed) else self._bg
            painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(rect)
        if self.hasFocus():
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(self._hover), 2.0))
            painter.drawEllipse(rect.adjusted(2.5, 2.5, -2.5, -2.5))

        arrow = QPen(QColor(self._fg), 2.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(arrow)
        painter.setBrush(Qt.NoBrush)
        center = rect.center()
        top = center.y() - 7.0
        bottom = center.y() + 7.0
        painter.drawLine(center.x(), bottom, center.x(), top)
        painter.drawLine(center.x() - 5.5, top + 5.5, center.x(), top)
        painter.drawLine(center.x() + 5.5, top + 5.5, center.x(), top)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            if self.rect().contains(event.position().toPoint()):
                self.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class WelcomePage(QWidget):
    """首页：丝带线稿背景 + 对话式输入框 + 黑/白两套配色。

    背景图只是装饰层，不影响任何文件操作；配色在「设置 → 外观」里切换。
    """

    choose_folder_requested = Signal()
    use_demo_requested = Signal()
    privacy_requested = Signal()
    prompt_submitted = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self._scheme = welcome_theme.scheme(welcome_theme.DEFAULT_SCHEME)
        self._hero_key: tuple | None = None
        self._hero_pixmap = None
        self._build_ui()
        self.set_scheme(self._scheme.key)

    # ---------------------------------------------------------------- 构建界面
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(40, 24, 40, 20)
        outer.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(11)
        self.brand = BrandMark(28)
        header.addWidget(self.brand, 0, Qt.AlignVCenter)
        brand_column = QVBoxLayout()
        brand_column.setSpacing(0)
        self.brand_name = QLabel("文件管理器")
        self.brand_name.setObjectName("BrandName")
        self.brand_sub = QLabel("个人文件管理 Agent · 安全执行版")
        self.brand_sub.setObjectName("BrandSub")
        brand_column.addWidget(self.brand_name)
        brand_column.addWidget(self.brand_sub)
        header.addLayout(brand_column)
        header.addStretch(1)
        self.privacy_link = make_button("隐私与数据边界", "GhostButton")
        self.privacy_link.clicked.connect(self.privacy_requested)
        header.addWidget(self.privacy_link, 0, Qt.AlignVCenter)
        outer.addLayout(header)

        outer.addStretch(2)

        center = QWidget()
        center.setMaximumWidth(880)
        column = QVBoxLayout(center)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(14)

        self.eyebrow = QLabel("文件管理 Agent · 只读调查 · 确认后执行")
        self.eyebrow.setObjectName("WelcomeEyebrow")
        self.eyebrow.setAlignment(Qt.AlignCenter)
        self.title_label = QLabel("把电脑里的文件管清楚")
        self.title_label.setObjectName("WelcomeTitle")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.subtitle = QLabel(
            "找文件、清理重复、整理下载、管理截图、删除到隔离区——说出你想让我做些什么，"
            "Agent 先只读调查、必要时追问，再给出可逐项勾选的计划；只有你确认后才会改动文件，"
            "删除只是移入隔离区，可随时恢复。"
        )
        self.subtitle.setObjectName("WelcomeSubtitle")
        self.subtitle.setWordWrap(True)
        self.subtitle.setAlignment(Qt.AlignCenter)
        self.subtitle.setMaximumWidth(760)
        self.subtitle.setMinimumHeight(48)
        heading = QHBoxLayout()
        heading.setSpacing(12)
        heading.addStretch(1)
        self.hero_mark = BrandMark(44)
        heading.addWidget(self.hero_mark, 0, Qt.AlignVCenter)
        heading.addWidget(self.title_label, 0, Qt.AlignVCenter)
        self.hero_pill = QLabel(f"v{__version__}")
        self.hero_pill.setObjectName("HeroPill")
        heading.addWidget(self.hero_pill, 0, Qt.AlignVCenter)
        heading.addStretch(1)

        column.addWidget(self.eyebrow)
        column.addLayout(heading)
        column.addWidget(self.subtitle, 0)

        column.addSpacing(4)
        column.addWidget(self._build_composer())

        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addStretch(1)
        self.choose_button = make_button("选择工作区文件夹", "PrimaryButton")
        self.choose_button.clicked.connect(self.choose_folder_requested)
        self.demo_button = make_button("用虚构示例体验", "SecondaryButton")
        self.demo_button.clicked.connect(self.use_demo_requested)
        actions.addWidget(self.choose_button)
        actions.addWidget(self.demo_button)
        actions.addStretch(1)
        column.addLayout(actions)

        chips = QHBoxLayout()
        chips.setSpacing(8)
        chips.addStretch(1)
        self.boundary_chips = []
        for text, tip in BOUNDARIES:
            chip = make_button(text, "BoundaryChip")
            chip.setToolTip(tip)
            chip.clicked.connect(self.privacy_requested)
            chips.addWidget(chip)
            self.boundary_chips.append(chip)
        chips.addStretch(1)
        column.addLayout(chips)

        outer.addWidget(center, 0, Qt.AlignHCenter)
        outer.addStretch(3)

        self.banner = Banner("", "warn")
        outer.addWidget(self.banner)
        self.progress = SpinnerBar()
        self.progress.setVisible(False)
        outer.addWidget(self.progress)
        self.busy_label = QLabel("")
        self.busy_label.setObjectName("Subtle")
        self.busy_label.setAlignment(Qt.AlignCenter)
        self.busy_label.setVisible(False)
        outer.addWidget(self.busy_label)

        self.footer = QLabel(
            "支持 Windows 10 22H2 / Windows 11 x64 · 示例文件全部为虚构资料 · "
            "未配置模型也可浏览文件库与历史"
        )
        self.footer.setObjectName("WelcomeFooter")
        self.footer.setWordWrap(True)
        self.footer.setAlignment(Qt.AlignCenter)
        outer.addWidget(self.footer)

    def _build_composer(self) -> QFrame:
        composer = QFrame()
        composer.setObjectName("Composer")
        composer.setFixedHeight(132)
        box = QVBoxLayout(composer)
        box.setContentsMargins(16, 14, 14, 12)
        box.setSpacing(8)

        self.prompt = ComposerEdit()
        self.prompt.setFixedHeight(56)
        self.prompt.submitted.connect(self._submit_prompt)
        box.addWidget(self.prompt, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        for preset in PRESETS:
            chip = make_button(_short_preset(preset), "ComposerChip")
            chip.setToolTip(preset)
            chip.clicked.connect(lambda checked=False, text=preset: self._use_preset(text))
            bottom.addWidget(chip)
        bottom.addStretch(1)
        self.send_button = SendButton()
        self.send_button.clicked.connect(self._submit_prompt)
        bottom.addWidget(self.send_button, 0, Qt.AlignVCenter)
        box.addLayout(bottom)
        return composer

    def _use_preset(self, text: str) -> None:
        self.prompt.setPlainText(text)
        self.prompt.setFocus()
        cursor = self.prompt.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.prompt.setTextCursor(cursor)

    def _submit_prompt(self) -> None:
        text = self.prompt.toPlainText().strip()
        if not text:
            self.prompt.setFocus()
            return
        self.prompt_submitted.emit(text)

    # ------------------------------------------------------------------ 配色
    @property
    def scheme(self) -> str:
        return self._scheme.key

    def set_scheme(self, key: str) -> None:
        theme = welcome_theme.scheme(key)
        self._scheme = theme
        self._hero_key = None
        self._hero_pixmap = None
        self.setStyleSheet(welcome_theme.page_stylesheet(theme))
        self.brand.set_ink(theme.mark_ink)
        self.hero_mark.set_ink(theme.mark_ink)
        palette = self.prompt.palette()
        palette.setColor(QPalette.PlaceholderText, QColor(theme.composer_hint))
        self.prompt.setPalette(palette)
        self.send_button.set_colors(
            theme.primary_bg, theme.primary_hover, theme.primary_text
        )
        self.update()

    # ------------------------------------------------------------------ 背景
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._hero_key = None

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._hero_key = None

    def _background(self):
        key = (self._scheme.key, self.width(), self.height(), round(self.devicePixelRatioF(), 3))
        if key != self._hero_key:
            self._hero_pixmap = scaled_hero(
                self._scheme.key,
                QSize(self.width(), self.height()),
                self.devicePixelRatioF(),
            )
            self._hero_key = key
        return self._hero_pixmap

    def paintEvent(self, event) -> None:
        del event
        theme = self._scheme
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = self.rect()
        width = max(1, rect.width())
        height = max(1, rect.height())
        pixmap = self._background()
        if pixmap is None:
            painter.fillRect(rect, QColor(theme.base))
        else:
            painter.drawPixmap(0, 0, pixmap)

        horizontal = QLinearGradient(0.0, 0.0, float(width), 0.0)
        for stop, alpha in theme.scrim_stops:
            color = QColor(theme.scrim)
            color.setAlphaF(min(1.0, max(0.0, alpha)))
            horizontal.setColorAt(stop, color)
        painter.fillRect(rect, horizontal)

        band_top = height * theme.bottom_start
        vertical = QLinearGradient(0.0, band_top, 0.0, float(height))
        for stop, alpha in theme.bottom_stops:
            color = QColor(theme.scrim)
            color.setAlphaF(min(1.0, max(0.0, alpha)))
            vertical.setColorAt(stop, color)
        painter.fillRect(QRectF(0.0, band_top, float(width), float(height) - band_top), vertical)

    # ------------------------------------------------------------------ 状态
    def set_busy(self, busy: bool, message: str = "") -> None:
        self.choose_button.setEnabled(not busy)
        self.demo_button.setEnabled(not busy)
        self.send_button.setEnabled(not busy)
        self.prompt.setReadOnly(busy)
        if busy:
            self.progress.start()
            self.busy_label.setText(message)
            self.busy_label.setVisible(True)
        else:
            self.progress.stop()
            self.busy_label.clear()
            self.busy_label.setVisible(False)

    def show_error(self, message: str) -> None:
        self.banner.set_message(message, "error")

    def focus_prompt(self) -> None:
        self.prompt.setFocus()


def _short_preset(text: str) -> str:
    return text.split("，")[0].rstrip("。")
