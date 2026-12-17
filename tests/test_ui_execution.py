from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from conftest import write_docx
from file_manager.agent.tool_gateway import PlanningSession
from file_manager.core.schemas import PlanDraft, canonical_json
from file_manager.ui.main_window import MainWindow
from file_manager.ui.theme import apply_theme

SH = timezone(timedelta(hours=8), "CST")
NOW = datetime(2026, 12, 16, 14, 0, tzinfo=SH)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def pump(app, predicate, timeout=10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached before timeout")


def prepare_ui_plan(ctx, workspace, root: Path):
    task = ctx.task_repo.create_task(workspace.id, "把上周课件按课程归档，完全重复副本隔离", status="planning")
    session = PlanningSession(
        task_id=task.id,
        workspace_id=workspace.id,
        workspace_root=root.resolve(),
        run_id="run_ui",
        candidate_revision=1,
    )
    search = ctx.tool_gateway.execute(
        session,
        "search_files",
        canonical_json({"time_preset": "last_week", "scope": "unarchived", "limit": 20}),
    ).payload
    ids = [item["file_id"] for item in search["items"]]
    exact = ctx.tool_gateway.execute(
        session, "find_exact_duplicates", canonical_json({"file_ids": ids})
    ).payload
    ctx.tool_gateway.execute(
        session, "find_version_candidates", canonical_json({"file_ids": ids})
    )
    records = {r.rel_path: r for r in ctx.file_repo.list_all(workspace.id)}
    operations = [
        {
            "file_id": records["桌面/高数第三章.docx"].id,
            "action": "archive_move",
            "course_name": "高等数学",
            "reason": "标题明确为高等数学第三章。",
        },
        {
            "file_id": records["下载/高数第三章(1).docx"].id,
            "action": "quarantine_duplicate",
            "keep_file_id": records["桌面/高数第三章.docx"].id,
            "reason": "与保留项完整 SHA-256 相同。",
        },
    ]
    draft = PlanDraft.model_validate(
        {
            "revision": 1,
            "requirement_summary": "把上周课件按课程归档，完全重复副本隔离",
            "operations": operations,
            "version_candidates": [],
            "unhandled": [],
            "questions": [],
        }
    )
    plan = ctx.plan_validator.validate(
        draft,
        task_id=task.id,
        workspace_root=root.resolve(),
        candidate_revision=1,
        expected_revision=1,
        session=session,
        now=NOW,
    )
    ctx.task_repo.save_validated_plan(
        task.id, run_id="run_ui", plan=plan, result={"file_changes": 0}
    )
    return ctx.task_repo.get(task.id), plan, records


def test_desktop_confirm_execute_report_undo_and_quarantine_restore(make_context, tmp_path, qapp):
    ctx = make_context()
    ctx.tool_gateway.now_provider = lambda: NOW
    root = tmp_path / "workspace"
    root.mkdir()
    ten = datetime(2026, 12, 10, 9, 0, tzinfo=SH)
    keep = write_docx(root / "桌面/高数第三章.docx", "高等数学 第三章", ["极限与连续。"], ten)
    copy = root / "下载/高数第三章(1).docx"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(keep.read_bytes())
    os.utime(copy, ((ten - timedelta(days=1)).timestamp(),) * 2)
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, records = prepare_ui_plan(ctx, workspace, root)
    assert [op.action for op in plan.operations] == ["archive_move", "quarantine_duplicate"]

    window = MainWindow(ctx)
    window.resize(1280, 800)
    window.show()
    window._workspace_loaded(workspace, start_scan=False)
    qapp.processEvents()
    page = window.organize_page
    page.task = task
    page._render_task_state()
    qapp.processEvents()
    assert page.current_plan is not None
    assert page.plan_view.confirm_button is not None
    assert page.plan_view.confirm_button.isEnabled()
    assert page.plan_view.selected_operation_ids() == [op.id for op in plan.operations]
    assert "已选择 2 / 2 项" in page.plan_view.selection_label.text()

    # 取消勾选第一项：未选项应跳过并留在原位
    first_item = page.plan_view._op_items[plan.operations[0].id]
    first_item.setCheckState(Qt.Unchecked)
    qapp.processEvents()
    selected = page.plan_view.selected_operation_ids()
    assert selected == [plan.operations[1].id]
    assert "已选择 1 / 2 项" in page.plan_view.selection_label.text()
    assert "确认并执行选中的 1 项" == page.plan_view.confirm_button.text()
    # 执行页使用真实进度回调更新进度条/当前项文案
    page._worker_progress(
        "执行整理",
        "正在执行第 1 / 2 项：高数第三章(1).docx",
        {"total": 2, "processed": 1, "success": 0, "failed": 0, "remaining": 1},
    )
    assert page.progress_bar.maximum() == 2
    assert page.progress_bar.value() == 1
    assert "正在执行第 1 / 2 项" in page.banner._label.text()
    assert "成功 0" in page.banner._label.text()
    assert "失败 0" in page.banner._label.text()
    assert "剩余 1" in page.banner._label.text()
    page.plan_view._confirm_clicked()
    pump(qapp, lambda: not page._busy, timeout=15)
    qapp.processEvents()
    assert page.task is not None and page.task.status == "completed"
    assert page.tabs.currentIndex() == 1
    assert page.report_view.last_report is not None
    report = page.report_view.last_report
    assert report["title"] == "全部完成"
    assert report["counts"]["succeeded"] == 1
    assert report["counts"]["skipped_unapproved"] == 1
    assert report["counts"]["failed"] == 0
    # 第一项未勾选不动，第二项已隔离
    assert (root / "桌面/高数第三章.docx").exists()
    assert not (root / "课程归档/高等数学/高数第三章.docx").exists()
    assert ctx.execution_service.list_quarantined(workspace.id)
    assert page.report_view.action_buttons["undo"].isEnabled()
    assert not page.report_view.action_buttons["retry"].isEnabled()
    # 明面上没有任何永久删除按钮
    all_button_texts = [b.text() for b in window.findChildren(QPushButton)]
    assert all("永久删除" not in text for text in all_button_texts)

    # 隔离区页列出真实隔离项并可单项恢复
    window._navigate("quarantine")
    qapp.processEvents()
    assert window.stack.currentWidget() is window.quarantine_page
    assert window.quarantine_page.table.rowCount() == 1
    window.quarantine_page.table.selectRow(0)
    qapp.processEvents()
    assert window.quarantine_page.restore_button.isEnabled()
    op_id = window.quarantine_page.items[0]["operation_id"]
    window.quarantine_page._launch_restore(op_id, confirm_modified=False)
    pump(qapp, lambda: not window.quarantine_page._busy, timeout=15)
    qapp.processEvents()
    assert window.quarantine_page.table.rowCount() == 0
    assert copy.exists()
    assert ctx.execution_service.list_quarantined(workspace.id) == []

    # 历史页展示审批/账本/执行报告，且重启同一数据目录后记录仍在
    window._navigate("history")
    qapp.processEvents()
    assert window.history_page.tabs.count() == 5
    assert window.history_page.report_view.last_report is not None
    assert window.history_page.report_view.last_report["counts"]["undo_executed"] == 1
    window.history_page.tabs.setCurrentIndex(3)
    qapp.processEvents()

    # 返回整理页，测试撤销归档（这里用服务层模拟用户确认后启动的真实撤销工作线程）
    window._navigate("organize")
    page.task = ctx.task_repo.get(task.id)
    page._render_task_state()
    qapp.processEvents()
    page._launch_undo(confirm_modified=False)
    pump(qapp, lambda: not page._busy, timeout=15)
    qapp.processEvents()
    assert copy.exists()
    # 只有已执行的第二项可被撤销；此时已经恢复，因此没有可撤销项
    assert page.report_view.last_report["counts"]["executed_now"] == 0
    window.close()
    qapp.processEvents()

    # 新窗口/新上下文重新打开同一数据库，审批、账本与报告仍在
    reopened = MainWindow(ctx)
    reopened._workspace_loaded(workspace, start_scan=False)
    qapp.processEvents()
    reopened._navigate("history")
    qapp.processEvents()
    assert reopened.history_page.tasks
    reopened.close()
    qapp.processEvents()


def test_desktop_undo_edited_file_requires_second_confirmation(make_context, tmp_path, qapp, monkeypatch):
    ctx = make_context()
    ctx.tool_gateway.now_provider = lambda: NOW
    root = tmp_path / "workspace_undo"
    root.mkdir()
    ten = datetime(2026, 12, 10, 9, 0, tzinfo=SH)
    keep = write_docx(root / "桌面/高数第三章.docx", "高等数学 第三章", ["极限与连续。"], ten)
    copy = root / "下载/高数第三章(1).docx"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(keep.read_bytes())
    os.utime(copy, ((ten - timedelta(days=1)).timestamp(),) * 2)
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, records = prepare_ui_plan(ctx, workspace, root)
    window = MainWindow(ctx)
    window.show()
    window._workspace_loaded(workspace, start_scan=False)
    qapp.processEvents()
    page = window.organize_page
    page.task = task
    page._render_task_state()
    qapp.processEvents()
    page.plan_view._confirm_clicked()
    pump(qapp, lambda: not page._busy, timeout=15)
    qapp.processEvents()
    assert ctx.task_repo.get(task.id).status == "completed"
    archived = root / "课程归档/高等数学/高数第三章.docx"
    edited = archived.read_bytes() + b" edited after archive"
    archived.write_bytes(edited)

    calls = {"count": 0}

    def fake_warning(*args, **kwargs):
        del args, kwargs
        calls["count"] += 1
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(fake_warning))
    # 第一次撤销预检发现编辑 → 工作线程返回 needs_confirmation → 界面弹出二次确认并按 Yes → 自动再次启动
    page._launch_undo(confirm_modified=False)
    pump(qapp, lambda: not page._busy and calls["count"] == 1, timeout=15)
    qapp.processEvents()
    assert calls["count"] == 1
    restored = root / "桌面/高数第三章.docx"
    assert restored.read_bytes() == edited
    assert copy.exists()
    assert not archived.exists()
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["reverted"] == 2
    assert report["counts"]["undo_executed"] == 2
    assert report["counts"]["executed_now"] == 0
    assert "已恢复 2 项" in report["title"]
    window.close()
    qapp.processEvents()


