"""向量化：优先使用已配置的 OpenAI 兼容 /embeddings 服务，未配置时用本地哈希向量兜底。

本地兜底向量（hashed bag-of-ngrams）完全离线、确定性，能让“语义检索”在没挂 API 时
仍给出合理的相关性排序；挂上 API 后同一个入口自动升级为真正的语义向量。
"""

from __future__ import annotations

import array
import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any, Sequence

import httpx

from file_manager.capabilities.net import PrivacyGuard, http_client
from file_manager.capabilities.tokenize import cosine, tokenize
from file_manager.config import EMBEDDING_BATCH, EMBEDDING_DIM_LOCAL, EMBEDDING_TIMEOUT_SECONDS
from file_manager.core.errors import AppError
from file_manager.storage.capability_repos import EmbeddingRepository

LOCAL_MODEL_NAME = "local-hash-v1"
_TOKEN_SPLIT = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


class EmbeddingError(AppError):
    def __init__(self, message: str = "向量服务调用失败", code: str = "EMBEDDING_FAILED"):
        super().__init__(code, message)


def pack(vector: Sequence[float]) -> bytes:
    data = array.array("f", [float(value) for value in vector])
    return data.tobytes()


def unpack(raw: bytes) -> list[float]:
    data = array.array("f")
    data.frombytes(raw)
    return list(data)


def _l2(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        return [0.0] * len(vector)
    return [value / norm for value in vector]


class LocalEmbedder:
    """离线兜底：词 + 字符二元组的哈希投影，带 L2 归一化。"""

    name = LOCAL_MODEL_NAME

    def __init__(self, dim: int = EMBEDDING_DIM_LOCAL):
        self.dim = dim

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]

    def _one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        lowered = (text or "").lower()
        features: list[str] = []
        for token in tokenize(lowered, limit=800):
            features.append("w:" + token)
        for chunk in _TOKEN_SPLIT.split(lowered):
            if not chunk:
                continue
            for index in range(len(chunk) - 1):
                features.append("c:" + chunk[index:index + 2])
            if len(chunk) > 2:
                features.append("s:" + chunk[:3])
        if not features:
            return vector
        counts: dict[str, int] = {}
        for feature in features:
            counts[feature] = counts.get(feature, 0) + 1
        for feature, count in counts.items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign * (1.0 + math.log(count))
        return _l2(vector)


@dataclass
class EmbeddingBackend:
    name: str
    dim: int
    remote: bool

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "dim": self.dim, "remote": self.remote}


