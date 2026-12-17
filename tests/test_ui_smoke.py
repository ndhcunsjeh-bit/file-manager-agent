from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from file_manager.core.schemas import (
    PlanOperation,
    PlanUnhandled,
    PlanVersionCandidate,
    ValidatedPlan,
)
from file_manager.indexing.demo import create_or_reuse_demo_workspace
from file_manager.ui.main_window import MainWindow
from file_manager.ui.theme import apply_theme

SH = timezone(timedelta(hours=8), "CST")
NOW = datetime(2026, 12, 16, 14, 0, tzinfo=SH)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def process_events(app, rounds: int = 3) -> None:
    for _ in range(rounds):
        app.processEvents()


def test_desktop_window_renders_welcome_library_plan_history_and_settings(make_context, tmp_path, qapp):
    ctx = make_context()
    window = MainWindow(ctx)
    window.show()
    process_events(qapp)
    assert window.stack.currentWidget() is window.welcome_page
    assert not window.nav_buttons["organize"].isEnabled()
    assert window.welcome_page.choose_button.isEnabled()
    welcome_image = tmp_path / "welcome.png"
    assert window.grab().save(str(welcome_image))
    assert welcome_image.stat().st_size > 10_000

    docs = tmp_path / "docs"
    docs.mkdir()
    demo = create_or_reuse_demo_workspace(now=NOW, destination_parent=docs).root
    workspace = ctx.workspace_service.open_workspace(demo, is_demo=True)
    ctx.workspace_service.scan(workspace)
    window._workspace_loaded(workspace, start_scan=False)
    process_events(qapp)
    assert window.stack.currentWidget() is window.organize_page
    assert window.nav_buttons["organize"].isEnabled()
    assert window.organize_page.primary_button.isEnabled() is False  # 空输入不可发送
    window.organize_page.input.setPlainText("把上周的课件按课程归档")
    process_events(qapp)
    assert window.organize_page.primary_button.isEnabled() is True

    window._navigate("library")
    process_events(qapp)
    assert window.stack.currentWidget() is window.library_page
    assert window.library_page.total_stat.value_label.text() == "23"
    assert window.library_page.table.rowCount() == 23
    window.library_page.search_input.setText("实验一")
    process_events(qapp)
    assert 1 <= window.library_page.table.rowCount() < 23
    if window.library_page.table.rowCount():
        window.library_page.table.selectRow(0)
        process_events(qapp)
        assert window.library_page.selected_file_id
    window.library_page._clear_filters()
    process_events(qapp)
    library_image = tmp_path / "library.png"
    assert window.grab().save(str(library_image))
    assert library_image.stat().st_size > 10_000

    # 直接渲染一个合法结构计划，覆盖计划预览、冲突提示、版本提醒与未处理区
    records = ctx.file_repo.list_all(workspace.id)
    sample = next(record for record in records if record.rel_path == "桌面/复习要点.docx")
    now_iso = NOW.isoformat(timespec="seconds")
    week_start = (NOW - timedelta(days=9)).replace(hour=0, minute=0, second=0).isoformat(timespec="seconds")
    week_end = (NOW - timedelta(days=2)).replace(hour=0, minute=0, second=0).isoformat(timespec="seconds")
    plan = ValidatedPlan.with_digest(
        task_id="task_ui_demo",
        plan_revision=1,
        requirement_summary="把上周课件按课程归档，重复副本只保留一份，拿不准的先不处理。",
        generated_at=now_iso,
        local_time=now_iso,
        last_week_start="2026-12-07T00:00:00+08:00",
        last_week_end="2026-12-14T00:00:00+08:00",
        timezone_name="CST",
        operations=[
            PlanOperation(
                id="op_ui_1",
                sequence_no=1,
                file_id=sample.id,
                action="archive_move",
                source_rel_path="桌面/高数第三章_重复下载副本.docx",
                target_rel_path="课程归档/高等数学/高数第三章_重复下载副本.docx",
                course_name="高等数学",
                expected_sha256="a" * 64,
                reason="标题与摘要指向高等数学。",
            ),
            PlanOperation(
                id="op_ui_2",
                sequence_no=2,
                file_id=sample.id + "_copy",
                action="quarantine_duplicate",
                source_rel_path="下载/第三章_极限与连续_讲义.docx",
                target_rel_path=".file_manager/quarantine/task_ui/下载/第三章_极限与连续_讲义.docx",
                keep_file_id=sample.id,
                keep_rel_path="桌面/高数第三章_重复下载副本.docx",
                expected_sha256="b" * 64,
                reason="完整 SHA-256 相同，保留最新修改的一份。",
            ),
        ],
        version_candidates=[
            PlanVersionCandidate(
                file_ids=["f_v1", "f_v2"],
                rel_paths=["下载/实验一_v1.pptx", "下载/实验一_v2.pptx"],
                normalized_name="实验一",
                extension="pptx",
                reason="完整哈希不同，只提醒，不自动清理。",
            )
        ],
        unhandled=[PlanUnhandled(file_id=sample.id, rel_path=sample.rel_path, reason="未写明课程，先不处理。")],
        warnings=["发现 1 组疑似不同版本：只作提醒，不进入自动隔离或移动。"],
    )
    window.organize_page.plan_view.render_plan(plan)
    process_events(qapp)
    # 计划页渲染不应提供任何执行写操作的按钮
    from PySide6.QtWidgets import QPushButton

    plan_buttons = [
        button.text()
        for button in window.organize_page.plan_view.findChildren(QPushButton)
    ]
    assert all("执行" not in text and "确认" not in text and "删除" not in text for text in plan_buttons)
    window._navigate("organize")
    process_events(qapp)
    plan_image = tmp_path / "plan.png"
    assert window.grab().save(str(plan_image))
    assert plan_image.stat().st_size > 10_000

    # 历史页在真实数据库记录下可渲染，空历史不崩溃
    window._navigate("history")
    process_events(qapp)
    assert window.stack.currentWidget() is window.history_page
    assert window.history_page.tasks == []

    task = ctx.task_repo.create_task(workspace.id, "把上周课件按课程归档", status="planning")
    ctx.task_repo.save_validated_plan(task.id, run_id="run_ui", plan=plan)
    ctx.task_repo.add_message(task.id, "assistant", "plan_summary", "已生成只读计划。")
    window.history_page.refresh()
    process_events(qapp)
    assert len(window.history_page.tasks) == 1
    assert window.history_page.detail_title.text() == "把上周课件按课程归档"

    window._navigate("settings")
    process_events(qapp)
    assert window.stack.currentWidget() is window.settings_page
    window.settings_page.tabs.setCurrentIndex(2)
    process_events(qapp)
    settings_image = tmp_path / "settings.png"
    assert window.grab().save(str(settings_image))
    assert settings_image.stat().st_size > 10_000
    window.close()
    process_events(qapp)

