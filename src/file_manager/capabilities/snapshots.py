"""版本快照、增量备份、差异对比与回滚（本地 Time Machine 式）。

- 内容寻址存储：同一份内容只落盘一次（SHA-256 去重），快照之间自动增量；
- 回滚永远先出计划：列出将恢复/覆盖/删除哪些文件，并把被覆盖的当前版本再存一份；
- 不静默删除：回滚只会“恢复历史内容”，当前内容会被移入 pre-restore 快照或隔离目录。
"""

from __future__ import annotations

import difflib
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from file_manager.capabilities.catalog import sha256_of
from file_manager.capabilities.disk import human_size
from file_manager.config import INTERNAL_DIR, SNAPSHOT_KEEP_DEFAULT, SNAPSHOT_MAX_FILE_BYTES
from file_manager.core.path_guard import is_reparse_point, normalize_relative_path, relative_path_key
from file_manager.storage.capability_repos import BlobRepository, SnapshotRepository

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", INTERNAL_DIR}


@dataclass
class SnapshotSummary:
    id: str
    root_path: str
    label: str
    note: str
    kind: str
    file_count: int
    total_bytes: int
    stored_bytes: int
    status: str
    created_at: str

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "SnapshotSummary":
        return cls(
            id=row["id"], root_path=row["root_path"], label=row["label"] or "", note=row["note"] or "",
            kind=row["kind"] or "manual", file_count=int(row["file_count"] or 0),
            total_bytes=int(row["total_bytes"] or 0), stored_bytes=int(row["stored_bytes"] or 0),
            status=row["status"] or "ok", created_at=row["created_at"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "root_path": self.root_path,
            "label": self.label,
            "note": self.note,
            "kind": self.kind,
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "total_text": human_size(self.total_bytes),
            "stored_bytes": self.stored_bytes,
            "stored_text": human_size(self.stored_bytes),
            "saved_bytes": max(self.total_bytes - self.stored_bytes, 0),
            "status": self.status,
            "created_at": self.created_at,
        }


@dataclass
class RestoreAction:
    rel_path: str
    action: str  # restore / overwrite / delete_extra / skipped
    source_blob: str | None
    current_exists: bool
    size_bytes: int
    reason: str
    status: str = "planned"
    backup_blob: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rel_path": self.rel_path,
            "action": self.action,
            "current_exists": self.current_exists,
            "size_bytes": self.size_bytes,
            "size_text": human_size(self.size_bytes),
            "reason": self.reason,
            "status": self.status,
            "error": self.error,
        }


@dataclass
class RestorePlan:
    snapshot_id: str
    root_path: str
    guard_snapshot_id: str | None = None
    actions: list[RestoreAction] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "root_path": self.root_path,
            "guard_snapshot_id": self.guard_snapshot_id,
            "counts": {
                "restore": sum(1 for a in self.actions if a.action == "restore"),
                "overwrite": sum(1 for a in self.actions if a.action == "overwrite"),
                "delete_extra": sum(1 for a in self.actions if a.action == "delete_extra"),
                "skipped": sum(1 for a in self.actions if a.action == "skipped"),
            },
            "actions": [action.to_dict() for action in self.actions],
        }


