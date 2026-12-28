"""能力层统一门面：把检索、清理、转换、快照、监控、自动化、云同步、知识库、
远程控制、审计与系统信息接成一个可被界面和 Agent 直接调用的服务。

对外承诺（与既有安全模型一致）：
- 只读能力随时可用；写能力一律“先出计划 → 用户确认 → 执行 → 审计留痕”；
- 模型未配置时，所有依赖模型的功能都返回明确的“未配置”说明与本地兜底结果，绝不编造；
- 隐私模式开启时，出网能力被 PrivacyGuard 统一拒绝。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from file_manager.capabilities.audit import AuditLog
from file_manager.capabilities.automation import ACTION_SPECS, AutomationService, RuleDraft
from file_manager.capabilities.catalog import CatalogIndexer
from file_manager.capabilities.cloud import CloudSyncService
from file_manager.capabilities.content import CallableOcr, ContentExtractor, TesseractOcr
from file_manager.capabilities.convert import FormatConverter, engine_status
from file_manager.capabilities.disk import CleanupPlanner, DiskAnalyzer, human_size
from file_manager.capabilities.embeddings import EmbeddingService, LocalEmbedder, RemoteEmbedder
from file_manager.capabilities.images import ImageSimilarityService
from file_manager.capabilities.intel import IntelService, IntelUnavailableError
from file_manager.capabilities.knowledge import KnowledgeBase
from file_manager.capabilities.net import PrivacyGuard
from file_manager.capabilities.pdf_tools import check_many, extract_text, images_to_pdf, merge_pdfs, split_pdf
from file_manager.capabilities.remote import RemoteAccessService
from file_manager.capabilities.search import SearchService, parse_query
from file_manager.capabilities.snapshots import SnapshotStore
from file_manager.capabilities.sysinfo import (
    folder_size,
    free_space,
    installed_programs,
    open_with_default_app,
    recycle,
    reveal_in_explorer,
    system_info,
    top_processes,
)
from file_manager.capabilities.watch import DirectoryWatcher
from file_manager.config import (
    INTERNAL_DIR,
    KIND_BY_EXTENSION,
    SETTING_CATALOG_ROOTS,
    SETTING_CONVERT_OUTPUT,
    SETTING_EMBED_ENABLED,
    SETTING_EMBED_MODEL,
    SETTING_KB_SCOPE,
    SETTING_OCR_ENGINE,
    SETTING_OCR_ENABLED,
    SETTING_REMOTE_ENABLED,
    SETTING_SNAPSHOT_AUTO,
    SETTING_SNAPSHOT_KEEP,
    SETTING_SNAPSHOT_ROOT,
    SETTING_WATCH_INTERVAL,
    SNAPSHOT_KEEP_DEFAULT,
    WATCH_POLL_INTERVAL_SECONDS,
)
from file_manager.core.errors import AppError
from file_manager.core.path_guard import validate_workspace
from file_manager.services.settings_service import KeyringCredentialStore
from file_manager.storage.capability_repos import (
    AuditRepository,
    BlobRepository,
    CatalogRepository,
    ChunkRepository,
    EmbeddingRepository,
    FeedbackRepository,
    FingerprintRepository,
    KbRepository,
    RemoteRepository,
    RuleRepository,
    SnapshotRepository,
    SuggestionRepository,
    SyncRepository,
    TagRepository,
    WatchRepository,
)
from file_manager.storage.database import Database

QUARANTINE_SUBDIR = "quarantine"
ORGANIZE_DIR = "整理归档"
KIND_LABELS = {
    "document": "文档", "spreadsheet": "表格", "slides": "演示", "pdf": "PDF",
    "image": "图片", "video": "视频", "audio": "音频", "archive": "压缩包",
    "text": "文本", "code": "代码", "other": "其他",
}


class CapabilityError(AppError):
    def __init__(self, message: str, code: str = "CAPABILITY_ERROR"):
        super().__init__(code, message)


class CapabilityService:
    def __init__(
        self,
        db: Database,
        *,
        data_dir: Path,
        settings_service: Any,
        settings_repo: Any,
        workspace_repo: Any = None,
        model_adapter_factory: Callable[[Any], Any] | None = None,
        credential_stores: dict[str, Any] | None = None,
        transport: Any = None,
        ocr_reader: Callable[[Path], str] | None = None,
    ):
        self.db = db
        self.data_dir = Path(data_dir)
        self.settings_service = settings_service
        self.settings_repo = settings_repo
        self.workspace_repo = workspace_repo
        self.transport = transport
        stores = dict(credential_stores or {})

        # -- 仓储 -----------------------------------------------------------
        self.catalog_repo = CatalogRepository(db)
        self.tag_repo = TagRepository(db)
        self.chunk_repo = ChunkRepository(db)
        self.embedding_repo = EmbeddingRepository(db)
        self.fingerprint_repo = FingerprintRepository(db)
        self.blob_repo = BlobRepository(db)
        self.snapshot_repo = SnapshotRepository(db, self.blob_repo)
        self.watch_repo = WatchRepository(db)
        self.rule_repo = RuleRepository(db)
        self.sync_repo = SyncRepository(db)
        self.remote_repo = RemoteRepository(db)
        self.audit_repo = AuditRepository(db)
        self.feedback_repo = FeedbackRepository(db)
        self.kb_repo = KbRepository(db)
        self.suggestion_repo = SuggestionRepository(db)

        # -- 基础设施 -------------------------------------------------------
        self.guard = PrivacyGuard(settings_repo)
        self.audit = AuditLog(self.audit_repo, self.data_dir / "logs" / "audit.jsonl")
        self.ocr = self._build_ocr(ocr_reader)
        self.extractor = ContentExtractor(ocr=self.ocr)
        self.indexer = CatalogIndexer(self.catalog_repo, tags=self.tag_repo, extractor=self.extractor)
        self.embeddings = EmbeddingService(
            self.embedding_repo,
            remote_factory=self._build_remote_embedder,
            guard=self.guard,
            local=LocalEmbedder(),
        )
        self.searcher = SearchService(self.catalog_repo, tags=self.tag_repo, embeddings=self.embeddings, indexer=self.indexer)
        self.intel = IntelService(settings_service, guard=self.guard, adapter_factory=model_adapter_factory) if settings_service is not None else None
        self.images = ImageSimilarityService(self.catalog_repo, self.fingerprint_repo)
        self.disk = DiskAnalyzer(self.catalog_repo)
        self.converter = FormatConverter()
        self.snapshot_store = SnapshotStore(
            self.snapshot_repo, self.blob_repo,
            self._setting_path(SETTING_SNAPSHOT_ROOT, self.data_dir / "snapshots"),
            audit=self.audit,
        )
        self.watcher = DirectoryWatcher(self.watch_repo, self.data_dir / "watch_state.json")
        self.automation = AutomationService(self.rule_repo, capabilities=self, audit=self.audit)
        self.cloud = CloudSyncService(
            self.sync_repo,
            secret_provider=self._cloud_secret_get,
            secret_setter=self._cloud_secret_set,
            guard=self.guard,
            audit=self.audit,
        )
        self.cleanup = CleanupPlanner(self.quarantine_root("*"), audit=self.audit)
        self.knowledge = (
            KnowledgeBase(
                self.catalog_repo, self.chunk_repo, self.embeddings, self.searcher,
                self.intel, self.kb_repo, audit=self.audit,
            )
            if self.intel is not None
            else None
        )
        self.remote = RemoteAccessService(
            self.remote_repo, settings_repo,
            secret_store=stores.get("remote") or KeyringCredentialStore(service="file_manager.remote", username="api_secret"),
            guard=self.guard, audit=self.audit,
        )
        self._register_remote_handlers()

    # -- 小工具 -------------------------------------------------------------
    def _setting_path(self, key: str, default: Path) -> Path:
        value = self.settings_repo.get(key, None)
        return Path(str(value)).expanduser() if value else Path(default)

    def _build_ocr(self, reader: Callable[[Path], str] | None) -> Any:
        engine = str(self.settings_repo.get(SETTING_OCR_ENGINE, "auto") or "auto")
        enabled = bool(self.settings_repo.get(SETTING_OCR_ENABLED, True))
        if not enabled:
            from file_manager.capabilities.content import NullOcr

            return NullOcr()
        tesseract = TesseractOcr()
        if tesseract.available() and engine in {"auto", "tesseract"}:
            return tesseract
        if reader is not None:
            return CallableOcr(reader)
        return tesseract if tesseract.available() else CallableOcr(reader or (lambda path: ""), enabled=False)

    def _build_remote_embedder(self) -> RemoteEmbedder | None:
        if not bool(self.settings_repo.get(SETTING_EMBED_ENABLED, True)):
            return None
        if self.settings_service is None:
            return None
        config = self.settings_service.resolve_ready_config()
        model = str(self.settings_repo.get(SETTING_EMBED_MODEL, "") or "").strip() or config.model_name
        return RemoteEmbedder(
            base_url=config.base_url, api_key=config.api_key, model=model,
            guard=self.guard, transport=self.transport,
        )

    def _cloud_secret_get(self, target_id: str) -> str | None:
        store = self._cloud_store(target_id)
        return store.get()

    def _cloud_secret_set(self, target_id: str, secret: str) -> None:
        self._cloud_store(target_id).set(secret)

    def _cloud_store(self, target_id: str) -> Any:
        return KeyringCredentialStore(service="file_manager.cloud", username="target." + str(target_id))

    def quarantine_root(self, root: str | Path | None) -> Path:
        if root:
            base = Path(str(root))
            if base.exists():
                return base / INTERNAL_DIR / QUARANTINE_SUBDIR
        return self.data_dir / QUARANTINE_SUBDIR

    def model_ready(self) -> bool:
        return bool(self.intel is not None and self.intel.ready())

    def intel_status(self) -> dict[str, Any]:
        if self.intel is None:
            return {"ready": False, "reason": "未接入模型服务"}
        return self.intel.status().to_dict()

    # -- 索引与检索 ---------------------------------------------------------
    def configured_roots(self) -> list[str]:
        stored = self.settings_repo.get(SETTING_CATALOG_ROOTS, []) or []
        roots = [str(item) for item in stored if str(item).strip()]
        if self.workspace_repo is not None:
            try:
                active = self.workspace_repo.get_active()
            except Exception:
                active = None
            if active is not None and active.root_path not in roots:
                roots.insert(0, active.root_path)
        return roots

    def add_root(self, path: str | Path) -> str:
        resolved = str(validate_workspace(path, require_writable=False))
        roots = [item for item in (self.settings_repo.get(SETTING_CATALOG_ROOTS, []) or []) if item != resolved]
        roots.append(resolved)
        self.settings_repo.set(SETTING_CATALOG_ROOTS, roots)
        self.audit.record(action="catalog_root_add", target=resolved, risk="low")
        return resolved

    def remove_root(self, path: str) -> None:
        roots = [item for item in (self.settings_repo.get(SETTING_CATALOG_ROOTS, []) or []) if item != path]
        self.settings_repo.set(SETTING_CATALOG_ROOTS, roots)
        self.catalog_repo.clear(path)
        self.audit.record(action="catalog_root_remove", target=path, risk="low")

    def reindex(
        self,
        root: str | Path | None = None,
        *,
        with_content: bool = True,
        build_vectors: bool = True,
        progress: Callable[[int, str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        target = str(Path(root).expanduser().resolve()) if root else None
        roots = [target] if target else self.configured_roots()
        if not roots:
            raise CapabilityError("还没有配置任何索引目录；请先选择工作区或在“智能检索”页添加目录", "NO_ROOT")
        reports: list[dict[str, Any]] = []
        for item in roots:
            report = self.indexer.scan(
                item, with_content=with_content, progress=progress, should_stop=should_stop,
                chunk_sink=self.chunk_sink if build_vectors else None,
            )
            reports.append(report.to_dict())
        if build_vectors and self.knowledge is not None:
            try:
                vector_report = self.knowledge.build(root=target, limit=200)
            except Exception as exc:
                vector_report = {"error": type(exc).__name__ + ": " + str(exc)[:160]}
        else:
            vector_report = {"skipped": True}
        summary = {
            "roots": reports,
            "entries": self.catalog_repo.count(target),
            "vectors": vector_report,
            "embeddings": self.embeddings.status(),
        }
        self.audit.record(action="catalog_reindex", target=target or "*", detail={"entries": summary["entries"]}, risk="low")
        return summary

    def chunk_sink(self, entry_id: str, chunks: Sequence[str]) -> None:
        self.chunk_repo.replace(entry_id, list(chunks))

    def search(self, query: str, *, root: str | None = None, limit: int = 30, mode: str = "hybrid", **filters: Any) -> dict[str, Any]:
        """自然语言 + 多维筛选检索；返回可直接渲染/交给模型的字典。"""
        return self.searcher.search(query, root=root, limit=limit, mode=mode, **filters).to_dict()

    def pointer_directory(self, root: str | Path | None = None, *, prefix: str = "", depth: int = 2) -> dict[str, Any]:
        target = root or (self.configured_roots() or ["."])[0]
        return self.indexer.pointer_directory(target, rel_prefix=prefix, depth=depth)

    def catalog_stats(self, root: str | None = None) -> dict[str, Any]:
        return self.indexer.stats(root)

    def explain_query(self, query: str) -> dict[str, Any]:
        return parse_query(query).to_dict()

    def related(self, entry_id: str, limit: int = 10) -> list[dict[str, Any]]:
        return self.searcher.recommend_related(entry_id, limit=limit)

    def entry_detail(self, entry_id: str) -> dict[str, Any] | None:
        entry = self.catalog_repo.get(entry_id)
        if entry is None:
            return None
        payload = entry.to_dict()
        payload["tags"] = self.tag_repo.tags_for(entry_id)
        payload["health"] = self.extractor.health(entry.abs_path) if entry.abs_path.exists() else {"exists": False}
        payload["related"] = self.related(entry_id, limit=5)
        return payload

    # -- 空间与清理 ---------------------------------------------------------
    def disk_report(self, root: str | Path, *, top_n: int = 20) -> dict[str, Any]:
        return self.disk.analyze(root, top_n=top_n).to_dict()

    def junk_candidates(self, root: str | None = None, *, limit: int = 300) -> list[dict[str, Any]]:
        return self.disk.junk_candidates(root, limit=limit)

    def duplicate_downloads(self, root: str | None = None) -> list[dict[str, Any]]:
        return self.disk.duplicate_downloads(root)

    def duplicate_groups(self, root: str | None = None, *, limit: int = 100) -> list[dict[str, Any]]:
        return self.disk.duplicate_groups(root, limit=limit)

    def plan_cleanup(self, items: Iterable[dict[str, Any]], *, root: str | Path | None = None,
                     batch_label: str = "cleanup") -> dict[str, Any]:
        planner = CleanupPlanner(self.quarantine_root(root), audit=self.audit)
        return planner.plan(items, batch_label=batch_label)

    def apply_cleanup(self, plan: dict[str, Any], *, selected: Sequence[str] | None = None,
                      root: str | Path | None = None) -> dict[str, Any]:
        planner = CleanupPlanner(self.quarantine_root(root), audit=self.audit)
        outcome = planner.apply(plan, selected=selected)
        outcome["undo_token"] = self._store_undo("cleanup", outcome.get("moves") or [])
        return outcome

    def undo_cleanup(self, moves: Sequence[dict[str, Any]]) -> dict[str, Any]:
        return CleanupPlanner.undo(list(moves))

    def _store_undo(self, kind: str, moves: list[dict[str, Any]]) -> str:
        import json

        from file_manager.storage.capability_repos import new_id

        token = new_id("undo")
        target = self.data_dir / "undo" / (token + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"kind": kind, "moves": moves}, ensure_ascii=False), encoding="utf-8")
        return token

    def load_undo(self, token: str) -> dict[str, Any] | None:
        import json

        target = self.data_dir / "undo" / (token + ".json")
        if not target.exists():
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    # -- 图片 ---------------------------------------------------------------
    def scan_images(self, root: str | None = None, *, force: bool = False) -> dict[str, Any]:
        return self.images.scan(root, force=force)

    def similar_images(self, root: str | None = None, *, threshold: int | None = None) -> list[dict[str, Any]]:
        from file_manager.config import PHASH_SIMILAR_DISTANCE

        groups = self.images.groups(root, threshold=threshold if threshold is not None else PHASH_SIMILAR_DISTANCE)
        return [group.to_dict() for group in groups]

    # -- 转换与 PDF ---------------------------------------------------------
    def convert_engines(self) -> dict[str, Any]:
        return engine_status()

    def convert(self, sources: Sequence[str | Path], out_dir: str | Path | None, target_format: str) -> dict[str, Any]:
        first = Path(sources[0]) if sources else Path(".")
        out_root = Path(out_dir) if out_dir else self._setting_path(SETTING_CONVERT_OUTPUT, first.parent / "converted")
        report = self.converter.convert_many(sources, out_root, target_format)
        self.audit.record(
            action="format_convert", target=str(out_root),
            detail={"target": target_format, "total": len(report.results), "ok": report.ok, "failed": report.failed},
            risk="low", approved=True,
        )
        return report.to_dict()

    def pdf_health(self, paths: Sequence[str | Path]) -> dict[str, Any]:
        return check_many(paths)

    def pdf_merge(self, paths: Sequence[str | Path], output: str | Path) -> dict[str, Any]:
        report = merge_pdfs(paths, output)
        if report.ok:
            self.audit.record(action="pdf_merge", target=str(output),
                              detail={"merged": report.merged, "skipped": len(report.skipped)},
                              risk="low", approved=True)
        return report.to_dict()

    def pdf_split(self, path: str | Path, out_dir: str | Path, *, ranges: Sequence[tuple[int, int]] | None = None) -> dict[str, Any]:
        return split_pdf(path, out_dir, ranges=ranges)

    def pdf_text(self, path: str | Path) -> dict[str, Any]:
        return extract_text(path)

    def images_to_pdf(self, images: Sequence[str | Path], output: str | Path) -> dict[str, Any]:
        return images_to_pdf(images, output)

    # -- 快照与回滚 ---------------------------------------------------------
    def create_snapshot(self, root: str | Path, *, label: str = "", note: str = "", kind: str = "manual",
                        rel_paths: Sequence[str] | None = None,
                        progress: Callable[[int, str], None] | None = None) -> dict[str, Any]:
        summary = self.snapshot_store.create(root, label=label, note=note, kind=kind, rel_paths=rel_paths, progress=progress)
        keep = int(self.settings_repo.get(SETTING_SNAPSHOT_KEEP, SNAPSHOT_KEEP_DEFAULT) or SNAPSHOT_KEEP_DEFAULT)
        pruned = self.snapshot_store.enforce_retention(root, keep=keep)
        return {**summary.to_dict(), "pruned": pruned}

    def auto_snapshot(self, root: str | Path, *, reason: str) -> dict[str, Any] | None:
        if not bool(self.settings_repo.get(SETTING_SNAPSHOT_AUTO, True)):
            return None
        return self.create_snapshot(root, label="操作前自动存档", note=reason, kind="pre_action")

    def list_snapshots(self, root: str | Path | None = None) -> list[dict[str, Any]]:
        return [item.to_dict() for item in self.snapshot_store.list(root)]

    def snapshot_stats(self) -> dict[str, Any]:
        return self.snapshot_store.stats()

    def diff_snapshots(self, left: str, right: str) -> dict[str, Any]:
        return self.snapshot_store.diff(left, right)

    def diff_text(self, snapshot_id: str, rel_path: str, *, root: str | Path | None = None) -> dict[str, Any]:
        return self.snapshot_store.text_diff(snapshot_id, rel_path, current_root=root)

    def export_snapshot_file(self, snapshot_id: str, rel_path: str, destination: str | Path) -> dict[str, Any]:
        return self.snapshot_store.export_file(snapshot_id, rel_path, destination)

    def plan_restore(self, snapshot_id: str, *, rel_paths: Sequence[str] | None = None,
                     delete_extra: bool = False) -> dict[str, Any]:
        plan = self.snapshot_store.plan_restore(snapshot_id, rel_paths=rel_paths, delete_extra=delete_extra)
        return plan.to_dict()

    def apply_restore(self, snapshot_id: str, *, selected: Sequence[str] | None = None,
                      delete_extra: bool = False, root: str | Path | None = None) -> dict[str, Any]:
        plan = self.snapshot_store.plan_restore(snapshot_id, rel_paths=selected, delete_extra=delete_extra, make_guard=True)
        outcome = self.snapshot_store.apply_restore(plan, quarantine_root=self.quarantine_root(root), selected=selected)
        outcome["guard_snapshot_id"] = plan.guard_snapshot_id
        return outcome

    def find_snapshot(self, description: str, root: str | Path | None = None) -> dict[str, Any]:
        local = self.snapshot_store.find_by_description(description, root)
        if self.model_ready() and local:
            try:
                choice = self.intel.choose_snapshot(description, local)
                chosen = str(choice.get("id") or "")
                if chosen and any(item["id"] == chosen for item in local):
                    return {"mode": "model", "match": next(item for item in local if item["id"] == chosen),
                            "reason": choice.get("reason"), "confidence": choice.get("confidence"),
                            "candidates": local}
            except IntelUnavailableError:
                pass
        return {"mode": "local", "match": local[0] if local else None, "candidates": local}

    def delete_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        return self.snapshot_store.delete(snapshot_id)

    # -- 监控与自动化 -------------------------------------------------------
    def watch_add(self, path: str | Path, *, recursive: bool = True) -> dict[str, Any]:
        return self.watcher.add_folder(path, recursive=recursive)

    def watch_remove(self, folder_id: str) -> None:
        self.watcher.remove_folder(folder_id)

    def watch_folders(self) -> list[dict[str, Any]]:
        return self.watcher.folders()

    def watch_poll(self) -> dict[str, Any]:
        result = self.watcher.poll()
        runs = self.automation.handle_watch_events([event.to_dict() for event in result.events])
        payload = result.to_dict()
        payload["triggered_rules"] = [{"run_id": item.get("run_id"), "status": item.get("status"),
                                       "rule": (item.get("rule") or {}).get("name")} for item in runs]
        return payload

    def watch_start(self) -> bool:
        interval = float(self.settings_repo.get(SETTING_WATCH_INTERVAL, WATCH_POLL_INTERVAL_SECONDS) or WATCH_POLL_INTERVAL_SECONDS)
        return self.watcher.start(interval=interval, on_events=lambda events: self.automation.handle_watch_events(
            [event.to_dict() for event in events]))

    def watch_stop(self) -> None:
        self.watcher.stop()

    def watch_running(self) -> bool:
        return self.watcher.running

    def watch_events(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.watcher.recent(limit)

    def compile_rule(self, text: str, *, default_root: str | None = None) -> dict[str, Any]:
        draft: RuleDraft | None = None
        error = ""
        try:
            draft = self.automation.compile(text, default_root=default_root)
        except AppError as exc:
            error = str(exc)
        if self.model_ready():
            try:
                payload = self.intel.compile_rule(text, available_actions=self.automation.describe_actions())
                model_draft = self._draft_from_payload(payload, default_root=default_root)
                if model_draft is not None:
                    if draft is None:
                        draft = model_draft
                    else:
                        draft.warnings = list(dict.fromkeys(draft.warnings + model_draft.warnings))
                        if model_draft.confidence > draft.confidence and model_draft.action_kind in ACTION_SPECS:
                            draft = model_draft
            except (IntelUnavailableError, AppError) as exc:
                error = (error + "；模型编译失败：" + str(exc)).strip("；")
        if draft is None:
            return {"ok": False, "error": error or "无法解析该规则", "available_actions": self.automation.describe_actions()}
        return {"ok": True, "draft": draft.to_dict(), "local_error": error,
                "available_actions": self.automation.describe_actions()}

    def _draft_from_payload(self, payload: dict[str, Any], *, default_root: str | None = None) -> RuleDraft | None:
        kind = str(payload.get("action_kind") or "")
        if kind not in ACTION_SPECS:
            return None
        trigger_kind = str(payload.get("trigger_kind") or "manual")
        if trigger_kind not in {"manual", "schedule", "watch", "startup"}:
            trigger_kind = "manual"
        trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
        action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
        if default_root and "root" not in action:
            action["root"] = default_root
        spec = ACTION_SPECS[kind]
        return RuleDraft(
            name=str(payload.get("name") or kind)[:120],
            trigger_kind=trigger_kind,
            trigger=trigger,
            action_kind=kind,
            action=action,
            description=str(payload.get("description") or "")[:300],
            needs_model=bool(spec["needs_model"]),
            needs_approval=bool(not spec["auto_safe"]),
            confidence=float(payload.get("confidence") or 0.5),
            warnings=[str(item)[:160] for item in (payload.get("warnings") or [])][:5],
        )

    def create_rule(self, draft: dict[str, Any] | RuleDraft) -> dict[str, Any]:
        if isinstance(draft, dict):
            parsed = RuleDraft(
                name=str(draft.get("name") or "未命名规则"),
                trigger_kind=str(draft.get("trigger_kind") or "manual"),
                trigger=draft.get("trigger") or {},
                action_kind=str(draft.get("action_kind") or ""),
                action=draft.get("action") or {},
                description=str(draft.get("description") or ""),
                needs_model=bool(draft.get("needs_model")),
                needs_approval=bool(draft.get("needs_approval", True)),
            )
        else:
            parsed = draft
        return self.automation.create(parsed)

    def create_rule_from_text(self, text: str, *, default_root: str | None = None, enabled: bool = True) -> dict[str, Any]:
        """一句话创建规则：本地模板优先，模型可用时再校正；解析失败如实报错。"""
        compiled = self.compile_rule(text, default_root=default_root)
        if not compiled.get("ok"):
            raise CapabilityError(str(compiled.get("error") or "无法解析规则"), "RULE_UNPARSED")
        draft = dict(compiled["draft"])
        draft["description"] = text[:300]
        rule = self.create_rule(draft)
        if not enabled:
            rule = self.automation.update(str(rule.get("id")), enabled=False) or rule
        return rule

    def list_rules(self) -> list[dict[str, Any]]:
        return self.automation.list()

    def delete_rule(self, rule_id: str) -> None:
        self.automation.delete(rule_id)

    def toggle_rule(self, rule_id: str, enabled: bool) -> dict[str, Any] | None:
        return self.automation.update(rule_id, enabled=enabled)

    def run_rule(self, rule_id: str, *, approved: bool = False) -> dict[str, Any]:
        return self.automation.run(rule_id, trigger_context={"trigger": "manual"}, approved=approved)

    def automation_tick(self) -> list[dict[str, Any]]:
        return self.automation.tick()

    def automation_runs(self, rule_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return self.automation.runs(rule_id, limit=limit)

    def action_catalog(self) -> list[dict[str, Any]]:
        return self.automation.describe_actions()

    # -- 云同步 -------------------------------------------------------------
    def cloud_targets(self) -> list[dict[str, Any]]:
        return self.cloud.targets()

    def cloud_add_target(self, *, provider: str, label: str, config: dict[str, Any], local_root: str,
                         remote_root: str = "", secret: str | None = None) -> dict[str, Any]:
        return self.cloud.add_target(provider=provider, label=label, config=config,
                                     local_root=local_root, remote_root=remote_root, secret=secret)

    def cloud_remove_target(self, target_id: str) -> None:
        self.cloud.remove_target(target_id)

    def cloud_test(self, target_id: str) -> dict[str, Any]:
        return self.cloud.test_target(target_id)

    def cloud_plan(self, target_id: str) -> dict[str, Any]:
        return self.cloud.plan(target_id)

    def cloud_sync(self, target_id: str, *, selected: Sequence[str] | None = None) -> dict[str, Any]:
        return self.cloud.run(target_id, selected=selected).to_dict()

    def cloud_status(self, target_id: str) -> dict[str, Any]:
        return self.cloud.status(target_id)

    # -- 远程访问 -----------------------------------------------------------
    def _register_remote_handlers(self) -> None:
        self.remote.register_handler("search", lambda payload: self.search(
            str(payload.get("query") or ""), root=payload.get("root"), limit=int(payload.get("limit") or 20)))
        self.remote.register_handler("status", lambda payload: self.overview())
        self.remote.register_handler("reindex", lambda payload: self.reindex(payload.get("root")))
        self.remote.register_handler("disk_report", lambda payload: self.disk_report(payload.get("root") or "."))
        self.remote.register_handler("snapshot", lambda payload: self.create_snapshot(
            payload.get("root") or ".", label=str(payload.get("label") or "远程快照"), kind="remote"))
        self.remote.register_handler("kb_ask", lambda payload: self.kb_ask(str(payload.get("question") or "")))
        self.remote.register_handler("run_rule", lambda payload: self.run_rule(str(payload.get("rule_id") or "")))
        self.remote.register_handler("cleanup_plan", lambda payload: {
            "junk": self.junk_candidates(payload.get("root")),
            "duplicates": self.duplicate_groups(payload.get("root"), limit=20),
        })

    def remote_status(self) -> dict[str, Any]:
        return self.remote.status().to_dict()

    def remote_set_config(self, **kwargs: Any) -> dict[str, Any]:
        return self.remote.set_config(**kwargs)

    def remote_pair(self, device_name: str, pairing_secret: str) -> dict[str, Any]:
        return self.remote.pair(device_name, pairing_secret)

    def remote_pairing_secret(self, *, rotate: bool = False) -> str:
        return self.remote.pairing_secret(rotate=rotate)

    def remote_start(self) -> dict[str, Any]:
        if bool(self.settings_repo.get(SETTING_REMOTE_ENABLED, False)):
            return self.remote.start()
        return {"ok": False, "error": "远程访问未开启；请先在设置中打开"}

    def remote_stop(self) -> None:
        self.remote.stop()

    def remote_pending(self) -> list[dict[str, Any]]:
        return self.remote.pending()

    def remote_approve(self, command_id: str) -> dict[str, Any]:
        return self.remote.process_one(command_id)

    # -- 知识库 -------------------------------------------------------------
    def kb_status(self) -> dict[str, Any]:
        if self.knowledge is None:
            return {"ready": False, "reason": "知识库未启用"}
        return self.knowledge.status()

    def kb_build(self, root: str | None = None, *, limit: int = 300,
                 progress: Callable[[int, str], None] | None = None) -> dict[str, Any]:
        if self.knowledge is None:
            raise CapabilityError("知识库未启用", "KB_DISABLED")
        return self.knowledge.build(root=root, limit=limit, progress=progress).to_dict()

    def kb_ask(self, question: str, *, root: str | None = None) -> dict[str, Any]:
        if self.knowledge is None:
            raise CapabilityError("知识库未启用", "KB_DISABLED")
        scope = root or str(self.settings_repo.get(SETTING_KB_SCOPE, "") or "") or None
        return self.knowledge.ask(question, root=scope).to_dict()

    def kb_history(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.kb_repo.list(limit=limit)

    def weekly_report(self, root: str | None = None) -> dict[str, Any]:
        if self.knowledge is None:
            return {"ok": False, "error": "知识库未启用"}
        return self.knowledge.weekly_report(root=root)

    # -- 标签与自学习 -------------------------------------------------------
    def auto_tag(self, entry_ids: Sequence[str] | None = None, *, root: str | None = None, limit: int = 40) -> dict[str, Any]:
        entries = (
            self.catalog_repo.get_many(list(entry_ids))
            if entry_ids
            else self.catalog_repo.query(root_path=root, limit=limit)
        )
        if not entries:
            return {"ok": False, "error": "没有可打标签的文件", "tagged": 0}
        if not self.model_ready():
            return {
                "ok": False,
                "mode": "heuristic",
                "reason": "智能标签需要模型 API；未配置时可用下面的规则标签",
                "tagged": 0,
                "heuristic": self.heuristic_tags([entry.id for entry in entries]),
            }
        payload = self.intel.auto_tags(
            [
                {"id": entry.id, "name": entry.name, "kind": entry.kind,
                 "rel_path": entry.rel_path, "excerpt": entry.excerpt}
                for entry in entries
            ]
        )
        tagged = 0
        for item in payload.get("items") or []:
            entry_id = str(item.get("id") or "")
            tags = [tag for tag in (item.get("tags") or []) if tag]
            if not entry_id or not tags:
                continue
            boost = self.feedback_repo.score("tag", entry_id)
            confidence = float(item.get("confidence") or 0.6) + max(min(boost * 0.05, 0.2), -0.2)
            self.tag_repo.set_tags(entry_id, tags, source="model", confidence=round(confidence, 3))
            self._retokenize_tags(entry_id)
            tagged += 1
        self.audit.record(action="auto_tag", target=root or "*", detail={"tagged": tagged}, risk="low", approved=True)
        return {"ok": True, "mode": "model", "tagged": tagged, "global_tags": payload.get("global_tags") or [],
                "items": payload.get("items") or []}

    def heuristic_tags(self, entry_ids: Sequence[str]) -> dict[str, list[str]]:
        """离线兜底：按类型、目录、年份、文件名关键词生成规则标签。"""
        out: dict[str, list[str]] = {}
        for entry_id in entry_ids:
            entry = self.catalog_repo.get(entry_id)
            if entry is None:
                continue
            tags = [KIND_LABELS.get(entry.kind, entry.kind)]
            if entry.year:
                tags.append(str(entry.year) + "年")
            parent = Path(entry.rel_path).parent.name
            if parent and parent not in {".", ""}:
                tags.append(parent[:20])
            for flag in entry.flags:
                if flag in {"temp", "cache", "corrupt", "encrypted", "duplicate", "duplicate_download"}:
                    tags.append({"temp": "临时文件", "cache": "缓存", "corrupt": "疑似损坏",
                                 "encrypted": "加密文件", "duplicate": "重复文件",
                                 "duplicate_download": "重复下载"}[flag])
            cleaned = list(dict.fromkeys(tags))[:8]
            self.tag_repo.set_tags(entry_id, cleaned, source="rule", confidence=0.4)
            self._retokenize_tags(entry_id)
            out[entry_id] = cleaned
        return out

    def _retokenize_tags(self, entry_id: str) -> None:
        entry = self.catalog_repo.get(entry_id)
        if entry is None:
            return
        names = [item["tag"] for item in self.tag_repo.tags_for(entry_id)]
        from file_manager.capabilities.tokenize import tokenize
        from collections import Counter

        existing: dict[str, dict[str, int]] = {}
        with self.catalog_repo.db.connection() as conn:
            rows = conn.execute(
                "SELECT field, token, tf FROM catalog_token WHERE entry_id = ? AND field <> 'tag'", (entry_id,)
            ).fetchall()
        for row in rows:
            existing.setdefault(row["field"], {})[row["token"]] = int(row["tf"])
        if names:
            existing["tag"] = dict(Counter(tokenize(" ".join(names))))
        self.catalog_repo.replace_tokens(entry_id, existing)
        del entry

    def set_tags(self, entry_id: str, tags: Sequence[str]) -> list[str]:
        cleaned = self.tag_repo.set_tags(entry_id, tags, source="manual", confidence=1.0)
        self._retokenize_tags(entry_id)
        self.audit.record(action="tag_set", target=entry_id, detail={"tags": cleaned}, risk="low", approved=True)
        return cleaned

    def tag_facets(self) -> list[dict[str, Any]]:
        return [{"tag": tag, "count": count} for tag, count in self.tag_repo.popular()]

    def feedback(self, kind: str, subject: str, *, accepted: bool, note: str = "") -> None:
        """自学习：记录采纳/纠正，用于调整标签置信度与后续建议排序。"""
        self.feedback_repo.record(kind=kind, subject=subject, accepted=accepted, note=note)
        if kind == "tag" and not accepted:
            entry_id, _, tag = subject.partition(":")
            if tag:
                self.tag_repo.remove(entry_id, tag)
                self._retokenize_tags(entry_id)

    def learning_summary(self) -> dict[str, Any]:
        return {
            "tags": self.feedback_repo.top("tag"),
            "rules": self.feedback_repo.top("rule"),
            "search": self.feedback_repo.top("search"),
        }

    # -- 关键信息提取 -------------------------------------------------------
    def extract_key_info(self, entry_id: str, *, doc_kind: str = "通用") -> dict[str, Any]:
        entry = self.catalog_repo.get(entry_id)
        if entry is None:
            raise CapabilityError("文件不在索引中：" + entry_id, "ENTRY_MISSING")
        if not self.model_ready():
            from file_manager.capabilities.content import heuristic_entities

            fallback = heuristic_entities(entry.excerpt or "")
            return {
                "ok": False,
                "mode": "heuristic",
                "reason": "关键信息提取需要模型 API；未配置时只给出本地正则抽取结果",
                "source": {"id": entry.id, "name": entry.name, "rel_path": entry.rel_path},
                "entities": fallback,
            }
        payload = self.intel.extract_key_info(
            {"id": entry.id, "name": entry.name, "rel_path": entry.rel_path, "excerpt": entry.excerpt},
            doc_kind=doc_kind,
        )
        tags = [tag for tag in (payload.get("tags") or []) if tag]
        if tags:
            self.tag_repo.set_tags(entry.id, tags, source="model", confidence=float(payload.get("confidence") or 0.6))
            self._retokenize_tags(entry.id)
        self.audit.record(action="extract_key_info", target=entry.rel_path,
                          detail={"doc_kind": payload.get("doc_kind")}, risk="low")
        return {"ok": True, "mode": "model", **payload}

    # -- 审计与系统 ---------------------------------------------------------
    def audit_query(self, **filters: Any) -> list[dict[str, Any]]:
        return self.audit.query(**filters)

    def audit_summary(self) -> dict[str, Any]:
        return self.audit.summarize().to_dict()

    def audit_export(self, destination: str | Path, *, fmt: str = "json", **filters: Any) -> dict[str, Any]:
        return self.audit.export(destination, fmt=fmt, **filters)

    def audit_verify(self) -> dict[str, Any]:
        return self.audit.verify_ledger()

    def system_info(self) -> dict[str, Any]:
        return system_info()

    def installed_programs(self, *, limit: int = 200) -> list[dict[str, Any]]:
        return installed_programs(limit=limit)

    def top_processes(self, *, limit: int = 15) -> list[dict[str, Any]]:
        return top_processes(limit=limit)

    def recycle(self, paths: Sequence[str | Path], *, confirmed: bool = False) -> dict[str, Any]:
        if not confirmed:
            raise CapabilityError("送入回收站需要显式确认（confirmed=True）", "CONFIRM_REQUIRED")
        outcome = recycle(paths)
        self.audit.record(action="recycle", target=", ".join(str(item) for item in paths)[:400],
                          detail={"recycled": len(outcome.get("recycled") or [])}, risk="high", approved=True)
        return outcome

    def reveal(self, path: str | Path) -> bool:
        return reveal_in_explorer(path)

    def open_file(self, path: str | Path) -> bool:
        return open_with_default_app(path)

    def folder_size(self, path: str | Path) -> int:
        return folder_size(path)

    def free_space(self, path: str | Path) -> dict[str, Any]:
        return free_space(path)

    # -- 自动化动作执行 -----------------------------------------------------
    def resolve_action_params(self, kind: str, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        resolved = dict(params or {})
        if "root" not in resolved or not resolved.get("root"):
            resolved["root"] = self._default_root()
        known = resolved.pop("known_folder", None)
        if known:
            from file_manager.capabilities.automation import resolve_known_folder

            resolved["root"] = resolve_known_folder(str(known)) or resolved.get("root")
        for event in (context or {}).get("events") or []:
            path = event.get("path")
            if path:
                resolved.setdefault("paths", []).append(path)
        return resolved

    def _default_root(self) -> str:
        roots = self.configured_roots()
        return roots[0] if roots else str(Path.home())

    def run_action(self, kind: str, params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
        context = context or {}
        if kind == "reindex":
            report = self.reindex(params.get("root"))
            return {"ok": True, "summary": "索引已更新，共 " + str(report.get("entries")) + " 条目录记录", "result": report}
        if kind == "create_snapshot":
            summary = self.create_snapshot(params.get("root") or self._default_root(),
                                           label=str(params.get("label") or "自动快照"), kind="auto")
            return {"ok": True, "summary": "已创建快照，包含 " + str(summary.get("file_count")) + " 个文件", "result": summary}
        if kind == "organize_by_type":
            outcome = self.organize_by_type(params.get("root") or self._default_root(),
                                            dry_run=bool(params.get("dry_run", False)))
            return {"ok": True, "summary": outcome.get("summary") or "", "result": outcome}
        if kind == "quarantine_duplicates":
            outcome = self.quarantine_duplicates(params.get("root") or self._default_root(),
                                                 dry_run=bool(params.get("dry_run", False)))
            return {"ok": True, "summary": outcome.get("summary") or "", "result": outcome}
        if kind == "cleanup_junk":
            items = self.junk_candidates(params.get("root"), limit=500)
            flags = set(params.get("flags") or [])
            if flags:
                items = [item for item in items if flags & set(item.get("flags") or [])]
            plan = self.plan_cleanup(items, root=params.get("root"), batch_label="auto_cleanup")
            if params.get("dry_run", True):
                return {"ok": True, "summary": "已生成清理计划：" + str(plan.get("planned")) + " 项，可回收 " + str(plan.get("reclaimable_text")),
                        "result": plan, "needs_approval": True}
            outcome = self.apply_cleanup(plan, root=params.get("root"))
            return {"ok": True, "summary": "已清理 " + str(outcome.get("executed")) + " 项到隔离目录", "result": outcome}
        if kind == "convert":
            root = Path(params.get("root") or self._default_root())
            extensions = [str(item).lstrip(".").lower() for item in (params.get("extensions") or ["docx", "pptx", "xlsx"])]
            sources = [path for path in sorted(root.rglob("*")) if path.is_file() and path.suffix.lstrip(".").lower() in extensions]
            target = str(params.get("target") or "pdf")
            report = self.convert([str(item) for item in sources[:200]], params.get("out_dir"), target)
            return {"ok": report.get("failed", 0) == 0,
                    "summary": "转换完成：成功 " + str(report.get("ok")) + " 个，失败 " + str(report.get("failed")) + " 个",
                    "result": report}
        if kind == "cloud_sync":
            report = self.cloud_sync(str(params.get("target_id") or ""))
            return {"ok": report.get("failed", 0) == 0,
                    "summary": "云同步完成：上传 " + str(report.get("uploaded")) + "，跳过 " + str(report.get("skipped")) + "，失败 " + str(report.get("failed")),
                    "result": report}
        if kind == "auto_tag":
            outcome = self.auto_tag(root=params.get("root"), limit=int(params.get("limit") or 40))
            return {"ok": bool(outcome.get("ok")), "summary": "已为 " + str(outcome.get("tagged")) + " 个文件打标签", "result": outcome}
        if kind == "extract_key_info":
            entries = self.catalog_repo.query(root_path=params.get("root"), limit=int(params.get("limit") or 20))
            results = [self.extract_key_info(entry.id) for entry in entries]
            return {"ok": True, "summary": "已提取 " + str(len(results)) + " 个文件的关键信息", "result": results}
        if kind == "weekly_report":
            report = self.weekly_report(params.get("root"))
            return {"ok": bool(report.get("ok")), "summary": "周报已生成" if report.get("ok") else "模型未配置，仅输出统计事实", "result": report}
        if kind == "agent_task":
            handler = context.get("agent_task_handler")
            if handler is None:
                return {"ok": False, "error": "整理 Agent 未接入，无法自动发起任务"}
            task = handler(str(params.get("prompt") or ""))
            return {"ok": True, "summary": "已发起整理任务，请在“整理”页查看计划并确认", "result": task}
        if kind == "notify":
            return {"ok": True, "summary": str(params.get("message") or "提醒"), "result": {"message": params.get("message")}}
        return {"ok": False, "error": "未实现的动作：" + kind}

    def organize_by_type(self, root: str | Path, *, dry_run: bool = True) -> dict[str, Any]:
        """按文件类型整理到 <root>/整理归档/<类型>/；同名不覆盖，自动追加编号。"""
        base = Path(root).expanduser()
        if not base.exists():
            return {"ok": False, "error": "目录不存在：" + str(base)}
        destination_root = base / ORGANIZE_DIR
        actions: list[dict[str, Any]] = []
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(base).as_posix()
            except ValueError:
                continue
            if rel.startswith(ORGANIZE_DIR + "/") or rel.startswith(INTERNAL_DIR + "/"):
                continue
            extension = path.suffix.lstrip(".").lower()
            if extension not in KIND_BY_EXTENSION:
                continue
            kind = KIND_BY_EXTENSION[extension]
            target_dir = destination_root / KIND_LABELS.get(kind, kind)
            target = target_dir / path.name
            counter = 1
            while target.exists() or any(action["target"] == str(target) for action in actions):
                target = target_dir / (path.stem + " (" + str(counter) + ")" + path.suffix)
                counter += 1
            actions.append({"source": str(path), "target": str(target), "kind": kind,
                            "size_bytes": path.stat().st_size, "rel_path": rel})
        summary = ("计划整理 " + str(len(actions)) + " 个文件" if dry_run else "已整理 " + str(len(actions)) + " 个文件")
        if dry_run:
            return {"ok": True, "dry_run": True, "summary": summary + "（试运行，未改动文件）", "actions": actions[:200],
                    "total": len(actions)}
        executed = 0
        failed: list[dict[str, Any]] = []
        snapshot = self.auto_snapshot(base, reason="按类型整理前自动存档")
        for action in actions:
            source = Path(action["source"])
            target = Path(action["target"])
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
                executed += 1
            except OSError as exc:
                action["error"] = type(exc).__name__
                failed.append(action)
        self.audit.record(action="organize_by_type", target=str(base),
                          detail={"executed": executed, "failed": len(failed),
                                  "snapshot": (snapshot or {}).get("id")}, risk="high", approved=True)
        return {"ok": not failed, "dry_run": False, "summary": "已整理 " + str(executed) + " 个文件，失败 " + str(len(failed)) + " 个",
                "executed": executed, "failed": failed, "snapshot_id": (snapshot or {}).get("id"),
                "destination": str(destination_root)}

    def quarantine_duplicates(self, root: str | Path, *, dry_run: bool = True) -> dict[str, Any]:
        """只处理 SHA-256 完全相同的副本；保留“已归档 → mtime 更新 → 路径字典序”最优的一份。"""
        base = Path(root).expanduser()
        groups = self.duplicate_groups(str(base) if base.exists() else None)
        actions: list[dict[str, Any]] = []
        reclaimable = 0
        for group in groups:
            files = group.get("files") or []
            keep = group.get("keep") or (files[0] if files else None)
            if keep is None:
                continue
            for item in files:
                if item["id"] == keep["id"]:
                    continue
                actions.append({"entry_id": item["id"], "root_path": item["root_path"], "rel_path": item["rel_path"],
                                "abs_path": str(Path(item["root_path"]) / item["rel_path"]),
                                "size_bytes": item["size_bytes"], "sha256": item["sha256"],
                                "keep_rel_path": keep["rel_path"], "flags": ["duplicate"],
                                "reason": "与 " + keep["rel_path"] + " 内容完全相同（SHA-256 一致）"})
                reclaimable += int(item["size_bytes"])
        if dry_run:
            return {"ok": True, "dry_run": True, "groups": len(groups),
                    "summary": "发现 " + str(len(groups)) + " 组完全重复，计划隔离 " + str(len(actions)) + " 个副本，可回收 " + human_size(reclaimable),
                    "actions": actions[:200], "reclaimable_bytes": reclaimable}
        plan = self.plan_cleanup(actions, root=base, batch_label="dedup")
        outcome = self.apply_cleanup(plan, root=base)
        return {"ok": True, "dry_run": False, "groups": len(groups),
                "summary": "已隔离 " + str(outcome.get("executed")) + " 个重复副本到隔离目录",
                "executed": outcome.get("executed"), "moves": outcome.get("moves"),
                "undo_token": outcome.get("undo_token"), "reclaimable_bytes": reclaimable}

    # -- 巡检与总览 ---------------------------------------------------------
    def overview(self) -> dict[str, Any]:
        roots = self.configured_roots()
        primary = roots[0] if roots else None
        facets = self.catalog_repo.facet_counts(primary)
        return {
            "roots": roots,
            "entries": self.catalog_repo.count(primary),
            "kinds": facets.get("kind"),
            "flags": facets.get("flag"),
            "duplicate_groups": len(self.catalog_repo.duplicate_groups(primary)),
            "tags": [{"tag": tag, "count": count} for tag, count in self.tag_repo.popular(20)],
            "snapshots": len(self.snapshot_repo.list(primary, limit=200)),
            "watch_folders": len(self.watcher.folders()),
            "rules": len(self.rule_repo.list()),
            "cloud_targets": len(self.sync_repo.list_targets()),
            "audit_entries": self.audit_repo.count(),
            "kb": {"chunks": self.chunk_repo.count(), "embeddings": self.embedding_repo.count()},
            "model": self.intel_status(),
            "privacy": self.guard.describe(),
            "remote": self.remote.status().to_dict(),
        }

    def inspection(self, root: str | None = None) -> dict[str, Any]:
        """主动巡检：给出“现在值得处理什么”的清单（只读，不改文件）。"""
        facets = self.catalog_repo.facet_counts(root)
        flags = facets.get("flag") or {}
        duplicates = self.catalog_repo.duplicate_groups(root, limit=50)
        junk = self.junk_candidates(root, limit=50)
        large = self.catalog_repo.query(root_path=root, min_size=100 * 1024 * 1024, limit=20, order_by="size_bytes DESC")
        suggestions: list[dict[str, Any]] = []
        if duplicates:
            wasted = sum(group.get("wasted_bytes") or 0 for group in duplicates)
            suggestions.append({
                "kind": "quarantine_duplicates", "title": "存在 " + str(len(duplicates)) + " 组完全重复文件",
                "detail": "可回收约 " + human_size(wasted) + "；保留策略为“已归档 → mtime 更新 → 路径字典序”",
                "risk": "medium", "count": len(duplicates),
            })
        if junk:
            suggestions.append({
                "kind": "cleanup_junk", "title": "发现 " + str(len(junk)) + " 个临时/缓存/损坏文件",
                "detail": "清理会移动到隔离目录，可随时撤销", "risk": "low", "count": len(junk),
            })
        if large:
            suggestions.append({
                "kind": "review_large_files", "title": "有 " + str(len(large)) + " 个超过 100MB 的大文件",
                "detail": "最大的是 " + Path(large[0].rel_path).name + "（" + human_size(large[0].size_bytes) + "）",
                "risk": "low", "count": len(large),
            })
        downloads = [item for item in (flags.items() if isinstance(flags, dict) else []) if item[0] == "duplicate_download"]
        if downloads:
            suggestions.append({
                "kind": "duplicate_downloads", "title": "下载目录里有 " + str(downloads[0][1]) + " 个重复下载副本",
                "detail": "名字带 (1)、副本 的文件通常是重复下载", "risk": "low", "count": downloads[0][1],
            })
        if not self.watcher.folders():
            suggestions.append({"kind": "enable_watch", "title": "还没有开启目录监控",
                                "detail": "监控下载/桌面后，新文件可以自动按规则整理", "risk": "low", "count": 0})
        if not self.rule_repo.list():
            suggestions.append({"kind": "create_rule", "title": "还没有自动化规则",
                                "detail": "可以用一句话创建，例如“每天 20:00 整理下载文件夹”", "risk": "low", "count": 0})
        if self.model_ready() and self.chunk_repo.count() == 0:
            suggestions.append({"kind": "build_kb", "title": "知识库还没有建立",
                                "detail": "建立后可以对文件内容直接提问，并生成周报", "risk": "low", "count": 0})
        return {"root": root, "suggestions": suggestions, "facets": facets,
                "duplicates": len(duplicates), "junk": len(junk), "large": len(large)}

    # -- 生命周期 -----------------------------------------------------------
    def shutdown(self) -> None:
        try:
            self.watcher.stop()
        except Exception:
            pass
        try:
            self.remote.stop()
        except Exception:
            pass

    def privacy_mode(self) -> bool:
        return self.guard.enabled

    def set_privacy_mode(self, enabled: bool) -> dict[str, Any]:
        self.guard.set_enabled(bool(enabled))
        if enabled:
            self.remote_stop()
        self.audit.record(action="privacy_mode", target=str(bool(enabled)), risk="medium", approved=True)
        return {"privacy": self.guard.describe(), "intel": self.intel_status()}


    # -- 模型建议动作的执行 -------------------------------------------------
    def run_suggestion(self, suggestion: dict[str, Any], *, confirmed: bool = False) -> dict[str, Any]:
        """执行模型在计划里提出的“工具箱动作建议”。

        所有会改动文件的动作都必须 confirmed=True（界面上由用户点确认）；
        未确认时只返回预览计划，不触碰任何文件。
        """
        kind = str(suggestion.get("kind") or "")
        params = dict(suggestion.get("params") or {})
        entry_ids = [str(item) for item in (suggestion.get("entry_ids") or [])]
        root = params.get("root") or (self.configured_roots() or [None])[0]
        preview_only = not confirmed
        if kind == "convert_format":
            paths = [str(self.catalog_repo.get(entry_id).abs_path) for entry_id in entry_ids if self.catalog_repo.get(entry_id)]
            paths += [str(item) for item in (params.get("paths") or []) if item]
            if not paths:
                return {"ok": False, "error": "没有可转换的文件"}
            if preview_only:
                return {"ok": True, "preview": True,
                        "plan": [self.converter.plan(item, str(params.get("target") or "pdf")) for item in paths[:20]],
                        "sources": paths[:50]}
            return self.convert(paths[:200], params.get("out_dir"), str(params.get("target") or "pdf"))
        if kind == "merge_pdf":
            paths = [str(item) for item in (params.get("paths") or [])]
            paths += [str(self.catalog_repo.get(entry_id).abs_path) for entry_id in entry_ids if self.catalog_repo.get(entry_id)]
            output = params.get("output")
            if not output:
                base = Path(paths[0]).parent if paths else Path(root or ".")
                output = str(base / "merged.pdf")
            if preview_only:
                return {"ok": True, "preview": True, "health": check_many(paths), "output": output}
            return self.pdf_merge(paths, output)
        if kind == "split_pdf":
            source = params.get("path") or (str(self.catalog_repo.get(entry_ids[0]).abs_path) if entry_ids and self.catalog_repo.get(entry_ids[0]) else None)
            if not source:
                return {"ok": False, "error": "没有指定要拆分的 PDF"}
            out_dir = params.get("out_dir") or str(Path(source).parent / "split")
            if preview_only:
                return {"ok": True, "preview": True, "health": check_many([source]), "out_dir": out_dir}
            return self.pdf_split(source, out_dir)
        if kind == "create_snapshot":
            if preview_only:
                usage = self.disk_report(root or ".", top_n=1)
                return {"ok": True, "preview": True, "root": root,
                        "file_count": usage.get("file_count"), "total_bytes": usage.get("total_bytes")}
            return self.create_snapshot(root or ".", label=str(params.get("label") or "快照"), note=str(suggestion.get("reason") or ""))
        if kind == "restore_snapshot":
            snapshot_id = str(params.get("snapshot_id") or "")
            if not snapshot_id:
                return {"ok": False, "error": "没有指定快照"}
            plan = self.plan_restore(snapshot_id)
            if preview_only:
                return {"ok": True, "preview": True, "plan": plan}
            return self.apply_restore(snapshot_id, root=root)
        if kind == "cleanup_junk":
            items = self.junk_candidates(root, limit=500)
            flags = set(params.get("flags") or [])
            if flags:
                items = [item for item in items if flags & set(item.get("flags") or [])]
            plan = self.plan_cleanup(items, root=root, batch_label="suggestion")
            if preview_only:
                return {"ok": True, "preview": True, "plan": plan}
            return self.apply_cleanup(plan, root=root)
        if kind == "delete_files":
            # 目录索引（任意扩展名）文件的删除：与受支持文件一样只移动到隔离区，可恢复。
            targets = self.catalog_repo.get_many(entry_ids)
            if not targets:
                return {"ok": False, "error": "没有指定要删除的文件（entry_ids 为空或条目已不在索引中）"}
            items = [
                {
                    "entry_id": entry.id,
                    "root_path": entry.root_path,
                    "rel_path": entry.rel_path,
                    "abs_path": str(entry.abs_path),
                    "size_bytes": entry.size_bytes,
                    "flags": ["user_delete"],
                    "risk": "high",
                    "reason": str(suggestion.get("reason") or "用户要求删除"),
                }
                for entry in targets
            ]
            target_root = root or targets[0].root_path
            plan = self.plan_cleanup(items, root=target_root, batch_label="agent_delete")
            if preview_only:
                return {"ok": True, "preview": True, "plan": plan, "count": plan.get("planned"),
                        "reclaimable_text": plan.get("reclaimable_text")}
            outcome = self.apply_cleanup(plan, root=target_root)
            outcome["ok"] = not outcome.get("failed")
            return outcome
        if kind == "dedupe_similar_images":
            groups = self.similar_images(root, threshold=int(params.get("threshold") or 8))
            items = []
            for group in groups:
                for item in group.get("files") or []:
                    if item.get("entry_id") == group.get("keep_id"):
                        continue
                    entry = self.catalog_repo.get(str(item.get("entry_id")))
                    if entry is None:
                        continue
                    items.append({"entry_id": entry.id, "root_path": entry.root_path, "rel_path": entry.rel_path,
                                  "abs_path": str(entry.abs_path), "size_bytes": entry.size_bytes,
                                  "flags": ["similar_image"], "risk": "medium",
                                  "reason": "与 " + str(group.get("keep_id")) + " 视觉相似（感知哈希距离 " + str(group.get("distance")) + "）"})
            plan = self.plan_cleanup(items, root=root, batch_label="similar_images")
            if preview_only:
                return {"ok": True, "preview": True, "groups": len(groups), "plan": plan}
            return self.apply_cleanup(plan, root=root)
        if kind == "organize_by_type":
            return self.organize_by_type(root or ".", dry_run=preview_only)
        if kind == "quarantine_duplicates":
            return self.quarantine_duplicates(root or ".", dry_run=preview_only)
        if kind == "apply_tags":
            return self.auto_tag(entry_ids or None, root=root, limit=int(params.get("limit") or 40))
        if kind == "extract_key_info":
            targets = entry_ids or [item.id for item in self.catalog_repo.query(root_path=root, limit=int(params.get("limit") or 10))]
            if preview_only:
                return {"ok": True, "preview": True, "targets": targets[:20], "model_ready": self.model_ready()}
            return {"ok": True, "results": [self.extract_key_info(item) for item in targets[:20]]}
        if kind == "cloud_sync":
            target_id = str(params.get("target_id") or "")
            targets = self.cloud_targets()
            if not target_id and targets:
                target_id = str(targets[0].get("id"))
            if not target_id:
                return {"ok": False, "error": "还没有配置同步目标；请在“工具箱 → 云同步”里添加"}
            if preview_only:
                return {"ok": True, "preview": True, "plan": self.cloud_plan(target_id)}
            return self.cloud_sync(target_id)
        if kind == "build_knowledge_base":
            if preview_only:
                return {"ok": True, "preview": True, "status": self.kb_status()}
            return self.kb_build(root, limit=int(params.get("limit") or 300))
        if kind == "create_rule":
            text = str(params.get("text") or suggestion.get("reason") or "")
            if preview_only:
                return self.compile_rule(text, default_root=root)
            return self.create_rule_from_text(text, default_root=root)
        if kind == "watch_folder":
            path = str(params.get("path") or root or "")
            if not path:
                return {"ok": False, "error": "没有指定要监控的目录"}
            if preview_only:
                return {"ok": True, "preview": True, "path": path}
            return self.watch_add(path)
        return {"ok": False, "error": "未知动作：" + kind}

    def suggestion_labels(self) -> dict[str, str]:
        return {
            "convert_format": "批量格式转换",
            "merge_pdf": "合并 PDF",
            "split_pdf": "拆分 PDF",
            "create_snapshot": "创建版本快照",
            "restore_snapshot": "回滚到快照",
            "cleanup_junk": "清理临时/损坏文件",
            "dedupe_similar_images": "隔离相似图片",
            "organize_by_type": "按类型归档",
            "quarantine_duplicates": "隔离完全重复文件",
            "apply_tags": "智能打标签",
            "delete_files": "删除文件到隔离区（可恢复）",
            "cloud_sync": "同步到云端",
            "extract_key_info": "提取关键信息",
            "build_knowledge_base": "建立知识库",
            "create_rule": "创建自动化规则",
            "watch_folder": "添加监控目录",
        }
