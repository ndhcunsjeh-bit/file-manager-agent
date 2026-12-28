r"""生成首页英雄背景图：墨黑 / 素白两套配色。

构建素材时运行（只用 PySide6 渲染，无额外依赖）：

    .venvScriptspython.exe scriptsuild_welcome_art.py

输出：src/file_manager/assets/welcome_hero_dark.png 与 welcome_hero_light.png
"""

from __future__ import annotations

import math
import os
import random
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
    QRadialGradient,
)

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src" / "file_manager" / "assets"

SCALE = 2  # 超采样倍数，缩小后线条更细腻

THEMES = {
    "dark": {
        "width": 2048,
        "height": 1280,
        "background": [
            (0.00, "#04060A"),
            (0.40, "#070C14"),
            (0.74, "#0A1622"),
            (1.00, "#04070B"),
        ],
        "nebulae": [
            (0.26, 0.40, 0.58, "#123A5E", 120),
            (0.60, 0.70, 0.52, "#0E2B47", 110),
            (0.88, 0.30, 0.46, "#102A44", 80),
        ],
        "lines": ["#EAF3FA", "#C6DCEC", "#9FC1DA", "#7FA8CA"],
        "line_alpha": (0.05, 0.50),
        "glow": "#4186BC",
        "glow_gain": 0.30,
        "vignette": 170,
    },
    "light": {
        "width": 2048,
        "height": 1280,
        "background": [
            (0.00, "#F9FCFF"),
            (0.42, "#F2F7FD"),
            (0.76, "#E8EFFA"),
            (1.00, "#F4F8FD"),
        ],
        "nebulae": [
            (0.26, 0.40, 0.58, "#D7E5F8", 135),
            (0.60, 0.70, 0.52, "#DDE9F8", 125),
            (0.88, 0.30, 0.46, "#E2ECF9", 105),
        ],
        "lines": ["#20344A", "#2C455E", "#3A5670", "#4B6A86"],
        "line_alpha": (0.05, 0.44),
        "glow": "#7288A0",
        "glow_gain": 0.22,
        "vignette": 30,
    },
}


def _baseline(t: float) -> float:
    """主曲线（归一化 y）：左侧缓坡上升，中偏右隆起，右侧陡降。"""
    hump = math.sin(math.pi * (0.04 + 0.94 * t)) ** 1.15
    return 0.660 - 0.300 * hump + 0.240 * (t ** 3.4)


def _light_envelope(t: float) -> float:
    """沿 x 的明暗包络：两处高光 + 一处右侧余辉。"""
    first = math.exp(-(((t - 0.20) / 0.17) ** 2))
    second = math.exp(-(((t - 0.58) / 0.15) ** 2))
    third = math.exp(-(((t - 0.86) / 0.13) ** 2))
    return 0.10 + 0.62 * first + 1.0 * second + 0.50 * third


def _line_profile(index: int, total: int, rng: random.Random):
    u = index / max(1, total - 1)
    # 透视式间距 + 束状聚拢，避免过于机械的等距
    spread = -0.140 + 0.760 * (u ** 1.42)
    spread += 0.016 * math.sin(u * 21.0 + 0.7) + 0.008 * math.sin(u * 47.0)
    amp = 0.008 + 0.070 * (u ** 1.3)
    freq = 0.50 + 0.90 * u
    phase = 0.42 * u ** 1.6 + rng.uniform(-0.06, 0.06)
    weight = 0.30 + 0.70 * math.sin(math.pi * min(1.0, 0.06 + u * 0.98)) ** 0.7
    return spread, amp, freq, phase, weight


def _line_polygon(
    spread: float, amp: float, freq: float, phase: float, width: int, height: int
) -> QPolygonF:
    step = 3 * SCALE
    points = QPolygonF()
    for x in range(0, width + step, step):
        t = min(1.0, x / width)
        y = _baseline(t) + spread
        y += amp * math.sin(2 * math.pi * freq * t + phase)
        y += amp * 0.30 * math.sin(2 * math.pi * 2.9 * freq * t + phase * 2.1)
        y += amp * 0.12 * math.sin(2 * math.pi * 7.3 * freq * t + phase * 3.7)
        points.append(QPointF(x, y * height))
    return points


def render(name: str) -> Path:
    theme = THEMES[name]
    width = theme["width"] * SCALE
    height = theme["height"] * SCALE
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.fill(QColor("#000000"))

    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)

    gradient = QLinearGradient(0, 0, width * 0.3, height)
    for stop, color in theme["background"]:
        gradient.setColorAt(stop, QColor(color))
    painter.fillRect(QRectF(0, 0, width, height), gradient)

    for cx, cy, radius, color, alpha in theme["nebulae"]:
        glow = QRadialGradient(QPointF(cx * width, cy * height), radius * width)
        start = QColor(color)
        start.setAlpha(alpha)
        middle = QColor(color)
        middle.setAlpha(int(alpha * 0.45))
        end = QColor(color)
        end.setAlpha(0)
        glow.setColorAt(0.0, start)
        glow.setColorAt(0.55, middle)
        glow.setColorAt(1.0, end)
        painter.setBrush(glow)
        painter.drawEllipse(
            QPointF(cx * width, cy * height), radius * width, radius * height * 0.85
        )

    total = 96
    rng = random.Random(20260129)
    low, high = theme["line_alpha"]
    chunk = 9  # 每段取样点数，段与段首尾重叠，避免缝隙
    glow_color = QColor(theme["glow"])

    profiles = [_line_profile(index, total, rng) for index in range(total)]
    for index, (spread, amp, freq, phase, weight) in enumerate(profiles):
        points = _line_polygon(spread, amp, freq, phase, width, height)
        count = points.count()
        base_color = QColor(theme["lines"][index % len(theme["lines"])])
        base_color = base_color.lighter(100 + rng.randint(0, 10))
        line_gain = 0.72 + 0.45 * rng.random()

        for start in range(0, count - 1, chunk):
            end = min(count - 1, start + chunk)
            segment = QPolygonF([points.at(i) for i in range(start, end + 1)])
            x_mid = points.at((start + end) // 2).x() / width
            light = _light_envelope(x_mid)
            alpha = int(255 * (low + (high - low) * weight * line_gain * light))
            if alpha <= 2:
                continue
            color = QColor(base_color)
            color.setAlpha(min(232, alpha))
            pen = QPen(color, 1.15 * SCALE)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(pen)
            painter.drawPolyline(segment)

            # 高光处的柔光，模拟胶片式泛光
            if light > 0.55:
                halo = QColor(glow_color)
                halo.setAlpha(min(90, int(alpha * theme["glow_gain"] * light)))
                pen = QPen(halo, 5.0 * SCALE)
                pen.setCapStyle(Qt.RoundCap)
                painter.setPen(pen)
                painter.drawPolyline(segment)

    painter.end()

    out = ASSETS / f"welcome_hero_{name}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    image.scaled(
        theme["width"],
        theme["height"],
        Qt.IgnoreAspectRatio,
        Qt.SmoothTransformation,
    ).save(str(out), "PNG")
    return out


def main() -> None:
    QGuiApplication.instance() or QGuiApplication([])
    for name in THEMES:
        path = render(name)
        print(f"{path.name}: {path.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()