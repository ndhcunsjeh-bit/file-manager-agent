from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from file_manager.agent.model_adapter import (
    ModelAdapter,
    ModelAdapterError,
    OpenAICompatibleAdapter,
)
from file_manager.agent.plan_validator import PlanValidator
from file_manager.agent.prompts import (
    SYSTEM_POLICY,
    build_runtime_context,
    model_tool_definitions,
)
from file_manager.agent.tool_gateway import (
    READ_ONLY_TOOLS,
    PlanningSession,
    ToolGateway,
    parse_tool_arguments,
)
from file_manager.config import (
    DEFAULT_MAX_MODEL_ROUNDS,
    DEFAULT_MAX_TOOL_CALLS,
    DEFAULT_PLANNING_TIMEOUT_SECONDS,
    MAX_INVALID_OUTPUTS,
)
from file_manager.core.errors import AgentStopped, AppError, PlanValidationError, SettingsError, ToolRejectedError, user_error
from file_manager.core.path_guard import validate_workspace
from file_manager.core.schemas import (
    AgentStep,
    ModelReply,
    ModelTestResult,
    PlanDraft,
    TaskRecord,
    canonical_json,
)
from file_manager.logging_config import get_logger
from file_manager.services.settings_service import (
    ResolvedProviderConfig,
    SettingsService,
)
from file_manager.storage.repositories import FileRepository, TaskRepository, WorkspaceRepository

ProgressCallback = Callable[[str, str, dict[str, Any] | None], None]
AdapterFactory = Callable[[ResolvedProviderConfig], ModelAdapter]
ProbeFunction = Callable[[ResolvedProviderConfig], ModelTestResult]
_UNVERIFIED_CHANGE_PATTERN = re.compile(
    r"(?:已经|已)(?:帮你|为你|给你)?(?:整理|删除|移动|归档|隔离|清理|改好|处理好|重命名)|已删除|已移动|已归档|已隔离"
)


def _noop_progress(stage: str, detail: str, info: dict[str, Any] | None = None) -> None:
    del stage, detail, info


