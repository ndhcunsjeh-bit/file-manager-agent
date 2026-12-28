"""跨格式内容解析、文件体检与 OCR 接口。

覆盖：PDF / Office（doc/ppt/xls 系列）/ 纯文本与代码 / 结构化数据 / 网页 / 压缩包目录，
并对每个文件给出“体检”结论（可读、空白、损坏、加密、超大、零字节）。
图片文字通过可插拔 OCR 引擎（本地 Tesseract 或已配置的视觉模型）获取。
"""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from xml.etree import ElementTree

from file_manager.capabilities.tokenize import tokenize
from file_manager.config import (
    CATALOG_ARCHIVE_EXTENSIONS,
    CATALOG_MAX_EXCERPT_CHARS,
    CATALOG_MAX_FILE_BYTES,
    CATALOG_MAX_TEXT_BYTES,
    CATALOG_TEXT_EXTENSIONS,
)
from file_manager.core.text import sanitize_unicode
from file_manager.indexing.parsers import TextExtractor

HTML_TAG = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
HTML_ANY_TAG = re.compile(r"<[^>]+>")
YEAR_IN_NAME = re.compile(r"(19|20)\d{2}")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
MONEY_RE = re.compile(r"(?:￥|¥|\$|RMB|CNY)?\s?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?:￥|¥|\$)\d+(?:\.\d+)?")
DATE_RE = re.compile(r"\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?")


@dataclass(frozen=True)
class ContentResult:
    status: str  # parsed / empty / failed / oversize / binary
    title: str | None = None
    author: str | None = None
    text: str = ""
    error: str | None = None
    pages: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


class OcrEngine(Protocol):
    name: str

    def available(self) -> bool: ...

    def read_text(self, path: Path) -> str: ...


class NullOcr:
    name = "none"

    def available(self) -> bool:
        return False

    def read_text(self, path: Path) -> str:
        return ""


