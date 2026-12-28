"""混合检索：自然语言查询解析 + BM25 全文 + 向量语义 + 多维筛选 + 相关推荐。

“找一下上个月关于预算的表格”这类描述会被解析为：
时间=上个月、类型=表格(xlsx/csv)、关键词=预算，然后在指针目录上做多路召回与融合排序。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from file_manager.capabilities.catalog import CatalogIndexer
from file_manager.capabilities.embeddings import EmbeddingService
from file_manager.capabilities.tokenize import Bm25Corpus, tokenize
from file_manager.config import SEARCH_MAX_QUERY_CHARS, SEARCH_MAX_RESULTS
from file_manager.core.clock import ns_to_datetime
from file_manager.storage.capability_repos import CatalogEntry, CatalogRepository, TagRepository

KIND_WORDS: dict[str, tuple[str, ...]] = {
    "spreadsheet": ("表格", "excel", "xlsx", "xls", "csv", "电子表格", "报表"),
    "document": ("文档", "word", "docx", "doc", "文章", "报告", "论文", "合同"),
    "slides": ("幻灯片", "演示", "ppt", "pptx", "课件", "slides"),
    "pdf": ("pdf",),
    "image": ("图片", "照片", "截图", "image", "png", "jpg", "jpeg", "壁纸"),
    "video": ("视频", "录像", "video", "mp4", "mkv"),
    "audio": ("音频", "录音", "music", "mp3", "wav"),
    "archive": ("压缩包", "压缩文件", "zip", "rar", "7z", "归档包"),
    "text": ("文本", "txt", "markdown", "md", "笔记"),
    "code": ("代码", "脚本", "code", "python", "源码"),
}
FLAG_WORDS: dict[str, tuple[str, ...]] = {
    "temp": ("临时文件", "临时", "temp", "tmp"),
    "cache": ("缓存", "cache", "node_modules"),
    "system_junk": ("垃圾文件", "系统垃圾", "junk"),
    "corrupt": ("损坏", "打不开", "corrupt", "坏文件"),
    "encrypted": ("加密", "有密码", "encrypted"),
    "duplicate": ("重复文件", "重复的", "duplicate", "dupe"),
    "duplicate_download": ("重复下载", "下载了多次"),
    "zero_byte": ("空文件", "0字节"),
    "large": ("大文件", "占空间", "很大"),
    "ocr": ("识别文字", "ocr"),
}
PATH_WORDS: dict[str, tuple[str, ...]] = {
    "Downloads": ("下载", "downloads"),
    "Desktop": ("桌面", "desktop"),
    "Documents": ("文档目录", "documents"),
    "Pictures": ("图片目录", "pictures"),
}
SORT_WORDS: dict[str, tuple[str, ...]] = {
    "mtime_ns DESC": ("最新", "最近", "latest", "newest"),
    "mtime_ns ASC": ("最早", "最旧", "oldest"),
    "size_bytes DESC": ("最大", "按大小", "largest", "biggest"),
    "size_bytes ASC": ("最小", "smallest"),
    "name ASC": ("按名称", "名字排序"),
}
_STRIP_CHARS = '的了吗呢吧啊呀哦 “”"\'()（）[]【】'
_NOISE_WORDS = (
    "帮我", "请帮", "麻烦", "我想", "我要", "需要", "有没有", "有什么", "看看", "查一下",
    "找一下", "找一个", "找找", "搜索", "查询", "关于", "有关", "一下", "所有", "哪些",
    "哪个", "什么", "怎么", "如何", "给我", "列出", "显示", "帮我找", "帮忙",
)
_IGNORE_WORDS = {"找", "帮我", "请", "看看", "关于", "有关", "一下", "所有", "哪些", "什么", "有没有", "搜索", "查询", "一下"}
_GENERIC_QUERY_WORDS = {"文件", "资料", "东西", "内容", "一下"}
_REQUEST_PREFIX_RE = re.compile(r"^(?:帮我找|帮忙找|找一下|查一下|查找|搜索|找|查|搜)")
_LATIN_PHRASE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+#.\-]*(?:\s+[A-Za-z][A-Za-z0-9_+#.\-]*)+")
_QUOTED_PHRASE_RE = re.compile(r'"([^"]{2,80})"|“([^”]{2,80})”|「([^」]{2,80})」|\'([^\']{2,80})\'')
_SIZE_RE = re.compile(r"(?:大于|超过|>|＞)\s*(\d+(?:\.\d+)?)\s*(gb|g|mb|m|kb|k|字节|b)", re.IGNORECASE)
_SIZE_SMALL_RE = re.compile(r"(?:小于|低于|<|＜)\s*(\d+(?:\.\d+)?)\s*(gb|g|mb|m|kb|k)", re.IGNORECASE)
_YEAR_RE = re.compile(r"(19|20)\d{2}\s*年?")
_MONTH_RE = re.compile(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月")
_NDAY_RE = re.compile(r"(\d{1,4})\s*(天|日|周|个?月|年)(之?前|以内|内)?")
_TIME_WORDS = (
    "今天", "今日", "昨天", "昨日", "前天", "本周", "这周", "上周", "上一个自然周",
    "本月", "这个月", "上个月", "上月", "今年", "去年", "前年", "最近", "近期", "之前", "以内",
)


@dataclass
class ParsedQuery:
    raw: str
    keywords: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    extensions: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    years: list[int] = field(default_factory=list)
    path_hints: list[str] = field(default_factory=list)
    mtime_from: int | None = None
    mtime_to: int | None = None
    min_size: int | None = None
    max_size: int | None = None
    order_by: str | None = None
    time_label: str = ""
    explain: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "keywords": self.keywords,
            "phrases": self.phrases,
            "kinds": self.kinds,
            "extensions": self.extensions,
            "flags": self.flags,
            "years": self.years,
            "path_hints": self.path_hints,
            "mtime_from": self.mtime_from,
            "mtime_to": self.mtime_to,
            "min_size": self.min_size,
            "max_size": self.max_size,
            "order_by": self.order_by,
            "time_label": self.time_label,
            "explain": self.explain,
        }


def _to_ns(value: datetime) -> int:
    if value.tzinfo is None:
        value = value.astimezone()
    delta = value.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return int(delta.total_seconds() * 1_000_000_000)


def _unit_seconds(unit: str) -> float:
    return {"天": 86400, "日": 86400, "周": 7 * 86400, "月": 30 * 86400, "年": 365 * 86400}.get(unit, 86400)


def _size_bytes(value: float, unit: str) -> int:
    unit = unit.lower()
    factor = {"gb": 1024 ** 3, "g": 1024 ** 3, "mb": 1024 ** 2, "m": 1024 ** 2,
              "kb": 1024, "k": 1024, "b": 1, "字节": 1}.get(unit, 1)
    return int(value * factor)


def _extract_phrases(raw: str) -> list[str]:
    """提取英文连续短语与显式引号短语，用于精确命中加权。"""
    out: list[str] = []
    for match in _QUOTED_PHRASE_RE.finditer(raw or ""):
        value = next((group for group in match.groups() if group), "").strip().lower()
        if len(value) >= 2 and value not in out:
            out.append(value)
    for match in _LATIN_PHRASE_RE.finditer(raw or ""):
        value = " ".join(match.group(0).lower().split())
        if value not in out:
            out.append(value)
    return out[:6]


def parse_query(raw: str, *, now: datetime | None = None) -> ParsedQuery:
    text = (raw or "").strip()[:SEARCH_MAX_QUERY_CHARS]
    current = (now or datetime.now()).astimezone()
    parsed = ParsedQuery(raw=text)
    if not text:
        return parsed
    lowered = text.lower()
    consumed = text

    def eat(words: Sequence[str]) -> bool:
        nonlocal consumed
        hit = False
        for word in words:
            if word and word.lower() in lowered:
                hit = True
                consumed = consumed.replace(word, " ")
        return hit

    # 时间：具体年月优先
    month_match = _MONTH_RE.search(text)
    if month_match:
        year = int(month_match.group(1))
        month = int(month_match.group(2))
        if 1 <= month <= 12:
            start = datetime(year, month, 1, tzinfo=current.tzinfo)
            end = datetime(year + (month == 12), (month % 12) + 1, 1, tzinfo=current.tzinfo)
            parsed.mtime_from, parsed.mtime_to = _to_ns(start), _to_ns(end)
            parsed.time_label = start.strftime("%Y 年 %m 月")
            parsed.explain.append("时间限定：" + parsed.time_label)
            consumed = consumed.replace(month_match.group(0), " ")
    if parsed.mtime_from is None:
        today = current.replace(hour=0, minute=0, second=0, microsecond=0)
        if eat(("今天", "今日")):
            parsed.mtime_from = _to_ns(today)
            parsed.time_label = "今天"
        elif eat(("昨天", "昨日")):
            parsed.mtime_from = _to_ns(today - timedelta(days=1))
            parsed.mtime_to = _to_ns(today)
            parsed.time_label = "昨天"
        elif eat(("前天",)):
            parsed.mtime_from = _to_ns(today - timedelta(days=2))
            parsed.mtime_to = _to_ns(today - timedelta(days=1))
            parsed.time_label = "前天"
        elif eat(("上周", "上一个自然周")):
            monday = today - timedelta(days=today.weekday())
            parsed.mtime_from = _to_ns(monday - timedelta(days=7))
            parsed.mtime_to = _to_ns(monday)
            parsed.time_label = "上一个自然周"
        elif eat(("本周", "这周")):
            monday = today - timedelta(days=today.weekday())
            parsed.mtime_from = _to_ns(monday)
            parsed.time_label = "本周"
        elif eat(("上个月", "上月")):
            first_this_month = today.replace(day=1)
            parsed.mtime_from = _to_ns((first_this_month - timedelta(days=32)).replace(day=1))
            parsed.mtime_to = _to_ns(first_this_month)
            parsed.time_label = "上个月"
        elif eat(("本月", "这个月")):
            parsed.mtime_from = _to_ns(today.replace(day=1))
            parsed.time_label = "本月"
        elif eat(("去年",)):
            parsed.years.append(current.year - 1)
            parsed.time_label = "去年"
        elif eat(("前年",)):
            parsed.years.append(current.year - 2)
            parsed.time_label = "前年"
        elif eat(("今年",)):
            parsed.years.append(current.year)
            parsed.time_label = "今年"
        else:
            nday = _NDAY_RE.search(consumed)
            if nday and any(word in lowered for word in ("最近", "近", "以内", "内", "之前")):
                amount = int(nday.group(1))
                unit = nday.group(2)
                parsed.mtime_from = _to_ns(current - timedelta(seconds=amount * _unit_seconds(unit)))
                parsed.time_label = "最近 " + str(amount) + " " + unit
                consumed = consumed.replace(nday.group(0), " ")
    if parsed.time_label:
        parsed.explain.append("时间限定：" + parsed.time_label)

    # 类型
    for kind, words in KIND_WORDS.items():
        if eat(words):
            parsed.kinds.append(kind)
    if parsed.kinds:
        parsed.explain.append("类型限定：" + "、".join(parsed.kinds))

    # 标记
    for flag, words in FLAG_WORDS.items():
        if eat(words):
            parsed.flags.append(flag)
    if parsed.flags:
        parsed.explain.append("状态限定：" + "、".join(parsed.flags))

    # 位置
    for folder, words in PATH_WORDS.items():
        if eat(words):
            parsed.path_hints.append(folder)
    if parsed.path_hints:
        parsed.explain.append("位置限定：" + "、".join(parsed.path_hints))

    # 排序
    for order, words in SORT_WORDS.items():
        if eat(words):
            parsed.order_by = order
            break

    # 大小
    size_match = _SIZE_RE.search(consumed)
    if size_match:
        parsed.min_size = _size_bytes(float(size_match.group(1)), size_match.group(2))
        consumed = consumed.replace(size_match.group(0), " ")
    small_match = _SIZE_SMALL_RE.search(consumed)
    if small_match:
        parsed.max_size = _size_bytes(float(small_match.group(1)), small_match.group(2))
        consumed = consumed.replace(small_match.group(0), " ")
    if parsed.min_size or parsed.max_size:
        parsed.explain.append("大小限定：已解析")

    # 年份
    if not parsed.years:
        for match in _YEAR_RE.finditer(consumed):
            year = int(match.group(0).rstrip("年"))
            if 1980 <= year <= 2100:
                parsed.years.append(year)
                consumed = consumed.replace(match.group(0), " ")
    parsed.years = sorted(set(parsed.years))

    # 剩余关键词：先剔除提问语气词与助词，再按标点/空白切分
    parsed.phrases = _extract_phrases(text)
    if parsed.phrases:
        parsed.explain.append("精确短语：" + "、".join(parsed.phrases))
    for noise in _NOISE_WORDS:
        consumed = consumed.replace(noise, " ")
    # 让“line的用户指南”这类中英混合表达在“的”两侧分词，避免把英文短语与中文限定粘成一个词。
    consumed = re.sub(r"(?<=[A-Za-z0-9])的(?=[\u3400-\u9fff])", " ", consumed)
    consumed = re.sub(r"(?<=[\u3400-\u9fff])的(?=[A-Za-z0-9])", " ", consumed)
    for word in re.split(r"[\s,，。、；;：:!！?？\-—_/\\|]+", consumed):
        cleaned = word.strip(_STRIP_CHARS).rstrip("的了吗呢吧啊呀哦")
        cleaned = _REQUEST_PREFIX_RE.sub("", cleaned, count=1).strip(_STRIP_CHARS)
        if len(cleaned) >= 1 and cleaned.lower() not in _IGNORE_WORDS and cleaned not in _GENERIC_QUERY_WORDS:
            parsed.keywords.append(cleaned)
    parsed.keywords = list(dict.fromkeys(parsed.keywords))[:12]
    return parsed


@dataclass
class SearchHit:
    entry: CatalogEntry
    score: float
    matched_by: list[str]
    snippet: str = ""
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = self.entry.to_dict()
        data.update(
            {
                "score": round(self.score, 4),
                "matched_by": self.matched_by,
                "snippet": self.snippet,
                "tags": self.tags,
                "mtime_local": ns_to_datetime(self.entry.mtime_ns).strftime("%Y-%m-%d %H:%M")
                if self.entry.mtime_ns
                else "",
            }
        )
        return data


@dataclass
class SearchResult:
    query: ParsedQuery
    hits: list[SearchHit]
    total: int
    mode: str
    backend: dict[str, Any]
    facets: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query.to_dict(),
            "mode": self.mode,
            "backend": self.backend,
            "total": self.total,
            "returned": len(self.hits),
            "results": [hit.to_dict() for hit in self.hits],
            "facets": self.facets,
        }


class SearchService:
    def __init__(
        self,
        catalog: CatalogRepository,
        *,
        tags: TagRepository | None = None,
        embeddings: EmbeddingService | None = None,
        indexer: CatalogIndexer | None = None,
    ):
        self.catalog = catalog
        self.tags = tags
        self.embeddings = embeddings
        self.indexer = indexer

    # -- 主检索 -------------------------------------------------------------
    def search(
        self,
        query: str,
        *,
        root: str | None = None,
        limit: int = 30,
        mode: str = "hybrid",
        kinds: Sequence[str] | None = None,
        extensions: Sequence[str] | None = None,
        flags: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        authors: Sequence[str] | None = None,
        years: Sequence[int] | None = None,
        min_size: int | None = None,
        max_size: int | None = None,
        mtime_from: int | None = None,
        mtime_to: int | None = None,
        path_contains: str | None = None,
        order_by: str | None = None,
        now: datetime | None = None,
    ) -> SearchResult:
        parsed = parse_query(query, now=now)
        limit = max(1, min(limit, SEARCH_MAX_RESULTS))
        effective_kinds = list(dict.fromkeys(list(kinds or []) + parsed.kinds)) or None
        effective_ext = list(dict.fromkeys(list(extensions or []) + parsed.extensions)) or None
        effective_flags = list(dict.fromkeys(list(flags or []) + parsed.flags)) or None
        effective_years = list(dict.fromkeys(list(years or []) + parsed.years)) or None
        effective_min = min_size if min_size is not None else parsed.min_size
        effective_max = max_size if max_size is not None else parsed.max_size
        effective_from = mtime_from if mtime_from is not None else parsed.mtime_from
        effective_to = mtime_to if mtime_to is not None else parsed.mtime_to
        effective_path = path_contains or (parsed.path_hints[0] if parsed.path_hints else None)
        effective_order = order_by or parsed.order_by or "mtime_ns DESC"

        candidates = self.catalog.query(
            root_path=root,
            kinds=effective_kinds,
            extensions=effective_ext,
            flags=effective_flags,
            tags=list(tags) if tags else None,
            authors=list(authors) if authors else None,
            years=effective_years,
            min_size=effective_min,
            max_size=effective_max,
            mtime_from=effective_from,
            mtime_to=effective_to,
            path_contains=effective_path,
            order_by=effective_order,
            limit=2000,
        )
        keywords = parsed.keywords
        scored: dict[str, SearchHit] = {}
        used_modes: list[str] = []
        if keywords and candidates:
            used_modes.append("bm25")
            corpus = Bm25Corpus()
            for entry in candidates:
                corpus.add_document(
                    entry.id,
                    {
                        "name": entry.name.replace("_", " "),
                        "path": entry.rel_path.replace("\\", " "),
                        "title": entry.title or "",
                        "excerpt": entry.excerpt or "",
                        "ocr": entry.ocr_text or "",
                        "tag": " ".join(item["tag"] for item in self.tags.tags_for(entry.id)),
                    },
                )
            for entry_id, score in corpus.search(tokenize(" ".join(keywords)), top_k=limit * 3):
                hit = next((item for item in candidates if item.id == entry_id), None)
                if hit is None:
                    continue
                scored[entry_id] = SearchHit(entry=hit, score=score, matched_by=["bm25"],
                                             snippet=self._snippet(hit, keywords))
        if mode in {"hybrid", "semantic"} and self.embeddings is not None and (keywords or query.strip()):
            semantic_hits = self._semantic(query or " ".join(keywords), candidates, limit)
            if semantic_hits:
                used_modes.append("semantic")
            for entry_id, score in semantic_hits:
                existing = scored.get(entry_id)
                entry = existing.entry if existing else next((item for item in candidates if item.id == entry_id), None)
                if entry is None:
                    continue
                if existing:
                    existing.score = existing.score + score * 3.0
                    existing.matched_by.append("semantic")
                else:
                    scored[entry_id] = SearchHit(entry=entry, score=score * 3.0, matched_by=["semantic"],
                                                 snippet=self._snippet(entry, keywords))
        if parsed.phrases and candidates:
            for entry in candidates:
                header = self._normalize_phrase_text(
                    " ".join(part for part in (entry.name, entry.rel_path, entry.title or "") if part)
                )
                body = self._normalize_phrase_text(
                    ((entry.excerpt or "")[:1600]) + " " + ((entry.ocr_text or "")[:1600])
                )
                bonus = 0.0
                matched_phrases: list[str] = []
                for phrase in parsed.phrases:
                    if phrase in header:
                        bonus += 46.0
                        matched_phrases.append(phrase)
                    elif len(phrase) >= 5 and phrase in body:
                        bonus += 24.0
                        matched_phrases.append(phrase)
                if not bonus:
                    continue
                existing = scored.get(entry.id)
                if existing is not None:
                    existing.score += bonus
                    if "phrase" not in existing.matched_by:
                        existing.matched_by.append("phrase")
                else:
                    scored[entry.id] = SearchHit(
                        entry=entry,
                        score=bonus,
                        matched_by=["phrase"],
                        snippet=self._snippet(entry, parsed.phrases),
                    )
        if not scored:
            # 没有关键词命中时，回退为按筛选条件 + 排序的直接结果
            used_modes.append("filter")
            for entry in candidates[:limit]:
                scored[entry.id] = SearchHit(entry=entry, score=0.0, matched_by=["filter"],
                                             snippet=self._snippet(entry, keywords))
        hits = sorted(scored.values(), key=lambda item: (-item.score, item.entry.mtime_ns * -1, item.entry.rel_path))
        if tags is not None and self.tags is not None:
            tag_map = self.tags.tags_for_many([hit.entry.id for hit in hits])
            for hit in hits:
                hit.tags = tag_map.get(hit.entry.id, [])
        elif self.tags is not None:
            tag_map = self.tags.tags_for_many([hit.entry.id for hit in hits[:limit]])
            for hit in hits:
                hit.tags = tag_map.get(hit.entry.id, [])
        backend = self.embeddings.status() if self.embeddings is not None else {"backend": {"name": "none", "remote": False}}
        return SearchResult(
            query=parsed,
            hits=hits[:limit],
            total=len(candidates),
            mode="+".join(used_modes) or "filter",
            backend=backend,
            facets=self.catalog.facet_counts(root),
        )

    def _semantic(self, text: str, candidates: Sequence[CatalogEntry], limit: int) -> list[tuple[str, float]]:
        if not candidates or self.embeddings is None:
            return []
        index = self.embeddings.load_index("catalog")
        allowed = {entry.id for entry in candidates}
        if not len(index):
            # 尚未建立向量索引时不做语义召回，避免用即时向量与库内向量混算
            return []
        query_vectors, _model = self.embeddings.embed_texts([text])
        if not query_vectors:
            return []
        results = index.search(query_vectors[0], top_k=limit * 4)
        return [(owner_id, score) for owner_id, score in results if owner_id in allowed][:limit]

    @staticmethod
    def _normalize_phrase_text(value: str) -> str:
        return " ".join(value.replace("_", " ").replace("-", " ").lower().split())

    @staticmethod
    def _snippet(entry: CatalogEntry, keywords: Sequence[str], width: int = 70) -> str:
        haystack = (entry.excerpt or entry.ocr_text or entry.title or "")
        if not haystack:
            return entry.rel_path
        lowered = haystack.lower()
        position = -1
        for keyword in keywords:
            found = lowered.find(keyword.lower())
            if found >= 0:
                position = found
                break
        if position < 0:
            return haystack[:width].strip() + ("…" if len(haystack) > width else "")
        start = max(0, position - width // 3)
        piece = haystack[start:start + width]
        return ("…" if start > 0 else "") + piece.strip() + ("…" if start + width < len(haystack) else "")

    # -- 相关推荐 -----------------------------------------------------------
    def recommend_related(self, entry_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        entry = self.catalog.get(entry_id)
        if entry is None:
            return []
        out: list[dict[str, Any]] = []
        if entry.sha256:
            for twin in self.catalog.entries_by_sha(entry.sha256, entry.root_path):
                if twin.id != entry.id:
                    out.append({"entry": twin.to_dict(), "reason": "内容完全相同（SHA-256 一致）", "score": 1.0})
        peers = self.catalog.query(
            root_path=entry.root_path,
            path_contains=str(Path(entry.rel_path).parent) if Path(entry.rel_path).parent != Path(".") else None,
            limit=60,
        )
        corpus = Bm25Corpus()
        pool = [item for item in peers if item.id != entry.id]
        pool.extend(
            item for item in self.catalog.query(root_path=entry.root_path, kinds=[entry.kind], limit=120)
            if item.id != entry.id and item.id not in {peer.id for peer in pool}
        )
        for item in pool:
            corpus.add_document(item.id, {"name": item.name, "title": item.title or "", "excerpt": (item.excerpt or "")[:1200]})
        query_tokens = tokenize(entry.name + " " + (entry.title or "") + " " + (entry.excerpt or "")[:600])
        seen = {item["entry"]["id"] for item in out}
        for other_id, score in corpus.search(query_tokens, top_k=limit * 2):
            if other_id in seen:
                continue
            other = next((item for item in pool if item.id == other_id), None)
            if other is None:
                continue
            reason = "内容/命名相似" if score > 0 else "同目录相关文件"
            out.append({"entry": other.to_dict(), "reason": reason, "score": round(score, 4)})
            seen.add(other_id)
            if len(out) >= limit:
                break
        return out[:limit]

    def explain(self, query: str, *, now: datetime | None = None) -> dict[str, Any]:
        return parse_query(query, now=now).to_dict()
