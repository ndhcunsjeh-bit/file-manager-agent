from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import write_docx
from file_manager.app_context import build_context
from file_manager.config import AppPaths
from file_manager.services.settings_service import MemoryCredentialStore

SH = timezone(timedelta(hours=8), "CST")


def test_migration_creates_core_tables_and_is_idempotent(make_context, tmp_path):
    ctx = make_context()
    tables = set(ctx.db.table_names())
    assert {
        "workspace",
        "file_index",
        "task",
        "agent_message",
        "agent_step",
        "approval",
        "file_operation",
        "app_setting",
        "screenshot",
        "user_account",
        # v1.2.0 能力扩展新表
        "catalog_entry",
        "catalog_token",
        "catalog_tag",
        "doc_chunk",
        "doc_embedding",
        "image_fingerprint",
        "snapshot",
        "snapshot_item",
        "blob_object",
        "watch_folder",
        "watch_event",
        "automation_rule",
        "automation_run",
        "sync_target",
        "sync_item",
        "remote_device",
        "remote_command",
        "audit_log",
        "feedback",
        "kb_question",
        "action_suggestion",
        # v1.3.0 智能截图管理新表
        "screenshot_analysis",
        "screenshot_tag",
        "screenshot_entity",
        "screenshot_token",
        "screenshot_group",
        "screenshot_group_member",
        "screenshot_dup_source",
        "screenshot_feedback",
        "screenshot_quarantine_batch",
        "screenshot_quarantine",
    } <= tables
    assert "schema_migrations" in tables
    ctx.db.migrate()
    ctx.db.migrate()
    with ctx.db.connection() as conn:
        versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    assert versions == [1, 2, 3, 4, 5, 6]
    assert journal.casefold() == "wal"
    assert foreign_keys == 1


def test_workspace_index_task_and_settings_survive_reopen(tmp_path):
    data_root = tmp_path / "persistent_appdata"
    paths = AppPaths(
        data_dir=data_root,
        db_path=data_root / "data" / "persist.db",
        log_dir=data_root / "logs",
        quarantine_dir=data_root / "cache",
    )
    root = tmp_path / "workspace"
    root.mkdir()
    write_docx(root / "持久化样本.docx", "高等数学", ["重启后仍在。"], datetime(2026, 12, 8, 10, 0, tzinfo=SH))
    first = build_context(paths=paths, credentials=MemoryCredentialStore())
    workspace = first.workspace_service.open_workspace(root)
    first.workspace_service.scan(workspace)
    first.settings_service.save_provider_settings(
        provider_name="本地兼容服务",
        base_url="http://localhost:11434/v1",
        model_name="tool-model",
        api_key="sk-persist-secret",
    )
    task = first.task_repo.create_task(workspace.id, "持久化任务")
    first.task_repo.add_message(task.id, "assistant", "text", "可见消息")

    # 使用新的 Database/Repository 实例重新打开同一数据目录
    second = build_context(paths=paths, credentials=MemoryCredentialStore("sk-persist-secret"))
    active = second.workspace_repo.get_active()
    assert active and active.id == workspace.id
    records = second.file_repo.list_all(workspace.id)
    assert len(records) == 1 and records[0].rel_path == "持久化样本.docx"
    saved_task = second.task_repo.get(task.id)
    assert saved_task.user_command == "持久化任务"
    assert [message.content for message in second.task_repo.list_messages(task.id)] == ["持久化任务", "可见消息"]
    stored = second.settings_service.get_provider_settings()
    assert stored.base_url == "http://localhost:11434/v1"
    assert stored.model_name == "tool-model"
    assert stored.api_key_configured is True

