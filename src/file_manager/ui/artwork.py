"""首页背景图（丝带线稿）的加载与缓存。

素材由 `scripts/build_welcome_art.py` 生成：
    src/file_manager/assets/welcome_hero_dark.png   （墨黑）
    src/file_manager/assets/welcome_hero_light.png  （素白）

素材缺失时不报错，首页退回纯色 + 遮罩，界面仍可用。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap

ASSET_DIR = Path(__file__).resolve().parent.parent / "assets"

HERO_FILES = {
    "dark": "welcome_hero_dark.png",
    "light": "welcome_hero_light.png",
}

_cache: dict[str, QPixmap | None] = {}


def hero_pixmap(scheme: str) -> QPixmap | None:
    """按配色读取原始背景图；读不到返回 None（不抛异常）。"""
    if scheme in _cache:
        return _cache[scheme]
    filename = HERO_FILES.get(scheme)
    pixmap: QPixmap | None = None
    if filename:
        path = ASSET_DIR / filename
        if path.is_file():
            loaded = QPixmap(str(path))
            pixmap = loaded if not loaded.isNull() else None
    _cache[scheme] = pixmap
    return pixmap


def scaled_hero(scheme: str, size: QSize, device_ratio: float = 1.0) -> QPixmap | None:
    """缩放并居中裁切为“铺满”尺寸，避免拉伸变形。"""
    source = hero_pixmap(scheme)
    if source is None or size.isEmpty():
        return None
    ratio = device_ratio if device_ratio > 0 else 1.0
    target_width = max(1, int(size.width() * ratio))
    target_height = max(1, int(size.height() * ratio))
    scale = max(target_width / source.width(), target_height / source.height())
    scaled = source.scaled(
        max(target_width, int(source.width() * scale) + 1),
        max(target_height, int(source.height() * scale) + 1),
        Qt.IgnoreAspectRatio,
        Qt.SmoothTransformation,
    )
    x = max(0, (scaled.width() - target_width) // 2)
    y = max(0, (scaled.height() - target_height) // 2)
    cropped = scaled.copy(x, y, target_width, target_height)
    cropped.setDevicePixelRatio(ratio)
    return cropped
