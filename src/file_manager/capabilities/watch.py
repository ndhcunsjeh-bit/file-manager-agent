"""目录监控：轮询式变更检测（新增/修改/删除），事件入库并可触发自动化规则。

用轮询而不是 ReadDirectoryChangesW，是为了：
1) 不依赖额外原生库，任何 Windows 版本都能跑；
2) 进程重启后可以用持久化状态补齐“离线期间”的变更；
3) 行为完全可预测、可测试。
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from file_manager.config import WATCH_MAX_EVENTS_PER_POLL, WATCH_POLL_INTERVAL_SECONDS
from file_manager.core.path_guard import is_reparse_point, normalize_relative_path
from file_manager.storage.capability_repos import WatchRepository

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


@dataclass
class WatchEvent:
    folder_id: str
    path: str
    event_type: str  # added / modified / removed
    size_bytes: int | None
    at_ns: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "folder_id": self.folder_id,
            "path": self.path,
            "event_type": self.event_type,
            "size_bytes": self.size_bytes,
            "at_ns": self.at_ns,
        }


@dataclass
class PollResult:
    events: list[WatchEvent] = field(default_factory=list)
    scanned: int = 0
    duration_ms: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "events": [event.to_dict() for event in self.events],
            "event_count": len(self.events),
            "scanned": self.scanned,
            "duration_ms": self.duration_ms,
            "errors": self.errors[:10],
        }


class DirectoryWatcher:
    def __init__(self, repository: WatchRepository, state_path: str | Path):
        self.repository = repository
        self.state_path = Path(state_path)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._interval = WATCH_POLL_INTERVAL_SECONDS
        self._callback: Callable[[list[WatchEvent]], None] | None = None
        self._state: dict[str, dict[str, tuple[int, int]]] = self._load_state()

    # -- 状态持久化 ---------------------------------------------------------
    def _load_state(self) -> dict[str, dict[str, tuple[int, int]]]:
        if not self.state_path.exists():
            return {}
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        out: dict[str, dict[str, tuple[int, int]]] = {}
        if isinstance(raw, dict):
            for folder_id, entries in raw.items():
                if isinstance(entries, dict):
                    out[str(folder_id)] = {
                        str(key): (int(value[0]), int(value[1]))
                        for key, value in entries.items()
                        if isinstance(value, (list, tuple)) and len(value) == 2
                    }
        return out

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(self.state_path))
        except OSError:
            pass

    # -- 文件夹管理 ---------------------------------------------------------
    def add_folder(self, path: str | Path, *, recursive: bool = True) -> dict[str, Any]:
        resolved = str(Path(path).expanduser().resolve())
        folder_id = self.repository.add_folder(resolved, recursive=recursive)
        with self._lock:
            self._state.setdefault(folder_id, {})
        baseline = self._scan_folder(resolved, recursive)
        with self._lock:
            self._state[folder_id] = baseline
            self._save_state()
        return {"id": folder_id, "path": resolved, "recursive": recursive, "baseline_files": len(baseline)}

    def remove_folder(self, folder_id: str) -> None:
        self.repository.remove_folder(folder_id)
        with self._lock:
            self._state.pop(folder_id, None)
            self._save_state()

    def folders(self) -> list[dict[str, Any]]:
        return self.repository.list_folders()

    def set_enabled(self, folder_id: str, enabled: bool) -> None:
        self.repository.set_enabled(folder_id, enabled)

    @staticmethod
    def _scan_folder(root: str, recursive: bool) -> dict[str, tuple[int, int]]:
        state: dict[str, tuple[int, int]] = {}
        base = Path(root)
        if not base.exists():
            return state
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
                        if recursive and item.name not in SKIP_DIRS:
                            stack.append(Path(item.path))
                        continue
                    if not item.is_file(follow_symlinks=False):
                        continue
                    stat = item.stat(follow_symlinks=False)
                    key = normalize_relative_path(str(Path(item.path).relative_to(base)))
                    state[key] = (int(stat.st_size), int(stat.st_mtime_ns))
                except (OSError, PermissionError, ValueError):
                    continue
        return state

    # -- 轮询 ---------------------------------------------------------------
    def poll(self, *, persist: bool = True) -> PollResult:
        started = time.perf_counter()
        result = PollResult()
        events: list[WatchEvent] = []
        for folder in self.repository.list_folders(enabled_only=True):
            folder_id = str(folder["id"])
            recursive = bool(folder["recursive"])
            current = self._scan_folder(folder["path"], recursive)
            result.scanned += len(current)
            if not current and not Path(folder["path"]).exists():
                result.errors.append(folder["path"] + ": 目录不存在")
            with self._lock:
                previous = self._state.get(folder_id, {})
            base = Path(folder["path"])
            now_ns = time.time_ns()
            for key, (size, mtime) in current.items():
                old = previous.get(key)
                if old is None:
                    events.append(WatchEvent(folder_id, str(base / key), "added", size, now_ns))
                elif old != (size, mtime):
                    events.append(WatchEvent(folder_id, str(base / key), "modified", size, now_ns))
            for key in previous.keys() - current.keys():
                events.append(WatchEvent(folder_id, str(base / key), "removed", None, now_ns))
            with self._lock:
                self._state[folder_id] = current
        events = events[:WATCH_MAX_EVENTS_PER_POLL]
        if persist and events:
            self.repository.add_events([event.to_dict() for event in events])
        if persist:
            with self._lock:
                self._save_state()
        result.events = events
        result.duration_ms = int((time.perf_counter() - started) * 1000)
        return result

    def pending(self, limit: int = 200) -> list[dict[str, Any]]:
        return self.repository.pending_events(limit)

    def mark_handled(self, event_ids: Iterable[int]) -> int:
        return self.repository.mark_handled(list(event_ids))

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.repository.recent_events(limit)

    # -- 后台线程 -----------------------------------------------------------
    def start(self, *, interval: float = WATCH_POLL_INTERVAL_SECONDS, on_events: Callable[[list[WatchEvent]], None] | None = None) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return False
        self._interval = max(2.0, float(interval))
        self._callback = on_events
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="dir-watcher", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                result = self.poll()
                if result.events and self._callback is not None:
                    self._callback(result.events)
            except Exception:
                pass
            self._stop.wait(self._interval)
