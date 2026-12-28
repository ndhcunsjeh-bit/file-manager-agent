"""智能截图管理（v1.3.0）的数据库仓储。

对应 SCHEMA_V6：衍生分析、标签、实体、分组、BM25 词元、重复来源、反馈与隔离区。
与既有 ScreenshotRepository（screenshot 主表）配合使用，不改动 v1.1 截图库的既有字段与语义。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Iterable, Sequence

from file_manager.core.schemas import canonical_json
from file_manager.storage.database import Database, utc_now_iso


def new_id(prefix: str = "") -> str:
    value = uuid.uuid4().hex
    return prefix + "_" + value if prefix else value


def _row(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _bool_or_none(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(int(value))


ANALYSIS_COLUMNS = (
    "semantic_name", "name_source", "scene", "scene_evidence", "scene_confidence",
    "project", "summary", "source_app", "ocr_engine", "ephemeral_kind", "ephemeral_reason", "ephemeral_confidence",
    "width", "height", "orientation", "aspect_ratio", "brightness", "dominant_color",
    "color_style", "dhash", "ahash", "has_face", "has_chart", "has_qr", "is_long",
    "visual_json", "quarantined", "analyzed_at",
)


def _analysis_from_row(row: sqlite3.Row) -> dict[str, Any]:
    data = _row(row)
    try:
        visual = json.loads(data.pop("visual_json", "{}") or "{}")
    except json.JSONDecodeError:
        visual = {}
    data["visual"] = visual if isinstance(visual, dict) else {}
    for key in ("has_face", "has_chart", "has_qr"):
        data[key] = _bool_or_none(data.get(key))
    data["is_long"] = bool(data.get("is_long"))
    data["quarantined"] = bool(data.get("quarantined"))
    return data


class ScreenshotAnalysisRepository:
    def __init__(self, db: Database):
        self.db = db

    def get(self, screenshot_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM screenshot_analysis WHERE screenshot_id = ?", (screenshot_id,)
            ).fetchone()
        return _analysis_from_row(row) if row else None

    def get_many(self, screenshot_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        if not screenshot_ids:
            return {}
        marks = ",".join("?" * len(screenshot_ids))
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM screenshot_analysis WHERE screenshot_id IN (" + marks + ")",
                tuple(screenshot_ids),
            ).fetchall()
        return {row["screenshot_id"]: _analysis_from_row(row) for row in rows}

    def all(self, *, include_quarantined: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM screenshot_analysis"
        if not include_quarantined:
            sql += " WHERE quarantined = 0"
        with self.db.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [_analysis_from_row(row) for row in rows]

    def upsert(self, screenshot_id: str, **fields: Any) -> None:
        unknown = set(fields) - set(ANALYSIS_COLUMNS)
        if unknown:
            raise ValueError("unsupported screenshot_analysis columns: " + str(sorted(unknown)))
        payload: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "visual_json" and isinstance(value, dict):
                payload[key] = canonical_json(value)
            elif isinstance(value, bool):
                payload[key] = 1 if value else 0
            else:
                payload[key] = value
        now = utc_now_iso()
        payload.setdefault("analyzed_at", now)
        payload["updated_at"] = now
        columns = ["screenshot_id", *payload.keys()]
        placeholders = ",".join("?" * len(columns))
        updates = ", ".join(key + "=excluded." + key for key in payload)
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO screenshot_analysis(" + ",".join(columns) + ") VALUES (" + placeholders + ") "
                    "ON CONFLICT(screenshot_id) DO UPDATE SET " + updates,
                    (screenshot_id, *payload.values()),
                )

    def set_quarantined(self, screenshot_id: str, flag: bool) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE screenshot_analysis SET quarantined = ?, updated_at = ? WHERE screenshot_id = ?",
                    (1 if flag else 0, utc_now_iso(), screenshot_id),
                )

    def count(self) -> int:
        with self.db.connection() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM screenshot_analysis").fetchone()[0])

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_analysis")
        return cursor.rowcount or 0


class ScreenshotTagRepository:
    MAX_PER_SCREENSHOT = 16

    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _clean(tags: Iterable[str]) -> list[str]:
        out: list[str] = []
        for tag in tags or []:
            value = str(tag or "").strip()[:24]
            if value and value not in out:
                out.append(value)
        return out[: ScreenshotTagRepository.MAX_PER_SCREENSHOT]

    def set_tags(
        self, screenshot_id: str, tags: Iterable[str], *, source: str = "rule", confidence: float | None = None
    ) -> list[str]:
        cleaned = self._clean(tags)
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "DELETE FROM screenshot_tag WHERE screenshot_id = ? AND source = ?",
                    (screenshot_id, source),
                )
                for tag in cleaned:
                    conn.execute(
                        "INSERT OR REPLACE INTO screenshot_tag(screenshot_id, tag, source, confidence, created_at) "
                        "VALUES (?,?,?,?,?)",
                        (screenshot_id, tag, source, confidence, now),
                    )
        return cleaned

    def replace_all(self, screenshot_id: str, tags: Iterable[str], *, source: str = "manual") -> list[str]:
        cleaned = self._clean(tags)
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM screenshot_tag WHERE screenshot_id = ?", (screenshot_id,))
                for tag in cleaned:
                    conn.execute(
                        "INSERT OR REPLACE INTO screenshot_tag(screenshot_id, tag, source, confidence, created_at) "
                        "VALUES (?,?,?,?,?)",
                        (screenshot_id, tag, source, 1.0, now),
                    )
        return cleaned

    def tags_for(self, screenshot_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT tag, source, confidence, created_at FROM screenshot_tag WHERE screenshot_id = ? ORDER BY tag",
                (screenshot_id,),
            ).fetchall()
        return [_row(row) for row in rows]

    def tags_for_many(self, screenshot_ids: Sequence[str]) -> dict[str, list[str]]:
        if not screenshot_ids:
            return {}
        marks = ",".join("?" * len(screenshot_ids))
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT screenshot_id, tag FROM screenshot_tag WHERE screenshot_id IN (" + marks + ") "
                "ORDER BY tag",
                tuple(screenshot_ids),
            ).fetchall()
        out: dict[str, list[str]] = {}
        for row in rows:
            out.setdefault(row["screenshot_id"], []).append(row["tag"])
        return out

    def count_tagged(self) -> int:
        with self.db.connection() as conn:
            return int(conn.execute("SELECT COUNT(DISTINCT screenshot_id) FROM screenshot_tag").fetchone()[0])

    def counts(self) -> list[tuple[str, int]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT tag, COUNT(*) AS n FROM screenshot_tag GROUP BY tag ORDER BY n DESC, tag"
            ).fetchall()
        return [(row["tag"], int(row["n"])) for row in rows]

    def remove(self, screenshot_id: str, tag: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "DELETE FROM screenshot_tag WHERE screenshot_id = ? AND tag = ?", (screenshot_id, tag)
                )

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_tag")
        return cursor.rowcount or 0


ENTITY_KINDS = (
    "date", "time", "amount", "person", "company", "order_no", "invoice_no",
    "url", "email", "phone", "verification_code", "address", "project",
)


class ScreenshotEntityRepository:
    def __init__(self, db: Database):
        self.db = db

    def replace_all(self, screenshot_id: str, entities: Iterable[dict[str, Any]], *, source: str = "rule") -> int:
        rows: list[tuple] = []
        seen: set[tuple[str, str]] = set()
        now = utc_now_iso()
        for item in entities or []:
            kind = str(item.get("kind") or "").strip()[:30]
            value = str(item.get("value") or "").strip()[:200]
            if not kind or not value:
                continue
            normalized = str(item.get("normalized") or value).strip()[:200]
            key = (kind, value)
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                (
                    new_id("se"), screenshot_id, kind, value, normalized,
                    float(item.get("confidence") or 0.8), str(item.get("source") or source),
                    now,
                )
            )
            if len(rows) >= 80:
                break
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM screenshot_entity WHERE screenshot_id = ?", (screenshot_id,))
                if rows:
                    conn.executemany(
                        "INSERT INTO screenshot_entity(id, screenshot_id, kind, value, normalized, confidence, "
                        "source, created_at) VALUES (?,?,?,?,?,?,?,?)",
                        rows,
                    )
        return len(rows)

    def for_screenshot(self, screenshot_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM screenshot_entity WHERE screenshot_id = ? ORDER BY kind, value",
                (screenshot_id,),
            ).fetchall()
        return [_row(row) for row in rows]

    def for_many(self, screenshot_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        if not screenshot_ids:
            return {}
        marks = ",".join("?" * len(screenshot_ids))
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM screenshot_entity WHERE screenshot_id IN (" + marks + ") ORDER BY kind, value",
                tuple(screenshot_ids),
            ).fetchall()
        out: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            out.setdefault(row["screenshot_id"], []).append(_row(row))
        return out

    def kinds(self) -> list[tuple[str, int]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT kind, COUNT(*) AS n FROM screenshot_entity GROUP BY kind ORDER BY n DESC, kind"
            ).fetchall()
        return [(row["kind"], int(row["n"])) for row in rows]

    def values(self, kind: str, limit: int = 80) -> list[tuple[str, int]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT COALESCE(normalized, value) AS v, COUNT(*) AS n FROM screenshot_entity "
                "WHERE kind = ? GROUP BY v ORDER BY n DESC, v LIMIT ?",
                (kind, limit),
            ).fetchall()
        return [(row["v"], int(row["n"])) for row in rows]

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_entity")
        return cursor.rowcount or 0


class ScreenshotGroupRepository:
    def __init__(self, db: Database):
        self.db = db

    def replace_topic_groups(self, groups: Sequence[dict[str, Any]]) -> int:
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM screenshot_group WHERE kind IN ('topic', 'project', 'meeting')")
                for group in groups:
                    group_id = str(group.get("id") or new_id("sgrp"))
                    conn.execute(
                        "INSERT INTO screenshot_group(id, kind, name, key, start_at, end_at, size, detail_json, "
                        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            group_id, group.get("kind") or "topic", group.get("name") or "相关截图",
                            group.get("key") or group_id, group.get("start_at"), group.get("end_at"),
                            int(group.get("size") or len(group.get("members") or [])),
                            canonical_json(group.get("detail") or {}), now, now,
                        ),
                    )
                    conn.executemany(
                        "INSERT OR IGNORE INTO screenshot_group_member(group_id, screenshot_id, score) VALUES (?,?,?)",
                        [(group_id, member["screenshot_id"], float(member.get("score") or 1.0)) for member in group.get("members") or []],
                    )
        return len(groups)

    def list_groups(self, *, kinds: Sequence[str] | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM screenshot_group"
        params: list[Any] = []
        if kinds:
            sql += " WHERE kind IN (" + ",".join("?" * len(kinds)) + ")"
            params.extend(kinds)
        sql += " ORDER BY COALESCE(start_at, created_at) DESC"
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            member_rows = conn.execute(
                "SELECT group_id, screenshot_id, score FROM screenshot_group_member ORDER BY score DESC"
            ).fetchall()
        members: dict[str, list[dict[str, Any]]] = {}
        for row in member_rows:
            members.setdefault(row["group_id"], []).append(
                {"screenshot_id": row["screenshot_id"], "score": float(row["score"] or 1.0)}
            )
        out: list[dict[str, Any]] = []
        for row in rows:
            data = _row(row)
            try:
                data["detail"] = json.loads(data.pop("detail_json", "{}") or "{}")
            except json.JSONDecodeError:
                data["detail"] = {}
            data["members"] = members.get(row["id"], [])
            data["size"] = len(data["members"])
            out.append(data)
        return out

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_group")
        return cursor.rowcount or 0


class ScreenshotTokenRepository:
    """截图全文检索的词元表（BM25 词频），由 ScreenshotService 在分析后写入。"""

    def __init__(self, db: Database):
        self.db = db

    def replace(self, screenshot_id: str, fields: dict[str, dict[str, int]]) -> None:
        rows = [
            (token, screenshot_id, field, int(tf))
            for field, tokens in fields.items()
            for token, tf in tokens.items()
        ]
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM screenshot_token WHERE screenshot_id = ?", (screenshot_id,))
                if rows:
                    conn.executemany(
                        "INSERT OR REPLACE INTO screenshot_token(token, screenshot_id, field, tf) VALUES (?,?,?,?)",
                        rows,
                    )

    def all_for(self, screenshot_ids: Sequence[str]) -> dict[str, dict[str, dict[str, int]]]:
        if not screenshot_ids:
            return {}
        marks = ",".join("?" * len(screenshot_ids))
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT screenshot_id, token, field, tf FROM screenshot_token WHERE screenshot_id IN (" + marks + ")",
                tuple(screenshot_ids),
            ).fetchall()
        out: dict[str, dict[str, dict[str, int]]] = {}
        for row in rows:
            out.setdefault(row["screenshot_id"], {}).setdefault(row["field"], {})[row["token"]] = int(row["tf"])
        return out

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_token")
        return cursor.rowcount or 0


class ScreenshotDupSourceRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(
        self,
        *,
        sha256: str,
        source_path: str,
        source_path_key: str,
        existing_screenshot_id: str | None,
        size_bytes: int,
        source_mtime_ns: int,
        captured_at: str | None,
    ) -> bool:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO screenshot_dup_source(id, sha256, source_path, source_path_key, "
                    "existing_screenshot_id, size_bytes, source_mtime_ns, captured_at, quarantined, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,0,?)",
                    (
                        new_id("sdup"), sha256, source_path, source_path_key, existing_screenshot_id,
                        size_bytes, source_mtime_ns, captured_at, utc_now_iso(),
                    ),
                )
                return bool(cursor.rowcount)

    def list_all(self, *, include_quarantined: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM screenshot_dup_source"
        if not include_quarantined:
            sql += " WHERE quarantined = 0"
        sql += " ORDER BY captured_at DESC, created_at DESC"
        with self.db.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [_row(row) for row in rows]

    def get(self, item_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM screenshot_dup_source WHERE id = ?", (item_id,)).fetchone()
        return _row(row) if row else None

    def mark_quarantined(self, item_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("UPDATE screenshot_dup_source SET quarantined = 1 WHERE id = ?", (item_id,))

    def mark_restored(self, item_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("UPDATE screenshot_dup_source SET quarantined = 0 WHERE id = ?", (item_id,))

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_dup_source")
        return cursor.rowcount or 0


class ScreenshotFeedbackRepository:
    def __init__(self, db: Database):
        self.db = db

    def record(
        self,
        *,
        screenshot_id: str | None,
        kind: str,
        original: str | None = None,
        corrected: str | None = None,
        accepted: bool = True,
    ) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    "INSERT INTO screenshot_feedback(screenshot_id, kind, original, corrected, accepted, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        screenshot_id, kind[:30], (original or "")[:200], (corrected or "")[:200],
                        1 if accepted else 0, utc_now_iso(),
                    ),
                )
                return int(cursor.lastrowid or 0)

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM screenshot_feedback ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for row in rows:
            data = _row(row)
            data["accepted"] = bool(data.get("accepted"))
            out.append(data)
        return out

    def stats(self) -> dict[str, Any]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT kind, accepted, COUNT(*) AS n FROM screenshot_feedback GROUP BY kind, accepted"
            ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for row in rows:
            bucket = out.setdefault(row["kind"], {"accepted": 0, "rejected": 0})
            bucket["accepted" if row["accepted"] else "rejected"] += int(row["n"])
        return out

    def hints(self, limit: int = 8) -> dict[str, Any]:
        """把最近的人工纠正整理成提示词与本地规则可用的提示。"""
        recent = self.recent(limit=40)
        name_corrections: list[dict[str, str]] = []
        rejected_tags: list[str] = []
        accepted_tags: list[str] = []
        for item in recent:
            if item["kind"] == "name" and item.get("corrected") and len(name_corrections) < limit:
                name_corrections.append(
                    {"original": str(item.get("original") or "")[:60], "corrected": str(item["corrected"])[:60]}
                )
            elif item["kind"] == "tag_remove" and item.get("original") and item["original"] not in rejected_tags:
                rejected_tags.append(str(item["original"])[:24])
            elif item["kind"] == "tag_add" and item.get("corrected") and item["corrected"] not in accepted_tags:
                accepted_tags.append(str(item["corrected"])[:24])
        return {
            "name_corrections": name_corrections,
            "rejected_tags": rejected_tags[:12],
            "accepted_tags": accepted_tags[:12],
        }

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_feedback")
        return cursor.rowcount or 0


class ScreenshotQuarantineRepository:
    def __init__(self, db: Database):
        self.db = db

    def create_batch(self, *, label: str, kind: str) -> str:
        batch_id = new_id("sqb")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO screenshot_quarantine_batch(id, label, kind, item_count, total_bytes, created_at) "
                    "VALUES (?,?,?,0,0,?)",
                    (batch_id, label[:120], kind[:40], utc_now_iso()),
                )
        return batch_id

    def add_item(
        self,
        *,
        batch_id: str,
        screenshot_id: str | None,
        source_kind: str,
        origin_path: str,
        quarantine_path: str,
        size_bytes: int,
        reason: str,
        dup_source_id: str | None = None,
    ) -> str:
        item_id = new_id("sqi")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO screenshot_quarantine(id, batch_id, screenshot_id, dup_source_id, source_kind, "
                    "origin_path, quarantine_path, size_bytes, reason, status, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        item_id, batch_id, screenshot_id, dup_source_id, source_kind, origin_path,
                        quarantine_path, int(size_bytes), reason[:300], "quarantined", utc_now_iso(),
                    ),
                )
        return item_id

    def finalize_batch(self, batch_id: str, *, item_count: int, total_bytes: int) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE screenshot_quarantine_batch SET item_count = ?, total_bytes = ? WHERE id = ?",
                    (item_count, total_bytes, batch_id),
                )

    def list_batches(self, *, include_restored: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM screenshot_quarantine_batch"
        if not include_restored:
            sql += " WHERE restored_at IS NULL"
        sql += " ORDER BY created_at DESC"
        with self.db.connection() as conn:
            batches = conn.execute(sql).fetchall()
            items = conn.execute("SELECT * FROM screenshot_quarantine ORDER BY created_at").fetchall()
        by_batch: dict[str, list[dict[str, Any]]] = {}
        for row in items:
            by_batch.setdefault(row["batch_id"], []).append(_row(row))
        out: list[dict[str, Any]] = []
        for row in batches:
            data = _row(row)
            data["items"] = by_batch.get(row["id"], [])
            out.append(data)
        return out

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        for batch in self.list_batches(include_restored=True):
            if batch["id"] == batch_id:
                return batch
        return None

    def items(self, batch_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM screenshot_quarantine WHERE batch_id = ? ORDER BY created_at", (batch_id,)
            ).fetchall()
        return [_row(row) for row in rows]

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM screenshot_quarantine WHERE id = ?", (item_id,)).fetchone()
        return _row(row) if row else None

    def mark_item(self, item_id: str, *, status: str, restored: bool = False) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE screenshot_quarantine SET status = ?, restored_at = ? WHERE id = ?",
                    (status, utc_now_iso() if restored else None, item_id),
                )

    def mark_batch_restored(self, batch_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE screenshot_quarantine_batch SET restored_at = ? WHERE id = ?",
                    (utc_now_iso(), batch_id),
                )

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM screenshot_quarantine_batch")
        return cursor.rowcount or 0
