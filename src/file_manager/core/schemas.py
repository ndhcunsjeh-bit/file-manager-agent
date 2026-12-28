from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Extension = Literal["pdf", "pptx", "docx"]
TimePreset = Literal["last_week", "all"]
FileScope = Literal["all", "unarchived", "archived"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetWorkspaceOverviewArgs(StrictModel):
    pass


class ListCoursesArgs(StrictModel):
    pass


class SearchFilesArgs(StrictModel):
    time_preset: TimePreset = "all"
    start_time: datetime | None = None
    end_time: datetime | None = None
    extensions: list[Extension] | None = None
    scope: FileScope = "all"
    cursor: str | None = None
    limit: Annotated[int, Field(ge=1, le=20)] = 20

    @model_validator(mode="after")
    def validate_time_range(self) -> "SearchFilesArgs":
        has_start = self.start_time is not None
        has_end = self.end_time is not None
        if has_start != has_end:
            raise ValueError("start_time 与 end_time 必须同时提供")
        if has_start:
            if self.time_preset != "all":
                raise ValueError("time_preset 与自定义起止时间不能同时使用")
            assert self.start_time is not None and self.end_time is not None
            if self.start_time.tzinfo is None or self.end_time.tzinfo is None:
                raise ValueError("自定义起止时间必须包含时区偏移")
            if self.start_time >= self.end_time:
                raise ValueError("start_time 必须早于 end_time")
        return self


class InspectFilesArgs(StrictModel):
    file_ids: Annotated[list[str], Field(min_length=1, max_length=10)]
    aspects: Annotated[
        list[Literal["metadata", "summary", "title", "author"]],
        Field(min_length=1, max_length=4),
    ] = ["metadata", "summary"]

    @field_validator("file_ids")
    @classmethod
    def non_empty_ids(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("file_id 不能为空")
        return list(dict.fromkeys(value))


class FindExactDuplicatesArgs(StrictModel):
    file_ids: Annotated[list[str], Field(min_length=1, max_length=50)]

    @field_validator("file_ids")
    @classmethod
    def unique_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class FindVersionCandidatesArgs(StrictModel):
    file_ids: Annotated[list[str], Field(min_length=1, max_length=50)]

    @field_validator("file_ids")
    @classmethod
    def unique_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class AskQuestion(StrictModel):
    question: Annotated[str, Field(min_length=1, max_length=300)]
    options: Annotated[list[Annotated[str, Field(min_length=1, max_length=80)]], Field(max_length=8)] = []
    file_ids: Annotated[list[str], Field(max_length=10)] = []


class AskUserArgs(StrictModel):
    questions: Annotated[list[AskQuestion], Field(min_length=1, max_length=3)]


class ActionSuggestionDraft(StrictModel):
    """模型提议的“工具箱动作”：只会被展示给用户，由用户在工具箱里确认后执行。"""

    kind: Literal[
        "convert_format",
        "merge_pdf",
        "split_pdf",
        "create_snapshot",
        "restore_snapshot",
        "cleanup_junk",
        "dedupe_similar_images",
        "organize_by_type",
        "quarantine_duplicates",
        "apply_tags",
        "delete_files",
        "cloud_sync",
        "extract_key_info",
        "build_knowledge_base",
        "create_rule",
        "watch_folder",
    ]
    params: dict[str, Any] = {}
    reason: Annotated[str, Field(min_length=1, max_length=400)]
    entry_ids: Annotated[list[str], Field(max_length=50)] = []
    risk: Literal["low", "medium", "high"] = "medium"


class SemanticSearchArgs(StrictModel):
    query: Annotated[str, Field(min_length=1, max_length=300)]
    root: Annotated[str | None, Field(max_length=500)] = None
    kinds: Annotated[list[str], Field(max_length=8)] = []
    extensions: Annotated[list[str], Field(max_length=12)] = []
    tags: Annotated[list[str], Field(max_length=8)] = []
    limit: Annotated[int, Field(ge=1, le=30)] = 10
    mode: Literal["hybrid", "semantic", "keyword"] = "hybrid"


class ContentSearchArgs(StrictModel):
    keywords: Annotated[list[str], Field(min_length=1, max_length=6)]
    root: Annotated[str | None, Field(max_length=500)] = None
    extensions: Annotated[list[str], Field(max_length=12)] = []
    limit: Annotated[int, Field(ge=1, le=30)] = 10


class PointerCatalogArgs(StrictModel):
    root: Annotated[str | None, Field(max_length=500)] = None
    prefix: Annotated[str, Field(max_length=500)] = ""
    depth: Annotated[int, Field(ge=1, le=3)] = 1


class CatalogEntryArgs(StrictModel):
    entry_id: Annotated[str, Field(min_length=1, max_length=100)]
    max_chars: Annotated[int, Field(ge=200, le=8000)] = 2000


class RelatedFilesArgs(StrictModel):
    entry_id: Annotated[str, Field(min_length=1, max_length=100)]
    limit: Annotated[int, Field(ge=1, le=20)] = 8


class SimilarImagesArgs(StrictModel):
    root: Annotated[str | None, Field(max_length=500)] = None
    threshold: Annotated[int, Field(ge=0, le=20)] = 8
    limit: Annotated[int, Field(ge=1, le=30)] = 10


class DiskUsageArgs(StrictModel):
    root: Annotated[str | None, Field(max_length=500)] = None
    top_n: Annotated[int, Field(ge=1, le=30)] = 15


class JunkFilesArgs(StrictModel):
    root: Annotated[str | None, Field(max_length=500)] = None
    flags: Annotated[list[str], Field(max_length=8)] = []
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class DuplicateDownloadsArgs(StrictModel):
    root: Annotated[str | None, Field(max_length=500)] = None
    limit: Annotated[int, Field(ge=1, le=30)] = 10


class SnapshotListArgs(StrictModel):
    root: Annotated[str | None, Field(max_length=500)] = None
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class SnapshotDiffArgs(StrictModel):
    left_snapshot_id: Annotated[str, Field(min_length=1, max_length=100)]
    right_snapshot_id: Annotated[str, Field(min_length=1, max_length=100)]


class InspectionArgs(StrictModel):
    root: Annotated[str | None, Field(max_length=500)] = None


class AuditTrailArgs(StrictModel):
    action: Annotated[str | None, Field(max_length=60)] = None
    keyword: Annotated[str | None, Field(max_length=120)] = None
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class EmptyArgs(StrictModel):
    pass


class ConversionCapabilityArgs(StrictModel):
    source_extension: Annotated[str, Field(min_length=1, max_length=12)]
    target_format: Annotated[str, Field(min_length=1, max_length=12)]


class KnowledgeSearchArgs(StrictModel):
    question: Annotated[str, Field(min_length=1, max_length=300)]
    root: Annotated[str | None, Field(max_length=500)] = None
    top_k: Annotated[int, Field(ge=1, le=10)] = 5


class PlanOperationDraft(StrictModel):
    file_id: Annotated[str, Field(min_length=1, max_length=100)]
    action: Literal["archive_move", "quarantine_duplicate", "delete_to_quarantine"]
    course_name: Annotated[str | None, Field(max_length=120)] = None
    keep_file_id: Annotated[str | None, Field(max_length=100)] = None
    reason: Annotated[str, Field(min_length=1, max_length=600)]

    @model_validator(mode="after")
    def check_action_fields(self) -> "PlanOperationDraft":
        if self.action == "archive_move":
            if not self.course_name:
                raise ValueError("archive_move 必须提供 course_name")
            if self.keep_file_id is not None:
                raise ValueError("archive_move 不应提供 keep_file_id")
        elif self.action == "delete_to_quarantine":
            if self.course_name is not None:
                raise ValueError("delete_to_quarantine 不应提供 course_name")
            if self.keep_file_id is not None:
                raise ValueError("delete_to_quarantine 不应提供 keep_file_id")
        else:
            if not self.keep_file_id:
                raise ValueError("quarantine_duplicate 必须提供 keep_file_id")
            if self.course_name is not None:
                raise ValueError("quarantine_duplicate 不应提供 course_name")
        return self


class VersionCandidateDraft(StrictModel):
    file_ids: Annotated[list[str], Field(min_length=2, max_length=50)]
    reason: Annotated[str, Field(min_length=1, max_length=500)]


class UnhandledDraft(StrictModel):
    file_id: Annotated[str, Field(min_length=1, max_length=100)]
    reason: Annotated[str, Field(min_length=1, max_length=500)]


class PlanQuestionDraft(StrictModel):
    question: Annotated[str, Field(min_length=1, max_length=300)]
    file_ids: list[str] = []


class PlanDraft(StrictModel):
    revision: Annotated[int, Field(ge=1, le=1000)]
    requirement_summary: Annotated[str, Field(min_length=1, max_length=600)]
    date_basis: Literal["mtime"] = "mtime"
    operations: Annotated[list[PlanOperationDraft], Field(max_length=50)] = []
    version_candidates: Annotated[list[VersionCandidateDraft], Field(max_length=50)] = []
    unhandled: Annotated[list[UnhandledDraft], Field(max_length=100)] = []
    questions: Annotated[list[PlanQuestionDraft], Field(max_length=3)] = []
    action_suggestions: Annotated[list[ActionSuggestionDraft], Field(max_length=20)] = []


class ReportOutOfScopeArgs(StrictModel):
    explanation: Annotated[str, Field(min_length=1, max_length=500)]


class ReplyToUserArgs(StrictModel):
    """控制输出：面向多轮对话的最终自然语言答复（不包含任何文件写操作）。"""

    message: Annotated[str, Field(min_length=1, max_length=4000)]


class ModelConnectionSettings(StrictModel):
    provider_name: str = Field(default="兼容服务", min_length=1, max_length=80)
    base_url: str = Field(min_length=1, max_length=500)
    model_name: str = Field(min_length=1, max_length=200)


class StoredProviderSettings(StrictModel):
    provider_name: str = "兼容服务"
    base_url: str = ""
    model_name: str = ""
    api_key_configured: bool = False
    status: Literal["unconfigured", "configured_untested", "ok", "failed"] = "unconfigured"
    status_message: str = ""
    last_tested_at: str | None = None


class ModelToolCall(StrictModel):
    id: str
    name: str
    arguments: str


class ModelReply(StrictModel):
    content: str = ""
    tool_calls: list[ModelToolCall] = []
    raw_finish_reason: str | None = None
    usage: dict[str, Any] = {}

    @property
    def tool_call(self) -> ModelToolCall | None:
        return self.tool_calls[0] if len(self.tool_calls) == 1 else None


class ModelTestResult(StrictModel):
    ok: bool
    status: Literal["ok", "auth", "network", "model_unavailable", "rate_limit", "incompatible", "server", "invalid_config"]
    message: str
    error_code: str | None = None
    latency_ms: int | None = None


class PlanOperation(StrictModel):
    id: str
    sequence_no: int
    file_id: str
    action: Literal["archive_move", "quarantine_duplicate", "delete_to_quarantine"]
    source_rel_path: str
    target_rel_path: str
    course_name: str | None = None
    keep_file_id: str | None = None
    keep_rel_path: str | None = None
    expected_sha256: str | None = None
    expected_size_bytes: int | None = None
    expected_mtime_ns: int | None = None
    reason: str
    target_adjusted: bool = False


class PlanVersionCandidate(StrictModel):
    file_ids: list[str]
    rel_paths: list[str]
    normalized_name: str
    extension: str
    reason: str


class PlanUnhandled(StrictModel):
    file_id: str | None = None
    rel_path: str | None = None
    reason: str


def canonical_json(value: Any) -> str:
    def default(obj: Any) -> Any:
        if isinstance(obj, BaseModel):
            return obj.model_dump(mode="json")
        raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=default,
    )


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class ValidatedPlan(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    task_id: str
    plan_revision: int
    requirement_summary: str
    date_basis: Literal["mtime"] = "mtime"
    generated_at: str
    local_time: str
    last_week_start: str
    last_week_end: str
    timezone_name: str
    operations: list[PlanOperation] = []
    version_candidates: list[PlanVersionCandidate] = []
    unhandled: list[PlanUnhandled] = []
    warnings: list[str] = []
    plan_digest: str

    @classmethod
    def with_digest(cls, **data: Any) -> "ValidatedPlan":
        payload = dict(data)
        payload.pop("plan_digest", None)
        digest = sha256_text(canonical_json(payload))
        return cls(plan_digest=digest, **payload)

    def computes_to_digest(self) -> bool:
        payload = self.model_dump(mode="json")
        claimed = payload.pop("plan_digest")
        return sha256_text(canonical_json(payload)) == claimed


class WorkspaceRecord(BaseModel):
    id: str
    display_name: str
    root_path: str
    is_active: bool
    is_demo: bool
    created_at: str
    last_scan_at: str | None = None


class FileRecord(BaseModel):
    id: str
    workspace_id: str
    rel_path: str
    path_key: str
    extension: str
    size_bytes: int
    mtime_ns: int
    sha256: str | None = None
    hash_size_bytes: int | None = None
    hash_mtime_ns: int | None = None
    doc_title: str | None = None
    text_excerpt: str | None = None
    extract_status: Literal["none", "parsed", "empty", "failed", "oversize"]
    extract_error: str | None = None
    course_guess: str | None = None
    course_confidence: float | None = None
    presence: Literal["present", "missing"]
    updated_at: str

    @property
    def is_archived(self) -> bool:
        return self.rel_path.casefold().startswith("课程归档/")


class TaskRecord(BaseModel):
    id: str
    workspace_id: str
    user_command: str
    status: Literal[
        "created",
        "planning",
        "needs_input",
        "plan_ready",
        "executing",
        "completed",
        "partially_completed",
        "failed",
        "cancelled",
    ]
    plan_revision: int
    model_provider: str | None = None
    model_name: str | None = None
    result_json: str | None = None
    error_code: str | None = None
    created_at: str
    updated_at: str
    finished_at: str | None = None
    active_run_id: str | None = None
    active_revision: int | None = None


class AgentMessage(BaseModel):
    id: int
    task_id: str
    role: Literal["user", "assistant"]
    kind: str
    content: str
    payload_json: str | None = None
    created_at: str


class AgentStep(BaseModel):
    id: int
    task_id: str
    run_id: str | None = None
    plan_revision: int | None = None
    seq: int
    step_kind: str
    tool_name: str | None = None
    payload_json: str | None = None
    status: str
    created_at: str


ApprovalDecision = Literal["approved", "rejected", "superseded"]
OperationType = Literal["archive_move", "quarantine", "undo_archive", "undo_quarantine"]
OperationStatus = Literal[
    "planned",
    "executing",
    "executed",
    "failed",
    "skipped",
    "undoing",
    "reverted",
    "undo_failed",
    "needs_review",
]


def compute_approval_digest(plan_digest: str, selected_operation_ids: list[str]) -> str:
    """执行授权摘要：绑定计划摘要和排序后的最终选中集合。"""

    return sha256_text(
        canonical_json(
            {
                "plan_digest": plan_digest,
                "approved_operation_ids": sorted(set(selected_operation_ids)),
            }
        )
    )


class ApprovalRecord(BaseModel):
    id: str
    task_id: str
    plan_revision: int
    plan_digest: str
    approved_operation_ids: list[str]
    approval_digest: str
    decision: ApprovalDecision
    decided_at: str

    def computes_to_digest(self) -> bool:
        return compute_approval_digest(self.plan_digest, self.approved_operation_ids) == self.approval_digest


class FileOperationRecord(BaseModel):
    id: str
    task_id: str
    approval_id: str | None = None
    sequence_no: int
    op_type: OperationType
    reverses_operation_id: str | None = None
    file_id: str | None = None
    from_rel_path: str
    to_rel_path: str
    expected_sha256: str
    observed_sha256: str | None = None
    status: OperationStatus
    error_code: str | None = None
    message: str | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    reverted_at: str | None = None
    expected_size_bytes: int | None = None
    expected_mtime_ns: int | None = None
    target_adjusted: bool = False
    course_name: str | None = None
    keep_file_id: str | None = None
    keep_rel_path: str | None = None

    @property
    def is_undo(self) -> bool:
        return self.op_type in {"undo_archive", "undo_quarantine"}

