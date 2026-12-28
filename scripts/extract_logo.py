"""Extract the brand mark from the app-icon screenshot as a transparent PNG.

The source ('packaging/windows/app_icon_source.png') is a screenshot of the
rounded-square mark sitting on a white page and carrying stray screenshot
artefacts (blue selection border, floating grey widget).  This script isolates
the mark, makes the page background transparent, rebuilds anti-aliased edge
coverage and writes square transparent masters plus a set of smaller sizes.

Two details drive the implementation:

* The mark carries a faint vignette, so transparency is decided by the
  silhouette rather than by brightness.  The silhouette is the convex hull of
  the dark ink: the rounded square is convex, so the hull closes the hairline
  where the white fold line runs out to the tile edge instead of punching a
  hole in the artwork.
* Everything inside the silhouette stays fully opaque - including the white
  paper glyph and the thin fold line - and only the outer rim keeps fractional
  alpha derived from its blend with the white page.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.spatial import ConvexHull

SOURCE_RELATIVE = Path("packaging") / "windows" / "app_icon_source.png"
OUTPUT_DIR_RELATIVE = Path("packaging") / "windows" / "logo"
SIZES = (1024, 512, 256, 128, 64)
MARGIN_RATIO = 0.04
MIN_COMPONENT = 2000


def _luminance(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114


def _silhouette(dark: np.ndarray, grow: int = 1) -> np.ndarray:
    """Convex hull of the ink: the rounded-square tile without its notch.

    The tile artwork needs one pixel of growth so it covers its own
    anti-aliased rim; the glyph cut-out must not grow at all, otherwise the
    page background leaks in as a one-pixel outline.
    """
    hull = ConvexHull(np.column_stack(np.nonzero(dark)))
    polygon = [(float(x), float(y)) for y, x in np.column_stack(np.nonzero(dark))[hull.vertices]]
    canvas = Image.new("L", (dark.shape[1], dark.shape[0]), 0)
    ImageDraw.Draw(canvas).polygon(polygon, fill=255)
    mask = ndimage.binary_fill_holes(np.asarray(canvas) > 0)
    return ndimage.binary_dilation(mask, iterations=grow) if grow else mask


def extract(source: Path) -> Image.Image:
    rgb = np.asarray(Image.open(source).convert("RGB"), dtype=np.float32)
    lum = _luminance(rgb)

    # Dark, neutral pixels only: this skips the blue selection border
    # (strong blue cast) and the grey floating widget (too bright).
    dark = (lum < 120) & ((rgb[..., 2] - rgb[..., 0]) < 40) & (rgb[..., 0] < 120)
    dark = ndimage.binary_opening(dark, iterations=1)
    labels, count = ndimage.label(dark)
    if count == 0:
        raise ValueError(f"no dark logo region found in {source}")
    areas = ndimage.sum(dark, labels, range(1, count + 1))
    keep = np.zeros_like(dark)
    for index, area in enumerate(areas, start=1):
        if area >= MIN_COMPONENT:
            keep |= labels == index
    if not keep.any():
        raise ValueError(f"no sizeable logo region found in {source}")

    filled = _silhouette(keep)

    rows = np.where(filled.any(axis=1))[0]
    cols = np.where(filled.any(axis=0))[0]
    pad = 6
    y0, y1 = max(0, rows[0] - pad), min(rgb.shape[0], rows[-1] + pad + 1)
    x0, x1 = max(0, cols[0] - pad), min(rgb.shape[1], cols[-1] + pad + 1)
    rgb, lum = rgb[y0:y1, x0:x1], lum[y0:y1, x0:x1]
    filled = filled[y0:y1, x0:x1]

    dist_out = ndimage.distance_transform_edt(~filled)
    dist_in = ndimage.distance_transform_edt(filled)
    signed = np.where(filled, -dist_in, dist_out)

    inner = ndimage.binary_erosion(filled, iterations=3)
    core = float(np.median(lum[inner & (lum < 120)])) if (inner & (lum < 120)).any() else 30.0
    core = min(max(core, 1.0), 60.0)
    page = 255.0

    coverage = np.clip((page - lum) / (page - core), 0.0, 1.0)
    band = np.abs(signed) <= 1.6
    alpha = np.where(band, coverage * 255.0, np.where(filled, 255.0, 0.0))
    alpha[signed > 1.6] = 0.0

    a = np.clip(alpha / 255.0, 0.0, 1.0)[..., None]
    raw = (rgb - (1.0 - a) * page) / np.maximum(a, 1e-3)
    color = np.where(band[..., None], np.clip(raw, 0.0, 255.0), rgb)

    img = Image.fromarray(np.dstack([color, alpha]).astype(np.uint8), mode="RGBA")

    bbox = img.getchannel("A").getbbox()
    if bbox is None:
        raise ValueError("extracted logo is fully transparent")
    img = img.crop(bbox)

    side = int(round(max(img.size) * (1.0 + 2 * MARGIN_RATIO)))
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(img, ((side - img.width) // 2, (side - img.height) // 2), img)
    return canvas


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    out_dir = root / OUTPUT_DIR_RELATIVE
    out_dir.mkdir(parents=True, exist_ok=True)

    master = extract(root / SOURCE_RELATIVE)
    for size in SIZES:
        path = out_dir / f"logo_{size}.png"
        master.resize((size, size), Image.Resampling.LANCZOS).save(path)
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
