"""顶栏即菜单栏：仿 ChatGPT 桌面版的单条顶栏。

左侧为侧边栏开关与前进/后退导航，中间是「文件 / 编辑 / 视图 / 帮助」四个菜单，
右侧在 Windows 上自绘最小化 / 最大化 / 关闭按钮：通过 WM_NCCALCSIZE 把客户区扩到
整个窗口、再用 WM_NCHITTEST 接管拖动与八向缩放，视觉上只保留这一条栏。
非 Windows 平台保留系统标题栏，本行只承载导航与菜单。
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QMenuBar, QPushButton

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
HTCLIENT = 1
HTCAPTION = 2
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17
MONITOR_DEFAULTTONEAREST = 0x2
RESIZE_BORDER = 6

ICON_IDLE = "#FFFFFF"
ICON_DIM = "#5A5A5A"
ICON_BRIGHT = "#FFFFFF"


def frameless_active() -> bool:
    """是否接管窗口边框（仅 Windows；可用环境变量回退到系统标题栏）。"""
    if sys.platform != "win32":
        return False
    return os.environ.get("FILE_MANAGER_NATIVE_TITLE", "") != "1"


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]


def _make_icon(paint) -> QIcon:
    """按屏幕设备像素比绘制图标，避免高缩放屏上 1x 位图被放大发虚。"""
    ratio = 1.0
    app = QApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    if screen is not None:
        ratio = screen.devicePixelRatio() or 1.0
    ratio = max(1.0, float(ratio))
    pixels = int(round(18 * ratio))
    pixmap = QPixmap(pixels, pixels)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    painter.scale(ratio, ratio)
    paint(painter)
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return QIcon(pixmap)


def panel_icon(color: str = ICON_IDLE) -> QIcon:
    """侧边栏开关：圆角面板 + 左侧分隔线（对应“收起/展开侧边栏”）。"""

    def paint(p: QPainter) -> None:
        p.setPen(QPen(QColor(color), 1.3))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(2.6, 3.6, 12.8, 10.8), 2.6, 2.6)
        p.drawLine(QPointF(7.6, 3.9), QPointF(7.6, 14.1))

    return _make_icon(paint)


def chevron_icon(direction: str, color: str = ICON_IDLE) -> QIcon:
    def paint(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        if direction == "left":
            p.drawLine(10.5, 4.5, 6.5, 9.0)
            p.drawLine(6.5, 9.0, 10.5, 13.5)
        else:
            p.drawLine(7.5, 4.5, 11.5, 9.0)
            p.drawLine(11.5, 9.0, 7.5, 13.5)

    return _make_icon(paint)


def compose_icon(color: str = ICON_BRIGHT) -> QIcon:
    def paint(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(2.8, 4.8, 10.4, 10.4), 2.2, 2.2)
        p.drawLine(10.2, 7.6, 15.2, 2.6)

    return _make_icon(paint)


def file_icon(color: str = ICON_BRIGHT) -> QIcon:
    def paint(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(4.2, 2.8, 9.6, 12.4), 2.0, 2.0)
        p.drawLine(7.0, 8.2, 11.0, 8.2)
        p.drawLine(7.0, 11.2, 11.0, 11.2)

    return _make_icon(paint)


def screenshot_icon(color: str = ICON_BRIGHT) -> QIcon:
    def paint(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(2.8, 4.0, 12.4, 10.0), 2.0, 2.0)
        p.drawLine(4.8, 12.0, 8.0, 8.4)
        p.drawLine(8.0, 8.4, 10.2, 10.8)
        p.drawLine(10.2, 10.8, 12.0, 8.8)
        p.drawLine(12.0, 8.8, 13.8, 11.4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(11.8, 6.9), 1.0, 1.0)

    return _make_icon(paint)


def _win_min_icon(color: str = ICON_BRIGHT) -> QIcon:
    def paint(p: QPainter) -> None:
        p.setPen(QPen(QColor(color), 1.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(5.0, 12.0, 13.0, 12.0)

    return _make_icon(paint)


def _win_max_icon(color: str = ICON_BRIGHT) -> QIcon:
    def paint(p: QPainter) -> None:
        p.setPen(QPen(QColor(color), 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(4.5, 4.5, 9.0, 9.0), 1.5, 1.5)

    return _make_icon(paint)


def _win_restore_icon(color: str = ICON_BRIGHT) -> QIcon:
    def paint(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(6.5, 6.5, 8.0, 8.0), 1.5, 1.5)
        p.drawLine(3.5, 11.0, 3.5, 3.5)
        p.drawLine(3.5, 3.5, 11.0, 3.5)

    return _make_icon(paint)


def _win_close_icon(color: str = "#FFFFFF") -> QIcon:
    def paint(p: QPainter) -> None:
        pen = QPen(QColor(color), 1.4, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(5.5, 5.5, 12.5, 12.5)
        p.drawLine(12.5, 5.5, 5.5, 12.5)

    return _make_icon(paint)


class TitleBar(QFrame):
    """单条顶栏：侧边栏开关 + 前进后退 + 菜单 + （Windows）窗口按钮。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TitleBar")
        self.setFixedHeight(40)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 0, 0, 0)
        layout.setSpacing(2)

        self._icon_idle = ICON_IDLE
        self._icon_dim = ICON_DIM
        self._icon_bright = ICON_BRIGHT
        self._icon_close = "#FFFFFF"
        self.toggle_button = self._bar_button("TitleBarButton", "显示或隐藏侧边栏（Ctrl+B）")
        self.toggle_button.setIcon(panel_icon(self._icon_idle))
        self.back_button = self._bar_button("TitleBarButton", "回到上一个页面")
        self.forward_button = self._bar_button("TitleBarButton", "前往下一个页面")
        for button in (self.toggle_button, self.back_button, self.forward_button):
            layout.addWidget(button)
        self.set_nav_state(False, False)

        layout.addSpacing(6)
        self.menubar = QMenuBar(self)
        self.menubar.setObjectName("AppMenuBar")
        layout.addWidget(self.menubar)
        layout.addStretch(1)

        self.min_button = self._bar_button("WinButton", "最小化")
        self.min_button.setIcon(_win_min_icon(self._icon_bright))
        self.max_button = self._bar_button("WinButton", "最大化")
        self.max_button.setIcon(_win_max_icon(self._icon_bright))
        self.close_button = self._bar_button("WinClose", "关闭")
        self.close_button.setIcon(_win_close_icon(self._icon_close))
        for button in (self.min_button, self.max_button, self.close_button):
            layout.addWidget(button)

    @staticmethod
    def _bar_button(object_name: str, tooltip: str) -> QPushButton:
        button = QPushButton()
        button.setObjectName(object_name)
        button.setToolTip(tooltip)
        button.setCursor(Qt.PointingHandCursor)
        return button

    def hide_window_buttons(self) -> None:
        for button in (self.min_button, self.max_button, self.close_button):
            button.hide()

    def set_nav_state(self, back_enabled: bool, forward_enabled: bool) -> None:
        self.back_button.setEnabled(back_enabled)
        self.forward_button.setEnabled(forward_enabled)
        self.back_button.setIcon(
            chevron_icon("left", self._icon_idle if back_enabled else self._icon_dim)
        )
        self.forward_button.setIcon(
            chevron_icon("right", self._icon_idle if forward_enabled else self._icon_dim)
        )

    def set_light(self, light: bool) -> None:
        """浅色外壳时把自绘图标换成深色，避免白底上看不见。"""
        self._icon_idle = "#4A5764" if light else ICON_IDLE
        self._icon_dim = "#B9C2CC" if light else ICON_DIM
        self._icon_bright = "#3D4B58" if light else ICON_BRIGHT
        self._icon_close = "#3D4B58" if light else "#FFFFFF"
        self.toggle_button.setIcon(panel_icon(self._icon_idle))
        self.set_nav_state(self.back_button.isEnabled(), self.forward_button.isEnabled())
        self.set_max_glyph(self.max_button.toolTip() == "还原")
        self.close_button.setIcon(_win_close_icon(self._icon_close))

    def set_max_glyph(self, maximized: bool) -> None:
        self.max_button.setIcon(
            _win_restore_icon(self._icon_bright)
            if maximized
            else _win_max_icon(self._icon_bright)
        )
        self.max_button.setToolTip("还原" if maximized else "最大化")

    def mouseDoubleClickEvent(self, event) -> None:
        if frameless_active() and self.childAt(event.position().toPoint()) is None:
            window = self.window()
            if window.isMaximized():
                window.showNormal()
            else:
                window.showMaximized()
            return
        super().mouseDoubleClickEvent(event)


DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2


class FramelessMixin:
    """Windows 上把客户区扩到整窗，并接管标题栏拖动与边缘缩放。"""

    def showEvent(self, event):
        super().showEvent(event)
        if frameless_active():
            self._apply_round_corners()

    def _apply_round_corners(self) -> None:
        """Win11 原生圆角（DWM），弧度与系统/参考应用一致；Win10 或失败时保持直角。"""
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            pref = ctypes.c_int(DWMWCP_ROUND)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
            )
        except Exception:
            pass

    def nativeEvent(self, eventType, message):
        if not frameless_active():
            return super().nativeEvent(eventType, message)
        try:
            if bytes(eventType) != b"windows_generic_MSG":
                return super().nativeEvent(eventType, message)
            address = message if isinstance(message, int) else int(message)
            msg = wintypes.MSG.from_address(address)
        except Exception:
            return super().nativeEvent(eventType, message)
        if msg.message == WM_NCCALCSIZE and msg.wParam:
            try:
                if self.isMaximized():
                    params = _NCCALCSIZE_PARAMS.from_address(msg.lParam)
                    target = params.rgrc[0]
                    monitor = ctypes.windll.user32.MonitorFromRect(
                        ctypes.byref(target), MONITOR_DEFAULTTONEAREST
                    )
                    info = wintypes.MONITORINFO()
                    info.cbSize = ctypes.sizeof(info)
                    ctypes.windll.user32.GetMonitorInfoW(monitor, ctypes.byref(info))
                    work = info.rcWork
                    target.left, target.top = work.left, work.top
                    target.right, target.bottom = work.right, work.bottom
            except Exception:
                pass
            return True, 0
        if msg.message == WM_NCHITTEST:
            try:
                return True, self._frameless_hit_test(msg.lParam)
            except Exception:
                return True, HTCLIENT
        return super().nativeEvent(eventType, message)

    def _frameless_hit_test(self, lparam: int) -> int:
        x = lparam & 0xFFFF
        if x > 0x7FFF:
            x -= 0x10000
        y = (lparam >> 16) & 0xFFFF
        if y > 0x7FFF:
            y -= 0x10000
        dpr = self.devicePixelRatioF() or 1.0
        local = self.mapFromGlobal(QPoint(int(x / dpr), int(y / dpr)))
        if not self.isMaximized():
            left = local.x() < RESIZE_BORDER
            right = local.x() >= self.width() - RESIZE_BORDER
            top = local.y() < RESIZE_BORDER
            bottom = local.y() >= self.height() - RESIZE_BORDER
            if top and left:
                return HTTOPLEFT
            if top and right:
                return HTTOPRIGHT
            if bottom and left:
                return HTBOTTOMLEFT
            if bottom and right:
                return HTBOTTOMRIGHT
            if left:
                return HTLEFT
            if right:
                return HTRIGHT
            if top:
                return HTTOP
            if bottom:
                return HTBOTTOM
        bar = getattr(self, "titlebar", None)
        if bar is not None and bar.isVisible():
            in_bar = bar.mapFromGlobal(self.mapToGlobal(local))
            if bar.rect().contains(in_bar) and bar.childAt(in_bar) is None:
                return HTCAPTION
        return HTCLIENT
