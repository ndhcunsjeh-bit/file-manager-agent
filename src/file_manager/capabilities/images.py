"""相似图片检测：感知哈希（dHash + aHash），纯 Qt 实现，不新增依赖。

用途：找出内容相近但分辨率/格式/压缩率不同的图片（例如同一张截图的多个版本、
微信自动保存的多份图片），给出“保留哪一张”的确定性建议，其余交由用户确认后隔离。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from file_manager.config import PHASH_MAX_IMAGES, PHASH_SIMILAR_DISTANCE
from file_manager.storage.capability_repos import CatalogEntry, CatalogRepository, FingerprintRepository


@dataclass
class ImageHash:
    dhash: str
    ahash: str
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        return {"dhash": self.dhash, "ahash": self.ahash, "width": self.width, "height": self.height}


def hamming(left: str, right: str) -> int:
    if not left or not right or len(left) != len(right):
        return 64
    value = int(left, 16) ^ int(right, 16)
    return bin(value).count("1")


def perceptual_hashes(path: str | Path) -> ImageHash | None:
    """读取图片并计算 64 位 dHash 与 aHash；读取失败返回 None（不抛异常）。"""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage
    except Exception:
        return None
    image = QImage(str(path))
    if image.isNull():
        return None
    width, height = image.width(), image.height()
    gray_small = image.scaled(9, 8, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(
        QImage.Format_Grayscale8
    )
    if gray_small.isNull():
        return None
    diff_bits: list[int] = []
    for y in range(8):
        row = [gray_small.pixel(x, y) & 0xFF for x in range(9)]
        for x in range(8):
            diff_bits.append(1 if row[x] < row[x + 1] else 0)
    gray_avg = image.scaled(8, 8, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(
        QImage.Format_Grayscale8
    )
    samples = [gray_avg.pixel(x, y) & 0xFF for y in range(8) for x in range(8)]
    average = sum(samples) / max(len(samples), 1)
    avg_bits = [1 if value > average else 0 for value in samples]
    return ImageHash(
        dhash=_bits_to_hex(diff_bits),
        ahash=_bits_to_hex(avg_bits),
        width=int(width),
        height=int(height),
    )


def _bits_to_hex(bits: Sequence[int]) -> str:
    value = 0
    for bit in bits:
        value = (value << 1) | (1 if bit else 0)
    return format(value, "016x")


@dataclass
class SimilarGroup:
    distance: int
    entries: list[CatalogEntry] = field(default_factory=list)
    keep_id: str = ""
    keep_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "distance": self.distance,
            "keep_id": self.keep_id,
            "keep_reason": self.keep_reason,
            "files": [
                {
                    "entry_id": entry.id,
                    "rel_path": entry.rel_path,
                    "size_bytes": entry.size_bytes,
                    "mtime_ns": entry.mtime_ns,
                    "sha256": entry.sha256,
                }
                for entry in self.entries
            ],
        }


class ImageSimilarityService:
    def __init__(self, catalog: CatalogRepository, fingerprints: FingerprintRepository):
        self.catalog = catalog
        self.fingerprints = fingerprints

    def scan(self, root: str | None = None, *, limit: int = PHASH_MAX_IMAGES, force: bool = False) -> dict[str, Any]:
        entries = [
            entry
            for entry in self.catalog.query(root_path=root, kinds=["image"], limit=limit)
        ]
        hashed = 0
        failed = 0
        skipped = 0
        for entry in entries:
            existing = self.fingerprints.get(entry.id)
            if existing and not force:
                skipped += 1
                continue
            result = perceptual_hashes(entry.abs_path)
            if result is None:
                failed += 1
                continue
            self.fingerprints.put(entry.id, result.dhash, result.ahash, result.width, result.height)
            hashed += 1
        return {
            "candidates": len(entries),
            "hashed": hashed,
            "already_indexed": skipped,
            "failed": failed,
        }

    def groups(
        self,
        root: str | None = None,
        *,
        threshold: int = PHASH_SIMILAR_DISTANCE,
        limit: int = 100,
    ) -> list[SimilarGroup]:
        rows = self.fingerprints.all()
        by_id = {row["entry_id"]: row for row in rows}
        entries = [entry for entry in self.catalog.query(root_path=root, kinds=["image"], limit=PHASH_MAX_IMAGES) if entry.id in by_id]
        parent = {entry.id: entry.id for entry in entries}

        def find(node: str) -> str:
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)

        distances: dict[tuple[str, str], int] = {}
        for index, left in enumerate(entries):
            for right in entries[index + 1:]:
                distance = min(
                    hamming(by_id[left.id]["dhash"], by_id[right.id]["dhash"]),
                    hamming(by_id[left.id]["ahash"], by_id[right.id]["ahash"]),
                )
                if distance <= threshold:
                    union(left.id, right.id)
                    distances[tuple(sorted((left.id, right.id)))] = distance
        buckets: dict[str, list[CatalogEntry]] = {}
        for entry in entries:
            buckets.setdefault(find(entry.id), []).append(entry)
        groups: list[SimilarGroup] = []
        for members in buckets.values():
            if len(members) < 2:
                continue
            worst = 0
            for index, left in enumerate(members):
                for right in members[index + 1:]:
                    worst = max(worst, distances.get(tuple(sorted((left.id, right.id))), 0))
            keep, reason = self._suggest_keep(members)
            groups.append(SimilarGroup(distance=worst, entries=sorted(members, key=lambda item: item.rel_path), keep_id=keep.id, keep_reason=reason))
        groups.sort(key=lambda group: (-len(group.entries), group.distance))
        return groups[:limit]

    @staticmethod
    def _suggest_keep(members: Iterable[CatalogEntry]) -> tuple[CatalogEntry, str]:
        ordered = sorted(
            members,
            key=lambda entry: (-entry.size_bytes, -entry.mtime_ns, entry.rel_path),
        )
        return ordered[0], "文件体积最大（通常质量最高）；体积相同再比 mtime 更新，最后按路径字典序"

    def stats(self) -> dict[str, Any]:
        return {"fingerprints": len(self.fingerprints.all())}
