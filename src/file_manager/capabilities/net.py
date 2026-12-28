"""出网统一闸门：隐私模式、HTTP 客户端、JWT 与通用网络错误。

所有需要联网的能力（语义向量、模型抽取、云同步、远程访问）都必须通过
`PrivacyGuard.ensure_allowed()`，这样“隐私模式/断网可用”是一条硬约束而不是约定。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import httpx

from file_manager.config import REMOTE_TOKEN_TTL_SECONDS, SETTING_PRIVACY_MODE
from file_manager.core.errors import AppError


class NetworkBlockedError(AppError):
    def __init__(self, purpose: str = "网络请求"):
        super().__init__(
            "PRIVACY_BLOCKED",
            f"隐私模式已开启，{purpose}被阻止；如需使用请在设置中关闭“本地隐私模式”",
        )


class RemoteAuthError(AppError):
    def __init__(self, message: str = "远程访问令牌无效或已过期"):
        super().__init__("REMOTE_AUTH", message)


class PrivacyGuard:
    """读取 `privacy.local_only` 设置；打开时拒绝一切出网调用。"""

    def __init__(self, settings_repo, *, enabled: bool | None = None):
        self._repo = settings_repo
        self._override = enabled

    @property
    def enabled(self) -> bool:
        if self._override is not None:
            return self._override
        try:
            return bool(self._repo.get(SETTING_PRIVACY_MODE, False))
        except Exception:
            return False

    def set_enabled(self, value: bool) -> None:
        self._override = None
        self._repo.set(SETTING_PRIVACY_MODE, bool(value))

    def ensure_allowed(self, purpose: str) -> None:
        if self.enabled:
            raise NetworkBlockedError(purpose)

    def describe(self) -> dict[str, Any]:
        return {"local_only": self.enabled}


def http_client(
    *,
    timeout: float = 60.0,
    transport: httpx.BaseTransport | None = None,
    follow_redirects: bool = True,
) -> httpx.Client:
    return httpx.Client(timeout=timeout, transport=transport, follow_redirects=follow_redirects)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def jwt_encode(payload: dict[str, Any], secret: str, *, ttl_seconds: int = REMOTE_TOKEN_TTL_SECONDS) -> str:
    """HS256 JWT（标准库实现，避免新增依赖）。"""
    now = int(time.time())
    body = dict(payload)
    body.setdefault("iat", now)
    body["exp"] = now + int(ttl_seconds)
    header = {"alg": "HS256", "typ": "JWT"}
    segments = [
        _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")),
        _b64url_encode(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")),
    ]
    signing_input = ".".join(segments).encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    segments.append(_b64url_encode(signature))
    return ".".join(segments)


def jwt_decode(token: str, secret: str, *, now: int | None = None) -> dict[str, Any]:
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise RemoteAuthError("令牌格式不正确")
    signing_input = ".".join(parts[:2]).encode("ascii")
    expected = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    try:
        provided = _b64url_decode(parts[2])
    except Exception as exc:
        raise RemoteAuthError("令牌签名无法解析") from exc
    if not hmac.compare_digest(expected, provided):
        raise RemoteAuthError("令牌签名校验失败")
    try:
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
    except Exception as exc:
        raise RemoteAuthError("令牌内容不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise RemoteAuthError("令牌内容必须是 JSON 对象")
    expires = payload.get("exp")
    if isinstance(expires, (int, float)) and int(expires) < int(now if now is not None else time.time()):
        raise RemoteAuthError("令牌已过期，请重新配对")
    return payload


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def require_https_or_loopback(url: str, *, allow_lan: bool = False) -> str:
    """远端地址必须 HTTPS；本机回环可 HTTP；允许局域网时放行 http://内网地址。"""
    from urllib.parse import urlparse

    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise AppError("INVALID_URL", "地址必须以 http:// 或 https:// 开头")
    host = (parsed.hostname or "").lower()
    if not host:
        raise AppError("INVALID_URL", "地址缺少主机名")
    if parsed.scheme == "https":
        return url.strip()
    loopback = host in {"localhost", "127.0.0.1", "::1"}
    if loopback:
        return url.strip()
    private = host.startswith(("192.168.", "10.", "172.")) or host.endswith(".local")
    if allow_lan and private:
        return url.strip()
    raise AppError("INVALID_URL", "远端地址必须使用 HTTPS；仅本机回环或已授权的局域网地址可用 HTTP")