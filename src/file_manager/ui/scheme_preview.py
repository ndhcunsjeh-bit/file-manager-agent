"""设置页里的配色预览：把首页按所选配色画一遍（标题 + 对话输入框），方便立刻看到差别。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from file_manager.ui import welcome_theme
from file_manager.ui.artwork import scaled_hero

PREVIEW_TITLE = "把电脑里的文件管清楚"
PREVIEW_HINT = "说说你想让我做些什么，例如：找到上周的预算表、清理重复文件"


class SchemePreview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = welcome_theme.scheme(welcome_theme.DEFAULT_SCHEME)
        self._pixmap = None
        self._pixmap_key: tuple | None = None
        self.setMinimumHeight(150)
        self.setMaximumHeight(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_scheme(self, key: str) -> None:
        self._theme = welcome_theme.scheme(key)
        self._pixmap_key = None
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._pixmap_key = None

    def _background(self):
        key = (self._theme.key, self.width(), self.height(), round(self.devicePixelRatioF(), 3))
        if key != self._pixmap_key:
            self._pixmap = scaled_hero(
                self._theme.key,
                QSize(self.width(), self.height()),
                self.devicePixelRatioF(),
            )
            self._pixmap_key = key
        return self._pixmap

    def paintEvent(self, event) -> None:
        del event
        theme = self._theme
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform
        )
        width = float(self.width())
        height = float(self.height())
        frame = QPainterPath()
        frame.addRoundedRect(QRectF(0.5, 0.5, width - 1.0, height - 1.0), 12.0, 12.0)
        painter.setClipPath(frame)
        painter.fillRect(self.rect(), QColor(theme.base))

        pixmap = self._background()
        if pixmap is not None:
            painter.drawPixmap(0, 0, pixmap)

        horizontal = QLinearGradient(0.0, 0.0, width, 0.0)
        for stop, alpha in theme.scrim_stops:
            color = QColor(theme.scrim)
            color.setAlphaF(min(1.0, max(0.0, alpha)))
            horizontal.setColorAt(stop, color)
        painter.fillRect(self.rect(), horizontal)

        eyebrow_font = QFont(self.font())
        eyebrow_font.setPixelSize(9)
        eyebrow_font.setBold(True)
        painter.setFont(eyebrow_font)
        painter.setPen(QColor(theme.eyebrow))
        painter.drawText(
            QRectF(0.0, 16.0, width, 14.0),
            Qt.AlignHCenter,
            "首页 · 背景与输入框预览",
        )

        title_font = QFont(self.font())
        title_font.setPixelSize(20)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor(theme.title))
        painter.drawText(QRectF(0.0, 34.0, width, 28.0), Qt.AlignHCenter, PREVIEW_TITLE)

        hint_font = QFont(self.font())
        hint_font.setPixelSize(9)
        painter.setFont(hint_font)
        painter.setPen(QColor(theme.subtitle))
        painter.drawText(
            QRectF(0.0, 62.0, width, 14.0),
            Qt.AlignHCenter,
            "说出要求，Agent 先只读调查，再给出可核对的计划",
        )

        composer = QRectF(26.0, 86.0, width - 52.0, 46.0)
        painter.setPen(QPen(QColor(theme.composer_border), 1.0))
        painter.setBrush(QColor(theme.composer_bg))
        painter.drawRoundedRect(composer, 14.0, 14.0)

        painter.setFont(hint_font)
        painter.setPen(QColor(theme.composer_hint))
        painter.drawText(
            QRectF(composer.left() + 14.0, composer.top() + 10.0, composer.width() - 70.0, 26.0),
            Qt.AlignLeft | Qt.AlignVCenter,
            PREVIEW_HINT,
        )

        send = QRectF(composer.right() - 46.0, composer.top() + 8.0, 30.0, 30.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme.primary_bg))
        painter.drawEllipse(send)
        painter.setPen(QColor(theme.primary_text))
        arrow_font = QFont(self.font())
        arrow_font.setPixelSize(13)
        arrow_font.setBold(True)
        painter.setFont(arrow_font)
        painter.drawText(send, Qt.AlignCenter, "↑")

        chip = QRectF(composer.left() + 14.0, composer.bottom() - 18.0, 74.0, 12.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme.chip_bg))
        painter.drawRoundedRect(chip, 6.0, 6.0)

        painter.setClipping(False)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QColor(theme.card_border))
        painter.drawPath(frame)
