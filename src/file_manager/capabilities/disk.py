"""空间占用分析、垃圾/临时/损坏文件识别、重复下载检测与安全清理。

安全约定：清理永远是“先出计划、再经确认、移动到隔离目录或回收站”，绝不直接永久删除。
"""

from __future__ import annotations

import os
import shutil
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from file_manager.capabilities.catalog import duplicate_download_base, sha256_of
from file_manager.core.path_guard import is_reparse_point, normalize_relative_path
from file_manager.storage.capability_repos import CatalogEntry, CatalogRepository

JUNK_FLAGS = ("temp", "cache", "system_junk", "zero_byte", "corrupt", "duplicate_download")


@dataclass
class FolderUsage:
    path: str
    total_bytes: int
    file_count: int
    children: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "total_bytes": self.total_bytes,
            "file_count": self.file_count,
            "children": dict(sorted(self.children.items(), key=lambda item: -item[1])[:12]),
        }


@dataclass
class DiskReport:
    root: str
    total_bytes: int = 0
    file_count: int = 0
    dir_count: int = 0
    by_kind: dict[str, dict[str, int]] = field(default_factory=dict)
    by_extension: dict[str, dict[str, int]] = field(default_factory=dict)
    largest_files: list[dict[str, Any]] = field(default_factory=list)
    largest_folders: list[dict[str, Any]] = field(default_factory=list)
    empty_dirs: int = 0
    duration_ms: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "total_bytes": self.total_bytes,
            "file_count": self.file_count,
            "dir_count": self.dir_count,
            "empty_dirs": self.empty_dirs,
            "by_kind": self.by_kind,
            "top_extensions": self.by_extension,
            "largest_files": self.largest_files,
            "largest_folders": self.largest_folders,
            "duration_ms": self.duration_ms,
            "errors": self.errors[:20],
        }


def human_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return (str(int(size)) + " " + unit) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024
    return str(value)


