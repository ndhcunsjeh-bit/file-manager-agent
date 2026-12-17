from __future__ import annotations

import os
import stat
import tempfile
import unicodedata
from pathlib import Path
from typing import Iterable

from file_manager import ARCHIVE_DIR, INTERNAL_DIR
from file_manager.core.errors import WorkspaceError

_INVALID_COURSE_CHARS = set('<>:"/\\|?*')
_RESERVED_DEVICE_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def is_reparse_point(path: str | Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse_flag)


def _norm_compare(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def is_same_or_inside(root: str | Path, candidate: str | Path) -> bool:
    root_s = _norm_compare(root)
    candidate_s = _norm_compare(candidate)
    try:
        return os.path.commonpath([root_s, candidate_s]) == root_s
    except ValueError:
        return False


def protected_directories() -> list[Path]:
    candidates: list[str] = []
    system_drive = os.environ.get("SystemDrive")
    if system_drive:
        candidates.extend(
            [
                system_drive + os.sep,
                os.path.join(system_drive + os.sep, "Windows"),
                os.path.join(system_drive + os.sep, "Program Files"),
                os.path.join(system_drive + os.sep, "Program Files (x86)"),
                os.path.join(system_drive + os.sep, "ProgramData"),
                os.path.join(system_drive + os.sep, "System Volume Information"),
                os.path.join(system_drive + os.sep, "$Recycle.Bin"),
            ]
        )
    for key in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        value = os.environ.get(key)
        if value:
            candidates.append(value)
    if os.name != "nt":
        candidates.extend(["/", "/etc", "/usr", "/bin", "/sbin", "/var", "/proc", "/sys"])

    result: list[Path] = []
    seen: set[str] = set()
    for raw in candidates:
        try:
            path = Path(raw).resolve(strict=False)
        except OSError:
            continue
        key = str(path).casefold()
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def is_protected_workspace(path: str | Path) -> bool:
    candidate = Path(path)
    if candidate.parent == candidate or candidate == Path(candidate.anchor):
        return True
    candidate_s = _norm_compare(candidate)
    for protected in protected_directories():
        protected_s = _norm_compare(protected)
        if candidate_s == protected_s:
            return True
        # 盘符根目录只用于拦截它自身，不能用来把所有同盘文件夹都视为受保护。
        if protected.parent == protected or protected == Path(protected.anchor):
            continue
        if is_same_or_inside(protected, candidate):
            return True
    return False


def _probe_writable(root: Path) -> tuple[bool, str | None]:
    probe_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            prefix=".file_manager_write_probe_",
            dir=root,
            delete=False,
            encoding="utf-8",
        ) as handle:
            probe_name = handle.name
            handle.write("probe")
        return True, None
    except OSError as exc:
        return False, str(exc)
    finally:
        if probe_name:
            try:
                os.unlink(probe_name)
            except OSError:
                pass


def validate_workspace(path: str | Path, require_writable: bool = True) -> Path:
    if not path or not str(path).strip():
        raise WorkspaceError("WORKSPACE_INVALID", "尚未选择工作区")
    raw = Path(str(path)).expanduser()
    try:
        raw_abs = raw.absolute()
    except OSError as exc:
        raise WorkspaceError("WORKSPACE_INVALID", f"路径无法访问：{exc}") from exc
    if not raw_abs.exists():
        raise WorkspaceError("WORKSPACE_INVALID", "所选文件夹不存在或已经被移动")
    if not raw_abs.is_dir():
        raise WorkspaceError("WORKSPACE_INVALID", "请选择一个文件夹，而不是单个文件")
    if is_reparse_point(raw_abs):
        raise WorkspaceError("WORKSPACE_INVALID", "所选路径是链接或目录联接，请改用真实文件夹")
    try:
        resolved = raw_abs.resolve(strict=True)
    except OSError as exc:
        raise WorkspaceError("WORKSPACE_INVALID", f"无法解析所选路径：{exc}") from exc
    if is_protected_workspace(resolved):
        raise WorkspaceError("WORKSPACE_PROTECTED", "磁盘根目录或 Windows、Program Files 等系统位置不能作为工作区")
    try:
        with os.scandir(resolved) as iterator:
            next(iterator, None)
    except OSError as exc:
        raise WorkspaceError("WORKSPACE_INVALID", f"无法读取所选文件夹：{exc}") from exc
    if require_writable:
        writable, reason = _probe_writable(resolved)
        if not writable:
            raise WorkspaceError("WORKSPACE_INVALID", f"所选文件夹不可写：{reason or '权限不足'}")
    return resolved


def initialize_workspace_directories(root: str | Path) -> None:
    root_path = Path(root)
    archive = root_path / ARCHIVE_DIR
    internal = root_path / INTERNAL_DIR
    quarantine = internal / "quarantine"
    for directory in (archive, internal, quarantine):
        if directory.exists() and not directory.is_dir():
            raise WorkspaceError("WORKSPACE_INVALID", f"无法初始化：{directory.name} 已存在但不是文件夹")
        if is_reparse_point(directory):
            raise WorkspaceError("WORKSPACE_INVALID", f"无法初始化：{directory.name} 是链接或目录联接")
        try:
            directory.mkdir(exist_ok=True)
        except OSError as exc:
            raise WorkspaceError("WORKSPACE_INVALID", f"无法创建工作区内部目录：{exc}") from exc


