from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import shutil
import threading
from pathlib import Path

import pytest

from conftest import snapshot_tree, write_docx, write_pptx
from file_manager.agent.tool_gateway import PlanningSession
from file_manager.core.errors import AppError
from file_manager.core.schemas import PlanDraft, canonical_json, compute_approval_digest
from file_manager.services.execution_service import (
    ExecutionHooks,
    InjectedCrash,
    RealFileSystem,
)


def _at(day: int, hour: int = 10):
    from datetime import datetime, timedelta, timezone

    return datetime(2026, 12, day, hour, 0, tzinfo=timezone(timedelta(hours=8)))


def prepare_plan(
    ctx,
    workspace,
    root: Path,
    *,
    command: str = "把上周课件按课程归档并隔离完全重复副本",
    operations_builder,
    unhandled=None,
    date_basis: str = "mtime",
):
    now = _at(16, 14)
    task = ctx.task_repo.create_task(workspace.id, command, status="planning")
    session = PlanningSession(
        task_id=task.id,
        workspace_id=workspace.id,
        workspace_root=root.resolve(),
        run_id="run_test",
        candidate_revision=1,
    )
    search = ctx.tool_gateway.execute(
        session,
        "search_files",
        canonical_json({"time_preset": "all", "scope": "unarchived", "limit": 20}),
    ).payload
    ids = [item["file_id"] for item in search["items"]]
    ctx.tool_gateway.execute(
        session, "find_exact_duplicates", canonical_json({"file_ids": ids[:50]})
    )
    ctx.tool_gateway.execute(
        session, "find_version_candidates", canonical_json({"file_ids": ids[:50]})
    )
    records = {record.rel_path: record for record in ctx.file_repo.list_all(workspace.id)}
    draft = PlanDraft.model_validate(
        {
            "revision": 1,
            "requirement_summary": command,
            "date_basis": date_basis,
            "operations": operations_builder(records),
            "version_candidates": [],
            "unhandled": unhandled or [],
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
        now=now,
    )
    ctx.task_repo.save_validated_plan(
        task.id,
        run_id="run_test",
        plan=plan,
        result={"file_changes": 0, "operations": len(plan.operations)},
    )
    return ctx.task_repo.get(task.id), plan, records


def make_basic_workspace(tmp_path: Path, count: int = 3):
    root = tmp_path / "workspace"
    root.mkdir()
    names = [
        ("下载/高数_第一章.docx", "高等数学 第一章"),
        ("下载/线代_矩阵.docx", "线性代数 矩阵"),
        ("桌面/英语_听力.docx", "大学英语 听力"),
    ][:count]
    for index, (rel, title) in enumerate(names):
        write_docx(root / rel, title, [f"虚构课件内容 {index}"], _at(8 + index, 9))
    ctx = None
    return root, names


def archive_ops(records, names):
    courses = ["高等数学", "线性代数", "大学英语"]
    return [
        {
            "file_id": records[rel].id,
            "action": "archive_move",
            "course_name": courses[index],
            "reason": "文件名与标题明确指向该课程。",
        }
        for index, (rel, _title) in enumerate(names)
    ]


def test_approval_only_executes_selected_and_records_skipped(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, records = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    assert task.status == "plan_ready"
    assert [op.source_rel_path for op in plan.operations] == [name[0] for name in names]
    assert all(op.expected_size_bytes and op.expected_mtime_ns for op in plan.operations)

    selected = [plan.operations[0].id, plan.operations[2].id]
    approval = ctx.approval_service.create_approval(
        task.id,
        selected,
        expected_plan_revision=1,
        expected_plan_digest=plan.plan_digest,
    )
    assert approval.decision == "approved"
    assert approval.approved_operation_ids == selected
    assert approval.computes_to_digest()
    assert ctx.task_repo.get(task.id).status == "executing"
    ledger_before = ctx.operation_repo.list_originals(task.id)
    by_id = {op.id: op for op in ledger_before}
    assert by_id[plan.operations[1].id].status == "skipped"
    assert by_id[plan.operations[1].id].error_code == "NOT_SELECTED"
    assert by_id[plan.operations[0].id].status == "planned"

    finished = ctx.execution_service.execute_approval(approval.id)
    assert finished.status == "completed"
    archive = root / "课程归档"
    assert (archive / "高等数学" / "高数_第一章.docx").exists()
    assert (archive / "大学英语" / "英语_听力.docx").exists()
    assert not (archive / "线性代数" / "线代_矩阵.docx").exists()
    assert (root / "下载/线代_矩阵.docx").exists()
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[plan.operations[0].id].status == "executed"
    assert ledger[plan.operations[1].id].status == "skipped"
    assert ledger[plan.operations[2].id].status == "executed"
    assert ledger[plan.operations[0].id].observed_sha256 == plan.operations[0].expected_sha256

    report = ctx.execution_service.build_report(task.id)
    assert report["title"] == "全部完成"
    assert report["counts"]["selected"] == 2
    assert report["counts"]["succeeded"] == 2
    assert report["counts"]["failed"] == 0
    assert report["counts"]["skipped_unapproved"] == 1
    assert report["counts"]["executed_now"] == 2
    # 被取消勾选的项和它的索引保持原位
    remaining = ctx.file_repo.get(records["下载/线代_矩阵.docx"].id)
    assert remaining is not None and remaining.rel_path == "下载/线代_矩阵.docx"
    moved = ctx.file_repo.get(records["下载/高数_第一章.docx"].id)
    assert moved is not None and moved.rel_path == "课程归档/高等数学/高数_第一章.docx"

    # 重复执行同一审批不会产生第二批次
    with pytest.raises(AppError) as exc:
        ctx.execution_service.execute_approval(approval.id)
    assert exc.value.code == "APPROVAL_STALE"


def test_concurrent_double_confirm_creates_single_approval_batch(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _records = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    selected = [op.id for op in plan.operations]
    barrier = threading.Barrier(4)
    successes=[]
    failures=[]

    def confirm():
        barrier.wait()
        try:
            successes.append(ctx.approval_service.create_approval(task.id, selected))
        except Exception as exc:  # noqa: BLE001
            failures.append(exc)

    threads = [threading.Thread(target=confirm) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(successes) == 1
    assert len(failures) == 3
    assert all(isinstance(exc, AppError) for exc in failures)
    assert len(ctx.approval_repo.list_for_task(task.id)) == 1
    assert len(ctx.operation_repo.list_originals(task.id)) == 3
    first = ctx.execution_service.execute_approval(successes[0].id)
    assert first.status == "completed"
    # 旧审批/已完成审批重放被拒绝且不重复移动
    with pytest.raises(AppError):
        ctx.execution_service.execute_approval(successes[0].id)
    assert not (root / "下载/高数_第一章.docx").exists()
    assert (root / "课程归档/高等数学/高数_第一章.docx").exists()


def test_forged_or_superseded_approval_rejected_with_zero_moves(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _records = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [plan.operations[0].id])
    before = snapshot_tree(root)
    with ctx.db.connection() as conn:
        with conn:
            conn.execute(
                "UPDATE approval SET approved_operation_ids = ? WHERE id = ?",
                (canonical_json([plan.operations[0].id, plan.operations[1].id]), approval.id),
            )
    with pytest.raises(AppError) as exc:
        ctx.execution_service.execute_approval(approval.id)
    assert exc.value.code in {"APPROVAL_INVALID", "PLAN_STALE"}
    assert snapshot_tree(root) == before

    # 恢复摘要后把审批改为 superseded 再试
    good = compute_approval_digest(plan.plan_digest, [plan.operations[0].id])
    with ctx.db.connection() as conn:
        with conn:
            conn.execute(
                "UPDATE approval SET approved_operation_ids = ?, approval_digest = ?, decision = 'superseded' WHERE id = ?",
                (canonical_json([plan.operations[0].id]), good, approval.id),
            )
    with pytest.raises(AppError) as exc:
        ctx.execution_service.execute_approval(approval.id)
    assert exc.value.code == "APPROVAL_INVALID"
    assert snapshot_tree(root) == before


def test_stale_preview_revision_cannot_approve_after_adjustment(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    with pytest.raises(AppError) as exc:
        ctx.approval_service.create_approval(
            task.id, [plan.operations[0].id], expected_plan_revision=0
        )
    assert exc.value.code == "PLAN_STALE"
    with pytest.raises(AppError) as exc2:
        ctx.approval_service.create_approval(
            task.id, [plan.operations[0].id], expected_plan_digest="0" * 64
        )
    assert exc2.value.code == "PLAN_STALE"
    assert ctx.approval_repo.list_for_task(task.id) == []


@pytest.fixture
def flow_scenario(make_context, tmp_path):
    root = tmp_path / "flow_workspace"
    root.mkdir()
    triple_1 = write_docx(root / "下载/第三章_讲义.docx", "高等数学 第三章", ["极限与连续。"], _at(8, 9))
    triple_2 = root / "下载/第三章_讲义(1).docx"
    triple_2.write_bytes(triple_1.read_bytes())
    os.utime(triple_2, (_at(9, 9).timestamp(), _at(9, 9).timestamp()))
    triple_3 = write_docx(
        root / "桌面/高数第三章_重复下载副本.docx",
        "高等数学 第三章",
        ["极限与连续。"],
        _at(10, 9),
    )
    # 与 triple_1 字节完全一致（docx 写入时间可能不同，直接复制确保哈希一致）
    triple_3.write_bytes(triple_1.read_bytes())
    os.utime(triple_3, (_at(10, 9).timestamp(), _at(10, 9).timestamp()))
    archived = write_docx(
        root / "课程归档/高等数学/期中复习提纲.docx",
        "高等数学 期中复习提纲",
        ["极限、导数与微分。"],
        _at(8, 12),
    )
    downloaded = root / "下载/期中复习提纲_新下载副本.docx"
    downloaded.parent.mkdir(parents=True, exist_ok=True)
    downloaded.write_bytes(archived.read_bytes())
    os.utime(downloaded, (_at(10, 12).timestamp(), _at(10, 12).timestamp()))
    write_docx(
        root / "课程归档/数据结构/实验二.docx",
        "数据结构 实验二 旧版",
        ["已归档的旧版内容。"],
        _at(1, 10),
    )
    (root / "课程归档/数据结构/实验二 (1).docx").write_bytes(b"occupied old archive")
    write_docx(
        root / "下载/实验二.docx",
        "数据结构 实验二 树",
        ["二叉树遍历。"],
        _at(9, 13),
    )
    write_pptx(root / "下载/实验一_v1.pptx", "数据结构 实验一 旧版", ["仅顺序表。"], _at(9, 10))
    write_pptx(root / "下载/实验一_v2.pptx", "数据结构 实验一 修订", ["增加链表。"], _at(10, 10))
    write_docx(root / "桌面/复习要点.docx", "复习要点", ["没有写明课程。"], _at(9, 11))
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    records = {record.rel_path: record for record in ctx.file_repo.list_all(workspace.id)}

    def ops(rec):
        return [
            {
                "file_id": rec["桌面/高数第三章_重复下载副本.docx"].id,
                "action": "archive_move",
                "course_name": "高等数学",
                "reason": "讲义指向高等数学；保留时间最新的重复副本。",
            },
            {
                "file_id": rec["下载/第三章_讲义.docx"].id,
                "action": "quarantine_duplicate",
                "keep_file_id": rec["桌面/高数第三章_重复下载副本.docx"].id,
                "reason": "完整 SHA-256 与保留项一致。",
            },
            {
                "file_id": rec["下载/第三章_讲义(1).docx"].id,
                "action": "quarantine_duplicate",
                "keep_file_id": rec["桌面/高数第三章_重复下载副本.docx"].id,
                "reason": "完整 SHA-256 与保留项一致。",
            },
            {
                "file_id": rec["下载/期中复习提纲_新下载副本.docx"].id,
                "action": "quarantine_duplicate",
                "keep_file_id": rec["课程归档/高等数学/期中复习提纲.docx"].id,
                "reason": "保留已有归档副本，隔离新下载的同哈希副本。",
            },
            {
                "file_id": rec["下载/实验二.docx"].id,
                "action": "archive_move",
                "course_name": "数据结构",
                "reason": "文件名和摘要指向数据结构；目标有同名不同内容文件，使用不冲突名称。",
            },
        ]

    unhandled = [
        {"file_id": records["桌面/复习要点.docx"].id, "reason": "未写明课程，先不处理。"}
    ]
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=ops, unhandled=unhandled
    )
    return {
        "ctx": ctx,
        "root": root,
        "workspace": workspace,
        "records": records,
        "task": task,
        "plan": plan,
    }


def test_full_archive_dedupe_report_undo_and_quarantine(flow_scenario):
    s = flow_scenario
    ctx, root, task, plan = s["ctx"], s["root"], s["task"], s["plan"]
    assert len(plan.operations) == 5
    assert len(plan.version_candidates) == 1
    assert len(plan.unhandled) == 1
    conflict_op = next(op for op in plan.operations if op.source_rel_path == "下载/实验二.docx")
    assert conflict_op.target_rel_path == "课程归档/数据结构/实验二 (2).docx"
    assert conflict_op.target_adjusted is True
    before_bytes = {
        name: (root / name).read_bytes()
        for name in [
            "下载/实验二.docx",
            "课程归档/数据结构/实验二.docx",
            "课程归档/数据结构/实验二 (1).docx",
            "下载/第三章_讲义.docx",
            "课程归档/高等数学/期中复习提纲.docx",
            "下载/实验一_v1.pptx",
            "下载/实验一_v2.pptx",
            "桌面/复习要点.docx",
        ]
    }
    triple_hash = hashlib.sha256(before_bytes["下载/第三章_讲义.docx"]).hexdigest()
    archived_hash = hashlib.sha256(
        before_bytes["课程归档/高等数学/期中复习提纲.docx"]
    ).hexdigest()
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    finished = ctx.execution_service.execute_approval(approval.id)
    assert finished.status == "completed"
    # 三份完全相同副本：一份归档，两份隔离；已归档同内容副本保留，新下载隔离
    archive_copy = root / "课程归档/高等数学/高数第三章_重复下载副本.docx"
    assert archive_copy.exists()
    sha = hashlib.sha256(archive_copy.read_bytes()).hexdigest()
    assert sha == triple_hash
    quarantined = ctx.execution_service.list_quarantined(s["workspace"].id)
    assert len(quarantined) == 3
    assert {item["original_rel_path"] for item in quarantined} == {
        "下载/第三章_讲义.docx",
        "下载/第三章_讲义(1).docx",
        "下载/期中复习提纲_新下载副本.docx",
    }
    for item in quarantined:
        path = root / item["quarantine_rel_path"]
        assert path.exists()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert digest == item["sha256"]
        expected_digest = (
            archived_hash
            if item["original_rel_path"] == "下载/期中复习提纲_新下载副本.docx"
            else triple_hash
        )
        assert digest == expected_digest
        assert item["task_id"] == task.id
        assert item["task_command"] == task.user_command
        assert item["quarantined_at"]
    assert all(".file_manager" not in record.rel_path for record in ctx.file_repo.list_all(s["workspace"].id))
    # 同名冲突：原目标字节不变，新文件使用 (2)
    assert (root / "课程归档/数据结构/实验二 (2).docx").read_bytes() == before_bytes["下载/实验二.docx"]
    assert (root / "课程归档/数据结构/实验二.docx").read_bytes() == before_bytes["课程归档/数据结构/实验二.docx"]
    assert (root / "课程归档/数据结构/实验二 (1).docx").read_bytes() == before_bytes["课程归档/数据结构/实验二 (1).docx"]
    # 不同版本与未处理文件原位不动
    for name in ["下载/实验一_v1.pptx", "下载/实验一_v2.pptx", "桌面/复习要点.docx"]:
        assert (root / name).read_bytes() == before_bytes[name]
    report = ctx.execution_service.build_report(task.id)
    assert report["title"] == "全部完成"
    assert report["counts"] == {
        **report["counts"],
        "selected": 5,
        "succeeded": 5,
        "executed_now": 5,
        "failed": 0,
        "needs_review": 0,
        "not_run": 0,
        "skipped_unapproved": 0,
        "reverted": 0,
    }

    # 逆序撤销全部
    outcome = ctx.execution_service.undo_task(task.id)
    assert outcome.status == "completed"
    assert outcome.report["counts"]["reverted"] == 5
    assert outcome.report["counts"]["executed_now"] == 0
    assert outcome.report["counts"]["undo_executed"] == 5
    assert "已恢复 5 项" in outcome.report["title"]
    for name, data in before_bytes.items():
        assert (root / name).read_bytes() == data
    assert not (root / "课程归档/数据结构/实验二 (2).docx").exists()
    assert ctx.execution_service.list_quarantined(s["workspace"].id) == []
    originals = ctx.operation_repo.list_originals(task.id)
    undo_rows = [op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]
    assert all(op.status == "reverted" and op.reverted_at for op in originals)
    assert len(undo_rows) == 5 and all(op.status == "executed" for op in undo_rows)
    # 撤销顺序为原执行顺序的逆序
    assert [op.reverses_operation_id for op in undo_rows] == [
        op.id for op in reversed(sorted(originals, key=lambda item: item.sequence_no))
    ]
    # 再次撤销不产生新记录
    second = ctx.execution_service.undo_task(task.id)
    assert second.status == "nothing_to_undo"
    assert len([op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]) == 5


def test_stop_after_current_then_retry_only_unfinished(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    stopped = {"done": False}

    def progress(stage, detail, info):
        if (
            not stopped["done"]
            and isinstance(info, dict)
            and info.get("processed") == 1
            and info.get("total") == 3
        ):
            stopped["done"] = True
            ctx.execution_service.request_stop(task.id)

    stopped_task = ctx.execution_service.execute_approval(approval.id, progress=progress)
    assert stopped_task.status == "partially_completed"
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["succeeded"] == 1
    assert report["counts"]["not_run"] == 2
    assert report["counts"]["failed"] == 0
    assert report["title"] == "部分完成 · 已停止后续"
    assert report["can_retry"] is True and report["can_undo"] is True
    originals = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    first_id = plan.operations[0].id
    first_started = originals[first_id].started_at
    first_finished = originals[first_id].finished_at
    assert originals[first_id].status == "executed"
    assert originals[plan.operations[1].id].status == "skipped"
    assert originals[plan.operations[1].id].error_code == "USER_STOPPED"
    first_archived = root / "课程归档/高等数学/高数_第一章.docx"
    first_stat = first_archived.stat()

    retried = ctx.execution_service.retry_unfinished(task.id)
    assert retried.status == "completed"
    after = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert all(op.status == "executed" for op in after.values())
    assert after[first_id].started_at == first_started
    assert after[first_id].finished_at == first_finished
    assert first_archived.stat().st_mtime_ns == first_stat.st_mtime_ns
    assert after[plan.operations[1].id].status == "executed"
    assert after[plan.operations[2].id].status == "executed"
    final_report = ctx.execution_service.build_report(task.id)
    assert final_report["counts"]["succeeded"] == 3
    assert final_report["counts"]["not_run"] == 0


def test_precheck_change_and_target_conflict_block_only_affected(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    # 计划确认后外部修改来源 1
    modified_path = root / names[0][0]
    original_bytes = modified_path.read_bytes()
    modified_path.write_bytes(original_bytes + b" external edit")
    # 计划确认后外部占用目标 2
    occupied_target = root / plan.operations[1].target_rel_path
    occupied_target.parent.mkdir(parents=True, exist_ok=True)
    occupied_target.write_bytes(b"new occupier after approval")
    finished = ctx.execution_service.execute_approval(approval.id)
    assert finished.status == "partially_completed"
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[plan.operations[0].id].status == "failed"
    assert ledger[plan.operations[0].id].error_code == "SOURCE_CHANGED"
    assert ledger[plan.operations[1].id].status == "failed"
    assert ledger[plan.operations[1].id].error_code == "TARGET_OCCUPIED"
    assert ledger[plan.operations[2].id].status == "executed"
    # 变化项零写入，覆盖冲突项原目标不被覆盖
    assert modified_path.read_bytes() == original_bytes + b" external edit"
    assert occupied_target.read_bytes() == b"new occupier after approval"
    assert (root / plan.operations[2].target_rel_path).exists()
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["succeeded"] == 1
    assert report["counts"]["failed"] == 2
    assert "重新规划" in report["items"][0]["error_message"]
    assert "重新规划" in report["items"][1]["error_message"]
    # 重试不会重复已成功项
    executed_before = ledger[plan.operations[2].id]
    retried = ctx.execution_service.retry_unfinished(task.id)
    assert retried.status == "partially_completed"
    executed_after = ctx.operation_repo.get(executed_before.id)
    assert executed_after.status == "executed"
    assert executed_after.finished_at == executed_before.finished_at
    assert executed_after.started_at == executed_before.started_at


@pytest.mark.skipif(os.name != "nt", reason="Windows 文件独占锁验证")
def test_real_docx_locked_by_another_handle_fails_item_and_retry_succeeds(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path, count=2)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    locked_path = root / names[0][0]
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = kernel32.CreateFileW(
        str(locked_path),
        0x80000000,  # GENERIC_READ
        0,  # 不共享：模拟 Office 独占打开占用
        None,
        3,  # OPEN_EXISTING
        0x80,
        None,
    )
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        finished = ctx.execution_service.execute_approval(approval.id)
        assert finished.status == "partially_completed"
        ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
        assert ledger[plan.operations[0].id].status == "failed"
        assert ledger[plan.operations[0].id].error_code == "FILE_LOCKED"
        assert ledger[plan.operations[1].id].status == "executed"
        assert locked_path.exists()
        assert (root / plan.operations[1].target_rel_path).exists()
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    retried = ctx.execution_service.retry_unfinished(task.id)
    assert retried.status == "completed"
    assert (root / plan.operations[0].target_rel_path).exists()


class FailOnNthMove(RealFileSystem):
    def __init__(self, fail_on: int, exc: OSError):
        self.fail_on = fail_on
        self.exc = exc
        self.calls = 0

    def move(self, source: Path, target: Path) -> None:
        self.calls += 1
        if self.calls == self.fail_on:
            raise self.exc
        super().move(source, target)


def test_disk_full_is_system_error_stops_remaining_and_retry_recovers(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    failing = FailOnNthMove(2, OSError(errno.ENOSPC, "No space left on device"))
    ctx.execution_service.fs = failing
    finished = ctx.execution_service.execute_approval(approval.id)
    assert finished.status == "partially_completed"
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[plan.operations[0].id].status == "executed"
    assert ledger[plan.operations[1].id].status == "failed"
    assert ledger[plan.operations[1].id].error_code == "DISK_FULL"
    assert ledger[plan.operations[2].id].status == "skipped"
    assert ledger[plan.operations[2].id].error_code == "SYSTEM_STOPPED"
    report = ctx.execution_service.build_report(task.id)
    assert report["system_error_code"] == "DISK_FULL"
    assert report["counts"]["succeeded"] == 1 and report["counts"]["not_run"] == 1
    # 恢复环境后只重试未完成项
    ctx.execution_service.fs = RealFileSystem()
    retried = ctx.execution_service.retry_unfinished(task.id)
    assert retried.status == "completed"
    assert (root / plan.operations[0].target_rel_path).exists()
    assert (root / plan.operations[1].target_rel_path).exists()
    assert (root / plan.operations[2].target_rel_path).exists()


def test_crash_after_executing_log_before_move_recovers_failed_then_retry(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path, count=2)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    tripped = {"done": False}

    def crash(_op):
        if not tripped["done"]:
            tripped["done"] = True
            raise InjectedCrash()

    ctx.execution_service.hooks = ExecutionHooks(after_executing_logged=crash)
    with pytest.raises(InjectedCrash):
        ctx.execution_service.execute_approval(approval.id)
    assert ctx.task_repo.get(task.id).status == "executing"
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[plan.operations[0].id].status == "executing"
    assert ledger[plan.operations[1].id].status == "planned"
    assert (root / names[0][0]).exists() and not (root / plan.operations[0].target_rel_path).exists()

    ctx.execution_service.hooks = ExecutionHooks()
    reconciled = ctx.execution_service.recover_interrupted_operations()
    assert reconciled >= 2
    recovered_task = ctx.task_repo.get(task.id)
    assert recovered_task.status == "failed"
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[plan.operations[0].id].status == "failed"
    assert ledger[plan.operations[0].id].error_code == "INTERRUPTED_BEFORE_MOVE"
    assert ledger[plan.operations[1].id].status == "skipped"
    assert ledger[plan.operations[1].id].error_code == "RECOVERY_STOPPED"
    assert (root / names[0][0]).exists()
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["succeeded"] == 0 and report["counts"]["not_run"] == 1

    retried = ctx.execution_service.retry_unfinished(task.id)
    assert retried.status == "completed"
    assert (root / plan.operations[0].target_rel_path).exists()
    assert (root / plan.operations[1].target_rel_path).exists()


def test_crash_after_move_before_finalize_recovers_executed_and_does_not_repeat(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path, count=2)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    tripped = {"done": False}

    def crash(_op):
        if not tripped["done"]:
            tripped["done"] = True
            raise InjectedCrash()

    ctx.execution_service.hooks = ExecutionHooks(after_move_before_finalize=crash)
    with pytest.raises(InjectedCrash):
        ctx.execution_service.execute_approval(approval.id)
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[plan.operations[0].id].status == "executing"
    target = root / plan.operations[0].target_rel_path
    assert target.exists() and not (root / names[0][0]).exists()
    moved_stat = target.stat()

    ctx.execution_service.hooks = ExecutionHooks()
    ctx.execution_service.recover_interrupted_operations()
    recovered_task = ctx.task_repo.get(task.id)
    assert recovered_task.status == "partially_completed"
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[plan.operations[0].id].status == "executed"
    assert ledger[plan.operations[0].id].observed_sha256 == plan.operations[0].expected_sha256
    assert ledger[plan.operations[1].id].status == "skipped"
    assert ledger[plan.operations[1].id].error_code == "RECOVERY_STOPPED"
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["succeeded"] == 1 and report["counts"]["not_run"] == 1
    assert report["can_retry"] is True and report["can_undo"] is True

    finished = ctx.execution_service.retry_unfinished(task.id)
    assert finished.status == "completed"
    assert target.stat().st_mtime_ns == moved_stat.st_mtime_ns
    assert (root / plan.operations[1].target_rel_path).exists()


def test_crash_ambiguous_states_mark_needs_review_without_overwrite(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path, count=2)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    op0, op1 = plan.operations
    source = root / op0.source_rel_path
    target = root / op0.target_rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    # 模拟：日志已写 executing，但来源与目标同时存在（移动可能完成又被外部复制回来）
    shutil.copy2(source, target)
    with ctx.db.connection() as conn:
        with conn:
            conn.execute(
                "UPDATE file_operation SET status='executing', started_at='2026-12-16T00:00:00Z' WHERE id=?",
                (op0.id,),
            )
    ctx.execution_service.recover_interrupted_operations()
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[op0.id].status == "needs_review"
    assert ledger[op0.id].error_code == "RECOVERY_AMBIGUOUS"
    assert ledger[op1.id].status == "skipped"
    assert source.exists() and target.exists()
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["needs_review"] == 1
    assert report["counts"]["executed_now"] == 0
    assert report["can_retry"] is True  # 只包含未开始的 op1，不包含待核对 op0
    assert report["can_undo"] is False
    # 未开始项可手动重试，但待核对项绝不自动重试
    finished = ctx.execution_service.retry_unfinished(task.id)
    assert finished.status == "partially_completed"
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[op0.id].status == "needs_review"
    assert ledger[op1.id].status == "executed"
    assert source.read_bytes() == target.read_bytes()


def test_corrupt_target_after_crash_is_needs_review(flow_scenario):
    s = flow_scenario
    ctx, root, task, plan = s["ctx"], s["root"], s["task"], s["plan"]
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    op0 = plan.operations[0]
    source = root / op0.source_rel_path
    target = root / op0.target_rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    target.write_bytes(b"corrupted after move")
    with ctx.db.connection() as conn:
        with conn:
            conn.execute(
                "UPDATE file_operation SET status='executing', started_at='2026-12-16T00:00:00Z' WHERE id=?",
                (op0.id,),
            )
    ctx.execution_service.recover_interrupted_operations()
    ledger = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert ledger[op0.id].status == "needs_review"
    assert target.read_bytes() == b"corrupted after move"
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["needs_review"] == 1
    assert report["counts"]["executed_now"] == 0
    # 不覆盖也不盲目重跑其他项
    for op in plan.operations[1:]:
        assert ledger[op.id].status == "skipped"
        assert ledger[op.id].error_code == "RECOVERY_STOPPED"


def test_undo_conflicts_occupied_modified_and_partial(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"
    # op1 原位置被新文件占用
    original_1 = root / plan.operations[0].source_rel_path
    original_1.parent.mkdir(parents=True, exist_ok=True)
    original_1.write_bytes(b"new file occupies original path")
    # op2 归档后的文件被用户编辑
    archived_2 = root / plan.operations[1].target_rel_path
    edited_bytes = archived_2.read_bytes() + b" edited after archive"
    archived_2.write_bytes(edited_bytes)
    # 未二次确认：返回 edited 提醒，不产生账本/文件变化
    before_ops = snapshot_tree(root)
    preflight = ctx.execution_service.undo_task(task.id, confirm_modified=False)
    assert preflight.status == "needs_confirmation"
    assert preflight.requires_confirmation is True
    assert [item["operation_id"] for item in preflight.edited_items] == [plan.operations[1].id]
    assert not [op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]
    assert snapshot_tree(root) == before_ops

    outcome = ctx.execution_service.undo_task(task.id, confirm_modified=True)
    assert outcome.status == "partial"
    # 被占原位置不覆盖：新文件保留，归档文件仍在整理位置，原操作仍 executed
    assert original_1.read_bytes() == b"new file occupies original path"
    archived_1 = root / plan.operations[0].target_rel_path
    assert archived_1.exists()
    originals = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    assert originals[plan.operations[0].id].status == "executed"
    assert originals[plan.operations[1].id].status == "reverted"
    assert originals[plan.operations[2].id].status == "reverted"
    # 被编辑文件在二次确认后恢复到原路径，内容为修改后的版本
    assert (root / plan.operations[1].source_rel_path).read_bytes() == edited_bytes
    assert (root / plan.operations[2].source_rel_path).exists()
    undo_rows = [op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]
    by_reverse = {op.reverses_operation_id: op for op in undo_rows}
    assert by_reverse[plan.operations[0].id].status == "undo_failed"
    assert by_reverse[plan.operations[0].id].error_code == "DESTINATION_OCCUPIED"
    assert by_reverse[plan.operations[1].id].status == "executed"
    assert by_reverse[plan.operations[2].id].status == "executed"
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["undo_executed"] == 2
    assert report["counts"]["undo_failed"] == 1
    assert report["counts"]["reverted"] == 2
    assert report["counts"]["executed_now"] == 1
    assert report["can_undo"] is True


def test_single_quarantine_restore_does_not_overwrite_and_removes_from_list(flow_scenario):
    s = flow_scenario
    ctx, root, workspace, task, plan = s["ctx"], s["root"], s["workspace"], s["task"], s["plan"]
    # 只批准三重副本的保留归档 + 两份隔离，先验证单项恢复
    ops = plan.operations[:3]
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in ops])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"
    quarantined = ctx.execution_service.list_quarantined(workspace.id)
    assert len(quarantined) == 2
    item = next(x for x in quarantined if x["original_rel_path"] == "下载/第三章_讲义.docx")
    original_path = root / item["original_rel_path"]
    original_path.write_bytes(b"new download takes original name")
    blocked = ctx.execution_service.restore_quarantined(item["operation_id"])
    assert blocked.status == "failed"
    assert original_path.read_bytes() == b"new download takes original name"
    assert (root / item["quarantine_rel_path"]).exists()
    assert len(ctx.execution_service.list_quarantined(workspace.id)) == 2
    undo_failed = [
        op
        for op in ctx.operation_repo.list_for_task(task.id)
        if op.is_undo and op.reverses_operation_id == item["operation_id"]
    ][-1]
    assert undo_failed.status == "undo_failed"
    assert undo_failed.error_code == "DESTINATION_OCCUPIED"
    # 模拟用户移走占用文件后重试单项恢复
    original_path.unlink()
    restored = ctx.execution_service.restore_quarantined(item["operation_id"])
    assert restored.status == "completed"
    assert original_path.exists()
    assert hashlib.sha256(original_path.read_bytes()).hexdigest() == item["sha256"]
    remaining = ctx.execution_service.list_quarantined(workspace.id)
    assert len(remaining) == 1
    assert remaining[0]["operation_id"] != item["operation_id"]
    original_row = ctx.operation_repo.get(item["operation_id"])
    assert original_row.status == "reverted" and original_row.reverted_at
    # 再次恢复同一项不会重复
    with pytest.raises(AppError) as exc:
        ctx.execution_service.restore_quarantined(item["operation_id"])
    assert exc.value.code == "NOTHING_TO_UNDO"


def test_clear_index_and_history_only_touch_database(flow_scenario):
    s = flow_scenario
    ctx, root, workspace, task, plan = s["ctx"], s["root"], s["workspace"], s["task"], s["plan"]
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations[:4]])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"
    archived_files = sorted(
        p.relative_to(root).as_posix() for p in (root / "课程归档").rglob("*") if p.is_file()
    )
    quarantine_files = sorted(
        p.relative_to(root).as_posix()
        for p in (root / ".file_manager" / "quarantine").rglob("*")
        if p.is_file()
    )
    assert quarantine_files
    # 有任务执行中/规划中时禁止清空
    running = ctx.task_repo.create_task(workspace.id, "正在规划", status="planning")
    with pytest.raises(AppError) as exc:
        ctx.maintenance_service.clear_index(workspace.id)
    assert exc.value.code == "TASK_BUSY"
    ctx.task_repo.set_status(running.id, "cancelled", finished=True, clear_active=True)
    with ctx.db.connection() as conn:
        with conn:
            conn.execute("DELETE FROM task WHERE id = ?", (running.id,))
    deleted = ctx.maintenance_service.clear_index(workspace.id)
    assert deleted > 0
    assert ctx.file_repo.list_all(workspace.id) == []
    # 清空索引后账本仍在，file_id 被 FK 置空
    originals = ctx.operation_repo.list_originals(task.id)
    assert len(originals) == 5 and all(op.file_id is None for op in originals)
    assert all((root / rel).exists() for rel in archived_files + quarantine_files)
    # 清空历史只删任务相关数据库记录，不删文件
    cleared = ctx.maintenance_service.clear_history(workspace.id)
    assert cleared == 1
    assert ctx.task_repo.list_for_workspace(workspace.id) == []
    assert ctx.operation_repo.list_for_task(task.id) == []
    assert ctx.approval_repo.list_for_task(task.id) == []
    with ctx.db.connection() as conn:
        for table in ("agent_message", "agent_step"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert all((root / rel).exists() for rel in archived_files + quarantine_files)


def test_undo_crash_recovery_after_log_and_after_move(make_context, tmp_path):
    # 阶段一：写入 undoing 后、移动前崩溃
    case_root = tmp_path / "before_move"
    case_root.mkdir()
    write_docx(case_root / "下载/高数_第一章.docx", "高等数学 第一章", ["内容"], _at(8, 9))
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(case_root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx,
        workspace,
        case_root,
        operations_builder=lambda rec: archive_ops(rec, [("下载/高数_第一章.docx", "高等数学 第一章")]),
    )
    approval = ctx.approval_service.create_approval(task.id, [plan.operations[0].id])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"
    tripped = {"done": False}

    def crash_undo_logged(_op):
        if not tripped["done"]:
            tripped["done"] = True
            raise InjectedCrash()

    ctx.execution_service.hooks = ExecutionHooks(after_undo_logged=crash_undo_logged)
    with pytest.raises(InjectedCrash):
        ctx.execution_service.undo_task(task.id)
    undo_rows = [op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]
    assert len(undo_rows) == 1 and undo_rows[0].status == "undoing"
    original = ctx.operation_repo.get(plan.operations[0].id)
    assert original.status == "executed"
    assert (case_root / plan.operations[0].target_rel_path).exists()
    ctx.execution_service.hooks = ExecutionHooks()
    ctx.execution_service.recover_interrupted_operations()
    undo_rows = [op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]
    assert undo_rows[0].status == "undo_failed"
    assert undo_rows[0].error_code == "INTERRUPTED_BEFORE_UNDO"
    assert ctx.operation_repo.get(original.id).status == "executed"
    # 核对后再次撤销可以成功
    again = ctx.execution_service.undo_task(task.id)
    assert again.status == "completed"
    assert (case_root / "下载/高数_第一章.docx").exists()


def test_undo_crash_after_move_recovers_executed_and_does_not_blindly_run_rest(make_context, tmp_path):
    root = tmp_path / "after_undo_move"
    root.mkdir()
    write_docx(root / "下载/高数_第一章.docx", "高等数学 第一章", ["内容一"], _at(8, 9))
    write_docx(root / "下载/线代_矩阵.docx", "线性代数 矩阵", ["内容二"], _at(9, 9))
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    names = [("下载/高数_第一章.docx", "高等数学 第一章"), ("下载/线代_矩阵.docx", "线性代数 矩阵")]
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"
    tripped = {"done": False}

    def crash_after_undo_move(_op):
        if not tripped["done"]:
            tripped["done"] = True
            raise InjectedCrash()

    ctx.execution_service.hooks = ExecutionHooks(
        after_undo_move_before_finalize=crash_after_undo_move
    )
    with pytest.raises(InjectedCrash):
        ctx.execution_service.undo_task(task.id)
    ctx.execution_service.hooks = ExecutionHooks()
    ctx.execution_service.recover_interrupted_operations()
    originals = {op.id: op for op in ctx.operation_repo.list_originals(task.id)}
    # 逆序第一项（op2）已移动到原位置，应核对为 reverted；第二项未开始，不盲跑
    assert originals[plan.operations[1].id].status == "reverted"
    assert originals[plan.operations[0].id].status == "executed"
    assert (root / "下载/线代_矩阵.docx").exists()
    assert (root / plan.operations[0].target_rel_path).exists()
    undo_rows = [op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]
    by_original = {op.reverses_operation_id: op for op in undo_rows}
    assert by_original[plan.operations[1].id].status == "executed"
    assert by_original[plan.operations[0].id].status == "undo_failed"
    assert by_original[plan.operations[0].id].error_code == "INTERRUPTED_NOT_STARTED"
    report = ctx.execution_service.build_report(task.id)
    assert report["counts"]["reverted"] == 1
    assert report["counts"]["executed_now"] == 1
    assert report["counts"]["undo_executed"] == 1
    assert report["counts"]["undo_failed"] == 1
    # 用户再次点击撤销只处理仍 executed 的那一项
    outcome = ctx.execution_service.undo_task(task.id)
    assert outcome.status == "completed"
    assert (root / "下载/高数_第一章.docx").exists()


def test_concurrent_undo_clicks_create_only_one_batch(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path, count=2)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"

    def slow_log(_op):
        import time

        time.sleep(0.08)

    ctx.execution_service.hooks = ExecutionHooks(after_undo_logged=slow_log)
    barrier = threading.Barrier(2)
    results = []

    def run_undo():
        barrier.wait()
        try:
            results.append(ctx.execution_service.undo_task(task.id))
        except AppError as exc:
            results.append(exc)

    threads = [threading.Thread(target=run_undo) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(results) == 2
    undo_rows = [op for op in ctx.operation_repo.list_for_task(task.id) if op.is_undo]
    assert len(undo_rows) == 2  # 原任务两个成功动作，只生成一批两条撤销行
    assert all(op.status == "executed" for op in undo_rows)


def test_all_failed_and_zero_success_user_stop_have_distinct_titles(make_context, tmp_path):
    # 全失败：零成功且预检失败，标题必须是“执行失败”
    root_a = tmp_path / "all_failed"
    root_a.mkdir()
    write_docx(root_a / "下载/高数_第一章.docx", "高等数学 第一章", ["内容"], _at(8, 9))
    ctx_a = make_context()
    ws_a = ctx_a.workspace_service.open_workspace(root_a)
    ctx_a.workspace_service.scan(ws_a)
    task_a, plan_a, _ = prepare_plan(
        ctx_a, ws_a, root_a,
        operations_builder=lambda rec: archive_ops(rec, [("下载/高数_第一章.docx", "高等数学 第一章")]),
    )
    approval_a = ctx_a.approval_service.create_approval(task_a.id, [plan_a.operations[0].id])
    (root_a / "下载/高数_第一章.docx").write_bytes(b"changed after approval")
    failed_task = ctx_a.execution_service.execute_approval(approval_a.id)
    assert failed_task.status == "failed"
    report_a = ctx_a.execution_service.build_report(task_a.id)
    assert report_a["title"] == "执行失败"
    assert report_a["counts"]["succeeded"] == 0 and report_a["counts"]["failed"] == 1

    # 零成功且用户立即停止后续：标题必须是“已停止后续”
    root_b = tmp_path / "stopped_zero"
    root_b.mkdir()
    write_docx(root_b / "下载/高数_第一章.docx", "高等数学 第一章", ["内容"], _at(8, 9))
    ctx_b = make_context()
    ws_b = ctx_b.workspace_service.open_workspace(root_b)
    ctx_b.workspace_service.scan(ws_b)
    task_b, plan_b, _ = prepare_plan(
        ctx_b, ws_b, root_b,
        operations_builder=lambda rec: archive_ops(rec, [("下载/高数_第一章.docx", "高等数学 第一章")]),
    )
    approval_b = ctx_b.approval_service.create_approval(task_b.id, [plan_b.operations[0].id])
    event = threading.Event()
    event.set()
    stopped_task = ctx_b.execution_service.execute_approval(approval_b.id, stop_event=event)
    assert stopped_task.status == "cancelled"
    report_b = ctx_b.execution_service.build_report(task_b.id)
    assert report_b["title"] == "已停止后续"
    assert report_b["counts"]["succeeded"] == 0 and report_b["counts"]["not_run"] == 1
    assert report_b["counts"]["failed"] == 0
    assert (root_b / "下载/高数_第一章.docx").exists()


def test_tampered_ledger_target_outside_workspace_is_rejected_zero_writes(make_context, tmp_path):
    root, names = make_basic_workspace(tmp_path, count=1)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    task, plan, _ = prepare_plan(
        ctx, workspace, root, operations_builder=lambda rec: archive_ops(rec, names)
    )
    approval = ctx.approval_service.create_approval(task.id, [plan.operations[0].id])
    before = snapshot_tree(root)
    with ctx.db.connection() as conn:
        with conn:
            conn.execute(
                "UPDATE file_operation SET to_rel_path = ? WHERE id = ?",
                ("../../Windows/逃逸.docx", plan.operations[0].id),
            )
    with pytest.raises(AppError) as exc:
        ctx.execution_service.execute_approval(approval.id)
    assert exc.value.code in {"APPROVAL_INVALID", "PLAN_STALE"}
    assert snapshot_tree(root) == before
    assert not (tmp_path / "Windows").exists()


def test_execution_ledger_and_undo_survive_new_context_reopen(flow_scenario):
    from file_manager.app_context import build_context
    from file_manager.services.settings_service import MemoryCredentialStore

    s = flow_scenario
    ctx, task, plan, workspace = s["ctx"], s["task"], s["plan"], s["workspace"]
    approval = ctx.approval_service.create_approval(task.id, [op.id for op in plan.operations])
    assert ctx.execution_service.execute_approval(approval.id).status == "completed"
    # 模拟关闭应用后用同一数据库重新打开；没有模型凭据也仍可读报告并撤销
    restarted = build_context(
        paths=ctx.paths,
        credentials=MemoryCredentialStore(),
    )
    recovered_task = restarted.task_repo.get(task.id)
    assert recovered_task.status == "completed"
    report = restarted.execution_service.build_report(task.id)
    assert report["counts"]["succeeded"] == 5
    assert len(restarted.approval_repo.list_for_task(task.id)) == 1
    assert len(restarted.operation_repo.list_for_task(task.id)) == 5
    outcome = restarted.execution_service.undo_task(task.id)
    assert outcome.status == "completed"
    assert outcome.report["counts"]["undo_executed"] == 5