def _safe_json_object(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _canonical_args_for_repeat(raw: str) -> str:
    try:
        return canonical_json(parse_tool_arguments(raw))
    except Exception:
        return (raw or "").strip()


class AgentOrchestrator:
    def __init__(
        self,
        *,
        workspaces: WorkspaceRepository,
        files: FileRepository,
        tasks: TaskRepository,
        settings: SettingsService,
        tool_gateway: ToolGateway,
        plan_validator: PlanValidator,
        approvals=None,
        adapter_factory: AdapterFactory | None = None,
        probe_function: ProbeFunction | None = None,
        now_provider: Callable[[], datetime] | None = None,
        sleep_function: Callable[[float], None] | None = None,
        max_model_rounds: int = DEFAULT_MAX_MODEL_ROUNDS,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
        timeout_seconds: float = DEFAULT_PLANNING_TIMEOUT_SECONDS,
        max_invalid_outputs: int = MAX_INVALID_OUTPUTS,
    ):
        self.workspaces = workspaces
        self.files = files
        self.tasks = tasks
        self.settings = settings
        self.tool_gateway = tool_gateway
        self.plan_validator = plan_validator
        self.approvals = approvals
        self.adapter_factory = adapter_factory or (
            lambda config: OpenAICompatibleAdapter(config)
        )
        self.probe_function = probe_function or self._default_probe
        self.now_provider = now_provider or (lambda: datetime.now().astimezone())
        self.sleep_function = sleep_function or time.sleep
        self.max_model_rounds = max_model_rounds
        self.max_tool_calls = max_tool_calls
        self.timeout_seconds = timeout_seconds
        self.max_invalid_outputs = max_invalid_outputs
        self._active_cancel: dict[str, threading.Event] = {}
        self._active_adapters: dict[str, ModelAdapter] = {}
        self._lock = threading.Lock()

    def _default_probe(self, config: ResolvedProviderConfig) -> ModelTestResult:
        from file_manager.agent.model_adapter import test_model_connection

        return test_model_connection(config)

    def test_connection(self) -> ModelTestResult:
        try:
            config = self.settings.resolve_ready_config()
        except SettingsError as exc:
            return ModelTestResult(
                ok=False,
                status="invalid_config",
                message=exc.message,
                error_code=exc.code,
            )
        result = self.probe_function(config)
        self.settings.mark_test_result(result)
        return result

    def recover_interrupted_tasks(self) -> int:
        recovered = 0
        with self._lock:
            active_ids = set(self._active_cancel)
        for workspace in self.workspaces.list_recent(200):
            for task in self.tasks.list_for_workspace(workspace.id, limit=500):
                if task.status != "planning" or task.id in active_ids:
                    continue
                title, message = user_error("TASK_INTERRUPTED")
                self.tasks.add_message(
                    task.id,
                    "assistant",
                    "text",
                    f"{title}：{message}",
                    {"error_code": "TASK_INTERRUPTED", "is_error": True},
                )
                self.tasks.set_status(
                    task.id,
                    "failed",
                    error_code="TASK_INTERRUPTED",
                    result={"title": title, "message": message, "file_changes": 0},
                    finished=True,
                    clear_active=True,
                )
                recovered += 1
        return recovered

    def start_new_task(
        self,
        workspace_id: str,
        user_command: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TaskRecord:
        command = (user_command or "").strip()
        if not command:
            raise ValueError("输入要求不能为空")
        workspace = self.workspaces.get_by_id(workspace_id)
        if workspace is None:
            raise AppError("WORKSPACE_INVALID", "当前工作区不存在，请重新选择")
        active_tasks = self.tasks.list_for_workspace(workspace_id, limit=100)
        if any(task.status == "planning" for task in active_tasks):
            raise AppError("TASK_BUSY", "当前工作区已有一个正在规划的整理任务，请先等待或停止它")

        stored = self.settings.get_provider_settings()
        task = self.tasks.create_task(
            workspace_id,
            command,
            model_provider=stored.provider_name if stored.base_url or stored.model_name else None,
            model_name=stored.model_name or None,
            status="created",
        )
        run_id = f"run_{uuid.uuid4().hex}"
        try:
            config = self.settings.resolve_ready_config()
        except SettingsError as exc:
            return self._fail(task.id, "MODEL_NOT_CONFIGURED", exc.message)
        revision = 1
        self.tasks.begin_planning(
            task.id,
            run_id=run_id,
            revision=revision,
            model_provider=config.provider_name,
            model_name=config.model_name,
        )
        return self._run_loop(
            task.id,
            run_id=run_id,
            candidate_revision=revision,
            config=config,
            progress=progress or _noop_progress,
            cancel_event=cancel_event,
        )

    def retry_task(
        self,
        task_id: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TaskRecord:
        task = self.tasks.get(task_id)
        if task.status != "failed":
            raise AppError("TASK_STATE_INVALID", "只有失败的任务可以在这里手动重试")
        try:
            config = self.settings.resolve_ready_config()
        except SettingsError as exc:
            return self._fail(task_id, "MODEL_NOT_CONFIGURED", exc.message)
        run_id = f"run_{uuid.uuid4().hex}"
        revision = max(1, task.plan_revision + 1)
        self.tasks.begin_planning(
            task_id,
            run_id=run_id,
            revision=revision,
            model_provider=config.provider_name,
            model_name=config.model_name,
            supersede_approvals=True,
        )
        return self._run_loop(
            task_id,
            run_id=run_id,
            candidate_revision=revision,
            config=config,
            progress=progress or _noop_progress,
            cancel_event=cancel_event,
        )

    def answer_clarification(
        self,
        task_id: str,
        answer: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TaskRecord:
        text = (answer or "").strip()
        if not text:
            raise ValueError("回答不能为空")
        task = self.tasks.get(task_id)
        if task.status != "needs_input" or not task.active_run_id or not task.active_revision:
            raise AppError("TASK_STATE_INVALID", "当前任务不在等待回答状态")
        if task.id in self._active_cancel:
            raise AppError("TASK_BUSY", "当前任务正在处理中")
        try:
            config = self.settings.resolve_ready_config()
        except SettingsError as exc:
            return self._fail(task_id, "MODEL_NOT_CONFIGURED", exc.message)
        self.tasks.add_message(
            task_id,
            "user",
            "answer",
            text,
            {"answers_questions_for_revision": task.active_revision},
        )
        run_id = task.active_run_id
        revision = task.active_revision
        self.tasks.begin_planning(
            task_id,
            run_id=run_id,
            revision=revision,
            model_provider=config.provider_name,
            model_name=config.model_name,
        )
        return self._run_loop(
            task_id,
            run_id=run_id,
            candidate_revision=revision,
            config=config,
            progress=progress or _noop_progress,
            cancel_event=cancel_event,
        )

    def adjust_plan(
        self,
        task_id: str,
        adjustment: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TaskRecord:
        text = (adjustment or "").strip()
        if not text:
            raise ValueError("调整要求不能为空")
        task = self.tasks.get(task_id)
        if task.status != "plan_ready":
            raise AppError("TASK_STATE_INVALID", "只有最新的待查看计划可以提交调整")
        if task.id in self._active_cancel:
            raise AppError("TASK_BUSY", "当前任务正在处理中")
        try:
            config = self.settings.resolve_ready_config()
        except SettingsError as exc:
            return self._fail(task_id, "MODEL_NOT_CONFIGURED", exc.message)
        run_id = f"run_{uuid.uuid4().hex}"
        next_revision = task.plan_revision + 1
        self.tasks.begin_adjustment(
            task_id,
            text,
            run_id=run_id,
            next_revision=next_revision,
            model_provider=config.provider_name,
            model_name=config.model_name,
        )
        return self._run_loop(
            task_id,
            run_id=run_id,
            candidate_revision=next_revision,
            config=config,
            progress=progress or _noop_progress,
            cancel_event=cancel_event,
        )

    def continue_chat(
        self,
        task_id: str,
        message: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TaskRecord:
        """在已结束（已回答/已停止/失败）的对话任务里继续追问，保留完整上下文。"""
        text = (message or "").strip()
        if not text:
            raise ValueError("消息不能为空")
        task = self.tasks.get(task_id)
        if task.id in self._active_cancel:
            raise AppError("TASK_BUSY", "当前对话正在处理中")
        if task.status not in {"completed", "cancelled", "failed"}:
            raise AppError("TASK_STATE_INVALID", "当前状态不能继续对话；待确认计划请直接提交调整，等待回答请直接回答")
        if self.approvals is not None and self.approvals.get_approved_for_task(task_id) is not None:
            raise AppError(
                "TASK_HAS_EXECUTION",
                "本次任务已有审批/执行记录；为保证旧账本可以撤销，请点击“新建整理”开始新的对话。",
            )
        try:
            config = self.settings.resolve_ready_config()
        except SettingsError as exc:
            return self._fail(task_id, "MODEL_NOT_CONFIGURED", exc.message)
        run_id = f"run_{uuid.uuid4().hex}"
        next_revision = max(1, task.plan_revision + 1)
        self.tasks.begin_chat_turn(
            task_id,
            text,
            run_id=run_id,
            next_revision=next_revision,
            model_provider=config.provider_name,
            model_name=config.model_name,
        )
        return self._run_loop(
            task_id,
            run_id=run_id,
            candidate_revision=next_revision,
            config=config,
            progress=progress or _noop_progress,
            cancel_event=cancel_event,
            history_mode=True,
        )

    def cancel_task(self, task_id: str) -> TaskRecord:
        with self._lock:
            event = self._active_cancel.get(task_id)
            adapter = self._active_adapters.get(task_id)
        if event is not None:
            event.set()
            if adapter is not None:
                adapter.close()
            return self.tasks.get(task_id)
        task = self.tasks.get(task_id)
        if task.status in {"created", "needs_input", "plan_ready"}:
            if task.status == "plan_ready" and self.approvals is not None:
                self.approvals.record_rejected(task_id)
            return self._finalize_cancelled(task_id)
        return task

    def _run_loop(
        self,
        task_id: str,
        *,
        run_id: str,
        candidate_revision: int,
        config: ResolvedProviderConfig,
        progress: ProgressCallback,
        cancel_event: threading.Event | None,
        history_mode: bool = False,
    ) -> TaskRecord:
        logger = get_logger(__name__, task_id)
        event = cancel_event or threading.Event()
        with self._lock:
            if task_id in self._active_cancel:
                raise AppError("TASK_BUSY", "当前任务已在规划中")
            self._active_cancel[task_id] = event
        adapter: ModelAdapter | None = None
        started = time.monotonic()
        try:
            task = self.tasks.get(task_id)
            workspace = self.workspaces.get_by_id(task.workspace_id)
            if workspace is None:
                return self._fail(task_id, "WORKSPACE_INVALID", "当前工作区记录不存在")
            try:
                workspace_root = validate_workspace(workspace.root_path, require_writable=False)
            except AppError as exc:
                return self._fail(task_id, "WORKSPACE_INVALID", exc.message)
            adapter = self.adapter_factory(config)
            with self._lock:
                self._active_adapters[task_id] = adapter
            logger.info(
                "planning run started revision=%s provider=%s model=%s",
                candidate_revision,
                config.provider_name,
                config.model_name,
            )
            run_now = self.now_provider().astimezone()
            session = PlanningSession(
                task_id=task_id,
                workspace_id=task.workspace_id,
                workspace_root=workspace_root,
                run_id=run_id,
                candidate_revision=candidate_revision,
            )
            all_steps = self.tasks.list_steps(task_id)
            run_steps = [step for step in all_steps if step.run_id == run_id]
            self.tool_gateway.hydrate_session(session, all_steps=all_steps, run_steps=run_steps)
            previous_plan = (
                self.tasks.get_validated_plan(task_id, revision=task.plan_revision)
                if task.plan_revision > 0
                else None
            )
            if history_mode:
                messages = self._build_chat_messages(
                    task=task,
                    workspace_display_name=workspace.display_name,
                    candidate_revision=candidate_revision,
                    previous_plan=previous_plan,
                    now=run_now,
                )
            else:
                messages = self._build_messages(
                    task=task,
                    workspace_display_name=workspace.display_name,
                    run_steps=run_steps,
                    now=run_now,
                    candidate_revision=candidate_revision,
                    previous_plan=previous_plan,
                )
            tools = model_tool_definitions()
            rounds_used = sum(1 for step in run_steps if step.step_kind == "model_response")
            tools_used = sum(
                1
                for step in run_steps
                if step.step_kind == "tool_call"
                and step.status == "ok"
                and (self._payload(step).get("name") in READ_ONLY_TOOLS)
            )
            invalid_count = self._invalid_count(run_steps)
            repeat_counts: Counter[tuple[str, str]] = Counter()
            for step in run_steps:
                if step.step_kind == "tool_call" and step.status == "ok":
                    payload = self._payload(step)
                    if payload.get("name") in READ_ONLY_TOOLS:
                        repeat_counts[
                            (
                                str(payload.get("name")),
                                _canonical_args_for_repeat(str(payload.get("arguments_raw") or "")),
                            )
                        ] += 1
            last_invalid_code: str | None = None

            while True:
                if event.is_set():
                    return self._finalize_cancelled(task_id)
                elapsed = time.monotonic() - started
                if elapsed >= self.timeout_seconds:
                    return self._fail(task_id, "PLANNING_TIMEOUT")
                if rounds_used >= self.max_model_rounds:
                    message = (
                        f"已达到本次对话的最大调查轮数（{self.max_model_rounds} 轮），为避免循环先停在这里。"
                        f"本轮已完成 {tools_used} 次只读调查，没有改动任何文件。"
                        "你可以把要求说得更具体一些，或继续追问，我会接着处理。"
                    )
                    progress("已到轮数上限", "已停止继续调查并给出说明", {"limit_reached": True})
                    return self._finish_chat(
                        task_id,
                        message,
                        run_id=run_id,
                        candidate_revision=candidate_revision,
                        limit_reached=True,
                    )
                remaining = max(0.05, self.timeout_seconds - elapsed)
                stage = "理解要求" if tools_used == 0 else "拟定计划"
                detail = (
                    "正在理解你的整理要求"
                    if stage == "理解要求"
                    else "正在结合只读观察决定下一步"
                )
                progress(stage, detail, {"round": rounds_used + 1, "tools_used": tools_used})

                reply: ModelReply | None = None
                retried = False
                while reply is None:
                    if event.is_set():
                        return self._finalize_cancelled(task_id)
                    try:
                        reply = adapter.complete(
                            messages,
                            tools,
                            timeout_seconds=max(0.05, min(remaining, 90.0)),
                        )
                    except ModelAdapterError as exc:
                        if event.is_set():
                            return self._finalize_cancelled(task_id)
                        elapsed = time.monotonic() - started
                        remaining = self.timeout_seconds - elapsed
                        if exc.retryable and not retried and remaining > 1.0:
                            retried = True
                            progress("模型暂时不可用", "正在进行一次有限重试", {"error_code": exc.code})
                            self.sleep_function(min(0.5, max(0.0, remaining - 0.2)))
                            continue
                        logger.warning("model call failed code=%s", exc.code)
                        self.tasks.add_step(
                            task_id,
                            run_id=run_id,
                            plan_revision=candidate_revision,
                            step_kind="model_response",
                            tool_name=None,
                            payload={
                                "error_code": exc.code,
                                "error_type": type(exc).__name__,
                                "retryable": exc.retryable,
                            },
                            status="error",
                        )
                        return self._fail(task_id, exc.code)
                    except Exception as exc:
                        if event.is_set():
                            return self._finalize_cancelled(task_id)
                        logger.exception("unexpected model adapter error type=%s", type(exc).__name__)
                        self.tasks.add_step(
                            task_id,
                            run_id=run_id,
                            plan_revision=candidate_revision,
                            step_kind="model_response",
                            tool_name=None,
                            payload={
                                "error_code": "MODEL_SERVER",
                                "error_type": type(exc).__name__,
                            },
                            status="error",
                        )
                        return self._fail(task_id, "MODEL_SERVER")
                if event.is_set():
                    return self._finalize_cancelled(task_id)
                rounds_used += 1

                if len(reply.tool_calls) == 0:
                    content = (reply.content or "").strip()
                    if not content:
                        invalid_count += 1
                        self.tasks.add_step(
                            task_id,
                            run_id=run_id,
                            plan_revision=candidate_revision,
                            step_kind="model_response",
                            tool_name=None,
                            payload={
                                "content": "",
                                "tool_calls": [],
                                "invalid_output": True,
                                "reason": "EMPTY_OUTPUT",
                            },
                            status="error",
                        )
                        messages.append({"role": "assistant", "content": "（空回复）"})
                        messages.append(
                            {"role": "user", "content": "上一轮没有返回内容；请调用工具继续调查，或直接用文字给出答复。"}
                        )
                        last_invalid_code = "INVALID_MODEL_OUTPUT"
                        if invalid_count >= self.max_invalid_outputs:
                            return self._fail(task_id, "INVALID_MODEL_OUTPUT")
                        continue
                    self.tasks.add_step(
                        task_id,
                        run_id=run_id,
                        plan_revision=candidate_revision,
                        step_kind="model_response",
                        tool_name=None,
                        payload={
                            "content": content[:4000],
                            "tool_calls": [],
                            "finish_reason": reply.raw_finish_reason,
                            "usage": reply.usage,
                        },
                        status="ok",
                    )
                    return self._finish_chat(
                        task_id, content, run_id=run_id, candidate_revision=candidate_revision
                    )

                # DeepSeek / OpenAI 风格：一条回复可以同时调用多个工具。
                calls = list(reply.tool_calls[:8])
                call_payloads: list[dict[str, Any]] = []
                for item in calls:
                    raw_args = item.arguments if isinstance(item.arguments, str) else canonical_json(item.arguments)
                    call_payloads.append({"id": item.id, "name": item.name, "arguments": raw_args})
                self.tasks.add_step(
                    task_id,
                    run_id=run_id,
                    plan_revision=candidate_revision,
                    step_kind="model_response",
                    tool_name=None,
                    payload={
                        "content": reply.content[:4000],
                        "tool_calls": call_payloads,
                        "finish_reason": reply.raw_finish_reason,
                        "usage": reply.usage,
                    },
                    status="ok",
                )
                messages.append(
                    {
                        "role": "assistant",
                        "content": reply.content or None,
                        "tool_calls": [
                            {
                                "id": item["id"],
                                "type": "function",
                                "function": {"name": item["name"], "arguments": item["arguments"]},
                            }
                            for item in call_payloads
                        ],
                    }
                )
                for call in calls:
                    arguments_raw = call.arguments if isinstance(call.arguments, str) else canonical_json(call.arguments)
                    is_read_tool = call.name in READ_ONLY_TOOLS
                    if is_read_tool:
                        if tools_used >= self.max_tool_calls:
                            self.tasks.add_step(
                                task_id,
                                run_id=run_id,
                                plan_revision=candidate_revision,
                                step_kind="tool_call",
                                tool_name=call.name,
                                payload={
                                    "tool_call_id": call.id,
                                    "name": call.name,
                                    "arguments_raw": arguments_raw,
                                    "error_code": "LIMIT_TOOL_CALLS",
                                },
                                status="rejected",
                            )
                            return self._fail(task_id, "LIMIT_TOOL_CALLS")
                        repeat_key = (call.name, _canonical_args_for_repeat(arguments_raw))
                        if repeat_counts[repeat_key] >= 2:
                            self.tasks.add_step(
                                task_id,
                                run_id=run_id,
                                plan_revision=candidate_revision,
                                step_kind="tool_call",
                                tool_name=call.name,
                                payload={
                                    "tool_call_id": call.id,
                                    "name": call.name,
                                    "arguments_raw": arguments_raw,
                                    "error_code": "LOOP_DETECTED",
                                },
                                status="rejected",
                            )
                            return self._fail(task_id, "LOOP_DETECTED")
                        repeat_counts[repeat_key] += 1
                        tools_used += 1
                        progress(
                            "检查文件",
                            f"正在调用只读工具 {call.name}",
                            {"tool": call.name, "tools_used": tools_used},
                        )
                    elif call.name == "submit_plan":
                        progress("拟定计划", "正在校验结构化计划", {"tool": call.name})
                    elif call.name == "ask_user":
                        progress("整理问题", "正在整理需要你确认的关键问题", {"tool": call.name})
                    else:
                        progress("判断范围", "正在判断要求是否属于课件整理", {"tool": call.name})

                    try:
                        execution = self.tool_gateway.execute(session, call.name, arguments_raw)
                    except ToolRejectedError as exc:
                        invalid_count += 1
                        last_invalid_code = exc.code
                        payload_error = {
                            "code": exc.code,
                            "message": exc.message,
                            "details": exc.details,
                        }
                        self.tasks.add_step(
                            task_id,
                            run_id=run_id,
                            plan_revision=candidate_revision,
                            step_kind="tool_call",
                            tool_name=call.name,
                            payload={
                                "tool_call_id": call.id,
                                "name": call.name,
                                "arguments_raw": arguments_raw,
                                "error_code": exc.code,
                                "message": exc.message,
                            },
                            status="rejected",
                        )
                        self.tasks.add_step(
                            task_id,
                            run_id=run_id,
                            plan_revision=candidate_revision,
                            step_kind="tool_result",
                            tool_name=call.name,
                            payload={"tool_call_id": call.id, "name": call.name, "error": payload_error},
                            status="rejected",
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": canonical_json({"ok": False, "error": payload_error}),
                            }
                        )
                        if invalid_count >= self.max_invalid_outputs:
                            if last_invalid_code in {"PLAN_TOO_LARGE"}:
                                return self._fail(task_id, "PLAN_TOO_LARGE")
                            if last_invalid_code in {"PLAN_SCHEMA_INVALID"}:
                                return self._fail(task_id, "PLAN_INVALID")
                            return self._fail(task_id, "INVALID_MODEL_OUTPUT")
                        continue

                    if execution.is_control:
                        self.tasks.add_step(
                            task_id,
                            run_id=run_id,
                            plan_revision=candidate_revision,
                            step_kind="tool_call",
                            tool_name=call.name,
                            payload={
                                "tool_call_id": call.id,
                                "name": call.name,
                                "arguments_raw": arguments_raw,
                            },
                            status="ok",
                        )
                        if execution.tool_name == "ask_user":
                            payload = execution.payload
                            lines = []
                            for index, question in enumerate(payload["questions"], start=1):
                                lines.append(f"{index}. {question['question']}")
                                for option in question.get("options", []):
                                    lines.append(f"   - {option}")
                            content = "\n".join(lines)
                            self.tasks.add_step(
                                task_id,
                                run_id=run_id,
                                plan_revision=candidate_revision,
                                step_kind="tool_result",
                                tool_name="ask_user",
                                payload={
                                    "tool_call_id": call.id,
                                    "name": "ask_user",
                                    "result": {"acknowledged": True, "status": "waiting_for_user"},
                                },
                                status="ok",
                            )
                            self.tasks.add_message(
                                task_id,
                                "assistant",
                                "question",
                                content,
                                {"questions": payload["questions"]},
                            )
                            updated = self.tasks.set_status(
                                task_id,
                                "needs_input",
                                result={
                                    "active_revision": candidate_revision,
                                    "questions": payload["questions"],
                                    "file_changes": 0,
                                },
                                finished=False,
                                clear_active=False,
                            )
                            progress("等待回答", "有几个关键问题需要你确认", {"questions": len(payload["questions"])})
                            return updated

                        if execution.tool_name == "reply_to_user":
                            message = str(execution.payload.get("message") or "").strip()
                            self.tasks.add_step(
                                task_id,
                                run_id=run_id,
                                plan_revision=candidate_revision,
                                step_kind="tool_result",
                                tool_name="reply_to_user",
                                payload={
                                    "tool_call_id": call.id,
                                    "name": "reply_to_user",
                                    "result": {"acknowledged": True, "delivered": bool(message)},
                                },
                                status="ok",
                            )
                            progress("已回复", "已给出答复", {"chat_answer": True})
                            return self._finish_chat(
                                task_id, message, run_id=run_id, candidate_revision=candidate_revision
                            )

                        if execution.tool_name == "report_out_of_scope":
                            explanation = str(execution.payload["explanation"]).strip()
                            self.tasks.add_step(
                                task_id,
                                run_id=run_id,
                                plan_revision=candidate_revision,
                                step_kind="tool_result",
                                tool_name="report_out_of_scope",
                                payload={
                                    "tool_call_id": call.id,
                                    "name": "report_out_of_scope",
                                    "result": {"acknowledged": True, "stopped": True},
                                },
                                status="ok",
                            )
                            self.tasks.add_message(
                                task_id,
                                "assistant",
                                "text",
                                explanation,
                                {"out_of_scope": True},
                            )
                            updated = self.tasks.set_status(
                                task_id,
                                "cancelled",
                                error_code=None,
                                result={
                                    "out_of_scope": True,
                                    "message": explanation,
                                    "file_changes": 0,
                                },
                                finished=True,
                                clear_active=True,
                            )
                            progress("超出范围", "已说明当前版本支持的能力", {"out_of_scope": True})
                            return updated

                        if execution.tool_name == "submit_plan":
                            draft = PlanDraft.model_validate(execution.payload)
                            try:
                                plan = self.plan_validator.validate(
                                    draft,
                                    task_id=task_id,
                                    workspace_root=workspace_root,
                                    candidate_revision=candidate_revision,
                                    expected_revision=candidate_revision,
                                    session=session,
                                    now=run_now,
                                )
                            except PlanValidationError as exc:
                                invalid_count += 1
                                last_invalid_code = "PLAN_INVALID"
                                self.tasks.add_step(
                                    task_id,
                                    run_id=run_id,
                                    plan_revision=candidate_revision,
                                    step_kind="validation",
                                    tool_name="submit_plan",
                                    payload={
                                        "tool_call_id": call.id,
                                        "errors": exc.errors,
                                        "invalid_output": True,
                                    },
                                    status="error",
                                )
                                error_payload = {
                                    "code": "PLAN_INVALID",
                                    "message": "计划未通过本地语义校验",
                                    "errors": exc.errors,
                                }
                                self.tasks.add_step(
                                    task_id,
                                    run_id=run_id,
                                    plan_revision=candidate_revision,
                                    step_kind="tool_result",
                                    tool_name="submit_plan",
                                    payload={
                                        "tool_call_id": call.id,
                                        "name": "submit_plan",
                                        "error": error_payload,
                                    },
                                    status="rejected",
                                )
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": call.id,
                                        "content": canonical_json({"ok": False, "error": error_payload}),
                                    }
                                )
                                if invalid_count >= self.max_invalid_outputs:
                                    return self._fail(task_id, "PLAN_INVALID")
                                continue

                            self.tasks.add_step(
                                task_id,
                                run_id=run_id,
                                plan_revision=candidate_revision,
                                step_kind="tool_result",
                                tool_name="submit_plan",
                                payload={
                                    "tool_call_id": call.id,
                                    "name": "submit_plan",
                                    "result": {
                                        "ok": True,
                                        "accepted": True,
                                        "plan_revision": plan.plan_revision,
                                        "message": "计划已通过校验并保存，等待用户查看；没有执行任何写操作。",
                                    },
                                },
                                status="ok",
                            )
                            result_payload = {
                                "file_changes": 0,
                                "operations": len(plan.operations),
                                "version_candidates": len(plan.version_candidates),
                                "unhandled": len(plan.unhandled),
                            }
                            self.tasks.save_validated_plan(
                                task_id,
                                run_id=run_id,
                                plan=plan,
                                result=result_payload,
                            )
                            for op in plan.operations:
                                if op.action == "archive_move" and op.course_name:
                                    self.files.update_course_suggestion(op.file_id, op.course_name)
                            summary = (
                                f"已生成第 {plan.plan_revision} 版整理计划：{len(plan.operations)} 项整理动作，"
                                f"{len(plan.unhandled)} 项未处理，{len(plan.version_candidates)} 组疑似不同版本。"
                                "尚未执行任何文件操作；请核对并勾选，确认后才由本地执行器处理。"
                            )
                            self.tasks.add_message(
                                task_id,
                                "assistant",
                                "plan_summary",
                                summary,
                                {
                                    "plan_revision": plan.plan_revision,
                                    "plan_digest": plan.plan_digest,
                                },
                            )
                            progress(
                                "计划已就绪",
                                "计划已通过校验，等待你核对",
                                {
                                    "plan_revision": plan.plan_revision,
                                    "operations": len(plan.operations),
                                },
                            )
                            return self.tasks.get(task_id)

                    # 成功执行的只读工具
                    self.tasks.add_step(
                        task_id,
                        run_id=run_id,
                        plan_revision=candidate_revision,
                        step_kind="tool_call",
                        tool_name=call.name,
                        payload={
                            "tool_call_id": call.id,
                            "name": call.name,
                            "arguments_raw": arguments_raw,
                        },
                        status="ok",
                    )
                    self.tasks.add_step(
                        task_id,
                        run_id=run_id,
                        plan_revision=candidate_revision,
                        step_kind="tool_result",
                        tool_name=call.name,
                        payload={
                            "tool_call_id": call.id,
                            "name": call.name,
                            "result": execution.payload,
                        },
                        status="ok",
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": canonical_json({"ok": True, "result": execution.payload}),
                        }
                    )
        except AppError as exc:
            logger.warning("orchestrator app error code=%s", exc.code)
            return self._fail(task_id, exc.code, exc.message)
        except Exception:
            logger.exception("orchestrator unexpected error")
            return self._fail(task_id, "MODEL_SERVER")
        finally:
            if adapter is not None:
                try:
                    adapter.close()
                except Exception:
                    pass
            with self._lock:
                self._active_cancel.pop(task_id, None)
                self._active_adapters.pop(task_id, None)

    @staticmethod
    def _payload(step: AgentStep) -> dict[str, Any]:
        return _safe_json_object(step.payload_json)

    def _invalid_count(self, run_steps: list[AgentStep]) -> int:
        count = 0
        for step in run_steps:
            if (
                (step.step_kind == "model_response" and step.status in {"error", "rejected"})
                or (step.step_kind == "tool_call" and step.status == "rejected")
                or (step.step_kind == "validation" and step.status in {"error", "rejected"})
            ):
                count += 1
        return count

    def _finish_chat(
        self,
        task_id: str,
        content: str,
        *,
        run_id: str | None = None,
        candidate_revision: int | None = None,
        limit_reached: bool = False,
    ) -> TaskRecord:
        """以自然语言答复结束这一轮对话；不执行任何文件操作，任务可继续追问。"""
        del run_id, candidate_revision
        text = (content or "").strip() or "（模型没有返回内容）"
        payload: dict[str, Any] = {"chat_answer": True, "limit_reached": limit_reached}
        if not limit_reached and _UNVERIFIED_CHANGE_PATTERN.search(text):
            text = (
                "说明：本轮对话没有改动任何文件；文件改动必须先由我提交计划、"
                "你在预览中勾选确认后才会执行。\n\n" + text
            )
            payload["unverified_claims"] = True
        self.tasks.add_message(task_id, "assistant", "chat", text, payload)
        return self.tasks.set_status(
            task_id,
            "completed",
            error_code=None,
            result={
                "kind": "chat",
                "message": text,
                "file_changes": 0,
                "limit_reached": limit_reached,
            },
            finished=True,
            clear_active=True,
        )

    def _build_chat_messages(
        self,
        *,
        task: TaskRecord,
        workspace_display_name: str,
        candidate_revision: int,
        previous_plan,
        now: datetime,
    ) -> list[dict[str, Any]]:
        """多轮对话的完整上下文：按时间合并消息、工具调用与工具结果（仅保留成功证据）。"""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_POLICY},
            {
                "role": "system",
                "content": build_runtime_context(
                    now=now,
                    workspace_display_name=workspace_display_name,
                    candidate_revision=candidate_revision,
                    previous_plan=previous_plan,
                ),
            },
        ]
        events: list[tuple[str, int, int, str, Any]] = []
        for message in self.tasks.list_messages(task.id):
            payload = _safe_json_object(message.payload_json)
            if message.role == "user":
                rank = 3
            elif message.role == "assistant":
                if (
                    payload.get("is_error")
                    or payload.get("is_cancel")
                    or message.kind not in {"chat", "text", "question", "plan_summary", "report"}
                ):
                    continue
                rank = 2
            else:
                continue
            events.append((message.created_at or "", rank, message.id, "message", message))
        for step in self.tasks.list_steps(task.id):
            if step.status != "ok":
                continue
            if step.step_kind == "model_response":
                payload = self._payload(step)
                if payload.get("tool_calls"):
                    events.append((step.created_at or "", 0, step.id, "model_response", step))
            elif step.step_kind == "tool_result":
                events.append((step.created_at or "", 1, step.id, "tool_result", step))
        events.sort(key=lambda item: (item[0], item[1], item[2]))
        sliced = events[-90:]
        while sliced and sliced[0][3] == "tool_result":
            sliced.pop(0)
        for _, _, _, kind, item in sliced:
            if kind == "message":
                messages.append({"role": item.role, "content": item.content})
            elif kind == "model_response":
                payload = self._payload(item)
                messages.append(
                    {
                        "role": "assistant",
                        "content": payload.get("content") or None,
                        "tool_calls": [
                            {
                                "id": call["id"],
                                "type": "function",
                                "function": {
                                    "name": call["name"],
                                    "arguments": call.get("arguments", "{}"),
                                },
                            }
                            for call in payload.get("tool_calls") or []
                        ],
                    }
                )
            else:
                payload = self._payload(item)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": payload.get("tool_call_id", "unknown"),
                        "content": canonical_json({"ok": True, "result": payload.get("result")}),
                    }
                )
        return messages

    def _build_messages(
        self,
        *,
        task: TaskRecord,
        workspace_display_name: str,
        run_steps: list[AgentStep],
        now: datetime,
        candidate_revision: int,
        previous_plan,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_POLICY},
            {
                "role": "system",
                "content": build_runtime_context(
                    now=now,
                    workspace_display_name=workspace_display_name,
                    candidate_revision=candidate_revision,
                    previous_plan=previous_plan,
                ),
            },
            {"role": "user", "content": task.user_command},
        ]
        all_messages = self.tasks.list_messages(task.id)
        user_followups = [message for message in all_messages if message.role == "user"][1:]
        events: list[tuple[str, int, int, str, Any]] = []
        for step in run_steps:
            if step.step_kind in {"model_response", "tool_result"}:
                events.append((step.created_at or "", 0, step.seq, "step", step))
        for message in user_followups:
            events.append((message.created_at or "", 1, message.id, "user", message))
        events.sort(key=lambda event: (event[0], event[1], event[2]))
        for _, _, _, event_kind, event_item in events:
            if event_kind == "user":
                messages.append({"role": "user", "content": event_item.content})
                continue
            step: AgentStep = event_item
            payload = self._payload(step)
            if step.step_kind == "model_response":
                if step.status == "ok" and payload.get("tool_calls"):
                    raw_calls = payload["tool_calls"]
                    messages.append(
                        {
                            "role": "assistant",
                            "content": payload.get("content") or None,
                            "tool_calls": [
                                {
                                    "id": item["id"],
                                    "type": "function",
                                    "function": {
                                        "name": item["name"],
                                        "arguments": item.get("arguments", "{}"),
                                    },
                                }
                                for item in raw_calls
                            ],
                        }
                    )
                else:
                    messages.append(
                        {
                            "role": "assistant",
                            "content": payload.get("content") or "（上一轮未返回有效工具调用）",
                        }
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": "上一轮输出无效：每次必须且只能调用一个已声明的结构化工具。",
                        }
                    )
            elif step.step_kind == "tool_result":
                if step.status == "ok":
                    content = canonical_json({"ok": True, "result": payload.get("result")})
                else:
                    content = canonical_json(
                        {"ok": False, "error": payload.get("error") or payload.get("result")}
                    )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": payload.get("tool_call_id", "unknown"),
                        "content": content,
                    }
                )
        return messages

    def _fail(self, task_id: str, error_code: str, message: str | None = None) -> TaskRecord:
        title, default_message = user_error(error_code)
        detail = message if message and error_code in {"MODEL_NOT_CONFIGURED", "WORKSPACE_INVALID"} else default_message
        task = self.tasks.set_status(
            task_id,
            "failed",
            error_code=error_code,
            result={"title": title, "message": detail, "error_code": error_code, "file_changes": 0},
            finished=True,
            clear_active=True,
        )
        self.tasks.add_message(
            task_id,
            "assistant",
            "text",
            f"{title}：{detail}",
            {"error_code": error_code, "is_error": True},
        )
        get_logger(__name__, task_id).warning("task failed code=%s", error_code)
        return task

    def _finalize_cancelled(self, task_id: str) -> TaskRecord:
        title, message = user_error("TASK_CANCELLED")
        task = self.tasks.set_status(
            task_id,
            "cancelled",
            error_code="TASK_CANCELLED",
            result={"title": title, "message": message, "error_code": "TASK_CANCELLED", "file_changes": 0},
            finished=True,
            clear_active=True,
        )
        self.tasks.add_message(
            task_id,
            "assistant",
            "text",
            f"{title}：{message}",
            {"error_code": "TASK_CANCELLED", "is_cancel": True},
        )
        return task