class RemoteEmbedder:
    """OpenAI 兼容 /embeddings 客户端；失败时抛出 EmbeddingError，由调用方决定是否降级。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        guard: PrivacyGuard | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = EMBEDDING_TIMEOUT_SECONDS,
    ):
        self.base_url = base_url.strip().rstrip("/")
        self.api_key = api_key
        self.model = model
        self.guard = guard
        self.transport = transport
        self.timeout = timeout
        self.name = model or "remote-embedding"
        self.dim = 0

    @property
    def endpoint(self) -> str:
        if self.base_url.casefold().endswith("/embeddings"):
            return self.base_url
        return self.base_url + "/embeddings"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self.guard is not None:
            self.guard.ensure_allowed("语义向量请求")
        payload_texts = [text if text else " " for text in texts]
        out: list[list[float]] = []
        client = http_client(timeout=self.timeout, transport=self.transport)
        try:
            for start in range(0, len(payload_texts), EMBEDDING_BATCH):
                batch = payload_texts[start:start + EMBEDDING_BATCH]
                response = client.post(
                    self.endpoint,
                    headers={"Authorization": "Bearer " + self.api_key},
                    json={"model": self.model, "input": batch},
                )
                if response.status_code != 200:
                    raise EmbeddingError(
                        "向量服务返回 " + str(response.status_code) + "：" + response.text[:200]
                    )
                body = response.json()
                items = body.get("data") if isinstance(body, dict) else None
                if not isinstance(items, list) or len(items) != len(batch):
                    raise EmbeddingError("向量服务返回结构不符合 OpenAI 兼容格式")
                for item in items:
                    vector = item.get("embedding") if isinstance(item, dict) else None
                    if not isinstance(vector, list):
                        raise EmbeddingError("向量服务返回的 embedding 不是数组")
                    floats = [float(value) for value in vector]
                    self.dim = len(floats)
                    out.append(_l2(floats))
        except httpx.HTTPError as exc:
            raise EmbeddingError("无法连接向量服务：" + type(exc).__name__) from exc
        finally:
            client.close()
        return out


class EmbeddingService:
    """统一入口：能用远端就用远端，否则本地兜底；向量落库并可增量更新。"""

    def __init__(
        self,
        repository: EmbeddingRepository,
        *,
        remote_factory: Any = None,
        guard: PrivacyGuard | None = None,
        local: LocalEmbedder | None = None,
    ):
        self.repository = repository
        self.remote_factory = remote_factory
        self.guard = guard
        self.local = local or LocalEmbedder()
        self._remote: RemoteEmbedder | None = None
        self._remote_error: str | None = None

    def remote(self) -> RemoteEmbedder | None:
        if self._remote is not None:
            return self._remote
        if self.guard is not None and self.guard.enabled:
            self._remote_error = "隐私模式已开启，语义向量改为本地离线模式"
            return None
        if self.remote_factory is None:
            self._remote_error = "未配置向量模型，已使用本地离线向量"
            return None
        try:
            self._remote = self.remote_factory()
        except Exception as exc:
            self._remote = None
            self._remote_error = "向量模型不可用（" + type(exc).__name__ + "），已使用本地离线向量"
        return self._remote

    def backend(self) -> EmbeddingBackend:
        remote = self.remote()
        if remote is not None:
            return EmbeddingBackend(name=remote.name, dim=remote.dim or EMBEDDING_DIM_LOCAL, remote=True)
        return EmbeddingBackend(name=LOCAL_MODEL_NAME, dim=self.local.dim, remote=False)

    def status(self) -> dict[str, Any]:
        backend = self.backend()
        return {
            "backend": backend.describe(),
            "note": self._remote_error or ("使用远端向量模型 " + backend.name if backend.remote else "使用本地离线向量"),
            "vectors": self.repository.count(),
        }

    def embed_texts(self, texts: Sequence[str]) -> tuple[list[list[float]], str]:
        if not texts:
            return [], LOCAL_MODEL_NAME
        remote = self.remote()
        if remote is not None:
            try:
                return remote.embed(list(texts)), remote.name
            except EmbeddingError as exc:
                self._remote_error = "向量服务不可用（" + str(exc) + "），已降级为本地离线向量"
            except Exception as exc:
                self._remote_error = "向量服务异常（" + type(exc).__name__ + "），已降级为本地离线向量"
        return self.local.embed(list(texts)), LOCAL_MODEL_NAME

    def embed_entry(self, *, owner_kind: str, owner_id: str, text: str) -> dict[str, Any]:
        vectors, model = self.embed_texts([text])
        if not vectors:
            return {"ok": False, "model": model}
        vector = vectors[0]
        self.repository.put(
            owner_kind=owner_kind,
            owner_id=owner_id,
            model=model,
            vector=pack(vector),
            dim=len(vector),
            preview=text[:200],
        )
        return {"ok": True, "model": model, "dim": len(vector)}

    def load_index(self, owner_kind: str, model: str | None = None) -> "VectorIndex":
        rows = self.repository.list(owner_kind=owner_kind, model=model)
        index = VectorIndex()
        for row in rows:
            index.add(row["owner_id"], unpack(row["vector"]), preview=row["preview"])
        return index

    def clear(self, model: str | None = None) -> int:
        return self.repository.clear(model)


class VectorIndex:
    def __init__(self) -> None:
        self._ids: list[str] = []
        self._vectors: list[list[float]] = []
        self._previews: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._ids)

    def add(self, owner_id: str, vector: Sequence[float], *, preview: str = "") -> None:
        self._ids.append(owner_id)
        self._vectors.append(list(vector))
        if preview:
            self._previews[owner_id] = preview

    def search(self, query: Sequence[float], *, top_k: int = 20) -> list[tuple[str, float]]:
        scored: list[tuple[str, float]] = []
        for owner_id, vector in zip(self._ids, self._vectors):
            value = cosine(query, vector)
            if value > 0:
                scored.append((owner_id, value))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_k]

    def preview(self, owner_id: str) -> str:
        return self._previews.get(owner_id, "")