def normalize_relative_path(value: str) -> str:
    text = str(value).replace("\\", "/").strip("/")
    while "//" in text:
        text = text.replace("//", "/")
    return text


def relative_path_key(value: str) -> str:
    return unicodedata.normalize("NFC", normalize_relative_path(value)).casefold()


def split_relative_path(value: str) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        raise WorkspaceError("PATH_INVALID", "相对路径为空")
    if "\x00" in value:
        raise WorkspaceError("PATH_INVALID", "路径包含非法控制字符")
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise WorkspaceError("PATH_ESCAPE", "不允许使用绝对路径或盘符路径")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise WorkspaceError("PATH_ESCAPE", "路径不能包含上级目录片段")
    if any(":" in part for part in parts):
        raise WorkspaceError("PATH_ESCAPE", "路径片段不能包含盘符或备用数据流分隔符")
    return parts


def check_no_reparse_chain(root: Path, target: Path) -> None:
    root_resolved = root.resolve(strict=True)
    candidate = target
    try:
        rel = candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise WorkspaceError("PATH_ESCAPE", "路径不在当前工作区内") from exc
    cursor = root_resolved
    for part in rel.parts:
        cursor = cursor / part
        if cursor.exists() or cursor.is_symlink():
            if is_reparse_point(cursor):
                raise WorkspaceError("PATH_ESCAPE", "路径经过链接或目录联接，已拒绝访问")


def resolve_workspace_relative(root: str | Path, rel_path: str, must_exist: bool = True) -> Path:
    root_path = Path(root).resolve(strict=True)
    parts = split_relative_path(rel_path)
    candidate = root_path.joinpath(*parts)
    check_no_reparse_chain(root_path, candidate)
    try:
        resolved = candidate.resolve(strict=must_exist)
    except OSError as exc:
        raise WorkspaceError("FILE_MISSING", "文件不存在或无法访问") from exc
    if not is_same_or_inside(root_path, resolved):
        raise WorkspaceError("PATH_ESCAPE", "路径越出当前工作区")
    if must_exist and not resolved.exists():
        raise WorkspaceError("FILE_MISSING", "文件不存在")
    return resolved


def validate_course_name(raw: str) -> str:
    if not isinstance(raw, str):
        raise WorkspaceError("COURSE_INVALID", "课程名必须是文字")
    name = unicodedata.normalize("NFC", raw).strip()
    if not name:
        raise WorkspaceError("COURSE_INVALID", "课程名不能为空")
    if ".." in name:
        raise WorkspaceError("COURSE_INVALID", "课程名不能包含连续点号")
    if any(ch in _INVALID_COURSE_CHARS or ord(ch) < 32 for ch in name):
        raise WorkspaceError("COURSE_INVALID", "课程名包含 Windows 路径非法字符或分隔符")
    if name.endswith((" ", ".")):
        raise WorkspaceError("COURSE_INVALID", "课程名不能以空格或点号结尾")
    if name.startswith("."):
        raise WorkspaceError("COURSE_INVALID", "课程名不能以点号开头")
    if len(name) > 100:
        raise WorkspaceError("COURSE_INVALID", "课程名过长")
    stem = name.split(".", 1)[0].upper()
    if stem in _RESERVED_DEVICE_NAMES:
        raise WorkspaceError("COURSE_INVALID", "课程名不能使用 Windows 保留设备名")
    return name


def safe_archive_target(root: str | Path, course_name: str, filename: str) -> Path:
    root_path = Path(root).resolve(strict=True)
    course = validate_course_name(course_name)
    if not filename or filename in (".", "..") or any(sep in filename for sep in ("/", "\\", "\x00")):
        raise WorkspaceError("PATH_INVALID", "文件名不安全")
    if ":" in filename or filename.endswith((" ", ".")):
        raise WorkspaceError("PATH_INVALID", "文件名不符合 Windows 命名规则")
    candidate = root_path / ARCHIVE_DIR / course / filename
    if not is_same_or_inside(root_path / ARCHIVE_DIR, candidate):
        raise WorkspaceError("PATH_ESCAPE", "归档目标越出课程归档目录")
    return candidate


def safe_quarantine_target(root: str | Path, task_id: str, source_rel_path: str) -> Path:
    root_path = Path(root).resolve(strict=True)
    if not task_id or any(ch in task_id for ch in ("/", "\\", ":", "..")):
        raise WorkspaceError("PATH_INVALID", "任务编号不安全")
    parts = split_relative_path(source_rel_path)
    base = root_path / INTERNAL_DIR / "quarantine" / task_id
    candidate = base.joinpath(*parts)
    if not is_same_or_inside(root_path / INTERNAL_DIR, candidate):
        raise WorkspaceError("PATH_ESCAPE", "隔离目标越出内部隔离目录")
    return candidate


def relative_display_path(root: str | Path, target: str | Path) -> str:
    root_path = Path(root).resolve(strict=True)
    relative = Path(target).resolve(strict=False).relative_to(root_path)
    return relative.as_posix()


def windows_path_length_ok(path: str | Path, limit: int = 259) -> bool:
    return len(str(path)) <= limit