class SnapshotStore:
    def __init__(
        self,
        repository: SnapshotRepository,
        blobs: BlobRepository,
        store_root: str | Path,
        *,
        audit: Any = None,
        hasher: Callable[[Path], str | None] = sha256_of,
    ):
        self.repository = repository
        self.blobs = blobs
        self.store_root = Path(store_root)
        self.audit = audit
        self.hasher = hasher

    # -- blob 存储 ----------------------------------------------------------
    @property
    def blob_root(self) -> Path:
        return self.store_root / "blobs"

    def blob_path(self, sha256: str) -> Path:
        return self.blob_root / sha256[:2] / sha256

    def _store_blob(self, source: Path, sha256: str) -> tuple[str | None, bool]:
        """返回 (blob_sha, 是否新写入)。已存在同内容则只做引用计数。"""
        rel = str(Path(sha256[:2]) / sha256)
        fresh = self.blobs.put(sha256, source.stat().st_size, rel)
        target = self.blob_root / sha256[:2] / sha256
        if fresh or not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".part")
            shutil.copy2(str(source), str(tmp))
            os.replace(str(tmp), str(target))
        return sha256, fresh

    # -- 创建快照 -----------------------------------------------------------
    def create(
        self,
        root: str | Path,
        *,
        label: str = "",
        note: str = "",
        kind: str = "manual",
        rel_paths: Sequence[str] | None = None,
        max_file_bytes: int = SNAPSHOT_MAX_FILE_BYTES,
        progress: Callable[[int, str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> SnapshotSummary:
        base = Path(root).expanduser()
        base = base.resolve() if base.exists() else base
        snapshot_id = self.repository.create(
            root_path=str(base), label=label or base.name, note=note, kind=kind
        )
        wanted = {relative_path_key(item) for item in rel_paths} if rel_paths else None
        total = 0
        stored = 0
        count = 0
        batch: list[dict[str, Any]] = []
        for path, rel in self._walk(base):
            if should_stop and should_stop():
                break
            key = relative_path_key(rel)
            if wanted is not None and key not in wanted:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > max_file_bytes:
                continue
            digest = stat.st_size == 0 and ("0" * 64) or self.hasher(path)
            if not digest:
                continue
            blob_sha: str | None = None
            if stat.st_size > 0:
                blob_sha, fresh = self._store_blob(path, digest)
                if fresh:
                    stored += stat.st_size
            batch.append(
                {
                    "rel_path": rel,
                    "path_key": key,
                    "size_bytes": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "sha256": digest,
                    "blob_sha256": blob_sha,
                }
            )
            total += stat.st_size
            count += 1
            if progress and count % 25 == 0:
                progress(count, rel)
            if len(batch) >= 200:
                self.repository.add_items(snapshot_id, batch)
                batch = []
        if batch:
            self.repository.add_items(snapshot_id, batch)
        self.repository.finalize(
            snapshot_id, file_count=count, total_bytes=total, stored_bytes=stored, status="ok"
        )
        if self.audit is not None:
            self.audit.record(
                action="snapshot_create", target=str(base),
                detail={"snapshot_id": snapshot_id, "files": count, "bytes": total, "stored": stored, "kind": kind},
                risk="low",
            )
        row = self.repository.get(snapshot_id)
        return SnapshotSummary.from_row(row or {})

    def _walk(self, base: Path) -> Iterable[tuple[Path, str]]:
        stack: list[Path] = [base]
        while stack:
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
                        if item.name in SKIP_DIRS:
                            continue
                        stack.append(Path(item.path))
                        continue
                    if not item.is_file(follow_symlinks=False):
                        continue
                except (OSError, PermissionError):
                    continue
                path = Path(item.path)
                try:
                    rel = normalize_relative_path(str(path.relative_to(base)))
                except ValueError:
                    continue
                yield path, rel

    # -- 查询 ---------------------------------------------------------------
    def list(self, root: str | Path | None = None, limit: int = 100) -> list[SnapshotSummary]:
        resolved = None
        if root is not None:
            base = Path(root).expanduser()
            resolved = str(base.resolve() if base.exists() else base)
        rows = self.repository.list(resolved, limit=limit)
        return [SnapshotSummary.from_row(row) for row in rows]

    def get(self, snapshot_id: str) -> SnapshotSummary | None:
        row = self.repository.get(snapshot_id)
        return SnapshotSummary.from_row(row) if row else None

    def stats(self) -> dict[str, Any]:
        blob_stats = self.blobs.stats()
        return {
            "snapshots": len(self.repository.list(None, limit=1000)),
            "blobs": blob_stats["blobs"],
            "blob_bytes": blob_stats["bytes"],
            "blob_bytes_text": human_size(blob_stats["bytes"]),
            "store_root": str(self.store_root),
        }

    # -- 差异 ---------------------------------------------------------------
    def diff(self, left_id: str, right_id: str) -> dict[str, Any]:
        left = {item["path_key"]: item for item in self.repository.items(left_id)}
        right = {item["path_key"]: item for item in self.repository.items(right_id)}
        added = [right[key] for key in right.keys() - left.keys()]
        removed = [left[key] for key in left.keys() - right.keys()]
        modified = [
            {"path_key": key, "before": left[key], "after": right[key]}
            for key in left.keys() & right.keys()
            if left[key]["sha256"] != right[key]["sha256"]
        ]

        def slim(item: dict[str, Any]) -> dict[str, Any]:
            return {
                "rel_path": item["rel_path"],
                "size_bytes": item["size_bytes"],
                "size_text": human_size(item["size_bytes"]),
                "sha256": item["sha256"],
            }

        return {
            "left": left_id,
            "right": right_id,
            "added": [slim(item) for item in sorted(added, key=lambda value: value["rel_path"])],
            "removed": [slim(item) for item in sorted(removed, key=lambda value: value["rel_path"])],
            "modified": [
                {"rel_path": item["before"]["rel_path"], "before": slim(item["before"]), "after": slim(item["after"])}
                for item in sorted(modified, key=lambda value: value["before"]["rel_path"])
            ],
            "counts": {"added": len(added), "removed": len(removed), "modified": len(modified)},
        }

    def text_diff(self, snapshot_id: str, rel_path: str, *, current_root: str | Path | None = None, context: int = 3) -> dict[str, Any]:
        item = self.repository.item_by_path(snapshot_id, relative_path_key(rel_path))
        if item is None:
            return {"ok": False, "error": "快照中没有该文件"}
        historical = self.read_blob(item)
        if historical is None:
            return {"ok": False, "error": "历史内容已丢失"}
        root = Path(current_root) if current_root else Path(self.repository.get(snapshot_id)["root_path"])
        live_path = root / rel_path
        if not live_path.exists():
            return {"ok": True, "kind": "missing_now", "historical_chars": len(historical), "lines": []}
        try:
            current = live_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"ok": False, "error": type(exc).__name__}
        old_lines = historical.splitlines()
        new_lines = current.splitlines()
        delta = list(
            difflib.unified_diff(old_lines, new_lines, fromfile="快照:" + rel_path, tofile="当前:" + rel_path, lineterm="", n=context)
        )
        return {
            "ok": True,
            "kind": "text",
            "changed_lines": len(delta),
            "identical": not delta,
            "lines": delta[:800],
        }

    def read_blob(self, item: dict[str, Any]) -> str | None:
        blob_sha = item.get("blob_sha256")
        if not blob_sha:
            return ""
        path = self.blob_path(blob_sha)
        if not path.exists():
            return None
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def export_file(self, snapshot_id: str, rel_path: str, destination: str | Path) -> dict[str, Any]:
        item = self.repository.item_by_path(snapshot_id, relative_path_key(rel_path))
        if item is None:
            return {"ok": False, "error": "快照中没有该文件"}
        target = Path(destination)
        if target.exists():
            return {"ok": False, "error": "目标已存在，未覆盖"}
        blob_sha = item.get("blob_sha256")
        if not blob_sha:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"")
            return {"ok": True, "output": str(target), "size_bytes": 0}
        source = self.blob_path(blob_sha)
        if not source.exists():
            return {"ok": False, "error": "历史内容已丢失"}
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(source), str(target))
        digest = sha256_of(target)
        if digest != item["sha256"]:
            target.unlink(missing_ok=True)
            return {"ok": False, "error": "恢复后校验失败，已删除产出文件"}
        return {"ok": True, "output": str(target), "size_bytes": target.stat().st_size}

    # -- 回滚 ---------------------------------------------------------------
    def plan_restore(
        self,
        snapshot_id: str,
        *,
        rel_paths: Sequence[str] | None = None,
        delete_extra: bool = False,
        make_guard: bool = True,
    ) -> RestorePlan:
        row = self.repository.get(snapshot_id)
        if row is None:
            raise KeyError("快照不存在：" + snapshot_id)
        root = Path(row["root_path"])
        items = self.repository.items(snapshot_id)
        wanted = {relative_path_key(item) for item in rel_paths} if rel_paths else None
        plan = RestorePlan(snapshot_id=snapshot_id, root_path=str(root))
        if make_guard and root.exists():
            guard = self.create(
                root,
                label="回滚前自动存档",
                note="回滚到快照 " + snapshot_id + " 之前自动创建，用于撤销本次回滚",
                kind="pre_restore",
            )
            plan.guard_snapshot_id = guard.id
        live_keys: set[str] = set()
        for path, rel in (self._walk(root) if root.exists() else []):
            live_keys.add(relative_path_key(rel))
        for item in items:
            key = item["path_key"]
            if wanted is not None and key not in wanted:
                continue
            exists = key in live_keys
            if exists:
                try:
                    digest = sha256_of(root / item["rel_path"])
                except OSError:
                    digest = None
                if digest == item["sha256"]:
                    plan.actions.append(
                        RestoreAction(rel_path=item["rel_path"], action="skipped", source_blob=item.get("blob_sha256"),
                                      current_exists=True, size_bytes=item["size_bytes"], reason="当前内容与快照一致，无需恢复")
                    )
                    continue
                plan.actions.append(
                    RestoreAction(rel_path=item["rel_path"], action="overwrite", source_blob=item.get("blob_sha256"),
                                  current_exists=True, size_bytes=item["size_bytes"],
                                  reason="当前内容与快照不同，将被历史版本覆盖（覆盖前已存入 pre-restore 快照）")
                )
            else:
                plan.actions.append(
                    RestoreAction(rel_path=item["rel_path"], action="restore", source_blob=item.get("blob_sha256"),
                                  current_exists=False, size_bytes=item["size_bytes"], reason="当前不存在，将从快照恢复")
                )
        if delete_extra:
            snapshot_keys = {item["path_key"] for item in items}
            for path, rel in self._walk(root) if root.exists() else []:
                key = relative_path_key(rel)
                if key in snapshot_keys or (wanted is not None and key not in wanted):
                    continue
                plan.actions.append(
                    RestoreAction(rel_path=rel, action="delete_extra", source_blob=None, current_exists=True,
                                  size_bytes=path.stat().st_size if path.exists() else 0,
                                  reason="快照中不存在该文件；回滚会把当前版本移入隔离目录而不是永久删除")
                )
        return plan

    def apply_restore(self, plan: RestorePlan, *, quarantine_root: Path | None = None, selected: Sequence[str] | None = None) -> dict[str, Any]:
        root = Path(plan.root_path)
        wanted = set(selected) if selected is not None else None
        executed = 0
        skipped = 0
        failed: list[dict[str, Any]] = []
        quarantined: list[dict[str, Any]] = []
        for action in plan.actions:
            if wanted is not None and action.rel_path not in wanted:
                action.status = "skipped"
                action.reason = "未选中"
                skipped += 1
                continue
            target = root / action.rel_path
            if action.action == "skipped":
                action.status = "skipped"
                skipped += 1
                continue
            if action.action == "delete_extra":
                if quarantine_root is None:
                    action.status = "failed"
                    action.error = "未提供隔离目录，拒绝删除"
                    failed.append(action.to_dict())
                    continue
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                destination = Path(quarantine_root) / "rollback" / stamp / Path(action.rel_path).name
                destination.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(target), str(destination))
                    action.status = "executed"
                    quarantined.append({"from": str(target), "to": str(destination)})
                    executed += 1
                except OSError as exc:
                    action.status = "failed"
                    action.error = type(exc).__name__
                    failed.append(action.to_dict())
                continue
            blob = action.source_blob
            if not blob:
                action.status = "failed"
                action.error = "快照中没有该文件的内容"
                failed.append(action.to_dict())
                continue
            source = self.blob_path(blob)
            if not source.exists():
                action.status = "failed"
                action.error = "历史内容已丢失"
                failed.append(action.to_dict())
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(target.suffix + ".restoring")
                shutil.copy2(str(source), str(tmp))
                digest = sha256_of(tmp)
                item = self.repository.item_by_path(plan.snapshot_id, relative_path_key(action.rel_path))
                expected = item["sha256"] if item else None
                if expected and digest != expected:
                    tmp.unlink(missing_ok=True)
                    action.status = "failed"
                    action.error = "恢复后哈希校验失败，未替换现有文件"
                    failed.append(action.to_dict())
                    continue
                os.replace(str(tmp), str(target))
                action.status = "executed"
                executed += 1
            except OSError as exc:
                action.status = "failed"
                action.error = type(exc).__name__ + ": " + str(exc)[:160]
                failed.append(action.to_dict())
        if self.audit is not None:
            self.audit.record(
                action="snapshot_restore", target=str(root),
                detail={
                    "snapshot_id": plan.snapshot_id,
                    "guard_snapshot_id": plan.guard_snapshot_id,
                    "executed": executed,
                    "skipped": skipped,
                    "failed": len(failed),
                    "quarantined": quarantined,
                },
                risk="high", approved=True,
            )
        return {"executed": executed, "skipped": skipped, "failed": failed, "quarantined": quarantined}

    # -- 清理与保留策略 -----------------------------------------------------
    def delete(self, snapshot_id: str, *, prune_blobs: bool = True) -> dict[str, Any]:
        blob_shas = self.repository.delete(snapshot_id)
        removed_files = 0
        freed = 0
        if prune_blobs:
            for sha in blob_shas:
                if self.blobs.release(sha) > 0:
                    continue
                path = self.blob_path(sha)
                if path.exists():
                    try:
                        freed += path.stat().st_size
                        path.unlink()
                        removed_files += 1
                    except OSError:
                        continue
                self.blobs.delete(sha)
        if self.audit is not None:
            self.audit.record(action="snapshot_delete", target=snapshot_id,
                              detail={"blobs_removed": removed_files, "freed_bytes": freed}, risk="medium", approved=True)
        return {"snapshot_id": snapshot_id, "blobs_removed": removed_files, "freed_bytes": freed,
                "freed_text": human_size(freed)}

    def enforce_retention(self, root: str | Path, *, keep: int = SNAPSHOT_KEEP_DEFAULT) -> dict[str, Any]:
        base = Path(root).expanduser()
        resolved = str(base.resolve() if base.exists() else base)
        snapshots = self.repository.list(resolved, limit=1000)
        keepers = {item["id"] for item in snapshots if item["kind"] == "pre_restore"}
        removable = [item for item in snapshots[keep:] if item["id"] not in keepers]
        freed = 0
        for item in removable:
            freed += self.delete(item["id"])["freed_bytes"]
        return {"removed": [item["id"] for item in removable], "freed_bytes": freed, "freed_text": human_size(freed)}

    # -- 语义回滚 -----------------------------------------------------------
    def find_by_description(self, description: str, root: str | Path | None = None) -> list[dict[str, Any]]:
        """按自然语言描述定位快照：先用本地规则（时间词/标签/备注关键词）排序。"""
        text = (description or "").strip()
        snapshots = self.list(root, limit=200)
        scored: list[tuple[float, SnapshotSummary]] = []
        for summary in snapshots:
            score = 0.0
            haystack = (summary.label + " " + summary.note).lower()
            for token in [word for word in text.lower().replace("，", " ").split() if word]:
                if token in haystack:
                    score += 2.0
            for char in set(text):
                if "\u4e00" <= char <= "\u9fff" and char in haystack:
                    score += 0.3
            created = summary.created_at or ""
            if "今天" in text and created[:10] == datetime.now().strftime("%Y-%m-%d"):
                score += 3.0
            if "昨天" in text and created[:10] == (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"):
                score += 3.0
            if "最近" in text or "上次" in text or "最新" in text:
                score += 1.0
            if "回滚" in text or "恢复" in text or "之前" in text:
                score += 0.5
            scored.append((score, summary))
        scored.sort(key=lambda item: item[1].created_at, reverse=True)
        scored.sort(key=lambda item: -item[0])
        return [{"score": round(score, 2), **summary.to_dict()} for score, summary in scored[:8]]


def snapshot_age_text(created_at: str) -> str:
    try:
        moment = datetime.fromisoformat(created_at)
    except ValueError:
        return created_at
    delta = datetime.now(moment.tzinfo) - moment
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "刚刚"
    if seconds < 3600:
        return str(seconds // 60) + " 分钟前"
    if seconds < 86400:
        return str(seconds // 3600) + " 小时前"
    return str(seconds // 86400) + " 天前"
