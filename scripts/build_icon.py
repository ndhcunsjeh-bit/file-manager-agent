"""Generate the Windows application icon from the brand mark.

The artwork now comes from the transparent master extracted by
`scripts/extract_logo.py` (packaging/windows/logo/logo_1024.png): a black
rounded tile with the white paper-fold glyph cut out of it.  The script only
needs to re-sample that master into the multi-size .ico used by the executable
and the installer (and therefore the Start Menu / desktop shortcuts).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

SOURCE_RELATIVE = Path("packaging") / "windows" / "logo" / "logo_1024.png"
ICON_SIZES = (256, 128, 64, 48, 32, 24, 16)


def build_icon(target: Path, source: Path | None = None) -> None:
    root = target.resolve().parents[2]
    source_path = source or (root / SOURCE_RELATIVE)
    image = Image.open(source_path)
    if image.mode != "RGBA":
        image = image.convert("RGBA")

    icons = [
        image.resize((size, size), Image.Resampling.LANCZOS) for size in ICON_SIZES
    ]
    target.parent.mkdir(parents=True, exist_ok=True)
    icons[0].save(target, format="ICO", append_images=icons[1:])


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    output = root / "packaging" / "windows" / "app.ico"
    build_icon(output)
    print(f"generated {output}")
