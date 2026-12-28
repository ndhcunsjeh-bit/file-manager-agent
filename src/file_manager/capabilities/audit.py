"""操作审计日志：数据库 + 哈希链 JSONL 双写，可查询、可导出、可校验是否被篡改。

每一次移动、重命名、删除、恢复、同步、转换、快照与远程指令都会留痕；
JSONL 账本每行都包含上一行的摘要，形成哈希链，任何中间篡改都会导致校验失败。
"""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from file_manager.config import AUDIT_EXPORT_MAX_ROWS
from file_manager.core.schemas import canonical_json
from file_manager.storage.capability_repos import AuditRepository

GENESIS = "0" * 64
CSV_COLUMNS = ("id", "at", "actor", "action", "target", "risk", "approved", "task_id", "detail")


@dataclass
class AuditSummary:
    total: int
    by_action: dict[str, int]
    by_risk: dict[str, int]
    by_day: dict[str, int]
    last_at: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "by_action": self.by_action,
            "by_risk": self.by_risk,
            "by_day": self.by_day,
            "last_at": self.last_at,
        }


class AuditLog:
    def __init__(self, repository: AuditRepository, ledger_path: str | Path | None = None):
        self.repository = repository
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self._last_digest: str | None = None

    # -- 记录 ---------------------------------------------------------------
    def record(
        self,
        *,
        action: str,
        target: str | None = None,
        detail: dict[str, Any] | None = None,
        risk: str = "low",
        approved: bool = False,
        actor: str = "app",
        task_id: str | None = None,
    ) -> int:
        row_id = self.repository.record(
            action=action, target=target, detail=detail or {}, risk=risk,
            approved=approved, actor=actor, task_id=task_id,
        )
        if self.ledger_path is not None:
            try:
                self._append_ledger(
                    {
                        "id": row_id,
                        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                        "actor": actor,
                        "action": action,
                        "target": target or "",
                        "risk": risk,
                        "approved": approved,
                        "task_id": task_id or "",
                        "detail": detail or {},
                    }
                )
            except OSError:
                pass
        return row_id

    def _append_ledger(self, payload: dict[str, Any]) -> str:
        assert self.ledger_path is not None
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        previous = self._last_digest if self._last_digest is not None else self._tail_digest()
        body = canonical_json(payload)
        digest = hashlib.sha256((previous + body).encode("utf-8")).hexdigest()
        line = canonical_json({**payload, "prev": previous, "hash": digest})
        with self.ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        self._last_digest = digest
        return digest

    def _tail_digest(self) -> str:
        assert self.ledger_path is not None
        if not self.ledger_path.exists():
            return GENESIS
        last = GENESIS
        try:
            with self.ledger_path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        last = json.loads(line).get("hash") or last
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return GENESIS
        return last

    # -- 查询 ---------------------------------------------------------------
    def query(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repository.query(**kwargs)

    def summarize(self, *, limit: int = 2000) -> AuditSummary:
        rows = self.repository.query(limit=limit)
        by_action: dict[str, int] = {}
        by_risk: dict[str, int] = {}
        by_day: dict[str, int] = {}
        for row in rows:
            by_action[row["action"]] = by_action.get(row["action"], 0) + 1
            by_risk[row["risk"]] = by_risk.get(row["risk"], 0) + 1
            day = (row["at"] or "")[:10]
            if day:
                by_day[day] = by_day.get(day, 0) + 1
        return AuditSummary(
            total=self.repository.count(),
            by_action=dict(sorted(by_action.items(), key=lambda item: -item[1])),
            by_risk=by_risk,
            by_day=dict(sorted(by_day.items())[-30:]),
            last_at=rows[0]["at"] if rows else None,
        )

    # -- 导出 ---------------------------------------------------------------
    def export(self, destination: str | Path, *, fmt: str = "json", **filters: Any) -> dict[str, Any]:
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self.repository.query(limit=min(int(filters.pop("limit", AUDIT_EXPORT_MAX_ROWS)), AUDIT_EXPORT_MAX_ROWS), **filters)
        if fmt == "csv":
            with target.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(CSV_COLUMNS))
                writer.writeheader()
                for row in rows:
                    writer.writerow(
                        {
                            "id": row.get("id"),
                            "at": row.get("at"),
                            "actor": row.get("actor"),
                            "action": row.get("action"),
                            "target": row.get("target"),
                            "risk": row.get("risk"),
                            "approved": row.get("approved"),
                            "task_id": row.get("task_id"),
                            "detail": canonical_json(row.get("detail") or {}),
                        }
                    )
        else:
            target.write_text(
                json.dumps({"exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                            "count": len(rows), "records": rows}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return {"output": str(target), "format": fmt, "rows": len(rows)}

    # -- 校验 ---------------------------------------------------------------
    def verify_ledger(self) -> dict[str, Any]:
        if self.ledger_path is None or not self.ledger_path.exists():
            return {"ok": True, "checked": 0, "message": "尚未生成 JSONL 账本"}
        previous = GENESIS
        checked = 0
        with self.ledger_path.open("r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    return {"ok": False, "checked": checked, "message": "第 " + str(number) + " 行不是合法 JSON"}
                claimed = record.pop("hash", "")
                stated_prev = record.pop("prev", "")
                if stated_prev != previous:
                    return {"ok": False, "checked": checked,
                            "message": "第 " + str(number) + " 行的前序摘要不匹配，账本可能被篡改或截断"}
                digest = hashlib.sha256((previous + canonical_json(record)).encode("utf-8")).hexdigest()
                if digest != claimed:
                    return {"ok": False, "checked": checked, "message": "第 " + str(number) + " 行摘要校验失败"}
                previous = digest
                checked += 1
        return {"ok": True, "checked": checked, "message": "哈希链校验通过，账本未被篡改"}

    def clear(self) -> int:
        if self.ledger_path is not None and self.ledger_path.exists():
            self._last_digest = None
        return self.repository.clear()
