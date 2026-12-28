"""Verify the Windows release build, silent install, frozen self-check and uninstall safety.

The script uses temporary directories only. It never reads real user workspaces.
Evidence written to evidence/round3_release_verification.json is path-sanitized.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist" / "FileManager"
DIST_EXE = DIST / "FileManager.exe"
INSTALLER = ROOT / "release" / "FileManager-1.0.0-Setup.exe"
EVIDENCE = ROOT / "evidence" / "round3_release_verification.json"

SECRET_PATTERNS = {
    "known_test_placeholder": re.compile(rb"sk-(?:ui-evidence-placeholder|scripted-placeholder|test-secret-never-store|super-secret-value|persist-secret)"),
    "private_key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "github_token": re.compile(rb"(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})"),
    "aws_access_key": re.compile(rb"AKIA[0-9A-Z]{16}"),
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def run_authenticode(path: Path) -> str:
    import pefile

    pe = pefile.PE(str(path), fast_load=True)
    directory = pe.OPTIONAL_HEADER.DATA_DIRECTORY[
        pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]
    ]
    return "EmbeddedSignaturePresent" if directory.Size > 0 else "NotSigned"


def scan_bundle() -> dict:
    files = [item for item in DIST.rglob("*") if item.is_file()]
    forbidden_names = []
    secret_hits: dict[str, list[str]] = {name: [] for name in SECRET_PATTERNS}
    for item in files:
        relative = item.relative_to(DIST).as_posix()
        lower_parts = [part.lower() for part in item.relative_to(DIST).parts]
        name_lower = item.name.lower()
        if (
            any(part in {"tests", "evaluation", "evidence", ".venv", ".git", ".pytest_tmp"} for part in lower_parts)
            or name_lower.endswith((".db", ".sqlite", ".sqlite3", ".env", ".log"))
            or name_lower.startswith(".env")
        ):
            forbidden_names.append(relative)
        if item.suffix.lower() in {".exe", ".dll", ".pyd", ".py", ".txt", ".json", ".toml", ".cfg", ".ini", ".qm"}:
            data = item.read_bytes()
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(data):
                    secret_hits[label].append(relative)
    total_bytes = sum(item.stat().st_size for item in files)
    return {
        "ok": not forbidden_names and not any(secret_hits.values()),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "forbidden_names": forbidden_names,
        "secret_hits": {key: value for key, value in secret_hits.items() if value},
        "scanned_patterns": sorted(SECRET_PATTERNS),
        "excluded_from_bundle": ["tests", "evaluation", "evidence", ".venv", ".build_tools", "source maps"],
    }


def find_visible_window(pid: int) -> tuple[int | None, str]:
    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    matches: list[tuple[int, str]] = []

    def callback(hwnd, _lparam):
        process_id = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        if process_id.value == pid and user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            matches.append((int(hwnd), buffer.value))
            return False
        return True

    user32.EnumWindows(callback_type(callback), 0)
    if matches:
        return matches[0]
    return None, ""


def minimal_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    keep = {
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "LOCALAPPDATA",
        "APPDATA",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "COMSPEC",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
    }
    env = {key: value for key, value in os.environ.items() if key in keep}
    env["PATH"] = r"C:\Windows\System32;C:\Windows"
    if extra:
        env.update(extra)
    return env


def verify_installer() -> dict:
    report: dict = {"ok": False, "steps": {}}
    installer_log = None
    with tempfile.TemporaryDirectory(prefix="fm_release_verify_") as temp:
        temp_root = Path(temp)
        install_dir = temp_root / "Installed App"
        app_data = temp_root / "appdata"
        guard = temp_root / "guard workspace"
        installer_log = temp_root / "install.log"
        installer_log_text = ""

        installed = subprocess.run(
            [
                str(INSTALLER),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/SP-",
                f"/DIR={install_dir}",
                "/TASKS=",
                f"/LOG={installer_log}",
            ],
            capture_output=True,
            timeout=180,
            env=minimal_env(),
        )
        if installer_log.exists():
            installer_log_text = installer_log.read_text(encoding="utf-8", errors="replace")
        installed_exe = install_dir / "FileManager.exe"
        uninstaller = install_dir / "unins000.exe"
        report["steps"]["install"] = {
            "exit_code": installed.returncode,
            "installed_exe": installed_exe.exists(),
            "uninstaller": uninstaller.exists(),
            "installer_size_matches_dist": (
                installed_exe.exists() and installed_exe.stat().st_size == DIST_EXE.stat().st_size
            ),
            "log_clean": (
                "fatal exception" not in installer_log_text.lower()
                and "internal error" not in installer_log_text.lower()
            ),
        }

        # 1) Frozen self-check from the installed copy with no Python on PATH.
        self_check_path = temp_root / "installed_selfcheck.json"
        if installed_exe.exists():
            checked = subprocess.run(
                [str(installed_exe), "--self-check", str(self_check_path)],
                capture_output=True,
                timeout=90,
                cwd=str(install_dir),
                env=minimal_env({"QT_QPA_PLATFORM": "offscreen"}),
            )
            self_check = {}
            if self_check_path.exists():
                self_check = json.loads(self_check_path.read_text(encoding="utf-8"))
            report["steps"]["installed_self_check"] = {
                "exit_code": checked.returncode,
                "ok": bool(self_check.get("ok")),
                "frozen": bool(self_check.get("frozen")),
                "version": self_check.get("version"),
                "executable": self_check.get("executable"),
                "qt": self_check.get("checks", {}).get("qt"),
                "document_parsers": self_check.get("checks", {}).get("document_parsers"),
                "demo_scan": self_check.get("checks", {}).get("demo_scan"),
                "elapsed_ms": self_check.get("elapsed_ms"),
                "error": self_check.get("error"),
            }

        # 2) Launch the installed GUI with isolated app data and wait for a real top-level window.
        gui_report: dict = {"ok": False}
        if installed_exe.exists():
            env = minimal_env({"FILE_MANAGER_DATA_DIR": str(app_data)})
            started = time.perf_counter()
            process = subprocess.Popen([str(installed_exe)], cwd=str(install_dir), env=env)
            hwnd = None
            title = ""
            deadline = started + 20.0
            while time.perf_counter() < deadline and process.poll() is None:
                hwnd, title = find_visible_window(process.pid)
                if hwnd:
                    break
                time.sleep(0.03)
            startup_ms = round((time.perf_counter() - started) * 1000, 1)
            if hwnd:
                ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=5)
            else:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            gui_report = {
                "ok": bool(hwnd) and process.returncode is not None,
                "visible_window": bool(hwnd),
                "window_title": title,
                "startup_to_visible_window_ms": startup_ms,
                "exit_code": process.returncode,
                "database_created": (app_data / "data" / "file_manager.db").exists(),
                "log_created": (app_data / "logs" / "app.log").exists(),
            }
        report["steps"]["installed_gui_launch"] = gui_report

        # 3) Uninstaller must remove program files and leave workspaces/app data untouched.
        archive_marker = guard / "课程归档" / "高等数学" / "保留讲义.pdf"
        quarantine_marker = guard / ".file_manager" / "quarantine" / "task_demo" / "重复副本.pdf"
        archive_marker.parent.mkdir(parents=True)
        quarantine_marker.parent.mkdir(parents=True)
        archive_marker.write_bytes(b"fictional archive marker")
        quarantine_marker.write_bytes(b"fictional quarantine marker")
        app_data.mkdir(parents=True, exist_ok=True)
        app_marker = app_data / "user-data-sentinel.bin"
        app_marker.write_bytes(b"fictional app data marker")
        before = {
            "archive": sha256(archive_marker),
            "quarantine": sha256(quarantine_marker),
            "app_data": sha256(app_marker),
        }
        # 3) Installing over the existing per-user copy must not touch user files.
        reinstall_log = temp_root / "reinstall.log"
        reinstalled = subprocess.run(
            [
                str(INSTALLER),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/SP-",
                f"/DIR={install_dir}",
                f"/LOG={reinstall_log}",
            ],
            capture_output=True,
            timeout=180,
            env=minimal_env(),
        )
        reinstall_text = (
            reinstall_log.read_text(encoding="utf-8", errors="replace")
            if reinstall_log.exists()
            else ""
        )
        during = {
            "archive": sha256(archive_marker),
            "quarantine": sha256(quarantine_marker),
            "app_data": sha256(app_marker),
        }
        report["steps"]["reinstall_over_existing"] = {
            "exit_code": reinstalled.returncode,
            "installed_exe": installed_exe.exists(),
            "log_clean": (
                "fatal exception" not in reinstall_text.lower()
                and "internal error" not in reinstall_text.lower()
            ),
            "workspace_archive_preserved": archive_marker.exists() and before["archive"] == during["archive"],
            "workspace_quarantine_preserved": quarantine_marker.exists() and before["quarantine"] == during["quarantine"],
            "app_data_preserved": app_marker.exists() and before["app_data"] == during["app_data"],
        }
        shortcut = (
            Path(os.environ.get("APPDATA", ""))
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "文件管理器.lnk"
        )
        uninstall = {"exit_code": None}
        if uninstaller.exists():
            removed = subprocess.run(
                [str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                capture_output=True,
                timeout=120,
                env=minimal_env(),
            )
            uninstall["exit_code"] = removed.returncode
            deadline = time.time() + 30
            while time.time() < deadline and installed_exe.exists():
                time.sleep(0.2)
        after = {
            "archive": sha256(archive_marker),
            "quarantine": sha256(quarantine_marker),
            "app_data": sha256(app_marker),
        }
        report["steps"]["uninstall"] = {
            "exit_code": uninstall["exit_code"],
            "program_exe_removed": not installed_exe.exists(),
            "start_menu_shortcut_removed": not shortcut.exists(),
            "workspace_archive_preserved": archive_marker.exists() and before["archive"] == after["archive"],
            "workspace_quarantine_preserved": quarantine_marker.exists() and before["quarantine"] == after["quarantine"],
            "app_data_preserved": app_marker.exists() and before["app_data"] == after["app_data"],
            "marker_sha256": after,
        }

        steps = report["steps"]
        report["ok"] = bool(
            steps["install"]["exit_code"] == 0
            and steps["install"]["installed_exe"]
            and steps["install"]["uninstaller"]
            and steps["install"]["installer_size_matches_dist"]
            and steps.get("installed_self_check", {}).get("exit_code") == 0
            and steps.get("installed_self_check", {}).get("ok")
            and steps.get("installed_self_check", {}).get("frozen")
            and gui_report.get("ok")
            and gui_report.get("database_created")
            and steps["reinstall_over_existing"]["exit_code"] == 0
            and steps["reinstall_over_existing"]["installed_exe"]
            and steps["reinstall_over_existing"]["workspace_archive_preserved"]
            and steps["reinstall_over_existing"]["workspace_quarantine_preserved"]
            and steps["reinstall_over_existing"]["app_data_preserved"]
            and steps["uninstall"]["exit_code"] == 0
            and steps["uninstall"]["program_exe_removed"]
            and steps["uninstall"]["workspace_archive_preserved"]
            and steps["uninstall"]["workspace_quarantine_preserved"]
            and steps["uninstall"]["app_data_preserved"]
        )
    return report


def sanitize(value, replacements: list[tuple[str, str]]):
    if isinstance(value, dict):
        return {key: sanitize(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize(item, replacements) for item in value]
    if isinstance(value, str):
        text = value
        for old, new in replacements:
            if old:
                text = text.replace(old, new)
                text = text.replace(old.replace("\\", "\\\\"), new)
        return text
    return value


def main() -> int:
    missing = [str(path.relative_to(ROOT)) for path in (DIST_EXE, INSTALLER) if not path.exists()]
    if missing:
        print("missing release artifacts: " + ", ".join(missing))
        return 1
    print("checking bundled files...", flush=True)
    bundle = scan_bundle()
    install = verify_installer()
    iss_text = (ROOT / "packaging" / "windows" / "FileManager.iss").read_text(encoding="utf-8")
    report = {
        "schema_version": "round3-release-verification-v1",
        "verified_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "installer": {
            "path": "release/FileManager-1.0.0-Setup.exe",
            "size_bytes": INSTALLER.stat().st_size,
            "size_mb": round(INSTALLER.stat().st_size / (1024 * 1024), 2),
            "sha256": sha256(INSTALLER),
            "authenticode_status": run_authenticode(INSTALLER),
            "per_user_install": (
                "PrivilegesRequired=lowest" in iss_text
                and "DefaultDirName={%LOCALAPPDATA}" in iss_text
            ),
            "privileges_required": "lowest" if "PrivilegesRequired=lowest" in iss_text else "unknown",
            "inno_setup_version": "6.7.4",
            "pyinstaller_version": "6.22.3",
        },
        "standalone": {
            "path": "dist/FileManager/FileManager.exe",
            "size_bytes": DIST_EXE.stat().st_size,
            "sha256": sha256(DIST_EXE),
            "authenticode_status": run_authenticode(DIST_EXE),
        },
        "bundle_scan": bundle,
        "install_verify": install,
        "ok": bool(bundle["ok"] and install["ok"]),
        "scope_note": (
            "安装验证在临时目录和隔离应用数据目录完成；未读取或修改真实用户工作区。"
            "安装包来自本机 PyInstaller + Inno Setup 构建，不代表已完成另一台干净电脑或真实用户试用。"
        ),
    }
    replacements = [
        (str(ROOT), "%PROJECT%"),
        (os.environ.get("TEMP", ""), "%TEMP%"),
        (os.environ.get("TMP", ""), "%TEMP%"),
        (os.environ.get("USERPROFILE", ""), "%USERPROFILE%"),
    ]
    # Prefer the longest concrete temp prefix so sanitization is deterministic.
    temp_root = None
    executable = install.get("steps", {}).get("installed_self_check", {}).get("executable")
    if executable:
        marker = "\\Installed App\\"
        if marker in executable:
            temp_root = executable.split(marker, 1)[0]
            replacements.insert(0, (temp_root, "%VERIFY_TEMP%"))
    clean = sanitize(report, replacements)
    EVIDENCE.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": clean["ok"], "installer": clean["installer"], "bundle_ok": bundle["ok"], "install_ok": install["ok"]}, ensure_ascii=False, indent=2))
    return 0 if clean["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
