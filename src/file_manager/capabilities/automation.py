"""自动化：规则引擎（“当 X 发生时做 Y”）、定时调度、目录监控联动与流水线执行。

安全策略：
- 规则默认 needs_approval=True，自动触发时只生成“待确认”的运行记录，不直接动文件；
- 只有明确标记为安全（建索引、建快照、生成报告、通知）的动作才允许自动执行；
- 每次运行都会写 automation_run 与审计日志，可追溯。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence

from file_manager.core.errors import AppError
from file_manager.storage.capability_repos import RuleRepository
from file_manager.storage.database import utc_now_iso

TRIGGER_KINDS = ("manual", "schedule", "watch", "startup")

# 动作白名单：needs_model 表示必须配置模型；auto_safe 表示可无人值守自动执行
ACTION_SPECS: dict[str, dict[str, Any]] = {
    "reindex": {"label": "重建目录索引", "auto_safe": True, "needs_model": False,
                "params": {"root": "str"}},
    "create_snapshot": {"label": "创建版本快照", "auto_safe": True, "needs_model": False,
                        "params": {"root": "str", "label": "str"}},
    "organize_by_type": {"label": "按类型归档", "auto_safe": False, "needs_model": False,
                         "params": {"root": "str", "dry_run": "bool"}},
    "quarantine_duplicates": {"label": "隔离完全重复文件", "auto_safe": False, "needs_model": False,
                              "params": {"root": "str", "dry_run": "bool"}},
    "cleanup_junk": {"label": "清理临时/缓存/损坏文件", "auto_safe": False, "needs_model": False,
                     "params": {"root": "str", "flags": "list", "dry_run": "bool"}},
    "convert": {"label": "批量格式转换", "auto_safe": False, "needs_model": False,
                "params": {"root": "str", "extensions": "list", "target": "str", "out_dir": "str"}},
    "cloud_sync": {"label": "同步到云端", "auto_safe": False, "needs_model": False,
                   "params": {"target_id": "str"}},
    "auto_tag": {"label": "智能打标签", "auto_safe": True, "needs_model": True,
                 "params": {"root": "str", "limit": "int"}},
    "extract_key_info": {"label": "提取关键信息", "auto_safe": True, "needs_model": True,
                         "params": {"root": "str", "limit": "int"}},
    "weekly_report": {"label": "生成周报", "auto_safe": True, "needs_model": True, "params": {}},
    "agent_task": {"label": "交给整理 Agent 规划", "auto_safe": False, "needs_model": True,
                   "params": {"prompt": "str"}},
    "notify": {"label": "仅提示", "auto_safe": True, "needs_model": False, "params": {"message": "str"}},
}

_TIME_WORDS = {
    "每天": "daily", "每日": "daily", "天天": "daily",
    "每周": "weekly", "每星期": "weekly", "每周一": "weekly",
    "每小时": "hourly", "每时每刻": "hourly",
    "每月": "monthly", "每个月": "monthly",
    "每5分钟": "interval", "每五分钟": "interval", "每10分钟": "interval", "每十分钟": "interval",
    "每30分钟": "interval", "每半小时": "interval",
}
_INTERVAL_RE = re.compile(r"每\s*(\d+)\s*(分钟|小时|天|周)")
_AT_RE = re.compile(r"(\d{1,2})[:：点](\d{2})?")
_ACTION_WORDS: dict[str, tuple[str, ...]] = {
    "reindex": ("重建索引", "重新索引", "更新索引", "扫描一遍", "建索引"),
    "create_snapshot": ("快照", "存档点", "备份", "存档"),
    "organize_by_type": ("按类型归档", "按格式整理", "分类整理", "归类", "整理下载"),
    "quarantine_duplicates": ("去重", "重复文件", "清理重复", "只留一份"),
    "cleanup_junk": ("清理临时", "清理缓存", "清理垃圾", "清垃圾", "清空临时"),
    "convert": ("转成pdf", "转为pdf", "转换成pdf", "批量转换", "转pdf", "格式转换"),
    "cloud_sync": ("同步到云", "云同步", "上传到网盘", "同步网盘", "备份到云"),
    "auto_tag": ("打标签", "加标签", "标注", "智能标签"),
    "extract_key_info": ("提取关键信息", "抽取要点", "生成摘要"),
    "weekly_report": ("周报", "工作总结", "汇报"),
    "agent_task": ("整理", "归档", "交给agent"),
    "notify": ("提醒我", "通知我", "提示我"),
}


@dataclass
class RuleDraft:
    name: str
    trigger_kind: str
    trigger: dict[str, Any]
    action_kind: str
    action: dict[str, Any]
    description: str = ""
    needs_model: bool = False
    needs_approval: bool = True
    confidence: float = 1.0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "trigger_kind": self.trigger_kind,
            "trigger": self.trigger,
            "action_kind": self.action_kind,
            "action": self.action,
            "description": self.description,
            "needs_model": self.needs_model,
            "needs_approval": self.needs_approval,
            "confidence": self.confidence,
            "warnings": self.warnings,
        }


class RuleCompilationError(AppError):
    def __init__(self, message: str):
        super().__init__("RULE_UNPARSED", message)


def _action_from_text(text: str) -> tuple[str | None, float]:
    lowered = text.lower()
    for kind, words in _ACTION_WORDS.items():
        for word in words:
            if word in lowered:
                return kind, 0.9 if len(word) >= 3 else 0.7
    return None, 0.0


def compile_rule_from_text(text: str, *, now: datetime | None = None, default_root: str | None = None) -> RuleDraft:
    """确定性地把中文自然语言规则编译成结构化规则；解析不出来时如实报错。"""
    current = (now or datetime.now()).astimezone()
    raw = (text or "").strip()
    if not raw:
        raise RuleCompilationError("规则描述为空")
    action_kind, confidence = _action_from_text(raw)
    if action_kind is None:
        raise RuleCompilationError(
            "没能识别出要执行的动作；可用动作：" + "、".join(spec["label"] for spec in ACTION_SPECS.values())
        )
    trigger_kind = "manual"
    trigger: dict[str, Any] = {}
    lowered = raw.lower()
    for word, kind in _TIME_WORDS.items():
        if word in lowered:
            trigger_kind = "schedule"
            trigger["every"] = kind
            break
    if trigger_kind == "manual":
        interval = _INTERVAL_RE.search(raw)
        if interval:
            amount = int(interval.group(1))
            unit = interval.group(2)
            seconds = {"分钟": 60, "小时": 3600, "天": 86400, "周": 604800}[unit] * amount
            trigger_kind = "schedule"
            trigger["every"] = "interval"
            trigger["interval_seconds"] = seconds
    if trigger_kind == "manual" and any(word in raw for word in ("当", "一旦", "如果", "有新文件", "新增", "变化时")):
        trigger_kind = "watch"
        trigger["event_types"] = ["added", "modified"]
    if trigger_kind == "manual" and any(word in raw for word in ("启动时", "开机", "打开应用")):
        trigger_kind = "startup"
    at_match = _AT_RE.search(raw)
    if trigger_kind == "schedule":
        if at_match:
            hour = min(int(at_match.group(1)), 23)
            minute = min(int(at_match.group(2) or 0), 59)
            trigger["at"] = "%02d:%02d" % (hour, minute)
        else:
            trigger.setdefault("at", "09:00")
        if trigger.get("every") == "weekly":
            weekday_match = re.search(r"周([一二三四五六日天])", raw)
            mapping = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
            trigger["weekday"] = mapping.get(weekday_match.group(1), 0) if weekday_match else 0
    action: dict[str, Any] = {}
    if default_root:
        action["root"] = default_root
    root_match = re.search(r"(下载文件夹|下载目录|桌面|文档|Downloads|Desktop|Documents)", raw)
    if root_match:
        folder = root_match.group(1)
        mapping = {
            "下载文件夹": "Downloads", "下载目录": "Downloads", "Downloads": "Downloads",
            "桌面": "Desktop", "Desktop": "Desktop", "文档": "Documents", "Documents": "Documents",
        }
        action["known_folder"] = mapping.get(folder, folder)
        action.pop("root", None)
    if action_kind == "convert":
        target_match = re.search(r"(pdf|docx|txt|md|png|html)", lowered)
        action["target"] = target_match.group(1) if target_match else "pdf"
        ext_match = re.findall(r"(word|excel|ppt|docx|xlsx|pptx|doc|xls|ppt)", lowered)
        if ext_match:
            action["extensions"] = sorted(set(ext_match))
    if action_kind == "notify":
        action["message"] = raw[:200]
    if action_kind == "agent_task":
        action["prompt"] = raw[:500]
    if action_kind == "cleanup_junk":
        action.setdefault("dry_run", True)
    spec = ACTION_SPECS[action_kind]
    dry_run = action.get("dry_run")
    needs_approval = bool(not spec["auto_safe"] and dry_run is not True)
    warnings: list[str] = []
    if spec["needs_model"]:
        warnings.append("该动作需要已配置的模型 API 才能运行")
    if needs_approval:
        warnings.append("该动作会改动文件，自动触发时只会生成待确认记录，需要你在界面点确认")
    name = raw[:40] or spec["label"]
    return RuleDraft(
        name=name,
        trigger_kind=trigger_kind,
        trigger=trigger,
        action_kind=action_kind,
        action=action,
        description=raw[:300],
        needs_model=bool(spec["needs_model"]),
        needs_approval=needs_approval,
        confidence=round(confidence, 2),
        warnings=warnings,
    )


def next_due(trigger: dict[str, Any], *, now: datetime, last_run_at: str | None = None) -> datetime | None:
    every = str(trigger.get("every") or "daily")
    at_text = str(trigger.get("at") or "09:00")
    try:
        hour, minute = (int(part) for part in at_text.split(":"))
    except ValueError:
        hour, minute = 9, 0
    hour = max(0, min(hour, 23))
    minute = max(0, min(minute, 59))
    base = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if every == "hourly":
        candidate = now.replace(minute=minute, second=0, microsecond=0)
        if candidate <= now:
            candidate = candidate + timedelta(hours=1)
        return candidate
    if every == "interval":
        seconds = max(60, int(trigger.get("interval_seconds") or 3600))
        if not last_run_at:
            return now
        try:
            last = datetime.fromisoformat(last_run_at)
        except ValueError:
            return now
        if last.tzinfo is None:
            last = last.astimezone()
        return last + timedelta(seconds=seconds)
    if every == "daily":
        return base if base > now else base + timedelta(days=1)
    if every == "weekly":
        weekday = int(trigger.get("weekday") or 0)
        candidate = base + timedelta(days=(weekday - base.weekday()) % 7)
        return candidate if candidate > now else candidate + timedelta(days=7)
    if every == "monthly":
        candidate = base.replace(day=min(int(trigger.get("day") or 1), 28))
        if candidate <= now:
            month = candidate.month % 12 + 1
            year = candidate.year + (1 if candidate.month == 12 else 0)
            candidate = candidate.replace(year=year, month=month)
        return candidate
    return None


class AutomationService:
    def __init__(
        self,
        rules: RuleRepository,
        *,
        capabilities: Any = None,
        audit: Any = None,
        now_provider: Callable[[], datetime] | None = None,
    ):
        self.rules = rules
        self.capabilities = capabilities
        self.audit = audit
        self.now_provider = now_provider or (lambda: datetime.now().astimezone())

    # -- 规则 CRUD ----------------------------------------------------------
    def compile(self, text: str, *, default_root: str | None = None) -> RuleDraft:
        return compile_rule_from_text(text, now=self.now_provider(), default_root=default_root)

    def create_from_text(self, text: str, *, default_root: str | None = None, enabled: bool = True) -> dict[str, Any]:
        draft = self.compile(text, default_root=default_root)
        return self.create(draft, enabled=enabled)

    def create(self, draft: RuleDraft, *, enabled: bool = True) -> dict[str, Any]:
        if draft.action_kind not in ACTION_SPECS:
            raise RuleCompilationError("未知动作：" + draft.action_kind)
        if draft.trigger_kind not in TRIGGER_KINDS:
            raise RuleCompilationError("未知触发方式：" + draft.trigger_kind)
        existing = self.rules.list()
        if len(existing) >= 100:
            raise RuleCompilationError("规则数量已达上限（100 条），请先删除不用的规则")
        rule_id = self.rules.create(
            name=draft.name,
            description=draft.description,
            trigger_kind=draft.trigger_kind,
            trigger=draft.trigger,
            action_kind=draft.action_kind,
            action=draft.action,
            enabled=enabled,
            needs_model=draft.needs_model,
            needs_approval=draft.needs_approval,
        )
        if self.audit is not None:
            self.audit.record(action="rule_create", target=rule_id, detail=draft.to_dict(), risk="low")
        return self.rules.get(rule_id) or {"id": rule_id}

    def update(self, rule_id: str, **fields: Any) -> dict[str, Any] | None:
        self.rules.update(rule_id, **fields)
        return self.rules.get(rule_id)

    def delete(self, rule_id: str) -> None:
        self.rules.delete(rule_id)
        if self.audit is not None:
            self.audit.record(action="rule_delete", target=rule_id, risk="low")

    def list(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        out = []
        now = self.now_provider()
        for rule in self.rules.list(enabled_only=enabled_only):
            enriched = dict(rule)
            if rule["trigger_kind"] == "schedule":
                due = next_due(rule["trigger"], now=now, last_run_at=rule.get("last_run_at"))
                enriched["next_due"] = due.isoformat(timespec="seconds") if due else None
            enriched["action_label"] = ACTION_SPECS.get(rule["action_kind"], {}).get("label", rule["action_kind"])
            out.append(enriched)
        return out

    # -- 执行 ---------------------------------------------------------------
    def due_rules(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        current = now or self.now_provider()
        due: list[dict[str, Any]] = []
        for rule in self.rules.list(enabled_only=True):
            if rule["trigger_kind"] != "schedule":
                continue
            moment = next_due(rule["trigger"], now=current, last_run_at=rule.get("last_run_at"))
            if moment is not None and moment <= current:
                due.append(rule)
        return due

    def tick(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for rule in self.due_rules(now=now):
            runs.append(self.run(rule["id"], trigger_context={"trigger": "schedule"}, auto=True))
        return runs

    def handle_watch_events(self, events: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        if not events:
            return runs
        for rule in self.rules.list(enabled_only=True):
            if rule["trigger_kind"] != "watch":
                continue
            wanted = set(rule["trigger"].get("event_types") or ["added", "modified"])
            matched = [event for event in events if event.get("event_type") in wanted]
            if not matched:
                continue
            folder = rule["trigger"].get("folder")
            if folder:
                matched = [event for event in matched if str(event.get("path", "")).startswith(str(folder))]
            if not matched:
                continue
            runs.append(
                self.run(rule["id"], trigger_context={"trigger": "watch", "events": matched[:50]}, auto=True)
            )
        return runs

    def run(self, rule_id: str, *, trigger_context: dict[str, Any] | None = None, auto: bool = False, approved: bool = False) -> dict[str, Any]:
        rule = self.rules.get(rule_id)
        if rule is None:
            raise RuleCompilationError("规则不存在：" + rule_id)
        context = dict(trigger_context or {})
        started = utc_now_iso()
        # 需要审批的动作：无论手动还是自动触发，都必须显式 approved=True 才真正执行
        if rule["needs_approval"] and not approved:
            run_id = self.rules.record_run(
                rule_id, status="awaiting_approval",
                summary="已按规则准备好动作，等待你在“自动化”页确认",
                detail={"rule": rule, "context": context, "started_at": started},
            )
            if self.audit is not None:
                self.audit.record(action="rule_pending", target=rule_id,
                                  detail={"run_id": run_id, "action_kind": rule["action_kind"]}, risk="medium")
            return {"run_id": run_id, "status": "awaiting_approval", "rule": rule}
        if rule["needs_model"] and self.capabilities is not None and not self.capabilities.model_ready():
            run_id = self.rules.record_run(
                rule_id, status="skipped",
                summary="该动作需要模型 API，当前未配置，已跳过（未改动任何文件）",
                detail={"rule": rule, "context": context},
            )
            return {"run_id": run_id, "status": "skipped", "rule": rule}
        try:
            outcome = self._execute(rule, context)
            status = "ok" if outcome.get("ok", True) else "failed"
        except AppError as exc:
            outcome = {"ok": False, "error": str(exc), "code": getattr(exc, "code", None)}
            status = "failed"
        except Exception as exc:
            outcome = {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:300]}
            status = "failed"
        summary = str(outcome.get("summary") or outcome.get("error") or "已执行")
        run_id = self.rules.record_run(rule_id, status=status, summary=summary[:400], detail={"rule": rule, "context": context, "outcome": outcome})
        if self.audit is not None:
            self.audit.record(
                action="rule_run", target=rule_id,
                detail={"run_id": run_id, "action_kind": rule["action_kind"], "status": status,
                        "auto": auto, "approved": approved, "summary": summary[:400]},
                risk="medium" if rule["needs_approval"] else "low", approved=approved or not rule["needs_approval"],
            )
        return {"run_id": run_id, "status": status, "rule": rule, "outcome": outcome}

    def _execute(self, rule: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        kind = rule["action_kind"]
        params = dict(rule.get("action") or {})
        caps = self.capabilities
        if caps is None:
            return {"ok": False, "error": "自动化服务未接入能力层，无法执行 " + kind}
        params = caps.resolve_action_params(kind, params, context)
        handler = getattr(caps, "run_action", None)
        if handler is None:
            return {"ok": False, "error": "能力层没有实现动作 " + kind}
        outcome = handler(kind, params, context)
        if not isinstance(outcome, dict):
            outcome = {"ok": True, "result": outcome}
        outcome.setdefault("ok", True)
        outcome.setdefault("summary", ACTION_SPECS.get(kind, {}).get("label", kind) + " 已完成")
        return outcome

    def runs(self, rule_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return self.rules.list_runs(rule_id, limit=limit)

    def describe_actions(self) -> list[dict[str, Any]]:
        return [
            {"kind": kind, "label": spec["label"], "auto_safe": spec["auto_safe"],
             "needs_model": spec["needs_model"], "params": spec["params"]}
            for kind, spec in ACTION_SPECS.items()
        ]


def resolve_known_folder(name: str) -> str | None:
    mapping = {
        "Downloads": ("USERPROFILE", "Downloads"),
        "Desktop": ("USERPROFILE", "Desktop"),
        "Documents": ("USERPROFILE", "Documents"),
        "Pictures": ("USERPROFILE", "Pictures"),
    }
    entry = mapping.get(name)
    if entry is None:
        return None
    import os

    base = os.environ.get(entry[0])
    if not base:
        return None
    candidate = Path(base) / entry[1]
    return str(candidate) if candidate.exists() else str(candidate)


def rule_to_json(rule: dict[str, Any]) -> str:
    return json.dumps(rule, ensure_ascii=False, sort_keys=True)
