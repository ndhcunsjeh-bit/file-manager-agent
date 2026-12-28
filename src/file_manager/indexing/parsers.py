from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from file_manager.config import (
    MAX_EXCERPT_CHARS,
    MAX_PARSE_FILE_BYTES,
    PARSE_TIMEOUT_SECONDS,
)
from file_manager.core.text import sanitize_unicode

ExtractStatus = Literal["parsed", "empty", "failed", "oversize"]


@dataclass(frozen=True)
class ExtractionOutcome:
    status: ExtractStatus
    title: str | None = None
    excerpt: str | None = None
    error: str | None = None


def _clean_text(value: str) -> str:
    value = sanitize_unicode(value)
    value = value.replace("\u0000", " ")
    value = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t\f\v]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _clean_title(value: str | None, fallback: str) -> str:
    candidate = _clean_text(value or "").replace("\n", " ")
    if candidate:
        return candidate[:160]
    return sanitize_unicode(fallback)[:160]


def _truncate_excerpt(value: str) -> str:
    compact = re.sub(r"[ \t]+", " ", value).strip()
    compact = re.sub(r"\n{3,}", "\n\n", compact)
    return compact[:MAX_EXCERPT_CHARS].rstrip()


def _extract_pdf(path: Path) -> ExtractionOutcome:
    from pypdf import PdfReader

    reader = PdfReader(str(path), strict=False)
    if reader.is_encrypted:
        try:
            decrypted = reader.decrypt("")
        except Exception:
            decrypted = 0
        if not decrypted:
            return ExtractionOutcome("failed", error="ENCRYPTED")

    metadata_title = None
    try:
        metadata = reader.metadata
        if metadata and metadata.title:
            metadata_title = str(metadata.title)
    except Exception:
        metadata_title = None

    chunks: list[str] = []
    page_count = min(len(reader.pages), 4)
    for index in range(page_count):
        text = reader.pages[index].extract_text() or ""
        if text.strip():
            chunks.append(text)
        if sum(len(item) for item in chunks) >= MAX_EXCERPT_CHARS * 4:
            break
    combined = _clean_text("\n\n".join(chunks))
    if not combined:
        return ExtractionOutcome("empty", title=_clean_title(metadata_title, path.stem))
    return ExtractionOutcome(
        "parsed",
        title=_clean_title(metadata_title or combined.splitlines()[0], path.stem),
        excerpt=_truncate_excerpt(combined),
    )


def _shape_texts(shape) -> list[str]:
    values: list[str] = []
    try:
        if getattr(shape, "has_text_frame", False) and shape.text_frame is not None:
            text = shape.text_frame.text.strip()
            if text:
                values.append(text)
    except Exception:
        pass
    try:
        if getattr(shape, "has_table", False) and shape.table is not None:
            for row in shape.table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    values.append(row_text)
    except Exception:
        pass
    return values


def _extract_pptx(path: Path) -> ExtractionOutcome:
    from pptx import Presentation

    presentation = Presentation(str(path))
    chunks: list[str] = []
    title = None
    try:
        title = presentation.core_properties.title
    except Exception:
        title = None
    for slide in list(presentation.slides)[:6]:
        slide_parts: list[str] = []
        for shape in list(slide.shapes)[:80]:
            slide_parts.extend(_shape_texts(shape))
        if slide_parts:
            chunks.append("\n".join(slide_parts))
        if sum(len(item) for item in chunks) >= MAX_EXCERPT_CHARS * 4:
            break
    combined = _clean_text("\n\n".join(chunks))
    if not combined:
        return ExtractionOutcome("empty", title=_clean_title(title, path.stem))
    return ExtractionOutcome(
        "parsed",
        title=_clean_title(title or combined.splitlines()[0], path.stem),
        excerpt=_truncate_excerpt(combined),
    )


def _extract_docx(path: Path) -> ExtractionOutcome:
    from docx import Document

    document = Document(str(path))
    title = None
    try:
        title = document.core_properties.title
    except Exception:
        title = None
    chunks: list[str] = []
    for paragraph in list(document.paragraphs)[:120]:
        text = paragraph.text.strip()
        if text:
            chunks.append(text)
        if sum(len(item) for item in chunks) >= MAX_EXCERPT_CHARS * 4:
            break
    if len(chunks) < 40:
        for table in list(document.tables)[:5]:
            for row in list(table.rows)[:12]:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    chunks.append(row_text)
                if sum(len(item) for item in chunks) >= MAX_EXCERPT_CHARS * 4:
                    break
            if sum(len(item) for item in chunks) >= MAX_EXCERPT_CHARS * 4:
                break
    combined = _clean_text("\n\n".join(chunks))
    if not combined:
        return ExtractionOutcome("empty", title=_clean_title(title, path.stem))
    return ExtractionOutcome(
        "parsed",
        title=_clean_title(title or combined.splitlines()[0], path.stem),
        excerpt=_truncate_excerpt(combined),
    )


def _extract_sync(path: Path, extension: str) -> ExtractionOutcome:
    try:
        if extension == "pdf":
            return _extract_pdf(path)
        if extension == "pptx":
            return _extract_pptx(path)
        if extension == "docx":
            return _extract_docx(path)
        return ExtractionOutcome("failed", error="UNSUPPORTED_EXTENSION")
    except Exception as exc:
        name = type(exc).__name__.upper()
        code = "PASSWORD_PROTECTED" if "password" in name.lower() or "decrypt" in name.lower() else name[:48]
        return ExtractionOutcome("failed", error=code)


class TextExtractor:
    def __init__(
        self,
        *,
        max_bytes: int = MAX_PARSE_FILE_BYTES,
        timeout_seconds: float = PARSE_TIMEOUT_SECONDS,
        max_chars: int = MAX_EXCERPT_CHARS,
    ):
        self.max_bytes = max_bytes
        self.timeout_seconds = timeout_seconds
        self.max_chars = max_chars

    def extract(self, path: str | Path, extension: str | None = None) -> ExtractionOutcome:
        file_path = Path(path)
        ext = (extension or file_path.suffix.lstrip(".")).casefold()
        try:
            size = file_path.stat().st_size
        except OSError:
            return ExtractionOutcome("failed", error="FILE_UNREADABLE")
        if size > self.max_bytes:
            return ExtractionOutcome("oversize", title=sanitize_unicode(file_path.stem)[:160], error="FILE_TOO_LARGE")

        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="file-parse")
        future = executor.submit(_extract_sync, file_path, ext)
        try:
            outcome = future.result(timeout=self.timeout_seconds)
        except FutureTimeoutError:
            future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            return ExtractionOutcome("failed", title=sanitize_unicode(file_path.stem)[:160], error="PARSE_TIMEOUT")
        except Exception as exc:
            executor.shutdown(wait=False, cancel_futures=True)
            return ExtractionOutcome("failed", error=type(exc).__name__.upper()[:48])
        executor.shutdown(wait=True)
        if outcome.excerpt and len(outcome.excerpt) > self.max_chars:
            outcome = ExtractionOutcome(
                outcome.status,
                title=outcome.title,
                excerpt=outcome.excerpt[: self.max_chars].rstrip(),
                error=outcome.error,
            )
        return outcome

