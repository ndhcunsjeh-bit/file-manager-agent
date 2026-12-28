"""Extract only the white paper-fold glyph of the brand mark.

Same source as extract_logo.py, but the black rounded-square tile is dropped:
what remains is the two white shapes of the artwork - the folded page and the
thin fold line - as white-on-transparent PNGs.  Both shapes are cut where they
meet the tile edge, then the pair is framed tightly with the same 4% padding
and square canvas as the logo_*.png set.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

from extract_logo import (
    MARGIN_RATIO,
    MIN_COMPONENT,
    SOURCE_RELATIVE,
    _luminance,
    _silhouette,
)

OUTPUT_DIR_RELATIVE = Path("packaging") / "windows" / "logo"
SIZES = (1024, 512, 256, 128, 64)
GLYPH_MIN_COMPONENT = 500
INK = 22.0


def extract_glyph(source: Path) -> Image.Image:
    rgb = np.asarray(Image.open(source).convert("RGB"), dtype=np.float32)
    lum = _luminance(rgb)

    dark = (lum < 120) & ((rgb[..., 2] - rgb[..., 0]) < 40) & (rgb[..., 0] < 120)
    dark = ndimage.binary_opening(dark, iterations=1)
    labels, count = ndimage.label(dark)
    if count == 0:
        raise ValueError(f"no dark logo region found in {source}")
    areas = ndimage.sum(dark, labels, range(1, count + 1))
    tile = np.zeros_like(dark)
    for index, area in enumerate(areas, start=1):
        if area >= MIN_COMPONENT:
            tile |= labels == index
    if not tile.any():
        raise ValueError(f"no sizeable logo region found in {source}")

    hull = _silhouette(tile)
    glyph = _silhouette(tile, grow=0) & (lum > 128)

    # Keep the real shapes only; the screenshot texture leaves speckles.
    labels, count = ndimage.label(glyph)
    areas = ndimage.sum(glyph, labels, range(1, count + 1))
    glyph = np.zeros_like(glyph)
    for index, area in enumerate(areas, start=1):
        if area >= GLYPH_MIN_COMPONENT:
            glyph |= labels == index
    glyph = ndimage.binary_fill_holes(glyph)

    # Crop window identical to extract_logo so both sets align.
    rows = np.where(hull.any(axis=1))[0]
    cols = np.where(hull.any(axis=0))[0]
    pad = 6
    y0, y1 = max(0, rows[0] - pad), min(rgb.shape[0], rows[-1] + pad + 1)
    x0, x1 = max(0, cols[0] - pad), min(rgb.shape[1], cols[-1] + pad + 1)
    rgb, lum, glyph = rgb[y0:y1, x0:x1], lum[y0:y1, x0:x1], glyph[y0:y1, x0:x1]

    signed = np.where(
        glyph,
        -ndimage.distance_transform_edt(glyph),
        ndimage.distance_transform_edt(~glyph),
    )
    interior = ndimage.binary_erosion(glyph, iterations=2)
    band = np.abs(signed) <= 2.0

    coverage = np.clip((lum - INK) / (255.0 - INK), 0.0, 1.0)
    alpha = np.where(band, coverage * 255.0, np.where(interior, 255.0, 0.0))
    alpha[~glyph & ~band] = 0.0
    alpha[glyph & ~band & ~interior] = 255.0

    color = np.where(interior[..., None], rgb, 255.0)
    img = Image.fromarray(np.dstack([color, alpha]).astype(np.uint8), mode="RGBA")

    bbox = img.getchannel("A").getbbox()
    if bbox is None:
        raise ValueError("extracted glyph is fully transparent")
    img = img.crop(bbox)

    side = int(round(max(img.size) * (1.0 + 2 * MARGIN_RATIO)))
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(img, ((side - img.width) // 2, (side - img.height) // 2), img)
    return canvas


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    out_dir = root / OUTPUT_DIR_RELATIVE
    out_dir.mkdir(parents=True, exist_ok=True)

    master = extract_glyph(root / SOURCE_RELATIVE)
    for size in SIZES:
        path = out_dir / f"glyph_{size}.png"
        master.resize((size, size), Image.Resampling.LANCZOS).save(path)
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
