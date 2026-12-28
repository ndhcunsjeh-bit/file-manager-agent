"""能力扩展与既有 Agent/界面链路的集成验收。

覆盖：模型动作建议的落库与执行闸门、离线知识库召回、相似图片、按类型整理、
回收站确认闸门、自学习反馈，以及三个新页面能否正常构建与刷新。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from file_manager.core.errors import AppError
from file_manager.core.schemas import ActionSuggestionDraft, PlanDraft


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from file_manager.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def context(make_context, tmp_path):
    ctx = make_context()
    root = tmp_path / "工作目录"
    _write(root / "课程" / "第一章.md", "# 第一章\n极限与连续性的定义、性质与例题。")
    _write(root / "课程" / "第二章.md", "# 第二章\n导数与微分，含中值定理证明。")
    _write(root / "下载" / "发票说明.txt", "报销需要发票原件与审批单。")
    _write(root / "下载" / "草稿.tmp", "临时内容")
    ctx.capabilities.add_root(root)
    ctx.capabilities.reindex(with_content=True, build_vectors=True)
    ctx._test_root = root
    return ctx


# ---------------------------------------------------------------------------
# 模型动作建议
# ---------------------------------------------------------------------------


def test_action_suggestions_are_validated_and_stored_outside_plan_digest(context):
    caps = context.capabilities
    workspace = context.workspace_repo.upsert_and_activate(
        context._test_root, display_name="工作目录", is_demo=False
    )
    draft = PlanDraft(
        revision=1,
        requirement_summary="把 PDF 转成可检索文本，并清理临时文件",
        action_suggestions=[
            ActionSuggestionDraft(
                kind="convert_format",
                params={"target": "txt", "root": str(context._test_root)},
                reason="这些文件是扫描版 PDF，转成文本后才能全文检索",
                risk="low",
            ),
            ActionSuggestionDraft(
                kind="cleanup_junk",
                params={"flags": ["temp"]},
                reason="下载目录里有临时文件，可回收空间",
                risk="medium",
            ),
        ],
    )
    from file_manager.agent.tool_gateway import PlanningSession

    task = context.task_repo.create_task(workspace.id, "把 PDF 转成文本并清理临时文件")
    session = PlanningSession(
        task_id=task.id,
        workspace_id=workspace.id,
        workspace_root=Path(workspace.root_path),
        run_id="run-1",
        candidate_revision=1,
    )
    plan = context.plan_validator.validate(
        draft,
        task_id=task.id,
        workspace_root=Path(workspace.root_path),
        candidate_revision=1,
        expected_revision=1,
        session=session,
        now=datetime.now().astimezone(),
    )
    assert plan.operations == []
    assert "action_suggestions" not in plan.model_dump(mode="json"), "建议不能进入计划摘要，避免影响既有审批链路"
    stored = caps.suggestion_repo.list_for(task.id, 1)
    assert [item["kind"] for item in stored] == ["convert_format", "cleanup_junk"]
    preview = caps.run_suggestion(stored[1], confirmed=False)
    assert preview["preview"] is True
    assert (context._test_root / "下载" / "草稿.tmp").exists(), "未确认时绝不能改动文件"
    outcome = caps.run_suggestion(stored[1], confirmed=True)
    assert outcome["executed"] == 1
    assert not (context._test_root / "下载" / "草稿.tmp").exists()
    quarantined = list((context._test_root / ".file_manager" / "quarantine").rglob("草稿.tmp"))
    assert quarantined, "清理必须移动到隔离目录"


def test_unknown_suggestion_kind_is_rejected():
    with pytest.raises(Exception):
        ActionSuggestionDraft(kind="delete_everything", reason="危险")


# ---------------------------------------------------------------------------
# 知识库（离线）
# ---------------------------------------------------------------------------


def test_knowledge_base_retrieves_locally_without_model(context):
    caps = context.capabilities
    assert caps.model_ready() is False
    caps.kb_build(str(context._test_root), limit=20)
    contexts = caps.knowledge.retrieve("中值定理", root=str(context._test_root), top_k=3)
    assert contexts
    assert any("第二章" in item["name"] for item in contexts)
    answer = caps.kb_ask("中值定理在哪一章？", root=str(context._test_root))
    assert answer["mode"] == "retrieve_only"
    assert answer["citations"]
    assert "第二章" in answer["answer"]
    report = caps.weekly_report(str(context._test_root))
    assert report["mode"] == "facts_only"
    assert report["facts"]["indexed_entries"] == 4


# ---------------------------------------------------------------------------
# 相似图片
# ---------------------------------------------------------------------------


def test_similar_images_use_perceptual_hash(context, qapp, tmp_path):
    del qapp
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage

    images = tmp_path / "图片"
    images.mkdir()
    base = QImage(64, 64, QImage.Format_RGB32)
    for y in range(64):
        for x in range(64):
            base.setPixel(x, y, QColor(x * 4 % 256, y * 4 % 256, 128).rgb())
    base.save(str(images / "原图.png"), "PNG")
    resized = base.scaled(32, 32, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    resized.save(str(images / "小图.jpg"), "JPEG")
    other = QImage(64, 64, QImage.Format_RGB32)
    other.fill(QColor(10, 200, 90).rgb())
    for x in range(0, 64, 8):
        for y in range(64):
            other.setPixel(x, y, QColor(250, 250, 250).rgb())
    other.save(str(images / "完全不同.png"), "PNG")

    caps = context.capabilities
    caps.add_root(images)
    caps.reindex(with_content=False, build_vectors=False)
    scan = caps.scan_images(str(images))
    assert scan["hashed"] >= 3
    groups = caps.similar_images(str(images), threshold=10)
    assert groups, "同一张图的两种尺寸应被判为相似"
    members = {Path(item["rel_path"]).name for item in groups[0]["files"]}
    assert {"原图.png", "小图.jpg"} <= members
    assert "完全不同.png" not in members


# ---------------------------------------------------------------------------
# 整理与安全删除
# ---------------------------------------------------------------------------


def test_organize_by_type_dry_run_then_execute(context):
    caps = context.capabilities
    root = context._test_root
    preview = caps.organize_by_type(root, dry_run=True)
    assert preview["dry_run"] is True
    assert preview["total"] >= 3
    assert not (root / "整理归档").exists()
    outcome = caps.organize_by_type(root, dry_run=False)
    assert outcome["executed"] == preview["total"]
    assert (root / "整理归档" / "文本").is_dir()
    assert outcome["snapshot_id"], "改动前必须自动创建 pre-action 存档点"
    # .tmp 不属于任何可归档类型，按类型整理不会碰它（清理由“清理与去重”负责）
    remaining = [path.name for path in (root / "下载").glob("*") if path.is_file()]
    assert remaining == ["草稿.tmp"]


def test_recycle_requires_explicit_confirmation(context):
    caps = context.capabilities
    target = context._test_root / "课程" / "第一章.md"
    with pytest.raises(AppError):
        caps.recycle([target])
    assert target.exists()


# ---------------------------------------------------------------------------
# 自学习
# ---------------------------------------------------------------------------


def test_feedback_adjusts_tag_state(context):
    caps = context.capabilities
    entries = caps.catalog_repo.query(root_path=str(context._test_root), limit=10)
    tagged = caps.heuristic_tags([entry.id for entry in entries])
    assert tagged
    target = entries[0]
    tags = [item["tag"] for item in caps.tag_repo.tags_for(target.id)]
    assert tags
    caps.feedback("tag", target.id + ":" + tags[0], accepted=False, note="这个标签不对")
    remaining = [item["tag"] for item in caps.tag_repo.tags_for(target.id)]
    assert tags[0] not in remaining
    caps.feedback("tag", target.id + ":课件", accepted=True)
    assert caps.learning_summary()["tags"]


# ---------------------------------------------------------------------------
# 界面
# ---------------------------------------------------------------------------


def test_new_pages_build_and_refresh(context, qapp):
    from file_manager.ui.automation_page import AutomationPage
    from file_manager.ui.smart_search_page import SmartSearchPage
    from file_manager.ui.toolbox_page import ToolboxPage

    search = SmartSearchPage(context)
    toolbox = ToolboxPage(context)
    automation = AutomationPage(context)
    for page in (search, toolbox, automation):
        page.set_workspace(None)
        page.refresh()
    for index in range(len(toolbox.panels)):
        toolbox._switch(index)
    assert search.tabs.count() == 2
    assert automation.tabs.count() == 3
    assert len(toolbox.panels) == 10
    search.input.setText("第一章")
    payload = context.capabilities.search("第一章", root=str(context._test_root))
    assert payload["total"] >= 1
    for page in (search, toolbox, automation):
        page.close()
