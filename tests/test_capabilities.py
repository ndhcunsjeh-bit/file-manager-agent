"""v1.2 能力扩展的自动化验收：检索、清理、版本、自动化、云同步、远程、审计与 Agent 工具。

全部离线运行：不调用真实模型、不联网、不删除任何真实文件。
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from file_manager.capabilities.automation import compile_rule_from_text, next_due
from file_manager.capabilities.catalog import detect_flags
from file_manager.capabilities.content import ContentResult
from file_manager.capabilities.net import NetworkBlockedError, jwt_decode, jwt_encode
from file_manager.capabilities.pdf_tools import check_pdf, merge_pdfs
from file_manager.capabilities.search import parse_query
from file_manager.core.errors import AppError, ToolRejectedError


def _write(path: Path, text: str, *, when: datetime | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if when is not None:
        stamp = when.timestamp()
        os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def sample_root(tmp_path: Path) -> Path:
    root = tmp_path / "资料"
    now = datetime.now().astimezone()
    last_month = (now.replace(day=1) - timedelta(days=3)).replace(hour=10, minute=0, second=0, microsecond=0)
    _write(root / "课程" / "预算表.xlsx", "科目,金额\n差旅,1200\n", when=last_month)
    _write(root / "课程" / "预算说明.md", "# 预算说明\n本学期的预算安排、差旅与设备采购规则。", when=last_month)
    _write(root / "课程" / "期末复习.md", "# 期末复习\n重点：极限、导数、积分。", when=now)
    _write(root / "下载" / "报告.pdf", "not a real pdf", when=now)
    _write(root / "下载" / "报告 (1).pdf", "not a real pdf", when=now)
    _write(root / "下载" / "残留.tmp", "temp", when=now)
    return root


@pytest.fixture
def context(make_context, sample_root):
    ctx = make_context()
    ctx.capabilities.add_root(sample_root)
    ctx.capabilities.reindex(with_content=True, build_vectors=False)
    return ctx


@pytest.fixture
def caps(context):
    return context.capabilities


# ---------------------------------------------------------------------------
# 目录索引 / 指针目录
# ---------------------------------------------------------------------------


def test_catalog_indexes_all_kinds_and_flags_junk(caps, sample_root):
    stats = caps.catalog_stats(str(sample_root))
    assert stats["entries"] == 6
    kinds = stats["facets"]["kind"]
    assert kinds.get("spreadsheet") == 1
    assert kinds.get("text") >= 2
    junk = caps.junk_candidates(str(sample_root))
    reasons = {item["rel_path"]: item["flags"] for item in junk}
    assert any("temp" in flags for flags in reasons.values())
    assert any("corrupt" in flags for flags in reasons.values())
    assert any("duplicate_download" in flags for flags in reasons.values())


def test_pointer_directory_describes_skeleton_without_reading_content(caps, sample_root):
    payload = caps.pointer_directory(sample_root, depth=2)
    assert payload["exists"] is True
    names = {node["path"] for node in payload["nodes"]}
    assert "." in names and "课程" in names and "下载" in names
    top = next(node for node in payload["nodes"] if node["path"] == ".")
    assert top["dir_count"] == 2
    assert top["file_count"] == 0
    course = next(node for node in payload["nodes"] if node["path"] == "课程")
    assert course["file_count"] == 3
    assert course["kinds"].get("spreadsheet") == 1


def test_duplicate_downloads_and_exact_duplicates_are_separated(caps, sample_root):
    downloads = caps.duplicate_downloads(str(sample_root))
    assert len(downloads) == 1
    assert downloads[0]["base_name"] == "报告"
    assert downloads[0]["same_content"] is True
    groups = caps.duplicate_groups(str(sample_root))
    assert len(groups) == 1
    assert groups[0]["count"] == 2


# ---------------------------------------------------------------------------
# 自然语言检索
# ---------------------------------------------------------------------------


def test_parse_query_understands_time_type_and_keywords():
    now = datetime(2026, 12, 28, 10, 0).astimezone()
    parsed = parse_query("找一下上个月关于预算的表格", now=now)
    assert parsed.kinds == ["spreadsheet"]
    assert parsed.time_label == "上个月"
    assert "预算" in parsed.keywords
    assert parsed.mtime_from is not None and parsed.mtime_to is not None
    assert parsed.mtime_from < parsed.mtime_to


def test_parse_query_cleans_wrapper_words_and_keeps_latin_phrase():
    parsed = parse_query("帮我找production line有关的文件")
    assert parsed.keywords == ["production", "line"]
    assert parsed.phrases == ["production line"]
    assert "精确短语：production line" in parsed.explain


def test_catalog_index_survives_bad_extracted_unicode_and_keeps_later_files(caps, tmp_path):
    """真实 Downloads 中曾因 PDF 提取文本含孤立代理字符导致整批索引中断。"""
    root = tmp_path / "index_robustness"
    root.mkdir()
    for name in ("a_crash.pdf", "b_surrogate.pdf", "z_player_guide.pdf"):
        (root / name).write_bytes(b"%PDF-1.4\n")

    class _MapExtractor:
        def health(self, path: Path):
            return {
                "exists": True,
                "readable": True,
                "zero_byte": False,
                "oversize": False,
                "corrupt": False,
                "encrypted": False,
                "extension": path.suffix.lstrip(".").lower(),
                "size_bytes": path.stat().st_size,
            }

        def extract(self, path: Path):
            if path.name == "a_crash.pdf":
                raise RuntimeError("broken extractor")
            if path.name == "b_surrogate.pdf":
                return ContentResult("parsed", title="坏\ud835标题", text="前文\ud835后文")
            return ContentResult("parsed", title="Production Line 玩家指南", text="Production Line Player Guide")

    caps.indexer.extractor = _MapExtractor()
    caps.indexer.hasher = lambda path: None
    report = caps.reindex(root=str(root), with_content=True, build_vectors=False)
    root_report = report["roots"][0]
    assert root_report["added"] == 2
    assert root_report["parse_failed"] == 1
    assert any(issue["path"] == "a_crash.pdf" for issue in root_report["issues"])
    assert caps.catalog_repo.count(str(root)) == 2

    result = caps.search("帮我找production line有关的文件", root=str(root), limit=10)
    assert result["query"]["keywords"] == ["production", "line"]
    assert result["query"]["phrases"] == ["production line"]
    assert result["results"][0]["rel_path"] == "z_player_guide.pdf"
    assert "phrase" in result["results"][0]["matched_by"]

    bad_entry = next(entry for entry in caps.catalog_repo.query(root_path=str(root), limit=20) if entry.name == "b_surrogate.pdf")
    assert bad_entry.excerpt == "前文\ufffd后文"
    assert "\ud835" not in (bad_entry.title or "")


def test_search_by_natural_language_returns_budget_sheet(caps, sample_root):
    now = datetime.now().astimezone()
    result = caps.search("找一下上个月关于预算的表格", root=str(sample_root))
    names = [item["rel_path"] for item in result["results"]]
    assert any(name.endswith("预算表.xlsx") for name in names)
    assert result["query"]["kinds"] == ["spreadsheet"]
    del now


def test_search_supports_multidimension_filters_and_tags(caps, sample_root):
    entries = caps.catalog_repo.query(root_path=str(sample_root), limit=20)
    target = next(entry for entry in entries if entry.name == "预算表.xlsx")
    caps.set_tags(target.id, ["报销", "2026"])
    by_tag = caps.search("预算", root=str(sample_root), tags=["报销"])
    assert [item["rel_path"] for item in by_tag["results"]] == ["课程/预算表.xlsx"]
    by_kind = caps.search("", root=str(sample_root), kinds=["text"])
    assert all(item["kind"] == "text" for item in by_kind["results"])
    by_flag = caps.search("", root=str(sample_root), flags=["temp"])
    assert [item["rel_path"] for item in by_flag["results"]] == ["下载/残留.tmp"]


def test_content_search_hits_body_text_and_related_recommendations(caps, sample_root):
    result = caps.searcher.search("导数", root=str(sample_root), mode="keyword", limit=10).to_dict()
    assert any(item["rel_path"].endswith("期末复习.md") for item in result["results"])
    entries = caps.catalog_repo.query(root_path=str(sample_root), limit=20)
    budget = next(entry for entry in entries if entry.name == "预算表.xlsx")
    related = caps.related(budget.id, limit=5)
    assert related, "同类文件应能被推荐"


def test_local_embedding_backend_is_offline_and_deterministic(caps):
    status = caps.embeddings.status()
    assert status["backend"]["remote"] is False
    first, model = caps.embeddings.embed_texts(["预算说明与差旅报销"])
    second, _ = caps.embeddings.embed_texts(["预算说明与差旅报销"])
    assert model == "local-hash-v1"
    assert first == second
    assert len(first[0]) == 384


def test_privacy_mode_blocks_network_paths(caps):
    guard = caps.guard
    assert guard.enabled is False
    caps.set_privacy_mode(True)
    with pytest.raises(NetworkBlockedError):
        guard.ensure_allowed("测试")
    assert caps.embeddings.status()["backend"]["remote"] is False
    caps.set_privacy_mode(False)
    guard.ensure_allowed("测试")


# ---------------------------------------------------------------------------
# 清理：计划 → 确认 → 执行 → 撤销，绝不永久删除
# ---------------------------------------------------------------------------


def test_cleanup_moves_to_quarantine_and_can_be_undone(caps, sample_root):
    junk = [item for item in caps.junk_candidates(str(sample_root)) if "temp" in item["flags"]]
    assert junk
    plan = caps.plan_cleanup(junk, root=str(sample_root))
    assert plan["planned"] == len(junk)
    assert (sample_root / "下载" / "残留.tmp").exists()
    outcome = caps.apply_cleanup(plan, root=str(sample_root))
    assert outcome["executed"] == len(junk)
    assert not (sample_root / "下载" / "残留.tmp").exists()
    quarantined = list((sample_root / ".file_manager" / "quarantine").rglob("残留.tmp"))
    assert quarantined, "清理必须移动到隔离目录而不是删除"
    undo = caps.undo_cleanup(outcome["moves"])
    assert undo["restored"] == len(junk)
    assert (sample_root / "下载" / "残留.tmp").exists()


def test_duplicate_quarantine_keeps_one_copy(caps, sample_root):
    preview = caps.quarantine_duplicates(sample_root, dry_run=True)
    assert preview["dry_run"] is True
    assert (sample_root / "下载" / "报告 (1).pdf").exists()
    outcome = caps.quarantine_duplicates(sample_root, dry_run=False)
    remaining = sorted(path.name for path in (sample_root / "下载").glob("*.pdf"))
    assert len(remaining) == 1
    assert outcome["executed"] == 1


# ---------------------------------------------------------------------------
# 版本快照与回滚
# ---------------------------------------------------------------------------


def test_snapshot_incremental_dedup_diff_and_rollback(caps, sample_root):
    first = caps.create_snapshot(sample_root, label="改预算表之前", note="基线")
    assert first["file_count"] == 6
    # 两个内容完全相同的 PDF 只会落盘一次：首个快照内部就已经去重
    assert first["stored_bytes"] < first["total_bytes"]
    target = sample_root / "课程" / "预算说明.md"
    target.write_text("# 预算说明 v2\n新增奖学金预算。", encoding="utf-8")
    second = caps.create_snapshot(sample_root, label="改完之后")
    assert second["stored_bytes"] < second["total_bytes"], "重复内容应被去重，不重复占用空间"
    diff = caps.diff_snapshots(first["id"], second["id"])
    assert diff["counts"] == {"added": 0, "removed": 0, "modified": 1}
    text_diff = caps.diff_text(first["id"], "课程/预算说明.md", root=sample_root)
    assert text_diff["ok"] is True and text_diff["identical"] is False
    plan = caps.plan_restore(first["id"])
    assert plan["counts"]["overwrite"] == 1
    outcome = caps.apply_restore(first["id"], root=sample_root)
    assert outcome["executed"] == 1
    assert outcome["guard_snapshot_id"], "回滚前必须自动生成保护快照"
    assert "奖学金" not in target.read_text(encoding="utf-8")


def test_semantic_snapshot_lookup_finds_the_right_one(caps, sample_root):
    caps.create_snapshot(sample_root, label="改预算表之前", note="准备修改预算")
    caps.create_snapshot(sample_root, label="整理下载目录之前", note="清理下载")
    found = caps.find_snapshot("预算", root=sample_root)
    assert found["match"]["label"] == "改预算表之前"


def test_snapshot_retention_keeps_requested_count(caps, sample_root):
    for index in range(4):
        caps.create_snapshot(sample_root, label="快照 " + str(index))
    caps.snapshot_store.enforce_retention(sample_root, keep=2)
    remaining = caps.list_snapshots(sample_root)
    assert len(remaining) == 2


# ---------------------------------------------------------------------------
# 自动化规则
# ---------------------------------------------------------------------------


def test_rule_compilation_from_chinese_text():
    draft = compile_rule_from_text("每天 20:00 整理下载文件夹", now=datetime(2026, 12, 28, 9, 0).astimezone())
    assert draft.trigger_kind == "schedule"
    assert draft.trigger == {"every": "daily", "at": "20:00"}
    assert draft.action_kind == "organize_by_type"
    assert draft.action["known_folder"] == "Downloads"
    assert draft.needs_approval is True
    watch = compile_rule_from_text("当下载文件夹有新文件时清理临时文件")
    assert watch.trigger_kind == "watch"
    assert watch.action_kind == "cleanup_junk"
    with pytest.raises(AppError):
        compile_rule_from_text("帮我写一首诗")


def test_next_due_computes_schedule():
    now = datetime(2026, 12, 28, 9, 0).astimezone()
    due = next_due({"every": "daily", "at": "20:00"}, now=now)
    assert due is not None and due > now and due.hour == 20
    passed = next_due({"every": "daily", "at": "08:00"}, now=now)
    assert passed is not None and passed.day == 29


def test_rule_needing_approval_only_queues_a_pending_run(caps, sample_root):
    rule = caps.create_rule_from_text("每天 20:00 整理下载文件夹", default_root=str(sample_root))
    runs = caps.automation.run(str(rule["id"]))
    assert runs["status"] == "awaiting_approval"
    assert (sample_root / "整理归档").exists() is False
    approved = caps.automation.run(str(rule["id"]), approved=True)
    assert approved["status"] in {"ok", "failed"}
    history = caps.automation_runs(limit=5)
    assert any(item["status"] == "awaiting_approval" for item in history)


def test_safe_rule_runs_without_approval(caps, sample_root):
    rule = caps.create_rule_from_text("每周一 09:00 创建一个快照", default_root=str(sample_root))
    payload = caps.automation.run(str(rule["id"]), auto=True)
    assert payload["status"] == "ok"
    assert caps.list_snapshots(sample_root)


def test_watch_detects_added_and_modified_files(caps, tmp_path):
    watched = tmp_path / "watched"
    watched.mkdir()
    caps.watch_add(watched)
    first = caps.watch_poll()
    assert first["event_count"] == 0
    (watched / "新文件.txt").write_text("hello", encoding="utf-8")
    second = caps.watch_poll()
    types = {event["event_type"] for event in second["events"]}
    assert "added" in types
    time.sleep(0.01)
    (watched / "新文件.txt").write_text("hello world", encoding="utf-8")
    third = caps.watch_poll()
    assert any(event["event_type"] == "modified" for event in third["events"])
    (watched / "新文件.txt").unlink()
    fourth = caps.watch_poll()
    assert any(event["event_type"] == "removed" for event in fourth["events"])


# ---------------------------------------------------------------------------
# PDF 与转换
# ---------------------------------------------------------------------------


def test_pdf_health_check_and_merge_skips_invalid(tmp_path: Path):
    from file_manager.indexing.demo import _pdf_bytes

    good = tmp_path / "a.pdf"
    good.write_bytes(_pdf_bytes("第一份"))
    good2 = tmp_path / "b.pdf"
    good2.write_bytes(_pdf_bytes("第二份"))
    bad = tmp_path / "c.pdf"
    bad.write_bytes(b"not a pdf at all")
    report = check_pdf(good)
    assert report.ok is True and report.pages >= 1
    broken = check_pdf(bad)
    assert broken.ok is False and broken.corrupt is True
    merged = merge_pdfs([good, bad, good2], tmp_path / "merged.pdf")
    assert merged.ok is True
    assert merged.merged == 2
    assert len(merged.skipped) == 1
    assert (tmp_path / "merged.pdf").exists()


def test_merge_refuses_to_overwrite_existing_output(tmp_path: Path):
    from file_manager.indexing.demo import _pdf_bytes

    source = tmp_path / "a.pdf"
    source.write_bytes(_pdf_bytes("内容"))
    output = tmp_path / "out.pdf"
    output.write_bytes(_pdf_bytes("已存在"))
    with pytest.raises(FileExistsError):
        merge_pdfs([source], output)


def test_conversion_reports_honestly_without_engine(caps, tmp_path):
    engines = caps.convert_engines()
    assert "libreoffice" in engines and "python_fallback" in engines
    plan = caps.converter.plan("x.docx", "pdf")
    if not engines["libreoffice"]["available"] and not engines["ms_office"]["available"]:
        assert plan["possible"] is False
        assert "引擎" in plan["reason"]
    source = tmp_path / "note.pdf"
    from file_manager.indexing.demo import _pdf_bytes

    source.write_bytes(_pdf_bytes("extractable body text"))
    result = caps.convert([str(source)], tmp_path / "out", "txt")
    assert result["ok"] == 1
    produced = Path(result["results"][0]["output"])
    assert "extractable body text" in produced.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 云同步（本地目标，离线可跑）
# ---------------------------------------------------------------------------


def test_cloud_sync_is_incremental_and_records_progress(caps, tmp_path):
    source = tmp_path / "sync_src"
    destination = tmp_path / "sync_dst"
    source.mkdir()
    _write(source / "a.txt", "第一份")
    _write(source / "b.txt", "第二份")
    target = caps.cloud_add_target(
        provider="local", label="本地备份", config={"root": str(destination)},
        local_root=str(source), remote_root="",
    )
    assert caps.cloud_test(target["id"])["ok"] is True
    plan = caps.cloud_plan(target["id"])
    assert plan["counts"]["upload"] == 2
    report = caps.cloud_sync(target["id"])
    assert report["uploaded"] == 2 and report["failed"] == 0
    assert (destination / "a.txt").read_text(encoding="utf-8") == "第一份"
    again = caps.cloud_sync(target["id"])
    assert again["skipped"] == 2 and again["uploaded"] == 0, "内容未变必须跳过"
    _write(source / "a.txt", "改过的第一份")
    third = caps.cloud_sync(target["id"])
    assert third["uploaded"] == 1
    assert (destination / "a.txt").read_text(encoding="utf-8") == "改过的第一份"


# ---------------------------------------------------------------------------
# 远程访问
# ---------------------------------------------------------------------------


def test_jwt_roundtrip_and_expiry():
    token = jwt_encode({"device_id": "dev1", "scopes": ["search"]}, "secret", ttl_seconds=60)
    payload = jwt_decode(token, "secret")
    assert payload["device_id"] == "dev1"
    expired = jwt_encode({"device_id": "dev1"}, "secret", ttl_seconds=-10)
    with pytest.raises(AppError):
        jwt_decode(expired, "secret")
    with pytest.raises(AppError):
        jwt_decode(token, "wrong-secret")


def test_remote_pairing_and_command_inbox_requires_local_confirmation(caps):
    class Store:
        def __init__(self):
            self.value = None

        def get(self):
            return self.value

        def set(self, secret):
            self.value = secret

        def delete(self):
            self.value = None

    caps.remote.secret_store = Store()
    caps.remote.register_handler("status", lambda payload: {"ok": True})
    secret = caps.remote_pairing_secret()
    paired = caps.remote_pair("我的手机", secret)
    assert paired["access_token"]
    device = caps.remote.authenticate("Bearer " + paired["access_token"], required_scope="command")
    assert device["name"] == "我的手机"
    with pytest.raises(AppError):
        caps.remote_pair("坏设备", "错的口令")
    queued = caps.remote.enqueue("status", {}, device_id=device["id"])
    assert queued["status"] == "pending"
    pending = caps.remote_pending()
    assert len(pending) == 1
    done = caps.remote_approve(queued["command_id"])
    assert done["ok"] is True
    assert caps.remote_pending() == []
    with pytest.raises(AppError):
        caps.remote.authenticate("Bearer " + jwt_encode({"token_hash": "伪造"}, "secret"))


def test_privacy_mode_blocks_remote_auth(caps):
    caps.set_privacy_mode(True)
    with pytest.raises(AppError):
        caps.remote.authenticate("Bearer whatever")
    caps.set_privacy_mode(False)


# ---------------------------------------------------------------------------
# 审计
# ---------------------------------------------------------------------------


def test_audit_records_exports_and_verifies_hash_chain(caps, tmp_path):
    caps.audit.record(action="unit_test", target="x", detail={"a": 1}, risk="low")
    rows = caps.audit_query(action="unit_test")
    assert rows and rows[0]["detail"] == {"a": 1}
    exported = caps.audit_export(tmp_path / "audit.json", fmt="json")
    assert exported["rows"] >= 1
    payload = json.loads(Path(exported["output"]).read_text(encoding="utf-8"))
    assert payload["count"] == exported["rows"]
    csv_export = caps.audit_export(tmp_path / "audit.csv", fmt="csv")
    assert Path(csv_export["output"]).read_text(encoding="utf-8-sig").startswith("id,at,actor")
    verify = caps.audit_verify()
    assert verify["ok"] is True and verify["checked"] >= 1
    ledger = caps.data_dir / "logs" / "audit.jsonl"
    lines = ledger.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["action"] = "被篡改"
    lines[0] = json.dumps(tampered, ensure_ascii=False)
    ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
    caps.audit._last_digest = None
    assert caps.audit_verify()["ok"] is False


# ---------------------------------------------------------------------------
# Agent 只读能力工具
# ---------------------------------------------------------------------------


def test_agent_can_use_capability_tools(context, sample_root, caps):
    gateway = context.tool_gateway
    session = _session_from_caps(caps, sample_root)
    execution = gateway.execute(session, "list_pointer_catalog", json.dumps({"depth": 1}))
    assert execution.is_control is False
    assert execution.payload["exists"] is True
    execution = gateway.execute(session, "semantic_search", json.dumps({"query": "预算", "limit": 5}))
    assert execution.payload["total"] >= 1
    execution = gateway.execute(session, "analyze_disk_usage", json.dumps({}))
    assert execution.payload["file_count"] >= 6
    execution = gateway.execute(session, "find_junk_files", json.dumps({}))
    assert execution.payload["count"] >= 1
    execution = gateway.execute(session, "get_inspection", json.dumps({}))
    assert execution.payload["suggestions"]
    execution = gateway.execute(session, "get_conversion_capability",
                                json.dumps({"source_extension": "docx", "target_format": "pdf"}))
    assert "engines" in execution.payload


def test_agent_capability_tools_respect_directory_boundary(context, sample_root, caps, tmp_path):
    gateway = context.tool_gateway
    session = _session_from_caps(caps, sample_root)
    outside = tmp_path / "别人的目录"
    outside.mkdir()
    with pytest.raises(ToolRejectedError) as exc:
        gateway.execute(session, "semantic_search", json.dumps({"query": "x", "root": str(outside)}))
    assert exc.value.code == "ROOT_NOT_ALLOWED"
    with pytest.raises(ToolRejectedError) as exc:
        gateway.execute(session, "read_file_content", json.dumps({"entry_id": "cat_不存在"}))
    assert exc.value.code == "ENTRY_NOT_FOUND"
    with pytest.raises(ToolRejectedError) as exc:
        gateway.execute(session, "shell", json.dumps({"command": "del *"}))
    assert exc.value.code == "TOOL_UNKNOWN"


def _session_from_caps(caps, root: Path):
    from file_manager.agent.tool_gateway import PlanningSession

    return PlanningSession(
        task_id="task-cap",
        workspace_id="ws-cap",
        workspace_root=Path(root),
        run_id="run-1",
        candidate_revision=1,
    )


def test_detect_flags_marks_cache_and_temp():
    flags = detect_flags("thumbs.db", "db", "桌面/thumbs.db", {"size_bytes": 10})
    assert "system_junk" in flags
    flags = detect_flags("build.log", "log", "node_modules/x/build.log", {"size_bytes": 10})
    assert "cache" in flags
    flags = detect_flags("课件 (1).pdf", "pdf", "下载/课件 (1).pdf", {"size_bytes": 10})
    assert "duplicate_download" in flags


def test_catalog_indexes_all_file_types_not_only_documents(make_context, tmp_path):
    """工作区/索引目录不再只限文档类型：任意扩展名与无扩展名文件都进入指针目录。"""
    ctx = make_context()
    caps = ctx.capabilities
    root = tmp_path / "全部文件"
    root.mkdir()
    (root / "预算.xlsx").write_text("科目,金额\n差旅,1200\n", encoding="utf-8")
    (root / "opaque.xyz").write_bytes(b"opaque-binary-data")
    (root / "无扩展名文件").write_text("hello", encoding="utf-8")
    (root / "截图.png").write_bytes(b"not a real png")
    caps.add_root(root)
    caps.reindex(root=str(root), with_content=True, build_vectors=False)
    entries = caps.catalog_repo.list_all(str(root))
    names = {entry.name for entry in entries}
    assert {"预算.xlsx", "opaque.xyz", "无扩展名文件", "截图.png"} <= names
    assert next(entry for entry in entries if entry.name == "opaque.xyz").kind == "other"
    # 任意类型文件的语义/关键词检索都能找到
    hits = caps.search("预算", root=str(root))
    assert any(hit["name"] == "预算.xlsx" for hit in hits["results"])


def test_agent_delete_files_suggestion_moves_to_quarantine_and_undoes(make_context, tmp_path):
    """对目录索引 entry_id 的其它类型文件：工具箱动作 delete_files 只移入隔离区，可撤销恢复。"""
    from file_manager.core.schemas import ActionSuggestionDraft

    draft = ActionSuggestionDraft(kind="delete_files", entry_ids=["e1"], reason="用户要求删除")
    assert draft.kind == "delete_files"
    ctx = make_context()
    caps = ctx.capabilities
    root = tmp_path / "全文件删除"
    root.mkdir()
    target = root / "report.xlsx"
    target.write_text("a,b\n1,2\n", encoding="utf-8")
    caps.add_root(root)
    caps.reindex(root=str(root), with_content=True, build_vectors=False)
    entry = next(item for item in caps.catalog_repo.list_all(str(root)) if item.name == "report.xlsx")
    suggestion = {"kind": "delete_files", "entry_ids": [entry.id], "reason": "用户要求删除报表"}
    preview = caps.run_suggestion(suggestion, confirmed=False)
    assert preview["preview"] is True and preview["count"] == 1
    assert target.exists(), "未确认前绝不能移动文件"
    outcome = caps.run_suggestion(suggestion, confirmed=True)
    assert outcome["executed"] == 1 and not target.exists()
    quarantined = list((root / ".file_manager" / "quarantine").rglob("report.xlsx"))
    assert quarantined, "删除必须移动到隔离目录而不是永久删除"
    restored = caps.undo_cleanup(outcome["moves"])
    assert restored["restored"] == 1 and target.exists()
