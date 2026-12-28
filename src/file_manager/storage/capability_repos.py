"""能力扩展相关的数据库仓储。

与既有 repositories.py 分开维护：新表全部来自 SCHEMA_V5，
不改动课件整理主线（工作区 / 文件索引 / 任务 / 审批 / 账本）的任何行为。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from file_manager.core.schemas import canonical_json
from file_manager.core.text import sanitize_unicode
from file_manager.storage.database import Database, utc_now_iso


def new_id(prefix: str = "") -> str:
    value = uuid.uuid4().hex
    return prefix + "_" + value if prefix else value


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def normalize_root(root: str | Path | None) -> str | None:
    """把调用方传入的目录规范化成入库时的形式（resolve 后的绝对路径）。

    Windows 上 tempfile/8.3 短名、末尾分隔符、相对路径都会导致同一目录出现多种写法，
    统一在这里归一，避免“索引里有、按目录查却查不到”。
    """
    if root is None:
        return None
    text = str(root).strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    try:
        return str(candidate.resolve())
    except OSError:
        return str(candidate)


# ---------------------------------------------------------------------------
# 指针目录（catalog）
# ---------------------------------------------------------------------------


@dataclass
class CatalogEntry:
    id: str
    root_path: str
    rel_path: str
    path_key: str
    name: str
    extension: str
    kind: str
    size_bytes: int
    mtime_ns: int
    ctime_ns: int
    sha256: str | None
    title: str | None
    author: str | None
    year: int | None
    excerpt: str
    ocr_text: str
    parse_status: str
    parse_error: str | None
    flags: list[str]
    present: bool
    token_count: int
    workspace_id: str | None = None
    indexed_at: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @property
    def abs_path(self) -> Path:
        return Path(self.root_path) / self.rel_path

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "root_path": self.root_path,
            "rel_path": self.rel_path,
            "name": self.name,
            "extension": self.extension,
            "kind": self.kind,
            "size_bytes": self.size_bytes,
            "mtime_ns": self.mtime_ns,
            "sha256": self.sha256,
            "title": self.title,
            "author": self.author,
            "year": self.year,
            "excerpt": self.excerpt,
            "ocr_text": self.ocr_text,
            "parse_status": self.parse_status,
            "parse_error": self.parse_error,
            "flags": list(self.flags),
            "present": self.present,
            "token_count": self.token_count,
            "workspace_id": self.workspace_id,
        }


def _entry_from_row(row: sqlite3.Row) -> CatalogEntry:
    try:
        flags = json.loads(row["flags"] or "[]")
    except json.JSONDecodeError:
        flags = []
    return CatalogEntry(
        id=row["id"],
        root_path=row["root_path"],
        rel_path=row["rel_path"],
        path_key=row["path_key"],
        name=row["name"],
        extension=row["extension"] or "",
        kind=row["kind"] or "other",
        size_bytes=int(row["size_bytes"] or 0),
        mtime_ns=int(row["mtime_ns"] or 0),
        ctime_ns=int(row["ctime_ns"] or 0),
        sha256=row["sha256"],
        title=row["title"],
        author=row["author"],
        year=row["year"],
        excerpt=row["excerpt"] or "",
        ocr_text=row["ocr_text"] or "",
        parse_status=row["parse_status"] or "none",
        parse_error=row["parse_error"],
        flags=[str(item) for item in flags] if isinstance(flags, list) else [],
        present=bool(row["present"]),
        token_count=int(row["token_count"] or 0),
        workspace_id=row["workspace_id"],
        indexed_at=row["indexed_at"],
        created_at=row["created_at"] or "",
        updated_at=row["updated_at"] or "",
    )


class CatalogRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert(self, entry: CatalogEntry) -> str:
        now = utc_now_iso()
        root_path = sanitize_unicode(entry.root_path)
        rel_path = sanitize_unicode(entry.rel_path)
        path_key = sanitize_unicode(entry.path_key)
        name = sanitize_unicode(entry.name)
        extension = sanitize_unicode(entry.extension)
        kind = sanitize_unicode(entry.kind)
        title = sanitize_unicode(entry.title) if entry.title is not None else None
        author = sanitize_unicode(entry.author) if entry.author is not None else None
        excerpt = sanitize_unicode(entry.excerpt)
        ocr_text = sanitize_unicode(entry.ocr_text)
        parse_status = sanitize_unicode(entry.parse_status)
        parse_error = sanitize_unicode(entry.parse_error) if entry.parse_error is not None else None
        flags = canonical_json([sanitize_unicode(item) for item in entry.flags])
        with self.db.connection() as conn:
            with conn:
                existing = conn.execute(
                    "SELECT id, created_at FROM catalog_entry WHERE root_path = ? AND path_key = ?",
                    (root_path, path_key),
                ).fetchone()
                entry_id = existing["id"] if existing else (entry.id or new_id("cat"))
                created_at = existing["created_at"] if existing else (entry.created_at or now)
                conn.execute(
                    """
                    INSERT INTO catalog_entry(
                        id, workspace_id, root_path, rel_path, path_key, name, extension, kind,
                        size_bytes, mtime_ns, ctime_ns, sha256, title, author, year, excerpt,
                        ocr_text, parse_status, parse_error, flags, present, token_count,
                        indexed_at, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(root_path, path_key) DO UPDATE SET
                        workspace_id=excluded.workspace_id, name=excluded.name,
                        extension=excluded.extension, kind=excluded.kind,
                        size_bytes=excluded.size_bytes, mtime_ns=excluded.mtime_ns,
                        ctime_ns=excluded.ctime_ns, sha256=excluded.sha256,
                        title=excluded.title, author=excluded.author, year=excluded.year,
                        excerpt=excluded.excerpt, ocr_text=excluded.ocr_text,
                        parse_status=excluded.parse_status, parse_error=excluded.parse_error,
                        flags=excluded.flags, present=excluded.present,
                        token_count=excluded.token_count, indexed_at=excluded.indexed_at,
                        updated_at=excluded.updated_at
                    """,
                    (
                        entry_id, entry.workspace_id, root_path, rel_path, path_key,
                        name, extension, kind, entry.size_bytes, entry.mtime_ns,
                        entry.ctime_ns, entry.sha256, title, author, entry.year,
                        excerpt, ocr_text, parse_status, parse_error,
                        flags, 1 if entry.present else 0, entry.token_count,
                        entry.indexed_at or now, created_at, now,
                    ),
                )
        return entry_id

    def bulk_upsert(self, entries: Iterable[CatalogEntry]) -> int:
        count = 0
        for entry in entries:
            self.upsert(entry)
            count += 1
        return count

    def get(self, entry_id: str) -> CatalogEntry | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM catalog_entry WHERE id = ?", (entry_id,)).fetchone()
        return _entry_from_row(row) if row else None

    def get_many(self, entry_ids: Sequence[str]) -> list[CatalogEntry]:
        if not entry_ids:
            return []
        marks = ",".join("?" * len(entry_ids))
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM catalog_entry WHERE id IN (" + marks + ")", tuple(entry_ids)
            ).fetchall()
        return [_entry_from_row(row) for row in rows]

    def find_by_path(self, root_path: str, path_key: str) -> CatalogEntry | None:
        root_path = normalize_root(root_path) or root_path
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM catalog_entry WHERE root_path = ? AND path_key = ?",
                (root_path, path_key),
            ).fetchone()
        return _entry_from_row(row) if row else None

    def replace_tokens(self, entry_id: str, fields: dict[str, dict[str, int]]) -> None:
        rows = [
            (token, entry_id, field, tf)
            for field, tokens in fields.items()
            for token, tf in tokens.items()
        ]
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM catalog_token WHERE entry_id = ?", (entry_id,))
                if rows:
                    conn.executemany(
                        "INSERT OR REPLACE INTO catalog_token(token, entry_id, field, tf) VALUES (?,?,?,?)",
                        rows,
                    )

    def postings(
        self, tokens: Sequence[str], *, entry_filter: Sequence[str] | None = None
    ) -> dict[str, dict[str, list[tuple[str, int]]]]:
        if not tokens:
            return {}
        marks = ",".join("?" * len(tokens))
        sql = "SELECT token, entry_id, field, tf FROM catalog_token WHERE token IN (" + marks + ")"
        params: list[Any] = list(tokens)
        if entry_filter is not None:
            if not entry_filter:
                return {}
            sql += " AND entry_id IN (" + ",".join("?" * len(entry_filter)) + ")"
            params.extend(entry_filter)
        out: dict[str, dict[str, list[tuple[str, int]]]] = {}
        with self.db.connection() as conn:
            for row in conn.execute(sql, tuple(params)):
                out.setdefault(row["token"], {}).setdefault(row["field"], []).append(
                    (row["entry_id"], int(row["tf"]))
                )
        return out

    def lengths(self, root_path: str | None = None) -> dict[str, int]:
        sql = "SELECT id, token_count FROM catalog_entry WHERE present = 1"
        params: tuple = ()
        if root_path:
            sql += " AND root_path = ?"
            params = (root_path,)
        with self.db.connection() as conn:
            return {row["id"]: int(row["token_count"] or 0) for row in conn.execute(sql, params)}

    def list_all(self, root_path: str | None = None, *, limit: int = 5000) -> list[CatalogEntry]:
        root_path = normalize_root(root_path)
        sql = "SELECT * FROM catalog_entry"
        params: list[Any] = []
        if root_path:
            sql += " WHERE root_path = ?"
            params.append(root_path)
        sql += " ORDER BY mtime_ns DESC LIMIT ?"
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [_entry_from_row(row) for row in rows]

    def query(
        self,
        *,
        root_path: str | None = None,
        entry_ids: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        extensions: Sequence[str] | None = None,
        authors: Sequence[str] | None = None,
        years: Sequence[int] | None = None,
        tags: Sequence[str] | None = None,
        flags: Sequence[str] | None = None,
        min_size: int | None = None,
        max_size: int | None = None,
        mtime_from: int | None = None,
        mtime_to: int | None = None,
        path_contains: str | None = None,
        present_only: bool = True,
        order_by: str = "mtime_ns DESC",
        limit: int = 100,
        offset: int = 0,
    ) -> list[CatalogEntry]:
        root_path = normalize_root(root_path)
        clauses: list[str] = []
        params: list[Any] = []
        if root_path:
            clauses.append("e.root_path = ?")
            params.append(root_path)
        if entry_ids is not None:
            if not entry_ids:
                return []
            clauses.append("e.id IN (" + ",".join("?" * len(entry_ids)) + ")")
            params.extend(entry_ids)
        if kinds:
            clauses.append("e.kind IN (" + ",".join("?" * len(kinds)) + ")")
            params.extend(kinds)
        if extensions:
            clauses.append("e.extension IN (" + ",".join("?" * len(extensions)) + ")")
            params.extend(extensions)
        if authors:
            clauses.append("e.author IN (" + ",".join("?" * len(authors)) + ")")
            params.extend(authors)
        if years:
            clauses.append("e.year IN (" + ",".join("?" * len(years)) + ")")
            params.extend(years)
        if tags:
            clauses.append(
                "(SELECT COUNT(DISTINCT t.tag) FROM catalog_tag t WHERE t.entry_id = e.id AND t.tag IN ("
                + ",".join("?" * len(tags))
                + ")) = ?"
            )
            params.extend(tags)
            params.append(len(tags))
        if flags:
            like = " OR ".join("e.flags LIKE ?" for _ in flags)
            clauses.append("(" + like + ")")
            params.extend(['%"' + flag + '"%' for flag in flags])
        if min_size is not None:
            clauses.append("e.size_bytes >= ?")
            params.append(min_size)
        if max_size is not None:
            clauses.append("e.size_bytes <= ?")
            params.append(max_size)
        if mtime_from is not None:
            clauses.append("e.mtime_ns >= ?")
            params.append(mtime_from)
        if mtime_to is not None:
            clauses.append("e.mtime_ns < ?")
            params.append(mtime_to)
        if path_contains:
            clauses.append("(e.rel_path LIKE ? COLLATE NOCASE OR e.name LIKE ? COLLATE NOCASE)")
            params.extend(["%" + path_contains + "%", "%" + path_contains + "%"])
        if present_only:
            clauses.append("e.present = 1")
        allowed_orders = {
            "mtime_ns DESC", "mtime_ns ASC", "size_bytes DESC", "size_bytes ASC",
            "name ASC", "created_at DESC",
        }
        order = order_by if order_by in allowed_orders else "mtime_ns DESC"
        sql = "SELECT e.* FROM catalog_entry e"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY " + order + " LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [_entry_from_row(row) for row in rows]

    def count(self, root_path: str | None = None) -> int:
        root_path = normalize_root(root_path)
        sql = "SELECT COUNT(*) AS n FROM catalog_entry"
        params: tuple = ()
        if root_path:
            sql += " WHERE root_path = ? AND present = 1"
            params = (root_path,)
        else:
            sql += " WHERE present = 1"
        with self.db.connection() as conn:
            return int(conn.execute(sql, params).fetchone()["n"])

    def facet_counts(self, root_path: str | None = None) -> dict[str, dict[str, int]]:
        root_path = normalize_root(root_path)
        out: dict[str, dict[str, int]] = {"kind": {}, "extension": {}, "author": {}, "year": {}, "flag": {}}
        where = " WHERE root_path = ? AND " if root_path else " WHERE "
        params: tuple = (root_path,) if root_path else ()
        with self.db.connection() as conn:
            for column in ("kind", "extension", "author", "year"):
                sql = (
                    "SELECT " + column + " AS key, COUNT(*) AS n FROM catalog_entry"
                    + where + column + " IS NOT NULL AND " + column + " <> '' "
                    + "GROUP BY " + column + " ORDER BY n DESC, key LIMIT 60"
                )
                rows = conn.execute(sql, params).fetchall()
                out[column] = {str(row["key"]): int(row["n"]) for row in rows}
            flag_sql = "SELECT flags FROM catalog_entry" + (" WHERE root_path = ?" if root_path else "")
            rows = conn.execute(flag_sql, params).fetchall()
        for row in rows:
            try:
                values = json.loads(row["flags"] or "[]")
            except json.JSONDecodeError:
                continue
            for value in values if isinstance(values, list) else []:
                out["flag"][str(value)] = out["flag"].get(str(value), 0) + 1
        return out

    def mark_missing(self, root_path: str, alive_ids: Sequence[str]) -> int:
        root_path = normalize_root(root_path) or root_path
        with self.db.connection() as conn:
            with conn:
                if alive_ids:
                    marks = ",".join("?" * len(alive_ids))
                    cursor = conn.execute(
                        "UPDATE catalog_entry SET present = 0, updated_at = ? WHERE root_path = ? "
                        "AND present = 1 AND id NOT IN (" + marks + ")",
                        (utc_now_iso(), root_path, *alive_ids),
                    )
                else:
                    cursor = conn.execute(
                        "UPDATE catalog_entry SET present = 0, updated_at = ? WHERE root_path = ? AND present = 1",
                        (utc_now_iso(), root_path),
                    )
                return cursor.rowcount or 0

    def delete_entry(self, entry_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM catalog_entry WHERE id = ?", (entry_id,))

    def clear(self, root_path: str | None = None) -> int:
        root_path = normalize_root(root_path)
        with self.db.connection() as conn:
            with conn:
                if root_path:
                    cursor = conn.execute("DELETE FROM catalog_entry WHERE root_path = ?", (root_path,))
                else:
                    cursor = conn.execute("DELETE FROM catalog_entry")
                return cursor.rowcount or 0

    def roots(self) -> list[str]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT DISTINCT root_path FROM catalog_entry ORDER BY root_path"
            ).fetchall()
        return [row["root_path"] for row in rows]

    def duplicate_groups(self, root_path: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        root_path = normalize_root(root_path)
        sql = (
            "SELECT sha256, COUNT(*) AS n, SUM(size_bytes) AS total, GROUP_CONCAT(id) AS ids "
            "FROM catalog_entry WHERE sha256 IS NOT NULL AND present = 1"
        )
        params: list[Any] = []
        if root_path:
            sql += " AND root_path = ?"
            params.append(root_path)
        sql += " GROUP BY sha256 HAVING n > 1 ORDER BY total DESC LIMIT ?"
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            {
                "sha256": row["sha256"],
                "count": int(row["n"]),
                "total_bytes": int(row["total"] or 0),
                "wasted_bytes": int(row["total"] or 0) - int(row["total"] or 0) // int(row["n"]),
                "entry_ids": [item for item in (row["ids"] or "").split(",") if item],
            }
            for row in rows
        ]

    def entries_by_sha(self, sha256: str, root_path: str | None = None) -> list[CatalogEntry]:
        root_path = normalize_root(root_path)
        sql = "SELECT * FROM catalog_entry WHERE sha256 = ? AND present = 1"
        params: list[Any] = [sha256]
        if root_path:
            sql += " AND root_path = ?"
            params.append(root_path)
        sql += " ORDER BY mtime_ns ASC"
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [_entry_from_row(row) for row in rows]


class TagRepository:
    def __init__(self, db: Database):
        self.db = db

    def set_tags(
        self, entry_id: str, tags: Sequence[str], *, source: str = "manual", confidence: float | None = None
    ) -> list[str]:
        cleaned = [tag.strip()[:40] for tag in tags if tag and tag.strip()]
        cleaned = list(dict.fromkeys(cleaned))[:24]
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM catalog_tag WHERE entry_id = ? AND source = ?", (entry_id, source))
                for tag in cleaned:
                    conn.execute(
                        "INSERT OR REPLACE INTO catalog_tag(entry_id, tag, source, confidence, created_at) "
                        "VALUES (?,?,?,?,?)",
                        (entry_id, tag, source, confidence, now),
                    )
                    conn.execute(
                        "INSERT OR IGNORE INTO tag_dict(tag, kind, created_at) VALUES (?, '通用', ?)",
                        (tag, now),
                    )
        return cleaned

    def tags_for(self, entry_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT tag, source, confidence, created_at FROM catalog_tag WHERE entry_id = ? ORDER BY tag",
                (entry_id,),
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def tags_for_many(self, entry_ids: Sequence[str]) -> dict[str, list[str]]:
        if not entry_ids:
            return {}
        marks = ",".join("?" * len(entry_ids))
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT entry_id, tag FROM catalog_tag WHERE entry_id IN (" + marks + ") ORDER BY tag",
                tuple(entry_ids),
            ).fetchall()
        out: dict[str, list[str]] = {}
        for row in rows:
            out.setdefault(row["entry_id"], []).append(row["tag"])
        return out

    def popular(self, limit: int = 60) -> list[tuple[str, int]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT tag, COUNT(*) AS n FROM catalog_tag GROUP BY tag ORDER BY n DESC, tag LIMIT ?",
                (limit,),
            ).fetchall()
        return [(row["tag"], int(row["n"])) for row in rows]

    def entries_with_tag(self, tag: str, limit: int = 500) -> list[str]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT entry_id FROM catalog_tag WHERE tag = ? LIMIT ?", (tag, limit)
            ).fetchall()
        return [row["entry_id"] for row in rows]

    def remove(self, entry_id: str, tag: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM catalog_tag WHERE entry_id = ? AND tag = ?", (entry_id, tag))

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM catalog_tag")
                return cursor.rowcount or 0


class ChunkRepository:
    def __init__(self, db: Database):
        self.db = db

    def replace(self, entry_id: str, chunks: Sequence[str]) -> list[str]:
        ids: list[str] = []
        rows: list[tuple] = []
        for seq, text in enumerate(chunks):
            chunk_id = new_id("chk")
            rows.append((chunk_id, entry_id, seq, text))
            ids.append(chunk_id)
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM doc_chunk WHERE entry_id = ?", (entry_id,))
                if rows:
                    conn.executemany(
                        "INSERT INTO doc_chunk(id, entry_id, seq, text) VALUES (?,?,?,?)", rows
                    )
        return ids

    def list_for(self, entry_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT id, seq, text FROM doc_chunk WHERE entry_id = ? ORDER BY seq", (entry_id,)
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def get(self, chunk_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM doc_chunk WHERE id = ?", (chunk_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def get_many(self, chunk_ids: Sequence[str]) -> list[dict[str, Any]]:
        if not chunk_ids:
            return []
        marks = ",".join("?" * len(chunk_ids))
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM doc_chunk WHERE id IN (" + marks + ") ORDER BY entry_id, seq",
                tuple(chunk_ids),
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def count(self) -> int:
        with self.db.connection() as conn:
            return int(conn.execute("SELECT COUNT(*) AS n FROM doc_chunk").fetchone()["n"])


class EmbeddingRepository:
    def __init__(self, db: Database):
        self.db = db

    def put(
        self, *, owner_kind: str, owner_id: str, model: str, vector: bytes, dim: int, preview: str = ""
    ) -> str:
        embedding_id = new_id("emb")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "DELETE FROM doc_embedding WHERE owner_kind = ? AND owner_id = ? AND model = ?",
                    (owner_kind, owner_id, model),
                )
                conn.execute(
                    "INSERT INTO doc_embedding(id, owner_kind, owner_id, model, dim, vector, preview, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (embedding_id, owner_kind, owner_id, model, dim, vector, preview[:300], utc_now_iso()),
                )
        return embedding_id

    def list(self, *, owner_kind: str, model: str | None = None, limit: int = 50000) -> list[dict[str, Any]]:
        sql = "SELECT id, owner_id, model, dim, vector, preview FROM doc_embedding WHERE owner_kind = ?"
        params: list[Any] = [owner_kind]
        if model:
            sql += " AND model = ?"
            params.append(model)
        sql += " LIMIT ?"
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            {
                "id": row["id"],
                "owner_id": row["owner_id"],
                "model": row["model"],
                "dim": int(row["dim"]),
                "vector": bytes(row["vector"]),
                "preview": row["preview"] or "",
            }
            for row in rows
        ]

    def delete_owner(self, owner_kind: str, owner_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "DELETE FROM doc_embedding WHERE owner_kind = ? AND owner_id = ?",
                    (owner_kind, owner_id),
                )

    def clear(self, model: str | None = None) -> int:
        with self.db.connection() as conn:
            with conn:
                if model:
                    cursor = conn.execute("DELETE FROM doc_embedding WHERE model = ?", (model,))
                else:
                    cursor = conn.execute("DELETE FROM doc_embedding")
                return cursor.rowcount or 0

    def count(self) -> int:
        with self.db.connection() as conn:
            return int(conn.execute("SELECT COUNT(*) AS n FROM doc_embedding").fetchone()["n"])


class FingerprintRepository:
    def __init__(self, db: Database):
        self.db = db

    def put(self, entry_id: str, dhash: str, ahash: str, width: int, height: int) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO image_fingerprint(entry_id, dhash, ahash, width, height, created_at)
                    VALUES (?,?,?,?,?,?)
                    ON CONFLICT(entry_id) DO UPDATE SET dhash=excluded.dhash, ahash=excluded.ahash,
                        width=excluded.width, height=excluded.height, created_at=excluded.created_at
                    """,
                    (entry_id, dhash, ahash, width, height, utc_now_iso()),
                )

    def get(self, entry_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM image_fingerprint WHERE entry_id = ?", (entry_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def all(self) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM image_fingerprint").fetchall()
        return [_row_to_dict(row) for row in rows]

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM image_fingerprint")
                return cursor.rowcount or 0