def test_desktop_clear_index_and_history_keep_files_and_refresh_pages(make_context, tmp_path, qapp, monkeypatch):
    ctx = make_context()
    ctx.tool_gateway.now_provider = lambda: NOW
    root = tmp_path / "workspace_clear"
    root.mkdir()
    ten = datetime(2026, 12, 10, 9, 0, tzinfo=SH)
    keep = write_docx(root / "桌面/高数第三章.docx", "高等数学 第三章", ["极限与连续。"], ten)
    copy = root / "下载/高数第三章(1).docx"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(keep.read_bytes())
    os.utime(copy, ((ten - timedelta(days=1)).timestamp(),) * 2)
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_ui_plan(ctx, workspace, root)
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"
    window = MainWindow(ctx)
    window.show()
    window._workspace_loaded(workspace, start_scan=False)
    qapp.processEvents()
    window._navigate("settings")
    qapp.processEvents()
    assert window.settings_page.clear_index_button.isEnabled()
    assert window.settings_page.clear_history_button.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    window.settings_page._clear_index_clicked()
    qapp.processEvents()
    window._navigate("library")
    qapp.processEvents()
    assert window.library_page.table.rowCount() == 0
    assert (root / "课程归档/高等数学/高数第三章.docx").exists()
    assert ctx.execution_service.list_quarantined(workspace.id)
    window._navigate("settings")
    window.settings_page._clear_history_clicked()
    qapp.processEvents()
    assert window.history_page.tasks == []
    assert ctx.task_repo.list_for_workspace(workspace.id) == []
    assert window.quarantine_page.items == []
    # 物理归档和隔离文件仍在磁盘
    assert (root / "课程归档/高等数学/高数第三章.docx").exists()
    quarantine_files = list((root / ".file_manager" / "quarantine").rglob("*.docx"))
    assert len(quarantine_files) == 1
    # 组织页不会悬挂已被清空的历史任务
    assert window.organize_page.task is None
    window.close()
    qapp.processEvents()

