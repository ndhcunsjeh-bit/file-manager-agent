"""PDF 体检、合并、拆分与文本提取（基于 pypdf，本地完成，不上传任何内容）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

PDF_MAGIC = b"%PDF"


@dataclass
class PdfHealth:
    path: str
    ok: bool
    encrypted: bool = False
    corrupt: bool = False
    pages: int = 0
    size_bytes: int = 0
    error: str | None = None
    title: str | None = None
    author: str | None = None
    producer: str | None = None
    repairable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "name": Path(self.path).name,
            "ok": self.ok,
            "encrypted": self.encrypted,
            "corrupt": self.corrupt,
            "pages": self.pages,
            "size_bytes": self.size_bytes,
            "error": self.error,
            "title": self.title,
            "author": self.author,
            "producer": self.producer,
            "repairable": self.repairable,
        }


def check_pdf(path: str | Path) -> PdfHealth:
    target = Path(path)
    try:
        size = target.stat().st_size
    except OSError:
        return PdfHealth(path=str(target), ok=False, error="FILE_NOT_FOUND", corrupt=True)
    try:
        with target.open("rb") as handle:
            head = handle.read(1024)
    except OSError as exc:
        return PdfHealth(path=str(target), ok=False, size_bytes=size, error=type(exc).__name__, corrupt=True)
    if not head.lstrip().startswith(PDF_MAGIC):
        return PdfHealth(
            path=str(target), ok=False, size_bytes=size, corrupt=True,
            error="NOT_A_PDF" if head.strip() else "EMPTY_FILE",
        )
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(target), strict=False)
        encrypted = bool(reader.is_encrypted)
        if encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return PdfHealth(path=str(target), ok=False, encrypted=True, size_bytes=size,
                                 error="PASSWORD_REQUIRED", repairable=False)
            if reader.is_encrypted:
                return PdfHealth(path=str(target), ok=False, encrypted=True, size_bytes=size,
                                 error="PASSWORD_REQUIRED")
        pages = len(reader.pages)
        readable = 0
        for page in reader.pages[:5]:
            try:
                page.extract_text()
                readable += 1
            except Exception:
                continue
        meta = reader.metadata or {}
        health = PdfHealth(
            path=str(target),
            ok=pages > 0,
            encrypted=False,
            corrupt=pages == 0,
            pages=pages,
            size_bytes=size,
            error=None if pages else "NO_PAGES",
            title=str(meta.get("/Title") or "")[:200] or None,
            author=str(meta.get("/Author") or "")[:160] or None,
            producer=str(meta.get("/Producer") or "")[:160] or None,
        )
        if readable == 0 and pages > 0:
            health.error = "TEXT_LAYER_MISSING"
            health.ok = True
        return health
    except Exception as exc:
        return PdfHealth(path=str(target), ok=False, size_bytes=size, corrupt=True,
                         error=type(exc).__name__ + ": " + str(exc)[:160], repairable=True)


def check_many(paths: Iterable[str | Path]) -> dict[str, Any]:
    results = [check_pdf(path) for path in paths]
    return {
        "total": len(results),
        "valid": [item.to_dict() for item in results if item.ok],
        "encrypted": [item.to_dict() for item in results if item.encrypted],
        "corrupt": [item.to_dict() for item in results if item.corrupt and not item.encrypted],
        "results": [item.to_dict() for item in results],
    }


@dataclass
class MergeReport:
    output: str
    merged: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)
    pages: int = 0
    ok: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "output": self.output,
            "merged": self.merged,
            "skipped": self.skipped,
            "pages": self.pages,
            "ok": self.ok,
            "error": self.error,
        }


def merge_pdfs(paths: Sequence[str | Path], output: str | Path, *, skip_invalid: bool = True) -> MergeReport:
    from pypdf import PdfWriter

    target = Path(output)
    report = MergeReport(output=str(target))
    writer = PdfWriter()
    used: list[Path] = []
    for raw in paths:
        health = check_pdf(raw)
        if not health.ok:
            report.skipped.append(health.to_dict())
            if not skip_invalid:
                report.error = "存在无效 PDF：" + health.error
                return report
            continue
        try:
            writer.append(str(health.path))
            used.append(Path(health.path))
        except Exception as exc:
            report.skipped.append({**health.to_dict(), "error": type(exc).__name__})
    report.merged = len(used)
    if not used:
        report.error = "没有可合并的有效 PDF"
        return report
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError("目标文件已存在，未覆盖：" + str(target))
    try:
        with target.open("wb") as handle:
            writer.write(handle)
    except OSError as exc:
        report.error = type(exc).__name__ + ": " + str(exc)[:200]
        return report
    finally:
        writer.close()
    final = check_pdf(target)
    report.pages = final.pages
    report.ok = final.ok
    if not final.ok:
        report.error = final.error
    return report


def split_pdf(path: str | Path, output_dir: str | Path, *, ranges: Sequence[tuple[int, int]] | None = None) -> dict[str, Any]:
    from pypdf import PdfReader, PdfWriter

    source = Path(path)
    health = check_pdf(source)
    if not health.ok:
        return {"ok": False, "error": health.error, "outputs": []}
    reader = PdfReader(str(source))
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    outputs: list[str] = []
    plans = list(ranges) if ranges else [(index + 1, index + 1) for index in range(len(reader.pages))]
    for start, end in plans:
        if start < 1 or end > len(reader.pages) or start > end:
            continue
        writer = PdfWriter()
        for index in range(start - 1, end):
            writer.add_page(reader.pages[index])
        name = source.stem + "_p" + str(start) + ("-" + str(end) if end != start else "") + ".pdf"
        target = out_root / name
        counter = 1
        while target.exists():
            target = out_root / (source.stem + "_p" + str(start) + "-" + str(end) + " (" + str(counter) + ").pdf")
            counter += 1
        with target.open("wb") as handle:
            writer.write(handle)
        writer.close()
        outputs.append(str(target))
    return {"ok": bool(outputs), "outputs": outputs, "pages": len(reader.pages)}


def extract_text(path: str | Path, *, max_chars: int = 200000) -> dict[str, Any]:
    health = check_pdf(path)
    if not health.ok and health.error != "TEXT_LAYER_MISSING":
        return {"ok": False, "error": health.error, "text": ""}
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        chunks: list[str] = []
        for page in reader.pages:
            try:
                chunks.append(page.extract_text() or "")
            except Exception:
                chunks.append("")
            if sum(len(item) for item in chunks) > max_chars:
                break
        text = "\n".join(chunks)[:max_chars]
        return {"ok": True, "pages": health.pages, "text": text, "chars": len(text)}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "text": ""}


def images_to_pdf(images: Sequence[str | Path], output: str | Path) -> dict[str, Any]:
    """把若干图片合成一个 PDF（用 Qt 的 QPdfWriter，无需额外依赖）。"""
    target = Path(output)
    if target.exists():
        return {"ok": False, "error": "TARGET_EXISTS"}
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, QPdfWriter, QPainter
    except Exception as exc:
        return {"ok": False, "error": "QT_UNAVAILABLE:" + type(exc).__name__}
    target.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(target))
    writer.setPageSize(9)  # A4
    painter = QPainter(writer)
    written = 0
    try:
        for index, raw in enumerate(images):
            image = QImage(str(raw))
            if image.isNull():
                continue
            if index > 0:
                writer.newPage()
            page = writer.pageLayout().paintRectPixels(writer.resolution())
            scaled = image.scaled(page.size(), aspectRatioMode=Qt.KeepAspectRatio, transformMode=Qt.SmoothTransformation)
            painter.drawImage(0, 0, scaled)
            written += 1
    finally:
        painter.end()
    if written == 0:
        try:
            target.unlink()
        except OSError:
            pass
        return {"ok": False, "error": "NO_VALID_IMAGE"}
    return {"ok": True, "output": str(target), "pages": written}
