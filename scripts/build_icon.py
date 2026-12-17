"""Generate the Windows application icon from the built-in brand mark."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def build_icon(target: Path) -> None:
    scale = 8
    size = 256 * scale
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    unit = size / 36.0

    def point(x: float, y: float) -> tuple[int, int]:
        return round(x * unit), round(y * unit)

    draw.rounded_rectangle(
        (0, 0, size - 1, size - 1),
        radius=round(10 * unit),
        fill="#176B63",
    )
    draw.polygon(
        [point(10, 9), point(21, 9), point(27, 15), point(27, 27), point(10, 27)],
        fill="#FFFEFA",
    )
    draw.polygon([point(21, 9), point(21, 15), point(27, 15)], fill="#E3F0EC")
    line_width = round(2.2 * unit)
    draw.line([point(14, 21), point(17, 24), point(23, 18)], fill="#176B63", width=line_width, joint="curve")
    for x, y in ((14, 21), (17, 24), (23, 18)):
        px, py = point(x, y)
        radius = line_width // 2
        draw.ellipse((px - radius, py - radius, px + radius, py + radius), fill="#176B63")

    target.parent.mkdir(parents=True, exist_ok=True)
    image.resize((256, 256), Image.Resampling.LANCZOS).save(
        target,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    output = root / "packaging" / "windows" / "app.ico"
    build_icon(output)
    print(f"generated {output}")