class BlobRepository:
    """内容寻址存储的元数据；实体 blob 文件由 SnapshotStore 管理。"""

    def __init__(self, db: Database):
        self.db = db

    def put(self, sha256: str, size_bytes: int, stored_rel_path: str) -> bool:
        """写入或引用计数 +1；返回 True 表示这是新内容（调用方需要真正落盘）。"""
        with self.db.connection() as conn:
            with conn:
                row = conn.execute(
                    "SELECT ref_count FROM blob_object WHERE sha256 = ?", (sha256,)
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO blob_object(sha256, size_bytes, ref_count, stored_rel_path, created_at) "
                        "VALUES (?,?,1,?,?)",
                        (sha256, size_bytes, stored_rel_path, utc_now_iso()),
                    )
                    return True
                conn.execute(
                    "UPDATE blob_object SET ref_count = ref_count + 1 WHERE sha256 = ?", (sha256,)
                )
                return False

    def get(self, sha256: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM blob_object WHERE sha256 = ?", (sha256,)).fetchone()
        return _row_to_dict(row) if row else None

    def release(self, sha256: str) -> int:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE blob_object SET ref_count = MAX(ref_count - 1, 0) WHERE sha256 = ?", (sha256,)
                )
                row = conn.execute(
                    "SELECT ref_count FROM blob_object WHERE sha256 = ?", (sha256,)
                ).fetchone()
        return int(row["ref_count"]) if row else 0

    def orphans(self) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM blob_object WHERE ref_count <= 0").fetchall()
        return [_row_to_dict(row) for row in rows]

    def delete(self, sha256: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM blob_object WHERE sha256 = ?", (sha256,))

    def stats(self) -> dict[str, int]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(size_bytes), 0) AS bytes FROM blob_object"
            ).fetchone()
        return {"blobs": int(row["n"]), "bytes": int(row["bytes"])}


