"""操作系统级集成：系统/磁盘/已安装程序信息、回收站安全删除、打开文件与目录。

“查配置、清冗余、找文件”这类跨层操作的只读部分都在这里；写操作只提供
recycle()（送入回收站，可从系统回收站还原），不提供任何永久删除接口。
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

from file_manager.capabilities.disk import drive_usage, human_size


def memory_info() -> dict[str, Any]:
    if os.name == "nt":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        try:
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        except Exception:
            return {}
        return {
            "total": int(status.ullTotalPhys),
            "available": int(status.ullAvailPhys),
            "percent_used": int(status.dwMemoryLoad),
            "total_text": human_size(int(status.ullTotalPhys)),
            "available_text": human_size(int(status.ullAvailPhys)),
        }
    try:
        info: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            info[key.strip()] = int(rest.strip().split()[0]) * 1024
        total = info.get("MemTotal", 0)
        available = info.get("MemAvailable", 0)
        return {
            "total": total,
            "available": available,
            "percent_used": int((total - available) * 100 / total) if total else 0,
            "total_text": human_size(total),
            "available_text": human_size(available),
        }
    except Exception:
        return {}


def system_info() -> dict[str, Any]:
    uname = platform.uname()
    info: dict[str, Any] = {
        "os": platform.system(),
        "os_release": platform.release(),
        "os_version": platform.version(),
        "machine": uname.machine,
        "node": uname.node,
        "processor": uname.processor or platform.processor(),
        "python": sys.version.split()[0],
        "cpus": os.cpu_count(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
        "home": str(Path.home()),
        "locale_encoding": sys.getfilesystemencoding(),
        "memory": memory_info(),
        "drives": drive_usage(),
    }
    return info


def installed_programs(*, limit: int = 200) -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    import winreg

    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for hive, path in roots:
        try:
            with winreg.OpenKey(hive, path) as key:
                index = 0
                while True:
                    try:
                        sub = winreg.EnumKey(key, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(key, sub) as item:
                            name, _ = winreg.QueryValueEx(item, "DisplayName")
                            version = ""
                            publisher = ""
                            try:
                                version, _ = winreg.QueryValueEx(item, "DisplayVersion")
                            except OSError:
                                pass
                            try:
                                publisher, _ = winreg.QueryValueEx(item, "Publisher")
                            except OSError:
                                pass
                    except OSError:
                        continue
                    label = str(name).strip()
                    if not label or label in seen:
                        continue
                    seen.add(label)
                    out.append({"name": label, "version": str(version), "publisher": str(publisher)})
                    if len(out) >= limit:
                        return sorted(out, key=lambda entry: entry["name"].casefold())
        except OSError:
            continue
    return sorted(out, key=lambda entry: entry["name"].casefold())


def recycle(paths: Iterable[str | Path]) -> dict[str, Any]:
    """把文件/目录送入系统回收站（Windows 用 SHFileOperationW）。

    非 Windows 平台没有回收站 API，直接返回失败并要求使用应用内隔离目录，
    绝不退化为永久删除。
    """
    targets = [Path(item) for item in paths]
    existing = [item for item in targets if item.exists()]
    missing = [str(item) for item in targets if not item.exists()]
    if os.name != "nt":
        return {"ok": False, "recycled": [], "failed": [str(item) for item in existing],
                "missing": missing, "error": "NON_WINDOWS_USE_QUARANTINE"}
    if not existing:
        return {"ok": True, "recycled": [], "failed": [], "missing": missing}

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", ctypes.c_int),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x40
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400
    buffer = "\0".join(str(item.resolve()) for item in existing) + "\0\0"
    operation = SHFILEOPSTRUCTW()
    operation.wFunc = FO_DELETE
    operation.pFrom = buffer
    operation.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    try:
        code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    except Exception as exc:
        return {"ok": False, "recycled": [], "failed": [str(item) for item in existing],
                "missing": missing, "error": type(exc).__name__}
    recycled = [str(item) for item in existing if not item.exists()]
    failed = [str(item) for item in existing if item.exists()]
    return {"ok": code == 0 and not failed, "code": int(code), "recycled": recycled,
            "failed": failed, "missing": missing}


def reveal_in_explorer(path: str | Path, *, select: bool = True) -> bool:
    target = Path(path)
    try:
        if os.name == "nt":
            if select and target.exists() and target.is_file():
                subprocess.Popen(["explorer.exe", "/select,", str(target.resolve())])
            elif target.exists():
                os.startfile(str(target.resolve()))  # type: ignore[attr-defined]
            else:
                return False
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target.parent if target.is_file() else target)])
        return True
    except Exception:
        return False


def open_with_default_app(path: str | Path) -> bool:
    target = Path(path)
    if not target.exists():
        return False
    try:
        if os.name == "nt":
            os.startfile(str(target.resolve()))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
        return True
    except Exception:
        return False


def top_processes(*, limit: int = 15) -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    try:
        completed = subprocess.run(
            ["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15, check=False
        )
    except Exception:
        return []
    import csv as csv_module
    import io

    rows: list[dict[str, Any]] = []
    for record in csv_module.reader(io.StringIO(completed.stdout or "")):
        if len(record) < 5:
            continue
        memory_text = record[4].replace(",", "").replace(" K", "").replace("K", "").strip()
        try:
            memory_kb = int(memory_text)
        except ValueError:
            memory_kb = 0
        rows.append({"name": record[0], "pid": record[1], "memory_kb": memory_kb,
                     "memory_text": human_size(memory_kb * 1024)})
    rows.sort(key=lambda item: -item["memory_kb"])
    return rows[:limit]


def folder_size(path: str | Path, *, max_depth: int = 6) -> int:
    base = Path(path)
    total = 0
    stack: list[tuple[Path, int]] = [(base, 0)]
    while stack:
        current, depth = stack.pop()
        if depth > max_depth:
            continue
        try:
            for item in os.scandir(current):
                if item.is_dir(follow_symlinks=False):
                    stack.append((Path(item.path), depth + 1))
                elif item.is_file(follow_symlinks=False):
                    total += item.stat(follow_symlinks=False).st_size
        except (OSError, PermissionError):
            continue
    return total


def free_space(path: str | Path) -> dict[str, Any]:
    anchor = Path(path).anchor or str(path)
    try:
        usage = shutil.disk_usage(anchor)
    except OSError:
        return {}
    return {"mount": anchor, "total": usage.total, "free": usage.free, "free_text": human_size(usage.free)}
