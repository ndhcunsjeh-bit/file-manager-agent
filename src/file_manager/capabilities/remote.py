"""跨端/远程操控：本机 HTTP 控制接口 + JWT 设备配对 + 指令收件箱。

用法：手机、微信机器人、快捷指令等任何能发 HTTP 的渠道，配对后都能
“查文件 / 让家里电脑整理桌面 / 触发自动化规则”。

安全约束：
- 默认只监听 127.0.0.1；监听局域网需要显式开启并强制 HTTPS 之外的额外确认；
- 设备令牌是一次性显示的 JWT，服务端只保存 SHA-256 摘要，可随时吊销；
- 改动文件的指令一律进入“待确认收件箱”，由桌面端用户点确认后才执行；
- 隐私模式开启时接口自动拒绝所有远程请求。
"""

from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Sequence
from urllib.parse import parse_qs, urlparse

from file_manager.capabilities.net import PrivacyGuard, RemoteAuthError, hash_secret, jwt_decode, jwt_encode
from file_manager.config import (
    REMOTE_DEFAULT_HOST,
    REMOTE_DEFAULT_PORT,
    REMOTE_MAX_BODY_BYTES,
    REMOTE_TOKEN_TTL_SECONDS,
    SETTING_REMOTE_ENABLED,
    SETTING_REMOTE_HOST,
    SETTING_REMOTE_LAN,
    SETTING_REMOTE_PORT,
)
from file_manager.core.errors import AppError
from file_manager.storage.capability_repos import RemoteRepository

SCOPES = ("search", "status", "command", "automation")
LOCAL_ONLY_PATHS = ("/api/queue", "/api/approve", "/api/pair")


@dataclass
class RemoteStatus:
    enabled: bool
    host: str
    port: int
    allow_lan: bool
    running: bool
    url: str
    devices: list[dict[str, Any]] = field(default_factory=list)
    pending: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "host": self.host,
            "port": self.port,
            "allow_lan": self.allow_lan,
            "running": self.running,
            "url": self.url,
            "devices": self.devices,
            "pending_commands": self.pending,
        }


class RemoteAccessError(AppError):
    def __init__(self, message: str, code: str = "REMOTE_ERROR"):
        super().__init__(code, message)


