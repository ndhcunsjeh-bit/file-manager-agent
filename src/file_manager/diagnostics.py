from __future__ import annotations

import importlib
import json
import platform
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from file_manager import APP_NAME, __version__


def collect_self_check() -> dict:
    """Run a non-destructive check of the packaged runtime in a temporary directory.

    The check never reads the user's real Documents folder, never calls a model
    endpoint and never touches workspaces outside the temporary directory.
    """
    started = time.perf_counter()
    result: dict = {
        "schema_version": "self-check-v1",
        "app": APP_NAME,
        "version": __version__,
        "ok": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "checks": {},
    }
    checks: dict = result["checks"]
    try:
        from PySide6.QtCore import qVersion

        checks["qt"] = {"ok": True, "version": qVersion()}
        keyring_backend = importlib.import_module("keyring.backends.Windows")
        checks["credential_backend"] = {
            "ok": True,
            "module": keyring_backend.__name__,
        }

        from file_manager.app_context import build_context
        from file_manager.config import AppPaths
        from file_manager.indexing.demo import create_or_reuse_demo_workspace
        from file_manager.services.settings_service import MemoryCredentialStore

        with tempfile.TemporaryDirectory(prefix="file_manager_selfcheck_") as temp:
            root = Path(temp)
            app_data = root / "appdata"
            paths = AppPaths(
                data_dir=app_data,
                db_path=app_data / "data" / "selfcheck.db",
                log_dir=app_data / "logs",
                quarantine_dir=app_data / "cache",
            )
            context = build_context(paths=paths, credentials=MemoryCredentialStore())
            checks["database"] = {"ok": paths.db_path.exists(), "migrated": True}

            demo = create_or_reuse_demo_workspace(
                now=datetime.now().astimezone(),
                destination_parent=root,
            )
            workspace = context.workspace_service.open_workspace(demo.root, is_demo=True)
            scan = context.workspace_service.scan(workspace)
            records = context.file_repo.list_all(workspace.id)
            present = [record for record in records if record.presence == "present"]
            status_by_extension: dict[str, Counter[str]] = {}
            for record in present:
                updated = context.file_service.ensure_extracted(record, workspace.root_path)
                counter = status_by_extension.setdefault(record.extension, Counter())
                counter[updated.extract_status] += 1
            checks["demo_scan"] = {
                "ok": len(present) >= 20 and not scan.issues,
                "supported_files": len(present),
                "directories_seen": scan.directories_seen,
                "files_seen": scan.files_seen,
                "scan_elapsed_ms": round(scan.elapsed_ms, 2),
            }
            parsers_ok = all(
                status_by_extension.get(extension, Counter()).get("parsed", 0) > 0
                for extension in ("pdf", "pptx", "docx")
            )
            checks["document_parsers"] = {
                "ok": parsers_ok,
                "status_by_extension": {
                    extension: dict(counter)
                    for extension, counter in sorted(status_by_extension.items())
                },
            }
        required = ("qt", "credential_backend", "database", "demo_scan", "document_parsers")
        result["ok"] = all(checks.get(key, {}).get("ok") is True for key in required)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return result


def write_self_check(output_path: str | Path | None = None) -> int:
    report = collect_self_check()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if output_path is not None:
        target = Path(output_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
    if sys.stdout is not None:
        try:
            print(text)
        except Exception:
            pass
    return 0 if report.get("ok") else 1
