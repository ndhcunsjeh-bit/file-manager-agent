"""Round 3 local performance evidence on synthetic files.

Measures metadata scan of 2,000 supported files, library filtering, and the
deterministic scripted planning/execution control plane. It does not claim a
real model's network latency or semantic accuracy.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.capture_screenshots import Factory, NOW, make_script

from file_manager import __version__
from file_manager.app_context import build_context
from file_manager.config import AppPaths
from file_manager.indexing.demo import create_or_reuse_demo_workspace
from file_manager.services.file_service import LibraryFilters
from file_manager.services.settings_service import MemoryCredentialStore


def machine_details() -> dict:
    cpu_name = os.environ.get("PROCESSOR_IDENTIFIER", platform.processor() or "unknown")
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            cpu_name = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except Exception:
        pass
    total_ram_gb = None
    try:
        class MemoryStatus(ctypes.Structure):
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

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            total_ram_gb = round(status.ullTotalPhys / (1024**3), 1)
    except Exception:
        pass
    return {
        "os": platform.platform(),
        "architecture": platform.machine(),
        "cpu": cpu_name,
        "logical_cpu_count": os.cpu_count(),
        "total_ram_gb": total_ram_gb,
        "python": platform.python_version(),
        "power_plan": "not queried",
        "background_load": "not specially controlled",
    }


def scripted_flow(root: Path) -> dict:
    app_data = root / "flow_appdata"
    context = build_context(
        paths=AppPaths(app_data, app_data / "data" / "bench.db", app_data / "logs", app_data / "cache"),
        credentials=MemoryCredentialStore(),
        orchestrator_overrides={
            "adapter_factory": Factory(make_script()),
            "now_provider": lambda: NOW,
            "sleep_function": lambda _: None,
        },
    )
    context.tool_gateway.now_provider = lambda: NOW
    context.settings_service.save_provider_settings(
        provider_name="性能基准用脚本控制面",
        base_url="https://example.test/v1",
        model_name="deterministic-benchmark",
        api_key="sk-benchmark-placeholder",
    )
    docs = root / "Documents"
    docs.mkdir()
    demo = create_or_reuse_demo_workspace(now=NOW, destination_parent=docs)
    workspace = context.workspace_service.open_workspace(demo.root, is_demo=True)
    scan = context.workspace_service.scan(workspace)
    records = context.file_repo.list_all(workspace.id)
    planning_started = time.perf_counter()
    task = context.orchestrator.start_new_task(
        workspace.id,
        "把上周的课件按课程归档，重复的只留一份；疑似不同版本先提醒，拿不准的先列为未处理。",
    )
    planning_ms = round((time.perf_counter() - planning_started) * 1000, 2)
    plan = context.task_repo.get_validated_plan(task.id, revision=task.plan_revision)
    if task.status != "plan_ready" or plan is None:
        raise RuntimeError(f"scripted planning did not reach plan_ready: {task.status} {task.error_code}")
    approval = context.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    execution_started = time.perf_counter()
    finished = context.execution_service.execute_approval(approval.id)
    execution_ms = round((time.perf_counter() - execution_started) * 1000, 2)
    report = context.execution_service.build_report(task.id)
    return {
        "model_mode": "deterministic-scripted-control-plane",
        "real_model_used": False,
        "note": "脚本适配器直接返回预置工具调用，耗时仅反映本地编排、校验、SQLite 与文件操作，不含真实模型推理和网络时延。",
        "demo_supported_files": scan.supported_seen,
        "plan_operations": len(plan.operations),
        "plan_version_candidates": len(plan.version_candidates),
        "plan_unhandled": len(plan.unhandled),
        "send_to_validated_plan_ms": planning_ms,
        "execute_operations_ms": execution_ms,
        "execution_outcome": finished.status,
        "report_title": report.get("title"),
        "report_counts": report.get("counts"),
    }


def scan_2000(root: Path) -> dict:
    app_data = root / "scan_appdata"
    context = build_context(
        paths=AppPaths(app_data, app_data / "data" / "scan_bench.db", app_data / "logs", app_data / "cache"),
        credentials=MemoryCredentialStore(),
    )
    fixture = root / "fixture_sources"
    fixture_docs = create_or_reuse_demo_workspace(now=NOW, destination_parent=fixture)
    supported = sorted(
        path
        for path in fixture_docs.root.rglob("*")
        if path.is_file() and path.suffix.lower() in {".pdf", ".pptx", ".docx"}
    )
    if not supported:
        raise RuntimeError("demo fixture has no supported files")
    workspace_root = root / "workspace_2000"
    workspace_root.mkdir()
    target_count = 2000
    for index in range(target_count):
        folder = workspace_root / f"课程资料{index % 20 + 1:02d}" / f"批次{index % 5 + 1}"
        folder.mkdir(parents=True, exist_ok=True)
        source = supported[index % len(supported)]
        destination = folder / f"实验资料_{index + 1:04d}{source.suffix.lower()}"
        shutil.copy2(source, destination)
    workspace = context.workspace_service.open_workspace(workspace_root, is_demo=False)
    started = time.perf_counter()
    report = context.workspace_service.scan(workspace)
    wall_ms = round((time.perf_counter() - started) * 1000, 2)
    indexed = context.file_repo.list_all(workspace.id)
    search_times = []
    search_count = 0
    for _ in range(7):
        t0 = time.perf_counter()
        matched = context.file_service.query(
            workspace.id,
            LibraryFilters(search="实验资料_19", course="all", presence="present", archive="unarchived"),
        )
        search_times.append((time.perf_counter() - t0) * 1000)
        search_count = len(matched)
    all_times = []
    for _ in range(7):
        t0 = time.perf_counter()
        context.file_service.query(workspace.id, LibraryFilters())
        all_times.append((time.perf_counter() - t0) * 1000)
    return {
        "target_file_count": target_count,
        "indexed_present_count": sum(1 for row in indexed if row.presence == "present"),
        "scan_directories": report.directories_seen,
        "scan_entries_seen": report.files_seen,
        "scan_supported_seen": report.supported_seen,
        "scan_elapsed_ms_internal": round(report.elapsed_ms, 2),
        "scan_wall_ms_end_to_end": wall_ms,
        "scan_target_under_10s": wall_ms < 10_000,
        "scan_issues": len(report.issues),
        "search_filter_median_ms": round(statistics.median(search_times), 2),
        "search_filter_max_ms": round(max(search_times), 2),
        "search_filter_result_count": search_count,
        "unfiltered_query_median_ms": round(statistics.median(all_times), 2),
        "filter_feedback_under_200ms": statistics.median(search_times) < 200,
    }


def main() -> int:
    result = {
        "schema_version": "round3-benchmarks-v1",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "app_version": __version__,
        "machine": machine_details(),
        "real_model_evaluation": {
            "status": "not_run",
            "reason": "当前环境没有可用的真实模型端点与密钥；不以脚本适配器耗时或结果冒充真实模型。",
        },
    }
    release_evidence = ROOT / "evidence" / "round3_release_verification.json"
    if release_evidence.exists():
        release = json.loads(release_evidence.read_text(encoding="utf-8"))
        gui = release.get("install_verify", {}).get("steps", {}).get("installed_gui_launch", {})
        result["installed_release_gui"] = {
            "startup_to_visible_window_ms": gui.get("startup_to_visible_window_ms"),
            "startup_target_under_5s": (
                isinstance(gui.get("startup_to_visible_window_ms"), (int, float))
                and gui["startup_to_visible_window_ms"] < 5000
            ),
            "source": "evidence/round3_release_verification.json",
        }
    with tempfile.TemporaryDirectory(prefix="fm_benchmark_round3_") as temp:
        root = Path(temp)
        print("measuring deterministic demo flow...", flush=True)
        result["scripted_demo_flow"] = scripted_flow(root)
        print("measuring 2,000-file metadata scan and filters...", flush=True)
        result["scan_2000_and_filters"] = scan_2000(root)
    target = ROOT / "evidence" / "benchmarks_round3.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