class DiskAnalyzer:
    def __init__(self, catalog: CatalogRepository | None = None, *, hasher: Callable[[Path], str | None] = sha256_of):
        self.catalog = catalog
        self.hasher = hasher

    # -- 空间分析 -----------------------------------------------------------
    def analyze(
        self,
        root: str | Path,
        *,
        top_n: int = 20,
        max_depth: int = 3,
        should_stop: Callable[[], bool] | None = None,
    ) -> DiskReport:
        started = time.perf_counter()
        base = Path(root).expanduser()
        report = DiskReport(root=str(base))
        sizes: dict[str, int] = defaultdict(int)
        counts: dict[str, int] = defaultdict(int)
        kinds: Counter = Counter()
        kind_bytes: Counter = Counter()
        exts: Counter = Counter()
        ext_bytes: Counter = Counter()
        files: list[tuple[int, str]] = []
        empty_dirs = 0
        skip_dirs = {".git", "node_modules", "__pycache__"}
        stack: list[Path] = [base]
        while stack:
            if should_stop and should_stop():
                break
            current = stack.pop()
            try:
                if is_reparse_point(current):
                    continue
                entries = list(os.scandir(current))
            except (OSError, PermissionError) as exc:
                report.errors.append(str(current) + ": " + type(exc).__name__)
                continue
            child_dirs = 0
            for item in entries:
                try:
                    if item.is_dir(follow_symlinks=False):
                        child_dirs += 1
                        if item.name in skip_dirs:
                            continue
                        stack.append(Path(item.path))
                        continue
                    if not item.is_file(follow_symlinks=False):
                        continue
                    stat = item.stat(follow_symlinks=False)
                except (OSError, PermissionError) as exc:
                    report.errors.append(str(item.path) + ": " + type(exc).__name__)
                    continue
                size = int(stat.st_size)
                path = Path(item.path)
                report.file_count += 1
                report.total_bytes += size
                extension = path.suffix.lstrip(".").casefold() or "(无扩展名)"
                kind = _kind_of(extension)
                kinds[kind] += 1
                kind_bytes[kind] += size
                exts[extension] += 1
                ext_bytes[extension] += size
                files.append((size, str(path)))
                try:
                    rel = normalize_relative_path(str(path.relative_to(base)))
                except ValueError:
                    rel = path.name
                parts = Path(rel).parts[:-1]
                for depth in range(min(max_depth, len(parts))):
                    key = str(Path(*parts[:depth + 1]))
                    sizes[key] += size
                    counts[key] += 1
                sizes["."] += size
                counts["."] += 1
            if child_dirs == 0 and not entries:
                empty_dirs += 1
        report.dir_count = len(sizes)
        report.empty_dirs = empty_dirs
        report.by_kind = {
            key: {"count": kinds[key], "bytes": kind_bytes[key]} for key in kinds
        }
        report.by_extension = {
            key: {"count": exts[key], "bytes": ext_bytes[key]}
            for key, _ in ext_bytes.most_common(top_n)
        }
        files.sort(key=lambda item: (-item[0], item[1]))
        report.largest_files = [
            {"path": path, "size_bytes": size, "size_text": human_size(size)} for size, path in files[:top_n]
        ]
        folder_items = sorted(
            ((key, value) for key, value in sizes.items() if key != "."),
            key=lambda item: (-item[1], item[0]),
        )
        report.largest_folders = [
            {
                "path": key,
                "total_bytes": value,
                "size_text": human_size(value),
                "file_count": counts[key],
            }
            for key, value in folder_items[:top_n]
        ]
        report.duration_ms = int((time.perf_counter() - started) * 1000)
        return report

    # -- 垃圾与重复 ---------------------------------------------------------
    def junk_candidates(self, root: str | None = None, *, limit: int = 500) -> list[dict[str, Any]]:
        if self.catalog is None:
            return []
        out: list[dict[str, Any]] = []
        entries = self.catalog.query(root_path=root, flags=list(JUNK_FLAGS), limit=limit, order_by="size_bytes DESC")
        for entry in entries:
            matched = [flag for flag in entry.flags if flag in JUNK_FLAGS]
            if not matched:
                continue
            out.append(
                {
                    "entry_id": entry.id,
                    "rel_path": entry.rel_path,
                    "root_path": entry.root_path,
                    "size_bytes": entry.size_bytes,
                    "size_text": human_size(entry.size_bytes),
                    "flags": matched,
                    "reason": _junk_reason(matched),
                    "risk": "high" if "corrupt" in matched or "zero_byte" in matched else "medium",
                }
            )
        return out

    def duplicate_downloads(self, root: str | None = None, *, limit: int = 300) -> list[dict[str, Any]]:
        """识别“同一文件被下载多次”：同目录下 base name 相同、仅带 (1)/副本 等后缀的成组文件。"""
        if self.catalog is None:
            return []
        entries = self.catalog.query(root_path=root, limit=20000)
        by_folder: dict[tuple[str, str], list[CatalogEntry]] = defaultdict(list)
        for entry in entries:
            folder = str(Path(entry.rel_path).parent)
            by_folder[(entry.root_path, folder)].append(entry)
        out: list[dict[str, Any]] = []
        for (_root, folder), members in by_folder.items():
            index: dict[str, list[CatalogEntry]] = defaultdict(list)
            for entry in members:
                stem = Path(entry.name).stem
                base = duplicate_download_base(stem) or stem
                key = base.casefold() + "|" + entry.extension
                index[key].append(entry)
            for key, group in index.items():
                if len(group) < 2:
                    continue
                if not any(duplicate_download_base(Path(item.name).stem) for item in group):
                    continue
                ordered = sorted(group, key=lambda item: (item.mtime_ns, item.rel_path))
                keep = ordered[0]
                rest = ordered[1:]
                shas = {item.sha256 for item in group if item.sha256}
                out.append(
                    {
                        "folder": folder,
                        "root_path": _root,
                        "base_name": key.split("|")[0],
                        "same_content": len(shas) <= 1,
                        "count": len(group),
                        "wasted_bytes": sum(item.size_bytes for item in rest),
                        "keep": keep.to_dict(),
                        "candidates": [item.to_dict() for item in rest],
                    }
                )
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
        out.sort(key=lambda item: -item["wasted_bytes"])
        return out

    def duplicate_groups(self, root: str | None = None, *, limit: int = 100) -> list[dict[str, Any]]:
        if self.catalog is None:
            return []
        out: list[dict[str, Any]] = []
        for group in self.catalog.duplicate_groups(root, limit=limit):
            entries = self.catalog.get_many(group["entry_ids"])
            keep = _keep_choice(entries)
            out.append(
                {
                    "sha256": group["sha256"],
                    "count": group["count"],
                    "wasted_bytes": sum(entry.size_bytes for entry in entries if entry.id != keep.id) if keep else 0,
                    "keep": keep.to_dict() if keep else None,
                    "files": [entry.to_dict() for entry in entries],
                }
            )
        out.sort(key=lambda item: -item["wasted_bytes"])
        return out


def _kind_of(extension: str) -> str:
    from file_manager.config import KIND_BY_EXTENSION

    return KIND_BY_EXTENSION.get(extension, "other")


def _junk_reason(flags: Sequence[str]) -> str:
    reasons = {
        "temp": "临时/残留文件（.tmp、.bak、~$ 前缀等），通常可安全清理",
        "cache": "应用缓存目录（node_modules、__pycache__、.cache 等），可重新生成",
        "system_junk": "系统缩略图/桌面配置缓存文件",
        "zero_byte": "0 字节文件，多半是中断或失败留下的空壳",
        "corrupt": "文件头与扩展名不符，可能已损坏、无法正常打开",
        "duplicate_download": "浏览器/聊天软件重复下载产生的副本（名字带 (1)、副本）",
    }
    return "；".join(reasons[flag] for flag in flags if flag in reasons)


