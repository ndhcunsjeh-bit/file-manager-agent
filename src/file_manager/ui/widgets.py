from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from file_manager.ui.branding import mark_pixmap
from file_manager.ui.theme import COLORS
from file_manager.ui.titlebar import compose_icon, file_icon, screenshot_icon


class BrandMark(QWidget):
    """折页标：读 assets/brand_mark.png，按墨色着色后等比绘制。

    深色底用白墨（ink="#FFFFFF"），浅色底用近黑墨；
    素材缺失时控件留空，界面不报错。
    """

    def __init__(self, size: int = 36, parent=None, *, ink: str = "#FFFFFF"):
        super().__init__(parent)
        self._size = size
        self._ink = ink
        self.setFixedSize(size, size)

    def set_ink(self, ink: str) -> None:
        if ink and ink != self._ink:
            self._ink = ink
            self.update()

    def paintEvent(self, event) -> None:
        del event
        pixmap = mark_pixmap(self._size, self._ink, self.devicePixelRatioF())
        if pixmap is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawPixmap(0, 0, pixmap)


class NewTaskPanel(QFrame):
    """侧边栏「新建任务」：点击展开，选文件整理或截图管理。

    两个入口对应应用的两块能力：文件整理（课件归档流程）与截图管理（截图库）。
    选中后自动收起，动作通过 action_selected 交给主窗口。
    """

    action_selected = Signal(str)

    OPTIONS = (
        ("files", "文件整理", "把课件按课程归档、去重", file_icon),
        ("screenshots", "截图管理", "收集截图、识别文字", screenshot_icon),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("NewTaskPanel")
        self._light = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.header = QPushButton()
        self.header.setObjectName("SideActionButton")
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.clicked.connect(self.toggle)
        layout.addWidget(self.header)

        self.body = QFrame()
        self.body.setObjectName("NewTaskBody")
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(6, 6, 6, 6)
        body_layout.setSpacing(2)
        self.option_buttons: dict[str, QPushButton] = {}
        for key, label, hint, icon_factory in self.OPTIONS:
            button = QPushButton(f"  {label}")
            button.setObjectName("NewTaskOption")
            button.setToolTip(hint)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda checked=False, name=key: self._choose(name))
            body_layout.addWidget(button)
            self.option_buttons[key] = button
        self._expanded = True  # 两个入口默认展开，随时可收起
        self.body.setVisible(self._expanded)
        layout.addWidget(self.body)

        self._refresh_visuals()

    # ---------------------------------------------------------------- 状态
    @property
    def expanded(self) -> bool:
        return self._expanded

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.body.setVisible(self._expanded)
        self._refresh_visuals()

    def collapse(self) -> None:
        self.set_expanded(False)

    def set_light(self, light: bool) -> None:
        if light == self._light:
            return
        self._light = light
        self._refresh_visuals()

    # ---------------------------------------------------------------- 内部
    def _ink(self) -> str:
        return "#3D4B58" if self._light else "#D9D9D9"

    def _refresh_visuals(self) -> None:
        expanded = self._expanded
        arrow = "▴" if expanded else "▾"
        self.header.setText(f"新建任务  {arrow}")
        self.header.setIcon(compose_icon(self._ink()))
        self.header.setToolTip("收起" if expanded else "选择文件整理或截图管理")
        for key, _label, _hint, icon_factory in self.OPTIONS:
            self.option_buttons[key].setIcon(icon_factory(self._ink()))

    def _choose(self, key: str) -> None:
        self.collapse()
        self.action_selected.emit(key)


class ElidedLabel(QLabel):
    def __init__(self, text: str = "", mode: Qt.TextElideMode = Qt.ElideMiddle, parent=None):
        super().__init__(parent)
        self._full_text = text
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self._refresh()

    def fullText(self) -> str:
        return self._full_text

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self) -> None:
        metrics = self.fontMetrics()
        elided = metrics.elidedText(self._full_text, self._mode, max(10, self.width() - 2))
        super().setText(elided)


