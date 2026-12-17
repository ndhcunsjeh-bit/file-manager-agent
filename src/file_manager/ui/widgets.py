from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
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

from file_manager.ui.theme import COLORS


class BrandMark(QWidget):
    def __init__(self, size: int = 36, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        scale = self._size / 36.0
        painter.scale(scale, scale)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(COLORS["green"]))
        painter.drawRoundedRect(QRectF(0, 0, 36, 36), 10, 10)
        path = QPainterPath()
        path.moveTo(10, 9)
        path.lineTo(21, 9)
        path.lineTo(27, 15)
        path.lineTo(27, 27)
        path.lineTo(10, 27)
        path.closeSubpath()
        painter.setBrush(QColor("#FFFEFA"))
        painter.drawPath(path)
        painter.setBrush(QColor("#E3F0EC"))
        fold = QPainterPath()
        fold.moveTo(21, 9)
        fold.lineTo(21, 15)
        fold.lineTo(27, 15)
        fold.closeSubpath()
        painter.drawPath(fold)
        pen = QPen(QColor(COLORS["green"]), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        painter.drawLine(QPointF(14, 21), QPointF(17, 24))
        painter.drawLine(QPointF(17, 24), QPointF(23, 18))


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
        "neutral": ("#5C6870", "#F1EFE9", "#DAD5CA"),
        "green": ("#0F514B", "#E3F0EC", "#B6D3CD"),
        "success": ("#176E4A", "#E3F0EC", "#B6D3CD"),
        "amber": ("#A45B08", "#FFF1D9", "#E8C999"),
        "error": ("#B1373D", "#FCE8E8", "#E5B6B8"),
        "dark": ("#FFFEFA", "#17222B", "#17222B"),
    }

    def __init__(self, text: str = "", tone: str = "neutral", parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.set_tone(tone)
        self.setText(text)

    def set_tone(self, tone: str) -> None:
        fg, bg, border = self._tones.get(tone, self._tones["neutral"])
        self.setStyleSheet(
            f"QLabel {{ color: {fg}; background: {bg}; border: 1px solid {border}; "
            "border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600; }}"
        )


class Banner(QFrame):
    _tones = {
        "info": ("#0F514B", "#E3F0EC", "#B6D3CD"),
        "warn": ("#7A4508", "#FFF1D9", "#E8C999"),
        "error": ("#8F2A30", "#FCE8E8", "#E5B6B8"),
        "success": ("#175D40", "#E3F0EC", "#B6D3CD"),
        "neutral": ("#44515A", "#F1EFE9", "#DAD5CA"),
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
    def __init__(self, label: str, value: str = "0", hint: str = "", tone: str = "green", parent=None):
        super().__init__(parent)
        self.setObjectName("StatCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(3)
        self.value_label = QLabel(value)
        self.value_label.setObjectName("Metric")
        color_map = {
            "green": COLORS["green"],
            "amber": COLORS["amber"],
            "error": COLORS["error"],
            "ink": COLORS["ink"],
        }
        self.value_label.setStyleSheet(
            f"font-size: 26px; font-weight: 700; color: {color_map.get(tone, COLORS['green'])};"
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