def _keep_choice(entries: Sequence[CatalogEntry]) -> CatalogEntry | None:
    if not entries:
        return None
    return sorted(entries, key=lambda entry: (-entry.mtime_ns, entry.rel_path))[0]


class CleanupPlanner:
    """把候选变成“可预览、可确认、可回滚”的清理计划。"""

    def __init__(self, quarantine_root: Path, *, audit=None):
        self.quarantine_root = Path(quarantine_root)
        self.audit = audit

    def plan(self, items: Iterable[dict[str, Any]], *, batch_label: str = "cleanup") -> dict[str, Any]:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        actions: list[dict[str, Any]] = []
        total = 0
        for item in items:
            source = Path(item.get("abs_path") or (Path(item["root_path"]) / item["rel_path"]))
            if not source.exists():
                actions.append({**item, "status": "skipped", "reason": "文件已不存在"})
                continue
            target = self.quarantine_root / batch_label / stamp / source.name
            counter = 1
            while target.exists():
                target = self.quarantine_root / batch_label / stamp / (source.stem + " (" + str(counter) + ")" + source.suffix)
                counter += 1
            actions.append(
                {
                    **item,
                    "abs_path": str(source),
                    "target_path": str(target),
                    "status": "planned",
                    "reason": item.get("reason") or "用户选择的清理项",
                }
            )
            total += int(item.get("size_bytes") or 0)
        return {
            "batch_label": batch_label,
            "actions": actions,
            "planned": sum(1 for action in actions if action["status"] == "planned"),
            "skipped": sum(1 for action in actions if action["status"] == "skipped"),
            "reclaimable_bytes": total,
            "reclaimable_text": human_size(total),
            "quarantine_root": str(self.quarantine_root),
        }

    def apply(self, plan: dict[str, Any], *, selected: Sequence[str] | None = None) -> dict[str, Any]:
        wanted = set(selected) if selected is not None else None
        executed = 0
        failed: list[dict[str, Any]] = []
        restored_from: list[dict[str, Any]] = []
        for action in plan.get("actions", []):
            if action.get("status") != "planned":
                continue
            if wanted is not None and action.get("entry_id") not in wanted and action.get("abs_path") not in wanted:
                action["status"] = "skipped"
                action["reason"] = "未选中"
                continue
            source = Path(action["abs_path"])
            target = Path(action["target_path"])
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
            except OSError as exc:
                action["status"] = "failed"
                action["error"] = type(exc).__name__ + ": " + str(exc)[:200]
                failed.append(action)
                continue
            action["status"] = "executed"
            executed += 1
            restored_from.append({"target": str(target), "source": str(source)})
            if self.audit is not None:
                self.audit.record(
                    action="cleanup_move",
                    target=str(source),
                    detail={"to": str(target), "reason": action.get("reason"), "flags": action.get("flags")},
                    risk="medium",
                    approved=True,
                )
        return {
            "executed": executed,
            "failed": failed,
            "moves": restored_from,
            "reclaimable_bytes": sum(int(action.get("size_bytes") or 0) for action in plan.get("actions", []) if action.get("status") == "executed"),
        }

    @staticmethod
    def undo(moves: Iterable[dict[str, Any]]) -> dict[str, Any]:
        restored = 0
        failed: list[dict[str, Any]] = []
        for move in list(moves)[::-1]:
            target = Path(move["target"])
            source = Path(move["source"])
            if not target.exists():
                failed.append({"target": str(target), "reason": "隔离副本已不在"})
                continue
            if source.exists():
                failed.append({"source": str(source), "reason": "原位置已被占用，未覆盖"})
                continue
            try:
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(target), str(source))
                restored += 1
            except OSError as exc:
                failed.append({"source": str(source), "error": type(exc).__name__})
        return {"restored": restored, "failed": failed}


def drive_usage() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if os.name == "nt":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            candidate = letter + ":\\"
            if not os.path.exists(candidate):
                continue
            try:
                usage = shutil.disk_usage(candidate)
            except OSError:
                continue
            out.append(
                {
                    "mount": candidate,
                    "total": usage.total,
                    "used": usage.used,
                    "free": usage.free,
                    "free_text": human_size(usage.free),
                }
            )
    else:
        for mount in ("/", "/home"):
            if os.path.exists(mount):
                usage = shutil.disk_usage(mount)
                out.append({"mount": mount, "total": usage.total, "used": usage.used, "free": usage.free,
                            "free_text": human_size(usage.free)})
    return out
