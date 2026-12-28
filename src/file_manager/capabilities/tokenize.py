"""中英混合分词与 BM25 打分（纯标准库实现，不依赖 FTS5 / jieba / numpy）。

- 拉丁字母与数字按词切分并小写；
- 中日韩字符按单字 + 相邻二元组切分，兼顾“预算”“预算表”两类查询；
- BM25 支持字段加权（文件名权重高于正文），供全文检索与知识库召回共用。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from file_manager.config import BM25_B, BM25_K1

_LATIN = re.compile(r"[a-z0-9][a-z0-9_+#.\-]*")
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
_STOPWORDS = {
    "的", "了", "和", "是", "在", "我", "有", "就", "都", "而", "及", "与", "或", "一个", "没有",
    "the", "a", "an", "of", "and", "or", "to", "in", "on", "for", "is", "are", "was", "be",
}


def _is_cjk(char: str) -> bool:
    return bool(_CJK.match(char))


def tokenize(text: str, *, limit: int = 4000) -> list[str]:
    if not text:
        return []
    lowered = text.lower()
    tokens: list[str] = []
    # 拉丁词
    for match in _LATIN.finditer(lowered):
        word = match.group(0).strip("._-")
        if len(word) >= 2 and word not in _STOPWORDS:
            tokens.append(word)
        if len(tokens) >= limit:
            return tokens
    # CJK 单字 + 二元组
    run: list[str] = []
    for char in lowered:
        if _is_cjk(char):
            run.append(char)
            continue
        if run:
            tokens.extend(_cjk_tokens(run))
            run = []
            if len(tokens) >= limit:
                return tokens[:limit]
    if run:
        tokens.extend(_cjk_tokens(run))
    return tokens[:limit]


def _cjk_tokens(run: Sequence[str]) -> list[str]:
    out: list[str] = []
    for char in run:
        if char not in _STOPWORDS:
            out.append(char)
    for index in range(len(run) - 1):
        bigram = run[index] + run[index + 1]
        if bigram not in _STOPWORDS:
            out.append(bigram)
    return out


def field_weights() -> dict[str, float]:
    return {"name": 4.0, "title": 3.0, "tag": 3.0, "path": 2.0, "excerpt": 1.4, "ocr": 1.2, "text": 1.0}


@dataclass
class Bm25Corpus:
    """内存 BM25 语料：doc_id -> {field: Counter(token -> tf)} 与字段长度。"""

    postings: dict[str, dict[str, list[tuple[str, int]]]] = field(default_factory=dict)
    lengths: dict[str, int] = field(default_factory=dict)
    weights: dict[str, float] = field(default_factory=field_weights)

    @property
    def doc_count(self) -> int:
        return len(self.lengths)

    @property
    def avg_length(self) -> float:
        if not self.lengths:
            return 0.0
        return sum(self.lengths.values()) / len(self.lengths)

    def add_document(self, doc_id: str, fields: dict[str, str]) -> None:
        per_field: dict[str, Counter] = {}
        total = 0
        for name, value in fields.items():
            counter = Counter(tokenize(value))
            if counter:
                per_field[name] = counter
                total += sum(counter.values())
        self.lengths[doc_id] = total
        for name, counter in per_field.items():
            for token, tf in counter.items():
                bucket = self.postings.setdefault(token, {})
                bucket.setdefault(name, []).append((doc_id, tf))

    def search(self, query_tokens: Iterable[str], *, top_k: int = 50) -> list[tuple[str, float]]:
        scores: dict[str, float] = {}
        tokens = [token for token in dict.fromkeys(query_tokens)]
        if not tokens or not self.doc_count:
            return []
        n_docs = self.doc_count
        avgdl = self.avg_length or 1.0
        for token in tokens:
            buckets = self.postings.get(token)
            if not buckets:
                continue
            doc_freq = len({doc_id for entries in buckets.values() for doc_id, _ in entries})
            idf = math.log(1 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
            for fname, entries in buckets.items():
                weight = self.weights.get(fname, 1.0)
                for doc_id, tf in entries:
                    length = self.lengths.get(doc_id, 0) or 1
                    denom = tf + BM25_K1 * (1 - BM25_B + BM25_B * length / avgdl)
                    scores[doc_id] = scores.get(doc_id, 0.0) + weight * idf * (tf * (BM25_K1 + 1)) / denom
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:top_k]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / math.sqrt(na * nb)


def dedupe_preserve_order(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))