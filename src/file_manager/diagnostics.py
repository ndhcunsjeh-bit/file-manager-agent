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
        from PySide6.QtWidgets import QApplication, QWidget

        qt_app = QApplication.instance() or QApplication([])
        probe = QWidget()
        probe.resize(64, 48)
        probe.close()
        checks["qt"] = {
            "ok": True,
            "version": qVersion(),
            "platform": qt_app.platformName(),
            "widgets": True,
        }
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

            # 能力层自检：目录索引、自然语言检索、快照与回滚、审计哈希链。
            # 全部在临时目录内完成，不请求模型、不联网、不读取真实文档。
            caps = context.capabilities
            caps_root = root / "capability_probe"
            (caps_root / "课程").mkdir(parents=True)
            (caps_root / "课程" / "预算表.csv").write_text("科目,金额\n差旅,1200\n", encoding="utf-8")
            (caps_root / "课程" / "预算说明.md").write_text("# 预算说明\n差旅与设备采购规则。", encoding="utf-8")
            (caps_root / "残留.tmp").write_text("temp", encoding="utf-8")
            caps.add_root(caps_root)
            reindex = caps.reindex(with_content=True, build_vectors=False)
            hits = caps.search("预算", root=str(caps_root))
            snapshot = caps.create_snapshot(caps_root, label="自检快照")
            (caps_root / "课程" / "预算说明.md").write_text("# 预算说明 v2", encoding="utf-8")
            diff = caps.diff_snapshots(
                snapshot["id"], caps.create_snapshot(caps_root, label="自检快照2")["id"]
            )
            caps.audit.record(action="self_check", target=str(caps_root), risk="low")
            checks["capabilities"] = {
                "ok": (
                    int(reindex.get("entries") or 0) >= 3
                    and int(hits.get("total") or 0) >= 1
                    and int(snapshot.get("file_count") or 0) >= 3
                    and diff.get("counts", {}).get("modified") == 1
                    and caps.audit_verify().get("ok") is True
                    and caps.embeddings.status()["backend"]["remote"] is False
                ),
                "entries": reindex.get("entries"),
                "search_hits": hits.get("total"),
                "snapshot_files": snapshot.get("file_count"),
                "diff": diff.get("counts"),
                "audit": caps.audit_verify().get("checked"),
                "model_ready": caps.model_ready(),
            }

            # 智能截图自检：收集 → 本地分析（视觉/命名）→ 近似重复 → 隔离 → 恢复。
            # 全程在临时目录内完成，不请求视觉模型，不触碰真实截图目录。
            from PySide6.QtGui import QColor, QImage

            shots_source = root / "screenshot_probe"
            shots_source.mkdir(parents=True, exist_ok=True)
            small = QImage(120, 80, QImage.Format_RGB32)
            for y in range(80):
                for x in range(120):
                    small.setPixel(x, y, QColor((x * 5 + y * 3) % 256, (x * 11 + y * 7) % 256, (x * 17 + y * 13 + 40) % 256).rgb())
            small.save(str(shots_source / "probe_small.png"), "PNG")
            small.scaled(240, 160).save(str(shots_source / "probe_large.png"), "PNG")
            # 截图缩略图使用 QImageReader 读取；自检必须确认冻结包中的 Qt 图片插件能真实解码 PNG。
            from PySide6.QtGui import QImageReader

            thumb_reader = QImageReader(str(shots_source / "probe_small.png"), b"png")
            thumb_reader.setAutoTransform(True)
            thumb_image = thumb_reader.read()
            checks["qt_image_reader"] = {
                "ok": not thumb_image.isNull() and thumb_image.width() == 120 and thumb_image.height() == 80,
                "format": bytes(thumb_reader.format()).decode("ascii", errors="ignore").lower(),
                "width": thumb_image.width(),
                "height": thumb_image.height(),
            }
            # 关闭 QImageReader 占用的文件句柄，确保临时目录可正常清理。
            thumb_reader.setFileName("")
            del thumb_image, thumb_reader
            shots = context.screenshot_service
            shots.set_local_ocr(False)
            shots.set_sources([shots_source])
            collected = shots.collect()
            shots.recognize_and_archive(None)
            shot_records = shots.search("")
            near_groups = shots.near_duplicate_groups()
            shot_plan = shots.plan_cleanup("near_duplicates")
            shot_move = shots.apply_cleanup(shot_plan) if shot_plan.get("count") else {}
            shot_restore = shots.restore_batch(shot_move["batch_id"]) if shot_move.get("batch_id") else {}
            after_restore = shots.search("")
            checks["screenshot_intelligence"] = {
                "ok": (
                    collected.new_count == 2
                    and len(shot_records) == 2
                    and bool(near_groups)
                    and shot_move.get("moved") == 1
                    and shot_restore.get("restored") == 1
                    and len(after_restore) == 2
                ),
                "collected": collected.new_count,
                "named": sum(1 for item in shot_records if item.get("semantic_name")),
                "near_groups": len(near_groups),
                "quarantined": shot_move.get("moved", 0),
                "restored": shot_restore.get("restored", 0),
            }
        required = (
            "qt", "credential_backend", "database", "demo_scan", "document_parsers",
            "capabilities", "qt_image_reader", "screenshot_intelligence",
        )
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
