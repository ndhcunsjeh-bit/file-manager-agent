from __future__ import annotations

import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from file_manager import INTERNAL_DIR
from file_manager.config import SUPPORTED_EXTENSIONS
from file_manager.core.path_guard import is_reparse_point, relative_path_key
from file_manager.storage.repositories import ScanEntry


class ScanCancelled(Exception):
    pass


@dataclass(frozen=True)
class ScanIssue:
    rel_path: str
    code: str
    message: str


@dataclass
class ScanProgress:
    directories_seen: int = 0
    files_seen: int = 0
    supported_seen: int = 0
    current_directory: str = ""


@dataclass
class ScanOutput:
    entries: list[ScanEntry] = field(default_factory=list)
    issues: list[ScanIssue] = field(default_factory=list)
    directories_seen: int = 0
    files_seen: int = 0
    elapsed_ms: float = 0.0


ProgressCallback = Callable[[ScanProgress], None]
CancelCallback = Callable[[], bool]


def _is_hidden_or_system(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    hidden = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x2)
    system = getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 0x4)
    return bool(attributes & (hidden | system))


def scan_workspace(
    root: str | Path,
    *,
    progress: ProgressCallback | None = None,
    cancel_check: CancelCallback | None = None,
) -> ScanOutput:
    started = time.perf_counter()
    root_path = Path(root).resolve(strict=True)
    output = ScanOutput()
    stack: list[Path] = [root_path]
    internal_name = INTERNAL_DIR.casefold()

    while stack:
        if cancel_check and cancel_check():
            raise ScanCancelled()
        directory = stack.pop()
        rel_dir = directory.relative_to(root_path).as_posix()
        if rel_dir == ".":
            rel_dir = ""
        output.directories_seen += 1
        current_progress = ScanProgress(
            directories_seen=output.directories_seen,
            files_seen=output.files_seen,
            supported_seen=len(output.entries),
            current_directory=rel_dir or "工作区根目录",
        )
        if progress:
            progress(current_progress)
        try:
            iterator = os.scandir(directory)
        except OSError as exc:
            output.issues.append(
                ScanIssue(rel_dir or ".", "DIRECTORY_ACCESS_DENIED", str(exc)[:180])
            )
            continue
        with iterator:
            while True:
                if cancel_check and cancel_check():
                    raise ScanCancelled()
                try:
                    entry = next(iterator)
                except StopIteration:
                    break
                except OSError as exc:
                    output.issues.append(
                        ScanIssue(rel_dir or ".", "DIRECTORY_READ_ERROR", str(exc)[:180])
                    )
                    break
                output.files_seen += 1
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    output.issues.append(ScanIssue(entry.name, "ENTRY_STAT_FAILED", str(exc)[:180]))
                    continue
                if is_reparse_point(entry.path):
                    continue
                if _is_hidden_or_system(info):
                    continue
                relative = directory.joinpath(entry.name).relative_to(root_path)
                rel_text = relative.as_posix()
                if stat.S_ISDIR(info.st_mode):
                    if entry.name.casefold() == internal_name:
                        continue
                    stack.append(directory / entry.name)
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                extension = Path(entry.name).suffix.lstrip(".").casefold()
                if extension not in SUPPORTED_EXTENSIONS:
                    continue
                output.entries.append(
                    ScanEntry(
                        rel_path=rel_text,
                        path_key=relative_path_key(rel_text),
                        extension=extension,
                        size_bytes=int(info.st_size),
                        mtime_ns=int(info.st_mtime_ns),
                    )
                )
    output.entries.sort(key=lambda item: item.path_key)
    output.elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    if progress:
        progress(
            ScanProgress(
                directories_seen=output.directories_seen,
                files_seen=output.files_seen,
                supported_seen=len(output.entries),
                current_directory="扫描完成",
            )
        )
    return output