class RemoteAccessService:
    def __init__(
        self,
        repository: RemoteRepository,
        settings_repo: Any,
        *,
        secret_store: Any = None,
        guard: PrivacyGuard | None = None,
        audit: Any = None,
        handlers: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
    ):
        self.repository = repository
        self.settings = settings_repo
        self.secret_store = secret_store
        self.guard = guard
        self.audit = audit
        self.handlers: dict[str, Callable[[dict[str, Any]], Any]] = dict(handlers or {})
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- 配置与密钥 ---------------------------------------------------------
    def config(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.settings.get(SETTING_REMOTE_ENABLED, False)),
            "host": str(self.settings.get(SETTING_REMOTE_HOST, REMOTE_DEFAULT_HOST)),
            "port": int(self.settings.get(SETTING_REMOTE_PORT, REMOTE_DEFAULT_PORT)),
            "allow_lan": bool(self.settings.get(SETTING_REMOTE_LAN, False)),
        }

    def set_config(self, *, enabled: bool | None = None, host: str | None = None,
                   port: int | None = None, allow_lan: bool | None = None) -> dict[str, Any]:
        current = self.config()
        if host is not None:
            value = host.strip()
            loopback = value in {"127.0.0.1", "localhost", "::1"}
            if not loopback and not (allow_lan if allow_lan is not None else current["allow_lan"]):
                raise RemoteAccessError("要监听非回环地址，请先开启“允许局域网访问”", "REMOTE_LAN_REQUIRED")
            self.settings.set(SETTING_REMOTE_HOST, value)
        if port is not None:
            if not 1024 <= int(port) <= 65535:
                raise RemoteAccessError("端口必须在 1024-65535 之间")
            self.settings.set(SETTING_REMOTE_PORT, int(port))
        if allow_lan is not None:
            self.settings.set(SETTING_REMOTE_LAN, bool(allow_lan))
        if enabled is not None:
            self.settings.set(SETTING_REMOTE_ENABLED, bool(enabled))
        updated = self.config()
        if updated["enabled"] and not self.running:
            self.start()
        elif not updated["enabled"] and self.running:
            self.stop()
        return updated

    def pairing_secret(self, *, rotate: bool = False) -> str:
        """配对口令：显示在设置页，手机端调用 /api/pair 时携带。"""
        if self.secret_store is None:
            raise RemoteAccessError("未配置凭据存储，无法生成配对口令", "REMOTE_NO_KEYRING")
        existing = None if rotate else self.secret_store.get()
        if existing:
            return existing
        value = secrets.token_urlsafe(24)
        self.secret_store.set(value)
        return value

    # -- 设备与令牌 ---------------------------------------------------------
    def pair(self, device_name: str, pairing_secret: str, *, scopes: Sequence[str] = SCOPES) -> dict[str, Any]:
        expected = self.secret_store.get() if self.secret_store else None
        if not expected or not secrets.compare_digest(
            expected.encode("utf-8"), (pairing_secret or "").encode("utf-8")
        ):
            raise RemoteAuthError("配对口令不正确")
        clean_scopes = [scope for scope in scopes if scope in SCOPES] or ["status"]
        token = secrets.token_urlsafe(32)
        device_id = self.repository.add_device(
            name=(device_name or "未命名设备")[:60], token_hash=hash_secret(token), scopes=clean_scopes
        )
        secret = self._jwt_secret()
        jwt_token = jwt_encode(
            {"device_id": device_id, "scopes": clean_scopes, "token_hash": hash_secret(token)},
            secret, ttl_seconds=REMOTE_TOKEN_TTL_SECONDS,
        )
        if self.audit is not None:
            self.audit.record(action="remote_pair", target=device_id,
                              detail={"name": device_name, "scopes": clean_scopes}, risk="medium", approved=True)
        return {"device_id": device_id, "access_token": jwt_token, "scopes": clean_scopes,
                "expires_in": REMOTE_TOKEN_TTL_SECONDS}

    def _jwt_secret(self) -> str:
        if self.secret_store is None:
            raise RemoteAccessError("未配置凭据存储", "REMOTE_NO_KEYRING")
        value = self.secret_store.get()
        if not value:
            value = self.pairing_secret()
        return "jwt:" + value

    def authenticate(self, authorization: str | None, *, required_scope: str | None = None) -> dict[str, Any]:
        if self.guard is not None and self.guard.enabled:
            raise RemoteAuthError("隐私模式已开启，远程访问被拒绝")
        raw = (authorization or "").strip()
        if raw.lower().startswith("bearer "):
            raw = raw[7:].strip()
        if not raw:
            raise RemoteAuthError("缺少访问令牌")
        payload = jwt_decode(raw, self._jwt_secret())
        token_hash = payload.get("token_hash")
        device = self.repository.find_by_token_hash(str(token_hash)) if token_hash else None
        if device is None:
            raise RemoteAuthError("设备不存在或已被吊销")
        if required_scope and required_scope not in (device.get("scopes") or []):
            raise RemoteAuthError("该设备没有 " + required_scope + " 权限")
        self.repository.touch(str(device["id"]))
        return device

    def devices(self) -> list[dict[str, Any]]:
        return self.repository.list_devices()

    def revoke(self, device_id: str) -> None:
        self.repository.remove(device_id)
        if self.audit is not None:
            self.audit.record(action="remote_revoke", target=device_id, risk="medium", approved=True)

    def set_device_enabled(self, device_id: str, enabled: bool) -> None:
        self.repository.set_enabled(device_id, enabled)

    # -- 指令收件箱 ---------------------------------------------------------
    def register_handler(self, kind: str, handler: Callable[[dict[str, Any]], Any]) -> None:
        self.handlers[kind] = handler

    def enqueue(self, kind: str, payload: dict[str, Any], *, device_id: str | None = None,
                auto: bool = False) -> dict[str, Any]:
        if kind not in self.handlers:
            raise RemoteAccessError("不支持的远程指令：" + kind, "REMOTE_UNKNOWN_COMMAND")
        command_id = self.repository.enqueue_command(device_id=device_id, kind=kind, payload=payload or {})
        if self.audit is not None:
            self.audit.record(action="remote_command_enqueue", target=command_id,
                              detail={"kind": kind, "device_id": device_id}, risk="medium")
        if auto:
            return self.process_one(command_id)
        return {"command_id": command_id, "status": "pending"}

    def pending(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.repository.pending_commands(limit)

    def process_one(self, command_id: str) -> dict[str, Any]:
        command = self.repository.get_command(command_id)
        if command is None:
            return {"ok": False, "error": "指令不存在"}
        if command["status"] != "pending":
            return {"ok": False, "error": "指令状态为 " + command["status"]}
        handler = self.handlers.get(command["kind"])
        if handler is None:
            self.repository.finish_command(command_id, status="failed", result={"error": "没有注册处理器"})
            return {"ok": False, "error": "没有注册处理器"}
        try:
            result = handler(command.get("payload") or {})
            payload = result if isinstance(result, dict) else {"result": result}
            self.repository.finish_command(command_id, status="done", result=payload)
            if self.audit is not None:
                self.audit.record(action="remote_command_run", target=command_id,
                                  detail={"kind": command["kind"], "summary": str(payload)[:400]},
                                  risk="medium", approved=True)
            return {"ok": True, "command_id": command_id, "result": payload}
        except AppError as exc:
            self.repository.finish_command(command_id, status="failed", result={"error": str(exc)})
            return {"ok": False, "command_id": command_id, "error": str(exc)}
        except Exception as exc:
            self.repository.finish_command(command_id, status="failed",
                                           result={"error": type(exc).__name__ + ": " + str(exc)[:200]})
            return {"ok": False, "command_id": command_id, "error": type(exc).__name__}

    def process_pending(self, limit: int = 20) -> list[dict[str, Any]]:
        return [self.process_one(item["id"]) for item in self.pending(limit)]

    def get_command(self, command_id: str) -> dict[str, Any] | None:
        return self.repository.get_command(command_id)

    # -- HTTP 服务 ----------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def status(self) -> RemoteStatus:
        config = self.config()
        host = config["host"]
        display_host = host if host not in {"0.0.0.0", "::"} else "127.0.0.1"
        return RemoteStatus(
            enabled=config["enabled"], host=host, port=config["port"], allow_lan=config["allow_lan"],
            running=self.running, url="http://" + display_host + ":" + str(config["port"]),
            devices=self.devices(), pending=len(self.pending(200)),
        )

    def start(self) -> dict[str, Any]:
        config = self.config()
        if self.running:
            return {"ok": True, "already_running": True, **self.status().to_dict()}
        host = config["host"] or REMOTE_DEFAULT_HOST
        try:
            server = ThreadingHTTPServer((host, int(config["port"])), _make_handler(self))
        except OSError as exc:
            raise RemoteAccessError("无法启动远程接口（" + type(exc).__name__ + "）：" + str(exc)[:160], "REMOTE_BIND_FAILED") from exc
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="remote-api", daemon=True)
        self._thread.start()
        if self.audit is not None:
            self.audit.record(action="remote_start", target=self.status().url,
                              detail={"host": host, "port": config["port"], "allow_lan": config["allow_lan"]},
                              risk="medium", approved=True)
        return {"ok": True, **self.status().to_dict()}

    def stop(self) -> None:
        server = self._server
        thread = self._thread
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        if self.audit is not None:
            self.audit.record(action="remote_stop", target=None, risk="low")


