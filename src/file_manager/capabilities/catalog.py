"""“指针目录”式全盘/工作区索引。

目标：让 Agent 与界面在不打开大量文件的前提下先知道“有什么、是什么类型、是否相关”，
再按需读取正文。所有操作只读，不移动、不改名、不删除任何文件。
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from file_manager.capabilities.content import ContentExtractor, guess_year
from file_manager.capabilities.tokenize import tokenize
from file_manager.config import (
    CATALOG_ALL_EXTENSIONS,
    CATALOG_MAX_ENTRIES_PER_SCAN,
    DOWNLOAD_DIR_NAMES,
    DUPLICATE_DOWNLOAD_PATTERNS,
    INTERNAL_DIR,
    JUNK_DIR_NAMES,
    JUNK_EXTENSIONS,
    JUNK_FILE_NAMES,
    JUNK_NAME_PREFIXES,
    JUNK_NAME_SUFFIXES,
    KIND_BY_EXTENSION,
)
from file_manager.core.path_guard import is_reparse_point, normalize_relative_path, relative_path_key
from file_manager.core.text import sanitize_unicode
from file_manager.storage.capability_repos import CatalogEntry, CatalogRepository, TagRepository, new_id

HASH_LIMIT_BYTES = 64 * 1024 * 1024
LARGE_FILE_BYTES = 100 * 1024 * 1024
_DUP_RES = [re.compile(pattern) for pattern in DUPLICATE_DOWNLOAD_PATTERNS]


@dataclass
class CatalogScanReport:
    root: str
    scanned: int = 0
    added: int = 0
    updated: int = 0
    marked_missing: int = 0
    parsed: int = 0
    parse_failed: int = 0
    junk: int = 0
    duplicates: int = 0
    skipped: int = 0
    duration_ms: int = 0
    issues: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "scanned": self.scanned,
            "added": self.added,
            "updated": self.updated,
            "marked_missing": self.marked_missing,
            "parsed": self.parsed,
            "parse_failed": self.parse_failed,
            "junk": self.junk,
            "duplicate_groups": self.duplicates,
            "skipped": self.skipped,
            "duration_ms": self.duration_ms,
            "issues": self.issues[:20],
        }


def classify_kind(extension: str) -> str:
    return KIND_BY_EXTENSION.get(extension, "other")


def detect_flags(name: str, extension: str, rel_path: str, probe: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    lowered_name = name.lower()
    lowered_rel = rel_path.lower()
    parts = {part.lower() for part in Path(rel_path).parts[:-1]}
    if lowered_name in JUNK_FILE_NAMES:
        flags.append("system_junk")
    if lowered_name.startswith(JUNK_NAME_PREFIXES):
        flags.append("temp")
    if lowered_name.endswith(JUNK_NAME_SUFFIXES) or extension in JUNK_EXTENSIONS:
        flags.append("temp")
    if parts & JUNK_DIR_NAMES:
        flags.append("cache")
    if probe.get("zero_byte"):
        flags.append("zero_byte")
    if probe.get("oversize"):
        flags.append("oversize")
    if probe.get("corrupt"):
        flags.append("corrupt")
    if probe.get("encrypted") or probe.get("error") == "PASSWORD_PROTECTED":
        flags.append("encrypted")
    if int(probe.get("size_bytes") or 0) >= LARGE_FILE_BYTES:
        flags.append("large")
    if not extension:
        flags.append("no_extension")
    if any(part in DOWNLOAD_DIR_NAMES for part in parts):
        flags.append("in_downloads")
        for pattern in _DUP_RES:
            if pattern.match(Path(lowered_name).stem):
                flags.append("duplicate_download")
                break
    if lowered_rel.startswith(".") or any(part.startswith(".") for part in parts):
        flags.append("hidden")
    return sorted(set(flags))


def duplicate_download_base(stem: str) -> str | None:
    for pattern in _DUP_RES:
        match = pattern.match(stem)
        if match:
            return match.group("base").strip()
    return None


def sha256_of(path: Path, *, chunk: int = 1024 * 1024) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                block = handle.read(chunk)
                if not block:
                    break
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


class CatalogIndexer:
    """扫描任意目录，建立轻量元数据目录 + 倒排索引 + 可选正文分块。"""

    def __init__(
        self,
        catalog: CatalogRepository,
        *,
        tags: TagRepository | None = None,
        extractor: ContentExtractor | None = None,
        hasher: Callable[[Path], str | None] = sha256_of,
    ):
        self.catalog = catalog
        self.tags = tags
        self.extractor = extractor or ContentExtractor()
        self.hasher = hasher

    # -- 扫描 ---------------------------------------------------------------
    def scan(
        self,
        root: str | Path,
        *,
        workspace_id: str | None = None,
        extensions: Sequence[str] | None = None,
        with_content: bool = True,
        with_hash: bool = True,
        max_files: int = CATALOG_MAX_ENTRIES_PER_SCAN,
        progress: Callable[[int, str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        chunk_sink: Callable[[str, list[str]], None] | None = None,
    ) -> CatalogScanReport:
        started = time.perf_counter()
        root_path = Path(root).expanduser()
        try:
            root_path = root_path.resolve()
        except OSError:
            pass
        # 不传 extensions 时索引目录里的"所有文件"（含无扩展名与未知扩展名，kind=other），
        # 不再只限于文档类扩展名；传 extensions 时才按白名单过滤。
        allowed: set[str] | None = None
        if extensions is not None:
            allowed = {ext.casefold().lstrip(".") for ext in extensions}
        report = CatalogScanReport(root=str(root_path))
        alive: list[str] = []
        seen_sha: dict[str, str] = {}
        for path, rel, stat in self._walk(root_path, should_stop=should_stop):
            if report.scanned >= max_files:
                report.skipped += 1
                continue
            name = path.name
            extension = path.suffix.lstrip(".").casefold()
            if allowed is not None and extension not in allowed and extension != "":
                report.skipped += 1
                continue
            report.scanned += 1
            if progress and report.scanned % 50 == 0:
                progress(report.scanned, rel)
            existing = self.catalog.find_by_path(str(root_path), relative_path_key(rel))
            try:
                entry = self._build_entry(
                    root_path, path, rel, stat, name, extension,
                    with_content=with_content, with_hash=with_hash, workspace_id=workspace_id,
                )
                if entry.sha256:
                    if entry.sha256 in seen_sha:
                        report.duplicates += 1
                        if "duplicate" not in entry.flags:
                            entry.flags = sorted(set(entry.flags) | {"duplicate"})
                    else:
                        seen_sha[entry.sha256] = entry.id or new_id("cat")
                entry_id = self.catalog.upsert(entry)
                report.added += 0 if existing else 1
                report.updated += 1 if existing else 0
                alive.append(entry_id)
                self._index_text(entry_id, entry)
                if chunk_sink is not None and with_content and entry.excerpt:
                    chunk_sink(entry_id, self.chunks_for(entry))
            except Exception as exc:  # 单个异常文件不得中断整个目录索引
                if existing is not None:
                    alive.append(existing.id)
                report.parse_failed += 1
                report.issues.append(
                    {
                        "path": rel,
                        "error": "INDEX_FAILED:" + type(exc).__name__ + ": " + str(exc)[:120],
                    }
                )
                continue
            if entry.parse_status == "parsed":
                report.parsed += 1
            elif entry.parse_status == "failed":
                report.parse_failed += 1
                report.issues.append({"path": rel, "error": entry.parse_error})
            junk_flags = {"temp", "cache", "system_junk", "zero_byte", "corrupt"}
            if junk_flags & set(entry.flags):
                report.junk += 1
        report.marked_missing = self.catalog.mark_missing(str(root_path), alive)
        report.duration_ms = int((time.perf_counter() - started) * 1000)
        return report

    def _walk(
        self, root: Path, *, should_stop: Callable[[], bool] | None = None
    ) -> Iterable[tuple[Path, str, os.stat_result]]:
        skip_dirs = {INTERNAL_DIR, ".git", "node_modules", "__pycache__", ".venv", "venv"}
        stack: list[Path] = [root]
        while stack:
            if should_stop and should_stop():
                return
            current = stack.pop()
            try:
                if is_reparse_point(current):
                    continue
                entries = list(os.scandir(current))
            except (OSError, PermissionError):
                continue
            for item in entries:
                try:
                    if item.is_dir(follow_symlinks=False):
                        if item.name in skip_dirs:
                            continue
                        stack.append(Path(item.path))
                        continue
                    if not item.is_file(follow_symlinks=False):
                        continue
                    stat = item.stat(follow_symlinks=False)
                except (OSError, PermissionError):
                    continue
                path = Path(item.path)
                try:
                    rel = normalize_relative_path(str(path.relative_to(root)))
                except ValueError:
                    continue
                yield path, rel, stat

    def _build_entry(
        self,
        root: Path,
        path: Path,
        rel: str,
        stat: os.stat_result,
        name: str,
        extension: str,
        *,
        with_content: bool,
        with_hash: bool,
        workspace_id: str | None,
    ) -> CatalogEntry:
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).astimezone()
        kind = classify_kind(extension)
        probe = self.extractor.health(path)
        flags = detect_flags(name, extension, rel, probe)
        title: str | None = None
        author: str | None = None
        excerpt = ""
        ocr_text = ""
        parse_status = "none"
        parse_error: str | None = None
        if with_content and kind in {"document", "pdf", "spreadsheet", "slides", "text", "archive"}:
            result = self.extractor.extract(path)
            parse_status = result.status
            parse_error = result.error
            title = result.title
            author = result.author
            excerpt = result.text
            if "encrypted" in (result.meta or {}):
                flags = sorted(set(flags) | {"encrypted"})
        elif with_content and kind == "image":
            result = self.extractor.extract(path)
            parse_status = result.status
            parse_error = result.error
            ocr_text = result.text
            excerpt = result.text
            if ocr_text:
                flags = sorted(set(flags) | {"ocr"})
        digest = None
        if with_hash and stat.st_size <= HASH_LIMIT_BYTES and "zero_byte" not in flags:
            digest = self.hasher(path)
        rel = sanitize_unicode(rel)
        name = sanitize_unicode(name)
        title = sanitize_unicode(title) if title is not None else None
        author = sanitize_unicode(author) if author is not None else None
        excerpt = sanitize_unicode(excerpt)
        ocr_text = sanitize_unicode(ocr_text)
        parse_error = sanitize_unicode(parse_error) if parse_error is not None else None
        return CatalogEntry(
            id="",
            root_path=sanitize_unicode(str(root)),
            rel_path=rel,
            path_key=relative_path_key(rel),
            name=name,
            extension=extension,
            kind=kind,
            size_bytes=int(stat.st_size),
            mtime_ns=int(stat.st_mtime_ns),
            ctime_ns=int(getattr(stat, "st_ctime_ns", 0) or 0),
            sha256=digest,
            title=title,
            author=author,
            year=guess_year(name, mtime),
            excerpt=excerpt,
            ocr_text=ocr_text,
            parse_status=parse_status,
            parse_error=parse_error,
            flags=flags,
            present=True,
            token_count=0,
            workspace_id=workspace_id,
        )

    def _index_text(self, entry_id: str, entry: CatalogEntry) -> None:
        fields: dict[str, str] = {
            "name": entry.name.replace("_", " ").replace("-", " "),
            "path": entry.rel_path.replace("\\", " ").replace("/", " ").replace("_", " "),
        }
        if entry.title:
            fields["title"] = entry.title
        if entry.excerpt:
            fields["excerpt"] = entry.excerpt
        if entry.ocr_text:
            fields["ocr"] = entry.ocr_text
        if self.tags is not None:
            names = [item["tag"] for item in self.tags.tags_for(entry_id)]
            if names:
                fields["tag"] = " ".join(names)
        per_field: dict[str, dict[str, int]] = {}
        total = 0
        for fname, value in fields.items():
            counter = Counter(tokenize(value))
            if counter:
                per_field[fname] = dict(counter)
                total += sum(counter.values())
        self.catalog.replace_tokens(entry_id, per_field)
        with self.catalog.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE catalog_entry SET token_count = ? WHERE id = ?", (total, entry_id)
                )

    @staticmethod
    def chunks_for(entry: CatalogEntry) -> list[str]:
        from file_manager.capabilities.content import chunk_text

        source = entry.excerpt or entry.ocr_text or ""
        head = entry.name + ("\n" + (entry.title or ""))
        return chunk_text(head + "\n" + source)

    # -- 指针目录 -----------------------------------------------------------
    def pointer_directory(
        self, root: str | Path, *, rel_prefix: str = "", depth: int = 2, limit: int = 400
    ) -> dict[str, Any]:
        """只读返回目录骨架：每层的条目数、类型分布、总大小与代表文件名。

        不读取任何正文，适合 Agent 先“发现什么存在”，再决定 inspect 哪些文件。
        """
        base = Path(root).expanduser()
        target = (base / rel_prefix) if rel_prefix else base
        if not target.exists():
            return {"exists": False, "root": str(base), "prefix": rel_prefix}
        nodes: list[dict[str, Any]] = []
        stack: list[tuple[Path, str, int]] = [(target, "", 0)]
        while stack and len(nodes) < limit:
            current, prefix, level = stack.pop()
            try:
                if is_reparse_point(current):
                    continue
                entries = list(os.scandir(current))
            except (OSError, PermissionError):
                continue
            dirs: list[str] = []
            kinds: Counter = Counter()
            total = 0
            files = 0
            samples: list[str] = []
            for item in entries:
                try:
                    if item.is_dir(follow_symlinks=False):
                        dirs.append(item.name)
                        continue
                    if not item.is_file(follow_symlinks=False):
                        continue
                    stat = item.stat(follow_symlinks=False)
                except (OSError, PermissionError):
                    continue
                files += 1
                total += stat.st_size
                ext = Path(item.name).suffix.lstrip(".").casefold()
                kinds[classify_kind(ext) if ext else "other"] += 1
                if len(samples) < 5:
                    samples.append(item.name)
            nodes.append(
                {
                    "path": prefix or ".",
                    "level": level,
                    "dirs": sorted(dirs)[:40],
                    "dir_count": len(dirs),
                    "file_count": files,
                    "total_bytes": total,
                    "kinds": dict(kinds),
                    "samples": samples,
                }
            )
            if level < depth:
                for name in sorted(dirs):
                    child_prefix = (prefix + "/" + name) if prefix else name
                    stack.append((current / name, child_prefix, level + 1))
        return {"exists": True, "root": str(base), "prefix": rel_prefix, "nodes": nodes}

    # -- 复用 ---------------------------------------------------------------
    def stats(self, root: str | None = None) -> dict[str, Any]:
        facets = self.catalog.facet_counts(root)
        return {
            "entries": self.catalog.count(root),
            "facets": facets,
            "duplicate_groups": len(self.catalog.duplicate_groups(root)),
        }


def group_by_directory(entries: Iterable[CatalogEntry]) -> dict[str, list[CatalogEntry]]:
    out: dict[str, list[CatalogEntry]] = defaultdict(list)
    for entry in entries:
        out[str(Path(entry.rel_path).parent)].append(entry)
    return dict(out)
