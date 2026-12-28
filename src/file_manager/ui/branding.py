"""品牌标识资源：折页标（可按文字颜色着色）与应用图标。

素材由 `scripts/extract_glyph.py` / `scripts/extract_logo.py` 从
`packaging/windows/app_icon_source.png` 抠出，落在 `assets/` 下：

    assets/brand_mark.png  白色折页标（带透明通道，运行时着色）
    assets/app_icon.png    黑色圆角底板 + 白色折页标（窗口与任务栏图标）

素材缺失时不抛异常：界面退回纯文字品牌，窗口图标退回系统默认。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

ASSET_DIR = Path(__file__).resolve().parent.parent / "assets"
MARK_FILE = ASSET_DIR / "brand_mark.png"
ICON_PNG = ASSET_DIR / "app_icon.png"
# Windows 优先用多尺寸 .ico（任务栏/标题栏取图标时最稳），没有就退回 PNG
ICON_ICO = ASSET_DIR / "app.ico"

_mark_source: QPixmap | None = None
_mark_tints: dict[tuple[int, float, str], QPixmap] = {}


def _source_mark() -> QPixmap | None:
    global _mark_source
    if _mark_source is None and MARK_FILE.is_file():
        loaded = QPixmap(str(MARK_FILE))
        _mark_source = loaded if not loaded.isNull() else QPixmap()
    if _mark_source is None or _mark_source.isNull():
        return None
    return _mark_source


def mark_pixmap(size: int, ink: str, device_ratio: float = 1.0) -> QPixmap | None:
    """返回按 `ink` 着色的折页标，已按设备像素比放大，可直接 drawPixmap。"""
    source = _source_mark()
    if source is None or size <= 0:
        return None
    ratio = device_ratio if device_ratio > 0 else 1.0
    key = (size, round(ratio, 3), ink.lower())
    cached = _mark_tints.get(key)
    if cached is not None:
        return cached

    pixels = max(1, int(round(size * ratio)))
    scaled = source.scaled(
        pixels,
        pixels,
        Qt.KeepAspectRatio,
        Qt.SmoothTransformation,
    )
    tinted = QPixmap(scaled.size())
    tinted.fill(Qt.transparent)
    painter = QPainter(tinted)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    painter.drawPixmap(0, 0, scaled)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), QColor(ink))
    painter.end()
    tinted.setDevicePixelRatio(ratio)
    _mark_tints[key] = tinted
    return tinted


def app_icon() -> QIcon:
    """窗口 / 任务栏图标：黑色圆角底板上的白色折页标（带透明通道）。"""
    icon = QIcon()
    if ICON_ICO.is_file():
        icon.addFile(str(ICON_ICO))
    elif ICON_PNG.is_file():
        icon.addFile(str(ICON_PNG))
    return icon
