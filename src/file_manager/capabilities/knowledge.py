"""本地私有知识库：分块 → 向量/关键词双路召回 → 模型作答（带引用），以及周报生成。

资料全部来自本地目录索引；回答必须给出引用文件与片段，资料不足时如实说明。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Sequence

from file_manager.capabilities.content import chunk_text
from file_manager.capabilities.embeddings import EmbeddingService, pack
from file_manager.capabilities.intel import IntelService, IntelUnavailableError
from file_manager.capabilities.search import SearchService, parse_query
from file_manager.capabilities.tokenize import Bm25Corpus, tokenize
from file_manager.config import CATALOG_CHUNK_CHARS, CATALOG_CHUNK_OVERLAP
from file_manager.storage.capability_repos import (
    CatalogRepository,
    ChunkRepository,
    KbRepository,
)


@dataclass
class BuildReport:
    entries: int = 0
    chunks: int = 0
    embedded: int = 0
    skipped: int = 0
    failed: int = 0
    duration_ms: int = 0
    backend: str = ""
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": self.entries,
            "chunks": self.chunks,
            "embedded": self.embedded,
            "skipped": self.skipped,
            "failed": self.failed,
            "duration_ms": self.duration_ms,
            "backend": self.backend,
            "errors": self.errors[:20],
        }


@dataclass
class AnswerResult:
    question: str
    answer: str
    citations: list[dict[str, Any]]
    contexts: list[dict[str, Any]]
    mode: str
    confidence: float = 0.0
    insufficient: bool = False
    follow_up: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "citations": self.citations,
            "contexts": [
                {
                    "entry_id": item.get("entry_id"),
                    "chunk_id": item.get("chunk_id"),
                    "name": item.get("name"),
                    "rel_path": item.get("rel_path"),
                    "score": round(float(item.get("score") or 0), 4),
                    "preview": (item.get("text") or "")[:220],
                }
                for item in self.contexts
            ],
            "mode": self.mode,
            "confidence": self.confidence,
            "insufficient": self.insufficient,
            "follow_up": self.follow_up,
            "error": self.error,
        }


class KnowledgeBase:
    def __init__(
        self,
        catalog: CatalogRepository,
        chunks: ChunkRepository,
        embeddings: EmbeddingService,
        search: SearchService,
        intel: IntelService,
        kb_repo: KbRepository,
        *,
        audit: Any = None,
    ):
        self.catalog = catalog
        self.chunks = chunks
        self.embeddings = embeddings
        self.search = search
        self.intel = intel
        self.kb_repo = kb_repo
        self.audit = audit

    # -- 构建 ---------------------------------------------------------------
    def build(
        self,
        *,
        root: str | None = None,
        limit: int = 500,
        with_embeddings: bool = True,
        progress: Callable[[int, str], None] | None = None,
    ) -> BuildReport:
        started = time.perf_counter()
        report = BuildReport()
        entries = self.catalog.query(root_path=root, limit=limit)
        texts: list[str] = []
        owners: list[tuple[str, str]] = []
        for index, entry in enumerate(entries):
            source = (entry.excerpt or "") + ("\n" + entry.ocr_text if entry.ocr_text else "")
            if not source.strip():
                report.skipped += 1
                continue
            pieces = chunk_text(source, size=CATALOG_CHUNK_CHARS, overlap=CATALOG_CHUNK_OVERLAP)
            if not pieces:
                report.skipped += 1
                continue
            ids = self.chunks.replace(entry.id, pieces)
            report.entries += 1
            report.chunks += len(ids)
            for chunk_id, piece in zip(ids, pieces):
                texts.append((entry.title or entry.name) + "\n" + piece)
                owners.append(("chunk", chunk_id))
            if progress and index % 20 == 0:
                progress(index, entry.rel_path)
        if with_embeddings and texts and self.embeddings is not None:
            backend = self.embeddings.backend()
            report.backend = backend.name
            for start in range(0, len(texts), 16):
                batch = texts[start:start + 16]
                batch_owners = owners[start:start + 16]
                try:
                    vectors, model = self.embeddings.embed_texts(batch)
                except Exception as exc:
                    report.failed += len(batch)
                    report.errors.append(type(exc).__name__ + ": " + str(exc)[:120])
                    break
                for position, pair in enumerate(zip(batch_owners, vectors)):
                    (owner_kind, owner_id), vector = pair
                    self.embeddings.repository.put(
                        owner_kind=owner_kind, owner_id=owner_id, model=model,
                        vector=pack(vector), dim=len(vector),
                        preview=batch[position][:120] if position < len(batch) else "",
                    )
                    report.embedded += 1
        report.duration_ms = int((time.perf_counter() - started) * 1000)
        if self.audit is not None:
            self.audit.record(action="kb_build", target=root or "*", detail=report.to_dict(), risk="low")
        return report

    def status(self) -> dict[str, Any]:
        return {
            "chunks": self.chunks.count(),
            "embeddings": self.embeddings.repository.count() if self.embeddings else 0,
            "backend": self.embeddings.status() if self.embeddings else {},
            "questions": len(self.kb_repo.list(limit=500)),
            "intel": self.intel.status().to_dict() if self.intel else {"ready": False},
        }

    # -- 召回 ---------------------------------------------------------------
    def retrieve(self, question: str, *, root: str | None = None, top_k: int = 8) -> list[dict[str, Any]]:
        parsed = parse_query(question, now=datetime.now())
        entry_ids: list[str] = []
        result = self.search.search(
            question, root=root, limit=40,
            kinds=parsed.kinds or None, mtime_from=parsed.mtime_from, mtime_to=parsed.mtime_to,
        )
        entry_ids = [hit.entry.id for hit in result.hits]
        if not entry_ids:
            entry_ids = [entry.id for entry in self.catalog.query(root_path=root, limit=200)]
        candidates: list[dict[str, Any]] = []
        for entry_id in entry_ids[:60]:
            entry = self.catalog.get(entry_id)
            if entry is None:
                continue
            for chunk in self.chunks.list_for(entry_id):
                candidates.append(
                    {
                        "entry_id": entry_id,
                        "chunk_id": chunk["id"],
                        "name": entry.name,
                        "rel_path": entry.rel_path,
                        "title": entry.title,
                        "text": chunk["text"],
                    }
                )
        if not candidates:
            return []
        corpus = Bm25Corpus()
        for item in candidates:
            corpus.add_document(item["chunk_id"], {"name": item["name"], "title": item["title"] or "", "text": item["text"]})
        scores: dict[str, float] = dict(corpus.search(tokenize(question), top_k=top_k * 3))
        semantic = self._semantic_scores(question, [item["chunk_id"] for item in candidates], top_k * 3)
        for chunk_id, score in semantic.items():
            scores[chunk_id] = scores.get(chunk_id, 0.0) + score * 4.0
        ranked = sorted(scores.items(), key=lambda item: -item[1])[:top_k]
        by_id = {item["chunk_id"]: item for item in candidates}
        out = []
        for chunk_id, score in ranked:
            item = by_id.get(chunk_id)
            if item is None:
                continue
            out.append({**item, "score": score})
        return out

    def _semantic_scores(self, question: str, chunk_ids: Sequence[str], top_k: int) -> dict[str, float]:
        if self.embeddings is None:
            return {}
        index = self.embeddings.load_index("chunk")
        if not len(index):
            return {}
        vectors, _model = self.embeddings.embed_texts([question])
        if not vectors:
            return {}
        allowed = set(chunk_ids)
        return {
            owner_id: score
            for owner_id, score in index.search(vectors[0], top_k=top_k * 4)
            if owner_id in allowed
        }

    # -- 问答 ---------------------------------------------------------------
    def ask(self, question: str, *, root: str | None = None, top_k: int = 8) -> AnswerResult:
        contexts = self.retrieve(question, root=root, top_k=top_k)
        if not contexts:
            outcome = AnswerResult(
                question=question, answer="本地知识库里还没有相关资料；先在“智能检索”页对目标目录建立索引与知识库。",
                citations=[], contexts=[], mode="no_context", insufficient=True,
            )
            return outcome
        if not self.intel.ready():
            preview = "\n\n".join(
                "【" + str(item["rel_path"]) + "】\n" + (item["text"] or "")[:400] for item in contexts[:5]
            )
            outcome = AnswerResult(
                question=question,
                answer="模型未配置，已为你召回最相关的本地资料片段（未生成回答）：\n\n" + preview,
                citations=[
                    {"index": index, "entry_id": item["entry_id"], "name": item["name"], "rel_path": item["rel_path"]}
                    for index, item in enumerate(contexts[:5], start=1)
                ],
                contexts=contexts,
                mode="retrieve_only",
                insufficient=False,
            )
            self.kb_repo.save(scope=root or "*", question=question, answer=outcome.answer,
                              citations=outcome.citations, model=None)
            return outcome
        try:
            payload = self.intel.answer(question, contexts, scope=root or "全部")
        except IntelUnavailableError as exc:
            return AnswerResult(question=question, answer="", citations=[], contexts=contexts,
                                mode="error", error=str(exc))
        outcome = AnswerResult(
            question=question,
            answer=payload.get("answer") or "",
            citations=payload.get("citations") or [],
            contexts=contexts,
            mode="rag",
            confidence=float(payload.get("confidence") or 0.0),
            insufficient=bool(payload.get("insufficient")),
            follow_up=payload.get("follow_up") or [],
        )
        self.kb_repo.save(scope=root or "*", question=question, answer=outcome.answer,
                          citations=outcome.citations, model=self.intel.status().model)
        if self.audit is not None:
            self.audit.record(action="kb_ask", target=root or "*",
                              detail={"question": question[:200], "citations": len(outcome.citations)}, risk="low")
        return outcome

    def history(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.kb_repo.list(limit=limit)

    # -- 周报 ---------------------------------------------------------------
    def weekly_facts(self, *, root: str | None = None, days: int = 7) -> dict[str, Any]:
        since = datetime.now().astimezone() - timedelta(days=days)
        since_ns = int(since.timestamp() * 1_000_000_000)
        recent = self.catalog.query(root_path=root, mtime_from=since_ns, limit=500, order_by="mtime_ns DESC")
        facets = self.catalog.facet_counts(root)
        duplicates = self.catalog.duplicate_groups(root, limit=50)
        return {
            "range_days": days,
            "recent_file_count": len(recent),
            "recent_total_bytes": sum(entry.size_bytes for entry in recent),
            "recent_samples": [
                {"name": entry.name, "rel_path": entry.rel_path, "kind": entry.kind, "size_bytes": entry.size_bytes}
                for entry in recent[:30]
            ],
            "kind_distribution": facets.get("kind"),
            "top_extensions": facets.get("extension"),
            "duplicate_groups": len(duplicates),
            "junk_flags": facets.get("flag"),
            "indexed_entries": self.catalog.count(root),
            "kb_chunks": self.chunks.count(),
        }

    def weekly_report(self, *, root: str | None = None, days: int = 7) -> dict[str, Any]:
        facts = self.weekly_facts(root=root, days=days)
        if not self.intel.ready():
            return {
                "ok": False,
                "mode": "facts_only",
                "facts": facts,
                "message": "模型未配置，只能给出统计事实；配置模型后可生成自然语言周报",
            }
        try:
            payload = self.intel.weekly_report(facts)
        except IntelUnavailableError as exc:
            return {"ok": False, "mode": "error", "facts": facts, "error": str(exc)}
        return {"ok": True, "mode": "model", "facts": facts, "report": payload}