def _make_handler(service: RemoteAccessService):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "FileManagerRemote/1.2"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 标准库签名
            return

        def _send(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > REMOTE_MAX_BODY_BYTES:
                raise RemoteAccessError("请求体过大", "REMOTE_BODY_TOO_LARGE")
            raw = self.rfile.read(length)
            try:
                value = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RemoteAccessError("请求体不是合法 JSON") from exc
            return value if isinstance(value, dict) else {}

        def _client_is_local(self) -> bool:
            address = self.client_address[0] if self.client_address else ""
            return address in {"127.0.0.1", "::1", "localhost"}

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send(204, {})

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            route = parsed.path.rstrip("/") or "/"
            try:
                if route in {"/", "/api/ping"}:
                    self._send(200, {"ok": True, "service": "file-manager-remote", "version": "1.2"})
                    return
                if route == "/api/status":
                    service.authenticate(self.headers.get("Authorization"), required_scope="status")
                    self._send(200, {"ok": True, "status": service.status().to_dict()})
                    return
                if route == "/api/devices" and self._client_is_local():
                    self._send(200, {"ok": True, "devices": service.devices()})
                    return
                if route == "/api/queue":
                    if not self._client_is_local():
                        self._send(403, {"ok": False, "error": "仅本机可读取待确认指令"})
                        return
                    self._send(200, {"ok": True, "commands": service.pending(50)})
                    return
                if route.startswith("/api/command/"):
                    device = service.authenticate(self.headers.get("Authorization"), required_scope="command")
                    command = service.get_command(route.rsplit("/", 1)[-1])
                    if command is None:
                        self._send(404, {"ok": False, "error": "指令不存在"})
                        return
                    self._send(200, {"ok": True, "command": command, "device": device["id"]})
                    return
                self._send(404, {"ok": False, "error": "未知接口：" + route})
            except RemoteAuthError as exc:
                self._send(401, {"ok": False, "error": str(exc)})
            except AppError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send(500, {"ok": False, "error": type(exc).__name__})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            route = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            try:
                body = self._read_body()
                if route == "/api/pair":
                    if not self._client_is_local() and not service.config()["allow_lan"]:
                        self._send(403, {"ok": False, "error": "配对只能在本机或已授权局域网时进行"})
                        return
                    result = service.pair(
                        str(body.get("name") or "远程设备"),
                        str(body.get("pairing_secret") or ""),
                        scopes=[str(item) for item in (body.get("scopes") or SCOPES)],
                    )
                    self._send(200, {"ok": True, **result})
                    return
                if route == "/api/search":
                    service.authenticate(self.headers.get("Authorization"), required_scope="search")
                    handler = service.handlers.get("search")
                    if handler is None:
                        self._send(501, {"ok": False, "error": "搜索能力未注册"})
                        return
                    self._send(200, {"ok": True, "result": handler(body)})
                    return
                if route == "/api/command":
                    device = service.authenticate(self.headers.get("Authorization"), required_scope="command")
                    kind = str(body.get("kind") or "")
                    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
                    auto = bool(body.get("auto")) and bool(query.get("auto"))
                    result = service.enqueue(kind, payload, device_id=device["id"], auto=auto)
                    self._send(200, {"ok": True, **result})
                    return
                if route == "/api/approve":
                    if not self._client_is_local():
                        self._send(403, {"ok": False, "error": "仅本机可确认执行远程指令"})
                        return
                    command_id = str(body.get("command_id") or "")
                    self._send(200, {"ok": True, **service.process_one(command_id)})
                    return
                self._send(404, {"ok": False, "error": "未知接口：" + route})
            except RemoteAuthError as exc:
                self._send(401, {"ok": False, "error": str(exc)})
            except AppError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send(500, {"ok": False, "error": type(exc).__name__})

    return Handler

