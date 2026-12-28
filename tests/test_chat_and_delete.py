"""v1.3.1 对话与删除能力验收：多工具调用、多轮对话、删除到隔离区（审批→执行→撤销）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from docx import Document
from pptx import Presentation

from file_manager.core.errors import AppError
from file_manager.core.schemas import ModelReply, ModelToolCall, PlanOperationDraft, canonical_json
from test_orchestrator import (
    NOW,
    configure,
    plain_reply,
    setup,
    tool_reply,
    tool_results,
)


def last_search_result(messages: list[dict]) -> dict:
    results = [item for item in tool_results(messages) if "items" in item]
    assert results, "上下文中没有 search_files 的结果"
    return results[-1]


def test_multiple_tool_calls_in_one_reply_are_executed_and_summarized(make_context, tmp_path):
    def two_tools(messages, calls):
        del messages, calls
        return ModelReply(
            tool_calls=[
                ModelToolCall(id="call_search", name="search_files", arguments="{}"),
                ModelToolCall(id="call_overview", name="get_workspace_overview", arguments="{}"),
            ]
        )

    ctx, workspace, root, records, factory = setup(
        make_context,
        tmp_path,
        script=[two_tools, tool_reply("reply_to_user", {"message": "我找到了这些文件，你想怎么处理？"})],
    )
    task = ctx.orchestrator.start_new_task(workspace.id, "找到关于人工智能技术基础的课件")
    assert task.status == "completed"
    result = json.loads(task.result_json)
    assert result["kind"] == "chat" and result["file_changes"] == 0
    assert "我找到了这些文件" in result["message"]
    assert len(factory.calls) == 2
    second_messages = factory.calls[1]["messages"]
    assistant_tool_messages = [
        message for message in second_messages if message.get("role") == "assistant" and message.get("tool_calls")
    ]
    assert [call["id"] for call in assistant_tool_messages[-1]["tool_calls"]] == ["call_search", "call_overview"]
    tool_ids = [message.get("tool_call_id") for message in second_messages if message.get("role") == "tool"]
    assert "call_search" in tool_ids and "call_overview" in tool_ids
    steps = ctx.task_repo.list_steps(task.id)
    executed = [
        step for step in steps
        if step.step_kind == "tool_call" and step.status == "ok"
        and step.tool_name in {"search_files", "get_workspace_overview"}
    ]
    assert len(executed) == 2
    messages = ctx.task_repo.list_messages(task.id)
    assert any(message.kind == "chat" and "我找到了这些文件" in message.content for message in messages)


def test_multiturn_chat_remembers_history_then_proposes_delete_plan(make_context, tmp_path, qapp):
    ctx, workspace, root, records, factory = setup(make_context, tmp_path, script=[])
    # 给一个文件写入“别人的”作者元数据，用来验证归属线索与删除范围
    ppt_path = root / "下载/数据结构实验一.pptx"
    presentation = Presentation(str(ppt_path))
    presentation.core_properties.author = "王老师"
    presentation.save(str(ppt_path))
    ctx.workspace_service.scan(workspace)

    def submit_delete(messages, calls):
        del calls
        search = last_search_result(messages)
        target = next(item for item in search["items"] if item["rel_path"] == "下载/数据结构实验一.pptx")
        return tool_reply(
            "submit_plan",
            {
                "revision": 1,
                "requirement_summary": "把作者不是小林的文件删除到隔离区（先处理数据结构实验一.pptx）",
                "operations": [
                    {
                        "file_id": target["file_id"],
                        "action": "delete_to_quarantine",
                        "reason": "文档元数据作者是王老师、不是当前用户小林，用户明确要求删除非本人文件；仅移入隔离区可恢复。",
                    }
                ],
                "action_suggestions": [],
            },
        )

    factory.script.extend(
        [
            tool_reply("search_files", {"time_preset": "all"}),
            tool_reply(
                "reply_to_user",
                {"message": "我找到了这些文件：高数讲义.docx、数据结构实验一.pptx 等。需要我帮你做什么？"},
            ),
            # 第二轮：继续追问
            tool_reply("search_files", {"time_preset": "all"}),
            submit_delete,
        ]
    )
    first = ctx.orchestrator.start_new_task(workspace.id, "帮我看看工作区里有哪些文件")
    assert first.status == "completed"
    assert json.loads(first.result_json)["kind"] == "chat"

    second = ctx.orchestrator.continue_chat(first.id, "把作者不是我的文件删掉")
    assert second.status == "plan_ready", (
        second.result_json,
        [(step.step_kind, step.tool_name, step.status, step.payload_json) for step in ctx.task_repo.list_steps(second.id)],
    )
    # 第二轮请求里带着第一轮的用户消息、助手回答与第二轮的追问
    history_payload = canonical_json(factory.calls[2]["messages"])
    assert "帮我看看工作区里有哪些文件" in history_payload
    assert "我找到了这些文件" in history_payload
    assert "把作者不是我的文件删掉" in history_payload
    plan = ctx.task_repo.get_validated_plan(second.id, current_only=True)
    assert plan is not None and len(plan.operations) == 1
    operation = plan.operations[0]
    assert operation.action == "delete_to_quarantine"
    assert operation.source_rel_path == "下载/数据结构实验一.pptx"
    assert operation.course_name is None and operation.keep_file_id is None
    assert operation.target_rel_path == ".file_manager/quarantine/" + second.id + "/下载/数据结构实验一.pptx"
    assert any("删除" in warning for warning in plan.warnings)
    # 计划预览里删除动作以“删除到隔离区（可恢复）”分组展示，并可逐项勾选
    from file_manager.ui.plan_view import PlanView
    from file_manager.ui.organize_page import OrganizePage

    view = PlanView()
    view.render_plan(plan, selectable=True)
    assert view.selected_operation_ids() == [operation.id]
    view.close()
    page = OrganizePage(ctx)
    page.set_workspace(workspace)
    page.task = ctx.task_repo.get(second.id)
    page._render_task_state()
    assert not page.right_panel.isHidden(), "有待确认计划时右侧计划面板应自动显示"
    assert page.tabs.currentWidget() is page.plan_view
    assert page.tabs.isTabVisible(0) and page.tabs.isTabVisible(1)
    page.close()

    # 审批 → 执行 → 可恢复删除
    approval = ctx.approval_service.create_approval(second.id, [operation.id])
    done = ctx.execution_service.execute_approval(approval.id)
    assert done.status == "completed"
    assert not ppt_path.exists(), "执行后原文件应已移走"
    quarantined = root / ".file_manager" / "quarantine" / second.id / "下载" / "数据结构实验一.pptx"
    assert quarantined.exists(), "删除应只是移动到隔离区"
    report = ctx.execution_service.build_report(second.id)
    item = next(entry for entry in report["items"] if entry["id"] == operation.id)
    assert item["action"] == "delete_to_quarantine"
    assert "删除" in item["action_label"]
    assert report["counts"]["succeeded"] == 1 and report["counts"]["executed_now"] == 1
    # 撤销后文件回到原位置
    undo = ctx.execution_service.undo_task(second.id)
    assert undo.status == "completed"
    assert ppt_path.exists() and not quarantined.exists()

    # 已有审批/执行记录的任务不能再直接追问（避免旧账本与新计划混用），需新建整理
    with pytest.raises(AppError) as exc:
        ctx.orchestrator.continue_chat(second.id, "再删一个")
    assert exc.value.code == "TASK_HAS_EXECUTION"


def test_inspect_files_returns_author_metadata_for_ownership(make_context, tmp_path):
    ctx, workspace, root, records, factory = setup(make_context, tmp_path, script=[])
    doc_path = root / "桌面/复习要点.docx"
    document = Document(str(doc_path))
    document.core_properties.author = "小林"
    document.save(str(doc_path))
    ctx.workspace_service.scan(workspace)

    def inspect(messages, calls):
        del calls
        search = last_search_result(messages)
        target = next(item for item in search["items"] if item["rel_path"] == "桌面/复习要点.docx")
        return tool_reply(
            "inspect_files",
            {"file_ids": [target["file_id"]], "aspects": ["metadata", "title", "author"]},
        )

    factory.script.extend(
        [
            tool_reply("search_files", {"time_preset": "all"}),
            inspect,
            tool_reply("reply_to_user", {"message": "复习要点.docx 的作者元数据是小林。"}),
        ]
    )
    task = ctx.orchestrator.start_new_task(workspace.id, "复习要点是谁写的？")
    assert task.status == "completed"
    inspected = [result for result in tool_results(factory.calls[2]["messages"]) if "files" in result]
    assert inspected
    file_info = inspected[-1]["files"][0]
    assert file_info["author"] == "小林"
    assert file_info["author_source"] == "document_metadata"


def test_delete_operation_rejects_schema_misuse():
    with pytest.raises(Exception):
        PlanOperationDraft(
            file_id="f1",
            action="delete_to_quarantine",
            course_name="高等数学",
            reason="不应提供 course_name",
        )
    with pytest.raises(Exception):
        PlanOperationDraft(
            file_id="f1",
            action="delete_to_quarantine",
            keep_file_id="f2",
            reason="不应提供 keep_file_id",
        )


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from file_manager.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def test_organize_page_supports_chat_followup(make_context, tmp_path, qapp):
    import time

    ctx, workspace, root, records, factory = setup(
        make_context, tmp_path, script=[plain_reply("第一轮回答：找到了 下载/高数讲义.docx。")]
    )
    task = ctx.orchestrator.start_new_task(workspace.id, "找一下高数讲义")
    assert task.status == "completed"
    from file_manager.ui.organize_page import OrganizePage

    page = OrganizePage(ctx)
    page.set_workspace(workspace)
    page._render_chat()
    page._update_controls()
    assert page._hero_title.text() == "你想让我做些什么？"
    code = ctx.account_service.issue_verification_code("13800000001")
    ctx.account_service.register(phone="13800000001", password="secret123", code=code, nickname="小林")
    page.refresh_greeting()
    assert page._hero_title.text() == "小林，你想让我做些什么？"
    ctx.account_service.logout()
    page.refresh_greeting()
    assert page._hero_title.text() == "你想让我做些什么？"
    page.task = ctx.task_repo.get(task.id)
    page._render_task_state()
    page._update_controls()
    assert page._mode() == "chat"
    assert page.input.isEnabled()
    assert page.primary_button.text() == "发送消息"
    assert not page.new_button.isHidden()
    # 页面顶部的“整理会话”标题/副标题与“审批后执行”徽标已移除，改为右上角两个图标按钮
    from PySide6.QtWidgets import QLabel

    labels_text = [label.text() for label in page.findChildren(QLabel)]
    assert "整理会话" not in labels_text
    assert "审批后执行 · 不永久删除" not in labels_text
    assert not any("先调查真实文件" in text for text in labels_text)
    assert page.history_button.isEnabled() and page.panel_button.isEnabled()
    # 已答复的纯聊天状态：右侧“计划会显示在这里”面板默认隐藏，避免露出空状态
    assert page.right_panel.isHidden()
    assert not page.tabs.isTabVisible(0) and not page.tabs.isTabVisible(1)
    messages = ctx.task_repo.list_messages(task.id)
    assistant_message = next(message for message in messages if message.role == "assistant")
    links = page._message_file_links(assistant_message)
    assert links and links[0]["display"].endswith("高数讲义.docx")
    from file_manager.ui.organize_page import ChatBubble

    clicked: list[str] = []
    bubble = ChatBubble(
        "第一轮回答：找到了 下载/高数讲义.docx。",
        "assistant",
        "chat",
        file_links=links,
        on_file_click=clicked.append,
    )
    assert 'href="fmfile://0"' in bubble.body_label.text()
    assert "color:#6EA8FF" in bubble.body_label.text()
    assert "background: transparent" in bubble.styleSheet(), "助手答复不应有灰色底框"
    bubble._activate_link("fmfile://0")
    assert clicked and Path(clicked[0]).name == "高数讲义.docx"
    bubble.close()
    # 模型在扩展名前多写空格（如“高数讲义 .docx”）时也应对應到真实文件并渲染为蓝色链接
    spaced = ChatBubble(
        "另外还找到了 高数讲义 .docx",
        "assistant",
        "chat",
        file_links=links,
        on_file_click=clicked.append,
    )
    assert 'href="fmfile://0"' in spaced.body_label.text()
    spaced.close()
    # 右上角面板图标可以手动展开调查轨迹，再点一次收起
    page._toggle_right_panel()
    assert not page.right_panel.isHidden()
    assert page.tabs.currentWidget() is page.trace_view
    assert not page.tabs.isTabVisible(0)
    page._toggle_right_panel()
    assert page.right_panel.isHidden()
    page.input.setPlainText("那第二份呢？")
    factory.script.append(plain_reply("第二轮回答：还有高数讲义(1).docx。"))
    page._primary_clicked()
    deadline = time.time() + 8
    while time.time() < deadline and page._busy:
        qapp.processEvents()
        time.sleep(0.02)
    qapp.processEvents()
    assert page._busy is False
    final = ctx.task_repo.get(task.id)
    assert final.status == "completed"
    contents = [message.content for message in ctx.task_repo.list_messages(task.id)]
    assert "第一轮回答：找到了 下载/高数讲义.docx。" in contents
    assert "第二轮回答：还有高数讲义(1).docx。" in contents
    assert "那第二份呢？" in contents
    page.close()