class Badge(QLabel):
    _tones = {
        "neutral": ("#B4B4B4", "#2A2A2A", "#3D3D3D"),
        "brand": ("#A8C3FA", "#26364F", "#3D5583"),
        "success": ("#9FD3A9", "#1E3024", "#3A5A40"),
        "amber": ("#E5C07B", "#3A2F1B", "#6B5636"),
        "error": ("#EF9A9A", "#3A2224", "#6B3A3D"),
        "dark": ("#171717", "#FFFFFF", "#FFFFFF"),
    }
    # 浅色外壳（素白配色）下的同一批语义色：深字 + 淡底 + 浅描边
    _tones_light = {
        "neutral": ("#5C6870", "#EEF2F8", "#D9E2EF"),
        "brand": ("#2A54C4", "#E4EBFC", "#C7D5F6"),
        "success": ("#1E6B34", "#E6F5E9", "#C4E6CC"),
        "amber": ("#8A5B12", "#FDF3E0", "#EBD5A8"),
        "error": ("#A5322F", "#FBEAEA", "#EFC6C6"),
        "dark": ("#FFFFFF", "#2A2A2A", "#2A2A2A"),
    }

    def __init__(self, text: str = "", tone: str = "neutral", parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._tone = tone
        self._light = False
        self.set_tone(tone)
        self.setText(text)

    @classmethod
    def colors(cls, tone: str, light: bool = False) -> tuple[str, str, str]:
        palette = cls._tones_light if light else cls._tones
        return palette.get(tone, palette["neutral"])

    def set_surface(self, light: bool) -> None:
        """浅色外壳时改用浅底深字配色。"""
        self._light = light
        self.set_tone(self._tone)

    def set_tone(self, tone: str) -> None:
        self._tone = tone
        fg, bg, border = self.colors(tone, self._light)
        self.setStyleSheet(
            f"QLabel {{ color: {fg}; background: {bg}; border: 1px solid {border}; "
            "border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600; }"
        )


class Banner(QFrame):
    _tones = {
        "info": ("#A8C3FA", "#26364F", "#3D5583"),
        "warn": ("#E5C07B", "#3A2F1B", "#6B5636"),
        "error": ("#F2B8BA", "#3A2224", "#6B3A3D"),
        "success": ("#9FD3A9", "#1E3024", "#3A5A40"),
        "neutral": ("#C9C9C9", "#2A2A2A", "#3D3D3D"),
    }

    def __init__(self, text: str = "", tone: str = "info", parent=None):
        super().__init__(parent)
        self._label = QLabel()
        self._label.setWordWrap(True)
        self._label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.addWidget(self._label, 1)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.set_message(text, tone)
        self.setVisible(bool(text))

    def set_message(self, text: str, tone: str = "info") -> None:
        fg, bg, border = self._tones.get(tone, self._tones["info"])
        self.setStyleSheet(
            f"QFrame {{ background: {bg}; border: 1px solid {border}; border-radius: 9px; }}"
            f"QLabel {{ color: {fg}; background: transparent; border: none; }}"
        )
        self._label.setText(text)
        self.setVisible(bool(text))

    def clear(self) -> None:
        self._label.clear()
        self.setVisible(False)


class Card(QFrame):
    def __init__(self, parent=None, *, object_name: str = "Card"):
        super().__init__(parent)
        self.setObjectName(object_name)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(20, 18, 20, 18)
        self.body.setSpacing(12)


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        text_layout = QVBoxLayout()
        text_layout.setSpacing(4)
        self.title = QLabel(title)
        self.title.setObjectName("PageTitle")
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("Subtitle")
        self.subtitle.setWordWrap(True)
        text_layout.addWidget(self.title)
        text_layout.addWidget(self.subtitle)
        layout.addLayout(text_layout, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        layout.addLayout(self.actions)


class StatCard(QFrame):
    def __init__(self, label: str, value: str = "0", hint: str = "", tone: str = "brand", parent=None):
        super().__init__(parent)
        self.setObjectName("StatCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(3)
        self.value_label = QLabel(value)
        self.value_label.setObjectName("Metric")
        color_map = {
            "brand": COLORS["accent"],
            "amber": COLORS["amber"],
            "error": COLORS["error"],
            "ink": COLORS["ink"],
        }
        self.value_label.setStyleSheet(
            f"font-size: 26px; font-weight: 700; color: {color_map.get(tone, COLORS['brand'])};"
        )
        self.title_label = QLabel(label)
        self.title_label.setStyleSheet("font-weight: 600;")
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("Subtle")
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.value_label)
        layout.addWidget(self.title_label)
        layout.addWidget(self.hint_label)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)


class SpinnerBar(QProgressBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 0)
        self.setTextVisible(False)
        self.setFixedHeight(6)

    def start(self) -> None:
        self.setRange(0, 0)
        self.setVisible(True)

    def stop(self) -> None:
        self.setRange(0, 1)
        self.setValue(1)
        self.setVisible(False)


def make_button(text: str, role: str = "SecondaryButton", parent=None) -> QPushButton:
    button = QPushButton(text, parent)
    button.setObjectName(role)
    button.setCursor(Qt.PointingHandCursor)
    return button


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())