class SnapshotRepository:
    def __init__(self, db: Database, blobs: BlobRepository | None = None):
        self.db = db
        self.blobs = blobs or BlobRepository(db)

    def create(self, *, root_path: str, label: str, note: str, kind: str) -> str:
        snapshot_id = new_id("snap")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO snapshot(id, root_path, label, note, kind, status, created_at) "
                    "VALUES (?,?,?,?,?, 'building', ?)",
                    (snapshot_id, root_path, label[:120], note[:500], kind, utc_now_iso()),
                )
        return snapshot_id

    def add_items(self, snapshot_id: str, items: Iterable[dict[str, Any]]) -> int:
        rows: list[tuple] = []
        count = 0
        for item in items:
            rows.append(
                (
                    new_id("sni"), snapshot_id, item["rel_path"], item["path_key"],
                    int(item["size_bytes"]), int(item["mtime_ns"]), item["sha256"], item.get("blob_sha256"),
                )
            )
            count += 1
            if len(rows) >= 500:
                self._insert_items(rows)
                rows = []
        if rows:
            self._insert_items(rows)
        return count

    def _insert_items(self, rows: list[tuple]) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO snapshot_item("
                    "id, snapshot_id, rel_path, path_key, size_bytes, mtime_ns, sha256, blob_sha256"
                    ") VALUES (?,?,?,?,?,?,?,?)",
                    rows,
                )

    def finalize(
        self, snapshot_id: str, *, file_count: int, total_bytes: int, stored_bytes: int, status: str = "ok"
    ) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE snapshot SET file_count = ?, total_bytes = ?, stored_bytes = ?, "
                    "status = ?, finished_at = ? WHERE id = ?",
                    (file_count, total_bytes, stored_bytes, status, utc_now_iso(), snapshot_id),
                )

    def list(self, root_path: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM snapshot"
        params: list[Any] = []
        if root_path:
            sql += " WHERE root_path = ?"
            params.append(root_path)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_dict(row) for row in rows]

    def get(self, snapshot_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM snapshot WHERE id = ?", (snapshot_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def items(self, snapshot_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM snapshot_item WHERE snapshot_id = ? ORDER BY path_key", (snapshot_id,)
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def item_by_path(self, snapshot_id: str, path_key: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM snapshot_item WHERE snapshot_id = ? AND path_key = ?",
                (snapshot_id, path_key),
            ).fetchone()
        return _row_to_dict(row) if row else None

    def latest_for_root(self, root_path: str) -> dict[str, Any] | None:
        items = self.list(root_path, limit=1)
        return items[0] if items else None

    def delete(self, snapshot_id: str) -> list[str]:
        with self.db.connection() as conn:
            with conn:
                rows = conn.execute(
                    "SELECT blob_sha256 FROM snapshot_item WHERE snapshot_id = ? AND blob_sha256 IS NOT NULL",
                    (snapshot_id,),
                ).fetchall()
                conn.execute("DELETE FROM snapshot_item WHERE snapshot_id = ?", (snapshot_id,))
                conn.execute("DELETE FROM snapshot WHERE id = ?", (snapshot_id,))
        return [row["blob_sha256"] for row in rows]


class WatchRepository:
    def __init__(self, db: Database):
        self.db = db

    def add_folder(self, path: str, *, recursive: bool = True) -> str:
        folder_id = new_id("wf")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO watch_folder(id, path, recursive, enabled, created_at) "
                    "VALUES (?,?,?,1,?)",
                    (folder_id, path, 1 if recursive else 0, utc_now_iso()),
                )
                row = conn.execute("SELECT id FROM watch_folder WHERE path = ?", (path,)).fetchone()
        return row["id"] if row else folder_id

    def list_folders(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM watch_folder"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at"
        with self.db.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [_row_to_dict(row) for row in rows]

    def set_enabled(self, folder_id: str, enabled: bool) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE watch_folder SET enabled = ? WHERE id = ?", (1 if enabled else 0, folder_id)
                )

    def remove_folder(self, folder_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM watch_event WHERE folder_id = ?", (folder_id,))
                conn.execute("DELETE FROM watch_folder WHERE id = ?", (folder_id,))

    def add_events(self, events: Iterable[dict[str, Any]]) -> int:
        rows = [
            (
                event.get("folder_id"), event["path"], event["event_type"], event.get("size_bytes"),
                int(event.get("at_ns") or 0), 0, utc_now_iso(),
            )
            for event in events
        ]
        if not rows:
            return 0
        with self.db.connection() as conn:
            with conn:
                conn.executemany(
                    "INSERT INTO watch_event(folder_id, path, event_type, size_bytes, at_ns, handled, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    rows,
                )
        return len(rows)

    def pending_events(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM watch_event WHERE handled = 0 ORDER BY id LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def mark_handled(self, event_ids: Sequence[int]) -> int:
        if not event_ids:
            return 0
        marks = ",".join("?" * len(event_ids))
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    "UPDATE watch_event SET handled = 1 WHERE id IN (" + marks + ")", tuple(event_ids)
                )
        return cursor.rowcount or 0

    def recent_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM watch_event ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def clear_events(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM watch_event")
        return cursor.rowcount or 0


class RuleRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(
        self,
        *,
        name: str,
        description: str = "",
        trigger_kind: str,
        trigger: dict[str, Any],
        action_kind: str,
        action: dict[str, Any],
        enabled: bool = True,
        needs_model: bool = False,
        needs_approval: bool = True,
    ) -> str:
        rule_id = new_id("rule")
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO automation_rule(id, name, description, trigger_kind, trigger_json, "
                    "action_kind, action_json, enabled, needs_model, needs_approval, run_count, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,0,?,?)",
                    (
                        rule_id, name[:120], description[:500], trigger_kind, canonical_json(trigger),
                        action_kind, canonical_json(action), 1 if enabled else 0,
                        1 if needs_model else 0, 1 if needs_approval else 0, now, now,
                    ),
                )
        return rule_id

    def update(self, rule_id: str, **fields: Any) -> None:
        allowed = {
            "name", "description", "trigger_kind", "action_kind", "enabled",
            "needs_model", "needs_approval",
        }
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key in allowed:
                sets.append(key + " = ?")
                params.append(1 if isinstance(value, bool) else value)
            elif key == "trigger":
                sets.append("trigger_json = ?")
                params.append(canonical_json(value))
            elif key == "action":
                sets.append("action_json = ?")
                params.append(canonical_json(value))
        if not sets:
            return
        sets.append("updated_at = ?")
        params.append(utc_now_iso())
        params.append(rule_id)
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE automation_rule SET " + ", ".join(sets) + " WHERE id = ?", tuple(params)
                )

    def list(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM automation_rule"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at"
        with self.db.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._hydrate(row) for row in rows]

    def get(self, rule_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM automation_rule WHERE id = ?", (rule_id,)).fetchone()
        return self._hydrate(row) if row else None

    @staticmethod
    def _hydrate(row: sqlite3.Row) -> dict[str, Any]:
        data = _row_to_dict(row)
        for key, column in (("trigger", "trigger_json"), ("action", "action_json")):
            try:
                data[key] = json.loads(data.pop(column) or "{}")
            except json.JSONDecodeError:
                data[key] = {}
        data["enabled"] = bool(data.get("enabled"))
        data["needs_model"] = bool(data.get("needs_model"))
        data["needs_approval"] = bool(data.get("needs_approval"))
        return data

    def delete(self, rule_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM automation_rule WHERE id = ?", (rule_id,))

    def record_run(self, rule_id: str | None, *, status: str, summary: str, detail: dict[str, Any]) -> str:
        run_id = new_id("run")
        now = utc_now_iso()
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO automation_run(id, rule_id, status, summary, detail_json, started_at, finished_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (run_id, rule_id, status, summary[:500], canonical_json(detail), now, now),
                )
                if rule_id:
                    conn.execute(
                        "UPDATE automation_rule SET run_count = run_count + 1, last_run_at = ? WHERE id = ?",
                        (now, rule_id),
                    )
        return run_id

    def list_runs(self, rule_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM automation_run"
        params: list[Any] = []
        if rule_id:
            sql += " WHERE rule_id = ?"
            params.append(rule_id)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        out = []
        for row in rows:
            data = _row_to_dict(row)
            try:
                data["detail"] = json.loads(data.pop("detail_json") or "{}")
            except json.JSONDecodeError:
                data["detail"] = {}
            out.append(data)
        return out

    def clear_runs(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM automation_run")
        return cursor.rowcount or 0


class SyncRepository:
    def __init__(self, db: Database):
        self.db = db

    def add_target(
        self, *, provider: str, label: str, config: dict[str, Any], local_root: str, remote_root: str
    ) -> str:
        target_id = new_id("sync")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO sync_target(id, provider, label, config_json, local_root, remote_root, "
                    "enabled, created_at) VALUES (?,?,?,?,?,?,1,?)",
                    (target_id, provider, label[:120], canonical_json(config), local_root, remote_root, utc_now_iso()),
                )
        return target_id

    def list_targets(self) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM sync_target ORDER BY created_at").fetchall()
        out = []
        for row in rows:
            data = _row_to_dict(row)
            try:
                data["config"] = json.loads(data.pop("config_json") or "{}")
            except json.JSONDecodeError:
                data["config"] = {}
            data["enabled"] = bool(data.get("enabled"))
            out.append(data)
        return out

    def get_target(self, target_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM sync_target WHERE id = ?", (target_id,)).fetchone()
        if row is None:
            return None
        data = _row_to_dict(row)
        try:
            data["config"] = json.loads(data.pop("config_json") or "{}")
        except json.JSONDecodeError:
            data["config"] = {}
        return data

    def remove_target(self, target_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM sync_item WHERE target_id = ?", (target_id,))
                conn.execute("DELETE FROM sync_target WHERE id = ?", (target_id,))

    def touch_target(self, target_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE sync_target SET last_sync_at = ? WHERE id = ?", (utc_now_iso(), target_id)
                )

    def upsert_item(
        self,
        *,
        target_id: str,
        local_path: str,
        remote_path: str,
        size_bytes: int,
        sha256: str | None,
        status: str,
        uploaded_bytes: int = 0,
        error: str | None = None,
    ) -> str:
        item_id = new_id("si")
        with self.db.connection() as conn:
            with conn:
                existing = conn.execute(
                    "SELECT id FROM sync_item WHERE target_id = ? AND local_path = ?",
                    (target_id, local_path),
                ).fetchone()
                if existing:
                    item_id = existing["id"]
                conn.execute(
                    "INSERT INTO sync_item(id, target_id, local_path, remote_path, size_bytes, sha256, "
                    "uploaded_bytes, status, error, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(target_id, local_path) DO UPDATE SET remote_path=excluded.remote_path, "
                    "size_bytes=excluded.size_bytes, sha256=excluded.sha256, "
                    "uploaded_bytes=excluded.uploaded_bytes, status=excluded.status, "
                    "error=excluded.error, updated_at=excluded.updated_at",
                    (
                        item_id, target_id, local_path, remote_path, size_bytes, sha256,
                        uploaded_bytes, status, error, utc_now_iso(),
                    ),
                )
        return item_id

    def list_items(self, target_id: str, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        sql = "SELECT * FROM sync_item WHERE target_id = ?"
        params: list[Any] = [target_id]
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_dict(row) for row in rows]

    def get_item(self, target_id: str, local_path: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM sync_item WHERE target_id = ? AND local_path = ?", (target_id, local_path)
            ).fetchone()
        return _row_to_dict(row) if row else None

    def stats(self, target_id: str) -> dict[str, int]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM sync_item WHERE target_id = ? GROUP BY status",
                (target_id,),
            ).fetchall()
        return {row["status"]: int(row["n"]) for row in rows}


class RemoteRepository:
    def __init__(self, db: Database):
        self.db = db

    def add_device(self, *, name: str, token_hash: str, scopes: Sequence[str]) -> str:
        device_id = new_id("dev")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO remote_device(id, name, token_hash, scopes, enabled, created_at) "
                    "VALUES (?,?,?,?,1,?)",
                    (device_id, name[:80], token_hash, canonical_json(list(scopes)), utc_now_iso()),
                )
        return device_id

    def list_devices(self) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM remote_device ORDER BY created_at").fetchall()
        out = []
        for row in rows:
            data = _row_to_dict(row)
            try:
                data["scopes"] = json.loads(data.pop("scopes") or "[]")
            except json.JSONDecodeError:
                data["scopes"] = []
            data["enabled"] = bool(data.get("enabled"))
            data.pop("token_hash", None)
            out.append(data)
        return out

    def find_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM remote_device WHERE token_hash = ? AND enabled = 1", (token_hash,)
            ).fetchone()
        if row is None:
            return None
        data = _row_to_dict(row)
        try:
            data["scopes"] = json.loads(data.get("scopes") or "[]")
        except json.JSONDecodeError:
            data["scopes"] = []
        return data

    def set_enabled(self, device_id: str, enabled: bool) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE remote_device SET enabled = ? WHERE id = ?", (1 if enabled else 0, device_id)
                )

    def touch(self, device_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE remote_device SET last_seen_at = ? WHERE id = ?", (utc_now_iso(), device_id)
                )

    def remove(self, device_id: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute("DELETE FROM remote_device WHERE id = ?", (device_id,))

    def enqueue_command(self, *, device_id: str | None, kind: str, payload: dict[str, Any]) -> str:
        command_id = new_id("cmd")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO remote_command(id, device_id, kind, payload_json, status, created_at) "
                    "VALUES (?,?,?,?, 'pending', ?)",
                    (command_id, device_id, kind, canonical_json(payload), utc_now_iso()),
                )
        return command_id

    def pending_commands(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM remote_command WHERE status = 'pending' ORDER BY id LIMIT ?", (limit,)
            ).fetchall()
        return [self._hydrate(row) for row in rows]

    def get_command(self, command_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM remote_command WHERE id = ?", (command_id,)
            ).fetchone()
        return self._hydrate(row) if row else None

    def finish_command(self, command_id: str, *, status: str, result: Any) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE remote_command SET status = ?, result_json = ?, finished_at = ? WHERE id = ?",
                    (status, canonical_json(result), utc_now_iso(), command_id),
                )

    @staticmethod
    def _hydrate(row: sqlite3.Row) -> dict[str, Any]:
        data = _row_to_dict(row)
        for key, column in (("payload", "payload_json"), ("result", "result_json")):
            raw = data.pop(column, None)
            try:
                data[key] = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                data[key] = None
        return data


class AuditRepository:
    def __init__(self, db: Database):
        self.db = db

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
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute(
                    "INSERT INTO audit_log(at, actor, action, target, detail_json, risk, approved, task_id) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        utc_now_iso(), actor, action[:80], (target or "")[:500],
                        canonical_json(detail or {})[:20000], risk, 1 if approved else 0, task_id,
                    ),
                )
                return int(cursor.lastrowid or 0)

    def query(
        self,
        *,
        action: str | None = None,
        actor: str | None = None,
        since: str | None = None,
        until: str | None = None,
        risk: str | None = None,
        keyword: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if action:
            clauses.append("action = ?")
            params.append(action)
        if actor:
            clauses.append("actor = ?")
            params.append(actor)
        if risk:
            clauses.append("risk = ?")
            params.append(risk)
        if since:
            clauses.append("at >= ?")
            params.append(since)
        if until:
            clauses.append("at <= ?")
            params.append(until)
        if keyword:
            clauses.append("(target LIKE ? OR detail_json LIKE ?)")
            params.extend(["%" + keyword + "%", "%" + keyword + "%"])
        sql = "SELECT * FROM audit_log"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        out = []
        for row in rows:
            data = _row_to_dict(row)
            try:
                data["detail"] = json.loads(data.pop("detail_json") or "{}")
            except json.JSONDecodeError:
                data["detail"] = {}
            data["approved"] = bool(data.get("approved"))
            out.append(data)
        return out

    def actions(self) -> list[tuple[str, int]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT action, COUNT(*) AS n FROM audit_log GROUP BY action ORDER BY n DESC LIMIT 80"
            ).fetchall()
        return [(row["action"], int(row["n"])) for row in rows]

    def count(self) -> int:
        with self.db.connection() as conn:
            return int(conn.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"])

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM audit_log")
        return cursor.rowcount or 0


class FeedbackRepository:
    """自学习：记录用户对建议/标签/分类的采纳与纠正。"""

    def __init__(self, db: Database):
        self.db = db

    def record(self, *, kind: str, subject: str, accepted: bool, note: str = "", weight: float = 1.0) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO feedback(kind, subject, accepted, note, weight, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (kind[:40], subject[:200], 1 if accepted else 0, note[:300], float(weight), utc_now_iso()),
                )

    def score(self, kind: str, subject: str) -> float:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN accepted = 1 THEN weight ELSE -weight END), 0) AS score, "
                "COUNT(*) AS n FROM feedback WHERE kind = ? AND subject = ?",
                (kind, subject),
            ).fetchone()
        return float(row["score"] or 0.0)

    def top(self, kind: str, limit: int = 30) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT subject, SUM(CASE WHEN accepted = 1 THEN weight ELSE -weight END) AS score, "
                "COUNT(*) AS n FROM feedback WHERE kind = ? GROUP BY subject "
                "ORDER BY score DESC LIMIT ?",
                (kind, limit),
            ).fetchall()
        return [
            {"subject": row["subject"], "score": float(row["score"] or 0), "count": int(row["n"])}
            for row in rows
        ]

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM feedback")
        return cursor.rowcount or 0