class TesseractOcr:
    """调用本机已安装的 tesseract（含中文语言包时效果最佳）。"""

    name = "tesseract"

    def __init__(self, executable: str | None = None, languages: str = "chi_sim+eng"):
        self.executable = executable or shutil.which("tesseract") or shutil.which("tesseract.exe")
        self.languages = languages

    def available(self) -> bool:
        return bool(self.executable and Path(str(self.executable)).exists())

    def read_text(self, path: Path) -> str:
        if not self.available():
            return ""
        import subprocess

        try:
            completed = subprocess.run(
                [str(self.executable), str(path), "stdout", "-l", self.languages, "--psm", "3"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except Exception:
            return ""
        return (completed.stdout or "").strip()[:CATALOG_MAX_EXCERPT_CHARS]


class CallableOcr:
    """把任意可调用对象（例如已配置的视觉模型）包装成 OCR 引擎。"""

    name = "model"

    def __init__(self, reader, *, enabled: bool = True):
        self._reader = reader
        self._enabled = enabled

    def available(self) -> bool:
        return self._enabled

    def read_text(self, path: Path) -> str:
        if not self._enabled:
            return ""
        try:
            return str(self._reader(path) or "").strip()[:CATALOG_MAX_EXCERPT_CHARS]
        except Exception:
            return ""


def decode_text_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def clean_text(value: str) -> str:
    value = sanitize_unicode(value)
    value = value.replace("\u0000", " ")
    value = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t\f\v]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _shared_strings(zf: zipfile.ZipFile) -> list[str]:
    try:
        raw = zf.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        return []
    out: list[str] = []
    for si in root.iter(f"{namespace}si"):
        out.append("".join(node.text or "" for node in si.iter(f"{namespace}t")))
    return out


def _xlsx_text(path: Path, limit: int) -> tuple[str, dict[str, Any]]:
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    meta: dict[str, Any] = {"sheets": []}
    chunks: list[str] = []
    with zipfile.ZipFile(path) as zf:
        shared = _shared_strings(zf)
        try:
            props = zf.read("docProps/core.xml")
            root = ElementTree.fromstring(props)
            for tag, key in (("creator", "author"), ("title", "title"), ("created", "created")):
                node = root.find(f".//{{http://purl.org/dc/elements/1.1/}}{tag}")
                if node is None and key == "created":
                    node = root.find(f".//{{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}}created")
                if node is not None and node.text:
                    meta[key] = node.text.strip()[:160]
        except (KeyError, ElementTree.ParseError):
            pass
        sheet_names = sorted(
            (name for name in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", name)),
            key=lambda value: int(re.search(r"(\d+)", value).group(1)),
        )
        for sheet in sheet_names[:8]:
            try:
                root = ElementTree.fromstring(zf.read(sheet))
            except ElementTree.ParseError:
                continue
            meta["sheets"].append(sheet.rsplit("/", 1)[-1])
            rows: list[str] = []
            for row in root.iter(f"{namespace}row"):
                cells: list[str] = []
                for cell in row.iter(f"{namespace}c"):
                    value_node = cell.find(f"{namespace}v")
                    inline = cell.find(f"{namespace}is/{namespace}t")
                    if inline is not None and inline.text:
                        cells.append(inline.text.strip())
                    elif value_node is not None and value_node.text:
                        if (cell.get("t") or "") == "s":
                            index = int(value_node.text or 0)
                            cells.append(shared[index] if 0 <= index < len(shared) else "")
                        else:
                            cells.append(value_node.text.strip())
                if cells:
                    rows.append(" | ".join(cell for cell in cells if cell))
                if sum(len(item) for item in rows) > limit:
                    break
            if rows:
                chunks.append(f"[{sheet.rsplit('/', 1)[-1]}]\n" + "\n".join(rows))
    return "\n\n".join(chunks), meta


def _archive_listing(path: Path, limit: int) -> tuple[str, dict[str, Any]]:
    entries: list[str] = []
    total = 0
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            entries.append(f"{info.filename} ({info.file_size} B)")
            total += info.file_size
            if len(entries) >= 200:
                break
    return "\n".join(entries)[:limit], {"members": len(entries), "uncompressed_bytes": total}


def _pdf_detail(path: Path) -> tuple[str, dict[str, Any], int | None]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    meta: dict[str, Any] = {}
    info = reader.metadata
    if info:
        for key, name in (("/Title", "title"), ("/Author", "author"), ("/Subject", "subject"), ("/Creator", "creator")):
            value = info.get(key)
            if value:
                meta[name] = str(value).strip()[:200]
    pages = len(reader.pages)
    chunks: list[str] = []
    for page in reader.pages[:40]:
        try:
            chunks.append(page.extract_text() or "")
        except Exception:
            continue
        if sum(len(item) for item in chunks) > CATALOG_MAX_TEXT_BYTES:
            break
    return "\n".join(chunks), meta, pages


def _office_detail(path: Path, ext: str) -> tuple[str, dict[str, Any], int | None]:
    meta: dict[str, Any] = {}
    if ext == "docx":
        from docx import Document

        document = Document(str(path))
        props = document.core_properties
        if props.title:
            meta["title"] = str(props.title)[:200]
        if props.author:
            meta["author"] = str(props.author)[:160]
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        for table in document.tables[:20]:
            for row in table.rows[:200]:
                text += "\n" + " | ".join(cell.text for cell in row.cells)
        return text, meta, None
    if ext == "pptx":
        from pptx import Presentation

        presentation = Presentation(str(path))
        props = presentation.core_properties
        if props.title:
            meta["title"] = str(props.title)[:200]
        if props.author:
            meta["author"] = str(props.author)[:160]
        chunks: list[str] = []
        for index, slide in enumerate(presentation.slides, start=1):
            chunks.append(f"[幻灯片 {index}]")
            for shape in slide.shapes:
                if shape.has_text_frame:
                    chunks.append(shape.text_frame.text)
        return "\n".join(chunks), meta, len(presentation.slides)
    raise ValueError(f"unsupported office extension: {ext}")


class ContentExtractor:
    """统一的“内容 + 体检”提取器；只读，不修改任何文件。"""

    def __init__(
        self,
        *,
        max_bytes: int = CATALOG_MAX_FILE_BYTES,
        max_chars: int = CATALOG_MAX_EXCERPT_CHARS,
        ocr: OcrEngine | None = None,
        legacy: TextExtractor | None = None,
    ):
        self.max_bytes = max_bytes
        self.max_chars = max_chars
        self.ocr = ocr or NullOcr()
        self.legacy = legacy or TextExtractor()

    # -- 体检 ---------------------------------------------------------------
    def health(self, path: Path) -> dict[str, Any]:
        result: dict[str, Any] = {
            "exists": path.exists(),
            "readable": False,
            "zero_byte": False,
            "oversize": False,
            "corrupt": False,
            "encrypted": False,
            "extension": path.suffix.lstrip(".").casefold(),
        }
        try:
            stat = path.stat()
        except OSError:
            result["error"] = "FILE_UNREADABLE"
            return result
        result["size_bytes"] = stat.st_size
        result["zero_byte"] = stat.st_size == 0
        result["oversize"] = stat.st_size > self.max_bytes
        try:
            with path.open("rb") as handle:
                head = handle.read(8)
            result["readable"] = True
        except OSError as exc:
            result["error"] = f"OPEN_FAILED:{type(exc).__name__}"
            return result
        ext = result["extension"]
        signature_ok = {
            "pdf": head.startswith(b"%PDF"),
            "zip": head.startswith(b"PK\x03\x04"),
            "docx": head.startswith(b"PK\x03\x04"),
            "pptx": head.startswith(b"PK\x03\x04"),
            "xlsx": head.startswith(b"PK\x03\x04"),
            "png": head.startswith(b"\x89PNG"),
            "jpg": head.startswith(b"\xff\xd8"),
            "jpeg": head.startswith(b"\xff\xd8"),
        }.get(ext)
        if signature_ok is False and ext in {"pdf", "png", "jpg", "jpeg", "docx", "pptx", "xlsx"}:
            result["corrupt"] = True
            result["error"] = "SIGNATURE_MISMATCH"
        if ext in {"doc", "ppt", "xls"} and head.startswith(b"\xd0\xcf\x11\xe0"):
            signature_ok = True
        return result

    # -- 内容 ---------------------------------------------------------------
    def extract(self, path: Path) -> ContentResult:
        path = Path(path)
        ext = path.suffix.lstrip(".").casefold()
        probe = self.health(path)
        if not probe.get("readable"):
            return ContentResult("failed", error=probe.get("error") or "FILE_UNREADABLE")
        if probe.get("zero_byte"):
            return ContentResult("empty", error="ZERO_BYTE")
        if probe.get("oversize"):
            return ContentResult("oversize", title=path.stem[:160], error="FILE_TOO_LARGE")
        if probe.get("corrupt"):
            return ContentResult("failed", error="CORRUPT_SIGNATURE")
        try:
            if ext == "pdf":
                return self._pdf(path, probe)
            if ext in {"docx", "pptx"}:
                text, meta, pages = _office_detail(path, ext)
                return self._finish(path, clean_text(text), meta, pages, probe)
            if ext == "xlsx":
                text, meta = _xlsx_text(path, CATALOG_MAX_TEXT_BYTES)
                return self._finish(path, clean_text(text), meta, None, probe)
            if ext in {"doc", "ppt", "xls"}:
                return ContentResult(
                    "failed",
                    title=path.stem[:160],
                    error="LEGACY_OFFICE_NEEDS_CONVERSION",
                    meta={"hint": "旧版 Office 二进制格式需先用“格式转换”转为 docx/pdf 后才能读取正文"},
                )
            if ext in CATALOG_ARCHIVE_EXTENSIONS:
                try:
                    text, meta = _archive_listing(path, self.max_chars)
                except zipfile.BadZipFile:
                    return ContentResult("failed", error="ARCHIVE_CORRUPT")
                except Exception as exc:
                    return ContentResult("failed", error=type(exc).__name__.upper()[:48])
                return self._finish(path, text, meta, None, probe)
            if ext in CATALOG_TEXT_EXTENSIONS or ext == "":
                return self._plain(path, probe)
            if ext in {"rtf", "epub"}:
                return self._rtf_or_epub(path, ext, probe)
            if ext in {"png", "jpg", "jpeg", "bmp", "webp", "tif", "tiff"}:
                return self._image(path, probe)
            return ContentResult("binary", title=path.stem[:160], meta={"extension": ext})
        except Exception as exc:
            name = type(exc).__name__.lower()
            if "password" in name or "encrypt" in name:
                return ContentResult("failed", error="PASSWORD_PROTECTED", meta={"encrypted": True})
            return ContentResult("failed", error=type(exc).__name__.upper()[:48])

    def _pdf(self, path: Path, probe: dict[str, Any]) -> ContentResult:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return ContentResult("failed", error="PASSWORD_PROTECTED", meta={"encrypted": True})
            if reader.is_encrypted:
                return ContentResult("failed", error="PASSWORD_PROTECTED", meta={"encrypted": True})
        text, meta, pages = _pdf_detail(path)
        return self._finish(path, clean_text(text), meta, pages, probe)

    def _plain(self, path: Path, probe: dict[str, Any]) -> ContentResult:
        try:
            with path.open("rb") as handle:
                data = handle.read(CATALOG_MAX_TEXT_BYTES)
        except OSError as exc:
            return ContentResult("failed", error=type(exc).__name__.upper()[:48])
        if b"\x00" in data[:4096]:
            return ContentResult("binary", title=path.stem[:160])
        text = decode_text_bytes(data)
        if path.suffix.lstrip(".").casefold() in {"html", "htm"}:
            text = HTML_ANY_TAG.sub(" ", HTML_TAG.sub(" ", text))
        return self._finish(path, clean_text(text), {}, None, probe)

    def _rtf_or_epub(self, path: Path, ext: str, probe: dict[str, Any]) -> ContentResult:
        if ext == "epub":
            try:
                chunks: list[str] = []
                with zipfile.ZipFile(path) as zf:
                    for name in zf.namelist():
                        if name.lower().endswith((".xhtml", ".html", ".htm")):
                            raw = decode_text_bytes(zf.read(name))
                            chunks.append(HTML_ANY_TAG.sub(" ", HTML_TAG.sub(" ", raw)))
                return self._finish(path, clean_text("\n".join(chunks)), {}, None, probe)
            except zipfile.BadZipFile:
                return ContentResult("failed", error="ARCHIVE_CORRUPT")
        try:
            raw = decode_text_bytes(path.read_bytes()[:CATALOG_MAX_TEXT_BYTES])
        except OSError:
            return ContentResult("failed", error="FILE_UNREADABLE")
        text = re.sub(r"\\'[0-9a-fA-F]{2}", " ", raw)
        text = re.sub(r"\\[a-zA-Z]+-?\d* ?", " ", text)
        text = text.replace("{", " ").replace("}", " ")
        return self._finish(path, clean_text(text), {}, None, probe)

    def _image(self, path: Path, probe: dict[str, Any]) -> ContentResult:
        text = ""
        if self.ocr.available():
            text = self.ocr.read_text(path)
        meta = {"ocr_engine": self.ocr.name if text else None}
        if text:
            return self._finish(path, clean_text(text), meta, None, probe, ocr=True)
        return ContentResult(
            "empty" if not text else "parsed",
            title=path.stem[:160],
            meta=meta,
            error=None if text else "OCR_UNAVAILABLE",
        )

    def _finish(
        self,
        path: Path,
        text: str,
        meta: dict[str, Any],
        pages: int | None,
        probe: dict[str, Any],
        *,
        ocr: bool = False,
    ) -> ContentResult:
        truncated = len(text) > self.max_chars
        excerpt = text[: self.max_chars].rstrip()
        title = sanitize_unicode(meta.get("title") or "").strip() or sanitize_unicode(path.stem)[:160]
        author_value = sanitize_unicode(meta.get("author") or "").strip()[:160] or None
        status = "parsed" if excerpt.strip() else "empty"
        payload = dict(meta)
        payload["truncated"] = truncated
        payload["probe"] = {key: probe.get(key) for key in ("size_bytes", "zero_byte", "oversize", "corrupt")}
        return ContentResult(
            status,
            title=title[:200],
            author=author_value,
            text=excerpt,
            pages=pages,
            meta=payload,
        ) if not ocr else ContentResult(
            "parsed",
            title=title[:200],
            author=None,
            text=excerpt,
            pages=None,
            meta=payload,
        )


def guess_year(name: str, mtime: datetime | None) -> int | None:
    match = YEAR_IN_NAME.search(name or "")
    if match:
        value = int(match.group(0))
        if 1980 <= value <= 2100:
            return value
    if mtime is not None:
        return mtime.year
    return None


def heuristic_entities(text: str) -> dict[str, Any]:
    """离线关键信息兜底：日期、金额、邮箱、手机号。"""
    head = text[:20000]
    return {
        "dates": sorted(set(DATE_RE.findall(head)))[:20],
        "amounts": sorted(set(MONEY_RE.findall(text[:20000])))[:20],
        "emails": sorted(set(EMAIL_RE.findall(text[:20000])))[:20],
        "phones": sorted(set(PHONE_RE.findall(text[:20000])))[:20],
    }


def chunk_text(text: str, *, size: int = 900, overlap: int = 120) -> list[str]:
    text = clean_text(text)
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        piece = text[start:end]
        if end < len(text):
            cut = piece.rfind("\n")
            if cut > size * 0.5:
                piece = piece[:cut]
                end = start + cut
        chunks.append(piece.strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [chunk for chunk in chunks if chunk]


def token_preview(text: str, limit: int = 40) -> list[str]:
    return tokenize(text)[:limit]


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