class KbRepository:
    def __init__(self, db: Database):
        self.db = db

    def save(self, *, scope: str, question: str, answer: str, citations: list[dict[str, Any]], model: str | None) -> str:
        question_id = new_id("kb")
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO kb_question(id, scope, question, answer, citations_json, model, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        question_id, scope[:300], question[:1000], answer[:20000],
                        canonical_json(citations)[:20000], model, utc_now_iso(),
                    ),
                )
        return question_id

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM kb_question ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for row in rows:
            data = _row_to_dict(row)
            try:
                data["citations"] = json.loads(data.pop("citations_json") or "[]")
            except json.JSONDecodeError:
                data["citations"] = []
            out.append(data)
        return out

    def clear(self) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM kb_question")
        return cursor.rowcount or 0


class SuggestionRepository:
    """模型提出的“工具箱动作建议”，与审批计划分开存放，不影响既有 plan_digest。"""

    KINDS = (
        "convert_format", "merge_pdf", "split_pdf", "create_snapshot", "restore_snapshot",
        "cleanup_junk", "dedupe_similar_images", "apply_tags", "cloud_sync", "extract_key_info",
        "delete_to_recycle_bin", "delete_files", "build_knowledge_base",
    )

    def __init__(self, db: Database):
        self.db = db

    def replace_for_revision(
        self, task_id: str, plan_revision: int, suggestions: Sequence[dict[str, Any]]
    ) -> list[str]:
        ids: list[str] = []
        rows: list[tuple] = []
        for seq, item in enumerate(suggestions):
            suggestion_id = new_id("sug")
            ids.append(suggestion_id)
            rows.append(
                (
                    suggestion_id, task_id, int(plan_revision), seq, str(item.get("kind", ""))[:60],
                    canonical_json(item.get("params") or {}), str(item.get("reason") or "")[:600],
                    "pending", utc_now_iso(),
                )
            )
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "DELETE FROM action_suggestion WHERE task_id = ? AND plan_revision = ?",
                    (task_id, plan_revision),
                )
                if rows:
                    conn.executemany(
                        "INSERT INTO action_suggestion(id, task_id, plan_revision, seq, kind, "
                        "params_json, reason, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        rows,
                    )
        return ids

    def list_for(self, task_id: str, plan_revision: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM action_suggestion WHERE task_id = ?"
        params: list[Any] = [task_id]
        if plan_revision is not None:
            sql += " AND plan_revision = ?"
            params.append(plan_revision)
        sql += " ORDER BY plan_revision, seq"
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        out = []
        for row in rows:
            data = _row_to_dict(row)
            try:
                data["params"] = json.loads(data.pop("params_json") or "{}")
            except json.JSONDecodeError:
                data["params"] = {}
            out.append(data)
        return out

    def mark(self, suggestion_id: str, status: str) -> None:
        with self.db.connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE action_suggestion SET status = ? WHERE id = ?", (status[:30], suggestion_id)
                )

    def clear_for_task(self, task_id: str) -> int:
        with self.db.connection() as conn:
            with conn:
                cursor = conn.execute("DELETE FROM action_suggestion WHERE task_id = ?", (task_id,))
        return cursor.rowcount or 0
