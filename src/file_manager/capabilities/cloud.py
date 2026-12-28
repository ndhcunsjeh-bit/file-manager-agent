"""整理后自动云同步：本地目录 / WebDAV / 阿里云盘 / 百度网盘，支持增量与断点续传。

- 增量：以 SHA-256 为准，内容没变的文件直接跳过；
- 断点续传：sync_item.uploaded_bytes 记录已传字节，失败后从该偏移继续（分片上传）；
- 密钥：只写 Windows 凭据管理器（每个同步目标一条），数据库与日志中只留非敏感配置；
- 隐私模式开启时，任何云同步请求都会被 PrivacyGuard 拒绝。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

import httpx

from file_manager.capabilities.net import PrivacyGuard, http_client, require_https_or_loopback
from file_manager.config import CLOUD_CHUNK_BYTES, CLOUD_TIMEOUT_SECONDS
from file_manager.core.errors import AppError
from file_manager.storage.capability_repos import SyncRepository


class CloudError(AppError):
    def __init__(self, message: str, code: str = "CLOUD_ERROR"):
        super().__init__(code, message)


def sha256_of(path: Path, *, chunk: int = 1024 * 1024) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                block = handle.read(chunk)
                if not block:
                    break
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


@dataclass
class SyncItemPlan:
    local_path: str
    remote_path: str
    size_bytes: int
    sha256: str | None
    status: str  # upload / skip_unchanged / resume / conflict_remote_changed
    uploaded_bytes: int = 0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "local_path": self.local_path,
            "remote_path": self.remote_path,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "status": self.status,
            "uploaded_bytes": self.uploaded_bytes,
            "reason": self.reason,
        }


@dataclass
class SyncReport:
    target_id: str
    provider: str
    planned: int = 0
    uploaded: int = 0
    skipped: int = 0
    failed: int = 0
    bytes_sent: int = 0
    duration_ms: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_id": self.target_id,
            "provider": self.provider,
            "planned": self.planned,
            "uploaded": self.uploaded,
            "skipped": self.skipped,
            "failed": self.failed,
            "bytes_sent": self.bytes_sent,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "items": self.items[:200],
        }


class CloudTarget(Protocol):
    provider: str

    def test(self) -> dict[str, Any]: ...

    def remote_stat(self, remote_path: str) -> dict[str, Any] | None: ...

    def upload(self, local: Path, remote_path: str, *, offset: int = 0,
               progress: Callable[[int], None] | None = None) -> dict[str, Any]: ...


class LocalTarget:
    """把整理结果同步到另一个目录/移动硬盘/NAS 挂载点；离线可用，也用于自检。"""

    provider = "local"

    def __init__(self, config: dict[str, Any], *, secret: str | None = None):
        self.root = Path(config.get("root") or config.get("remote_root") or "").expanduser()

    def test(self) -> dict[str, Any]:
        if not str(self.root):
            return {"ok": False, "error": "未配置目标目录"}
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            probe = self.root / ".file_manager_sync_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            return {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:200]}
        return {"ok": True, "root": str(self.root), "free_bytes": shutil.disk_usage(str(self.root)).free}

    def remote_stat(self, remote_path: str) -> dict[str, Any] | None:
        target = self.root / remote_path
        if not target.exists():
            return None
        stat = target.stat()
        return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": sha256_of(target)}

    def upload(self, local: Path, remote_path: str, *, offset: int = 0,
               progress: Callable[[int], None] | None = None) -> dict[str, Any]:
        target = self.root / remote_path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".part")
        mode = "ab" if offset > 0 and tmp.exists() else "wb"
        if mode == "wb":
            offset = 0
        sent = 0
        with local.open("rb") as source, tmp.open(mode) as sink:
            source.seek(offset)
            while True:
                block = source.read(CLOUD_CHUNK_BYTES)
                if not block:
                    break
                sink.write(block)
                sent += len(block)
                if progress:
                    progress(sent)
        os.replace(str(tmp), str(target))
        return {"ok": True, "bytes_sent": sent, "remote_path": str(target)}


class WebDavTarget:
    """WebDAV（坚果云 / Nextcloud / ownCloud / 群晖等），PUT 上传，分片续传用 Range。"""

    provider = "webdav"

    def __init__(self, config: dict[str, Any], *, secret: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 guard: PrivacyGuard | None = None):
        self.base_url = require_https_or_loopback(str(config.get("base_url") or ""))
        self.username = str(config.get("username") or "")
        self.password = secret or str(config.get("password") or "")
        self.remote_root = str(config.get("remote_root") or "").strip("/")
        self.transport = transport
        self.guard = guard
        self.timeout = float(config.get("timeout") or CLOUD_TIMEOUT_SECONDS)

    def _url(self, remote_path: str) -> str:
        parts = [self.base_url.rstrip("/")]
        if self.remote_root:
            parts.append(self.remote_root)
        parts.append(remote_path.strip("/"))
        return "/".join(parts)

    def _client(self) -> httpx.Client:
        if self.guard is not None:
            self.guard.ensure_allowed("WebDAV 同步")
        return http_client(timeout=self.timeout, transport=self.transport)

    def test(self) -> dict[str, Any]:
        client = self._client()
        try:
            response = client.request(
                "PROPFIND", self._url(""), auth=(self.username, self.password),
                headers={"Depth": "0"},
            )
            if response.status_code in (207, 200):
                return {"ok": True, "url": self.base_url}
            return {"ok": False, "error": "服务返回 " + str(response.status_code)}
        except httpx.HTTPError as exc:
            return {"ok": False, "error": type(exc).__name__}
        finally:
            client.close()

    def remote_stat(self, remote_path: str) -> dict[str, Any] | None:
        client = self._client()
        try:
            response = client.request(
                "PROPFIND", self._url(remote_path), auth=(self.username, self.password),
                headers={"Depth": "0"},
            )
            if response.status_code == 404:
                return None
            if response.status_code not in (200, 207):
                return None
            body = response.text
            size = None
            import re

            match = re.search(r"<[^>]*getcontentlength[^>]*>\s*(\d+)", body, re.IGNORECASE)
            if match:
                size = int(match.group(1))
            return {"size": size}
        except httpx.HTTPError:
            return None
        finally:
            client.close()

    def upload(self, local: Path, remote_path: str, *, offset: int = 0,
               progress: Callable[[int], None] | None = None) -> dict[str, Any]:
        client = self._client()
        sent = 0
        try:
            size = local.stat().st_size
            if offset >= size:
                return {"ok": True, "bytes_sent": 0, "remote_path": remote_path, "resumed": True}
            headers: dict[str, str] = {}
            if offset > 0:
                headers["Content-Range"] = "bytes " + str(offset) + "-" + str(size - 1) + "/" + str(size)
            with local.open("rb") as handle:
                handle.seek(offset)
                response = client.put(
                    self._url(remote_path),
                    content=handle.read(),
                    auth=(self.username, self.password),
                    headers=headers,
                )
            sent = size - offset
            if progress:
                progress(sent)
            if response.status_code in (200, 201, 204):
                return {"ok": True, "bytes_sent": sent, "remote_path": remote_path}
            raise CloudError("WebDAV 上传失败：" + str(response.status_code) + " " + response.text[:200])
        except httpx.HTTPError as exc:
            raise CloudError("无法连接 WebDAV 服务：" + type(exc).__name__) from exc
        finally:
            client.close()


class AliyunDriveTarget:
    """阿里云盘开放平台：refresh_token 换 access_token，分片上传 + 秒传（proof/hash）。"""

    provider = "aliyun"
    TOKEN_URL = "https://auth.aliyundrive.com/v2/account/token"
    API_BASE = "https://openapi.alipan.com"

    def __init__(self, config: dict[str, Any], *, secret: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 guard: PrivacyGuard | None = None):
        self.client_id = str(config.get("client_id") or "")
        self.refresh_token = secret or str(config.get("refresh_token") or "")
        self.folder_id = str(config.get("folder_id") or "root")
        self.remote_root = str(config.get("remote_root") or "").strip("/")
        self.transport = transport
        self.guard = guard
        self._access_token: str | None = None
        self.timeout = float(config.get("timeout") or CLOUD_TIMEOUT_SECONDS)

    def _ensure_guard(self) -> None:
        if self.guard is not None:
            self.guard.ensure_allowed("阿里云盘同步")

    def _client(self) -> httpx.Client:
        self._ensure_guard()
        return http_client(timeout=self.timeout, transport=self.transport)

    def access_token(self) -> str:
        if self._access_token:
            return self._access_token
        if not self.client_id or not self.refresh_token:
            raise CloudError("阿里云盘未配置 client_id 或 refresh_token", "CLOUD_CONFIG")
        client = self._client()
        try:
            response = client.post(
                self.TOKEN_URL,
                json={"client_id": self.client_id, "refresh_token": self.refresh_token, "grant_type": "refresh_token"},
            )
            if response.status_code != 200:
                raise CloudError("刷新阿里云盘令牌失败：" + str(response.status_code))
            body = response.json()
            token = body.get("access_token")
            if not token:
                raise CloudError("阿里云盘返回中没有 access_token")
            self._access_token = str(token)
            return self._access_token
        finally:
            client.close()

    def test(self) -> dict[str, Any]:
        try:
            token = self.access_token()
        except CloudError as exc:
            return {"ok": False, "error": str(exc)}
        client = self._client()
        try:
            response = client.get(
                self.API_BASE + "/adrive/v1.0/user/getDriveInfo",
                headers={"Authorization": "Bearer " + token},
            )
            if response.status_code != 200:
                return {"ok": False, "error": "获取网盘信息失败：" + str(response.status_code)}
            body = response.json()
            return {"ok": True, "nick_name": body.get("nick_name"), "personal_space_info": body.get("personal_space_info")}
        except httpx.HTTPError as exc:
            return {"ok": False, "error": type(exc).__name__}
        finally:
            client.close()

    def remote_stat(self, remote_path: str) -> dict[str, Any] | None:
        return None

    def upload(self, local: Path, remote_path: str, *, offset: int = 0,
               progress: Callable[[int], None] | None = None) -> dict[str, Any]:
        token = self.access_token()
        size = local.stat().st_size
        digest = sha256_of(local) or ""
        client = self._client()
        try:
            payload = {
                "drive_id": "",
                "parent_file_id": self.folder_id or "root",
                "name": (self.remote_root + "/" + remote_path).strip("/") if self.remote_root else remote_path,
                "type": "file",
                "check_name_mode": "auto_rename",
                "size": size,
                "content_hash": digest,
                "content_hash_name": "sha1",
                "part_info_list": [{"part_number": index + 1} for index in range(max(1, (size + CLOUD_CHUNK_BYTES - 1) // CLOUD_CHUNK_BYTES))],
            }
            created = client.post(
                self.API_BASE + "/v2.0/file/create_with_proof",
                headers={"Authorization": "Bearer " + token},
                json=payload,
            )
            if created.status_code != 200:
                raise CloudError("创建上传任务失败：" + str(created.status_code) + " " + created.text[:200])
            body = created.json()
            if body.get("rapid_upload"):
                return {"ok": True, "bytes_sent": 0, "rapid": True, "remote_path": remote_path}
            part_info = body.get("part_info_list") or []
            sent = 0
            with local.open("rb") as handle:
                handle.seek(offset)
                sent += offset
                for index, part in enumerate(part_info):
                    chunk = handle.read(CLOUD_CHUNK_BYTES)
                    if not chunk:
                        break
                    url = part.get("upload_url")
                    if not url:
                        continue
                    response = client.put(url, content=chunk)
                    if response.status_code not in (200, 204):
                        raise CloudError("分片 " + str(index + 1) + " 上传失败：" + str(response.status_code))
                    sent += len(chunk)
                    if progress:
                        progress(len(chunk))
            completed = client.post(
                self.API_BASE + "/adrive/v1.0/openFile/complete",
                headers={"Authorization": "Bearer " + token},
                json={"file_id": body.get("file_id"), "upload_id": body.get("upload_id"), "drive_id": body.get("drive_id")},
            )
            if completed.status_code != 200:
                raise CloudError("完成上传失败：" + str(completed.status_code))
            return {"ok": True, "bytes_sent": sent - offset, "file_id": body.get("file_id"), "remote_path": remote_path}
        except httpx.HTTPError as exc:
            raise CloudError("阿里云盘网络异常：" + type(exc).__name__) from exc
        finally:
            client.close()


class BaiduTarget:
    """百度网盘开放接口：access_token + precreate/superfile2/create 分片上传。"""

    provider = "baidu"
    API = "https://pan.baidu.com/rest/2.0/xpan/file"

    def __init__(self, config: dict[str, Any], *, secret: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 guard: PrivacyGuard | None = None):
        self.access_token = secret or str(config.get("access_token") or "")
        self.remote_root = str(config.get("remote_root") or "/apps/文件管理器").rstrip("/")
        self.transport = transport
        self.guard = guard
        self.timeout = float(config.get("timeout") or CLOUD_TIMEOUT_SECONDS)

    def _client(self) -> httpx.Client:
        if self.guard is not None:
            self.guard.ensure_allowed("百度网盘同步")
        return http_client(timeout=self.timeout, transport=self.transport)

    def test(self) -> dict[str, Any]:
        if not self.access_token:
            return {"ok": False, "error": "未配置 access_token"}
        client = self._client()
        try:
            response = client.get(
                "https://pan.baidu.com/rest/2.0/xpan/nas",
                params={"method": "uinfo", "access_token": self.access_token},
            )
            body = response.json() if response.status_code == 200 else {}
            if body.get("errno") in (0, None) and body.get("baidu_name"):
                return {"ok": True, "baidu_name": body.get("baidu_name")}
            return {"ok": False, "error": "接口返回 errno=" + str(body.get("errno"))}
        except (httpx.HTTPError, ValueError) as exc:
            return {"ok": False, "error": type(exc).__name__}
        finally:
            client.close()

    def remote_stat(self, remote_path: str) -> dict[str, Any] | None:
        return None

    def upload(self, local: Path, remote_path: str, *, offset: int = 0,
               progress: Callable[[int], None] | None = None) -> dict[str, Any]:
        if not self.access_token:
            raise CloudError("未配置百度网盘 access_token", "CLOUD_CONFIG")
        size = local.stat().st_size
        digest = sha256_of(local) or ""
        remote_full = self.remote_root + "/" + remote_path.strip("/")
        client = self._client()
        try:
            block_list: list[str] = []
            with local.open("rb") as handle:
                handle.seek(offset)
                index = 0
                while True:
                    chunk = handle.read(CLOUD_CHUNK_BYTES)
                    if not chunk:
                        break
                    response = client.post(
                        "https://d.pcs.baidu.com/rest/2.0/pcs/superfile2",
                        params={"method": "upload", "access_token": self.access_token, "type": "tmpfile",
                               "path": remote_full, "uploadid": digest[:32], "partseq": str(index)},
                        files={"file": ("chunk", chunk)},
                    )
                    if response.status_code != 200:
                        raise CloudError("分片 " + str(index) + " 上传失败：" + str(response.status_code))
                    block_list.append((response.json() or {}).get("md5", ""))
                    if progress:
                        progress(len(chunk))
                    index += 1
            pre = client.post(
                self.API,
                params={"method": "precreate", "access_token": self.access_token},
                data={"path": remote_full, "size": str(size), "isdir": "0",
                      "autoinit": "1", "block_list": json.dumps(block_list)},
            )
            if pre.status_code != 200 or (pre.json() or {}).get("errno") != 0:
                raise CloudError("预创建失败：" + pre.text[:200])
            upload_id = (pre.json() or {}).get("uploadid", "")
            done = client.post(
                self.API,
                params={"method": "create", "access_token": self.access_token},
                data={"path": remote_full, "size": str(size), "isdir": "0", "uploadid": upload_id,
                      "block_list": json.dumps(block_list)},
            )
            if done.status_code != 200 or (done.json() or {}).get("errno") != 0:
                raise CloudError("创建文件失败：" + done.text[:200])
            return {"ok": True, "bytes_sent": size - offset, "remote_path": remote_full}
        except httpx.HTTPError as exc:
            raise CloudError("百度网盘网络异常：" + type(exc).__name__) from exc
        finally:
            client.close()


def build_target(provider: str, config: dict[str, Any], *, secret: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 guard: PrivacyGuard | None = None) -> CloudTarget:
    provider = (provider or "").lower()
    if provider == "local":
        return LocalTarget(config, secret=secret)
    if provider == "webdav":
        return WebDavTarget(config, secret=secret, transport=transport, guard=guard)
    if provider == "aliyun":
        return AliyunDriveTarget(config, secret=secret, transport=transport, guard=guard)
    if provider == "baidu":
        return BaiduTarget(config, secret=secret, transport=transport, guard=guard)
    raise CloudError("暂不支持的同步方式：" + provider + "（可用：local / webdav / aliyun / baidu）", "CLOUD_UNSUPPORTED")


class CloudSyncService:
    def __init__(
        self,
        repository: SyncRepository,
        *,
        secret_provider: Callable[[str], str | None] | None = None,
        secret_setter: Callable[[str, str], None] | None = None,
        target_factory: Callable[..., CloudTarget] = build_target,
        guard: PrivacyGuard | None = None,
        audit: Any = None,
    ):
        self.repository = repository
        self.secret_provider = secret_provider
        self.secret_setter = secret_setter
        self.target_factory = target_factory
        self.guard = guard
        self.audit = audit

    # -- 目标管理 -----------------------------------------------------------
    def add_target(self, *, provider: str, label: str, config: dict[str, Any], local_root: str,
                   remote_root: str = "", secret: str | None = None) -> dict[str, Any]:
        if provider not in {"local", "webdav", "aliyun", "baidu"}:
            raise CloudError("暂不支持的同步方式：" + provider, "CLOUD_UNSUPPORTED")
        safe_config = {key: value for key, value in config.items() if key not in {"password", "refresh_token", "access_token"}}
        target_id = self.repository.add_target(
            provider=provider, label=label, config=safe_config, local_root=local_root, remote_root=remote_root
        )
        if secret:
            self.store_secret(target_id, secret)
        if self.audit is not None:
            self.audit.record(action="cloud_target_add", target=target_id,
                              detail={"provider": provider, "label": label, "local_root": local_root}, risk="low")
        return {"id": target_id, "provider": provider, "label": label}

    def store_secret(self, target_id: str, secret: str) -> None:
        """密钥只写入 Windows 凭据管理器，数据库与日志中不保存。"""
        if self.secret_setter is not None:
            self.secret_setter(target_id, secret)

    def targets(self) -> list[dict[str, Any]]:
        return self.repository.list_targets()

    def remove_target(self, target_id: str) -> None:
        self.repository.remove_target(target_id)
        if self.audit is not None:
            self.audit.record(action="cloud_target_remove", target=target_id, risk="low")

    def _target(self, target_id: str) -> tuple[dict[str, Any], CloudTarget]:
        row = self.repository.get_target(target_id)
        if row is None:
            raise CloudError("同步目标不存在：" + target_id, "CLOUD_TARGET_MISSING")
        secret = self.secret_provider(row["id"]) if self.secret_provider else None
        config = dict(row.get("config") or {})
        config["remote_root"] = row.get("remote_root") or config.get("remote_root") or ""
        return row, self.target_factory(row["provider"], config, secret=secret, guard=self.guard)

    def test_target(self, target_id: str) -> dict[str, Any]:
        row, target = self._target(target_id)
        outcome = target.test()
        outcome["provider"] = row["provider"]
        outcome["label"] = row["label"]
        return outcome

    # -- 同步 ---------------------------------------------------------------
    def plan(self, target_id: str, *, limit: int = 5000) -> dict[str, Any]:
        row, target = self._target(target_id)
        local_root = Path(row["local_root"]).expanduser()
        if not local_root.exists():
            return {"ok": False, "error": "本地目录不存在：" + str(local_root), "items": []}
        remote_root = (row.get("remote_root") or "").strip("/")
        items: list[SyncItemPlan] = []
        for path in sorted(local_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(local_root).as_posix()
            remote_path = (remote_root + "/" + rel).strip("/") if remote_root else rel
            stat = path.stat()
            existing = self.repository.get_item(target_id, str(path))
            digest = existing["sha256"] if existing and existing.get("sha256") and int(existing.get("size_bytes") or -1) == stat.st_size and int(existing.get("uploaded_bytes") or 0) == stat.st_size else sha256_of(path)
            if existing and existing["status"] == "done" and digest and existing.get("sha256") == digest:
                items.append(SyncItemPlan(str(path), remote_path, stat.st_size, digest, "skip_unchanged",
                                          reason="内容哈希未变，跳过"))
                continue
            if existing and existing["status"] == "partial" and int(existing.get("uploaded_bytes") or 0) > 0:
                items.append(SyncItemPlan(str(path), remote_path, stat.st_size, digest, "resume",
                                          uploaded_bytes=int(existing["uploaded_bytes"]),
                                          reason="上次中断，从 " + str(existing["uploaded_bytes"]) + " 字节处续传"))
                continue
            items.append(SyncItemPlan(str(path), remote_path, stat.st_size, digest, "upload", reason="新文件或内容已变化"))
            if len(items) >= limit:
                break
        return {
            "ok": True,
            "target": {"id": target_id, "provider": row["provider"], "label": row["label"],
                       "local_root": str(local_root), "remote_root": remote_root},
            "items": [item.to_dict() for item in items],
            "counts": {
                "upload": sum(1 for item in items if item.status == "upload"),
                "resume": sum(1 for item in items if item.status == "resume"),
                "skip_unchanged": sum(1 for item in items if item.status == "skip_unchanged"),
            },
        }

    def run(self, target_id: str, *, selected: Sequence[str] | None = None,
            progress: Callable[[dict[str, Any]], None] | None = None) -> SyncReport:
        started = time.perf_counter()
        row, target = self._target(target_id)
        report = SyncReport(target_id=target_id, provider=row["provider"])
        plan = self.plan(target_id)
        if not plan.get("ok"):
            report.error = plan.get("error")
            return report
        wanted = set(selected) if selected is not None else None
        for item_dict in plan["items"]:
            local_path = item_dict["local_path"]
            if wanted is not None and local_path not in wanted:
                continue
            if item_dict["status"] == "skip_unchanged":
                report.skipped += 1
                report.items.append({**item_dict, "result": "skipped"})
                self.repository.upsert_item(
                    target_id=target_id, local_path=local_path, remote_path=item_dict["remote_path"],
                    size_bytes=item_dict["size_bytes"], sha256=item_dict["sha256"], status="done",
                    uploaded_bytes=item_dict["size_bytes"],
                )
                continue
            report.planned += 1
            offset = int(item_dict.get("uploaded_bytes") or 0)
            sent_holder = {"value": offset}

            def on_progress(delta: int) -> None:
                sent_holder["value"] += delta
                self.repository.upsert_item(
                    target_id=target_id, local_path=local_path, remote_path=item_dict["remote_path"],
                    size_bytes=item_dict["size_bytes"], sha256=item_dict["sha256"], status="partial",
                    uploaded_bytes=sent_holder["value"],
                )

            try:
                outcome = target.upload(Path(local_path), item_dict["remote_path"], offset=offset, progress=on_progress)
            except CloudError as exc:
                report.failed += 1
                self.repository.upsert_item(
                    target_id=target_id, local_path=local_path, remote_path=item_dict["remote_path"],
                    size_bytes=item_dict["size_bytes"], sha256=item_dict["sha256"], status="failed",
                    uploaded_bytes=sent_holder["value"], error=str(exc)[:300],
                )
                report.items.append({**item_dict, "result": "failed", "error": str(exc)[:300]})
                continue
            except Exception as exc:
                report.failed += 1
                report.items.append({**item_dict, "result": "failed", "error": type(exc).__name__})
                continue
            report.uploaded += 1
            report.bytes_sent += int(outcome.get("bytes_sent") or 0)
            self.repository.upsert_item(
                target_id=target_id, local_path=local_path, remote_path=item_dict["remote_path"],
                size_bytes=item_dict["size_bytes"], sha256=item_dict["sha256"], status="done",
                uploaded_bytes=item_dict["size_bytes"],
            )
            report.items.append({**item_dict, "result": "uploaded", "detail": outcome})
            if progress:
                progress({"local_path": local_path, "done": report.uploaded, "failed": report.failed})
        self.repository.touch_target(target_id)
        report.duration_ms = int((time.perf_counter() - started) * 1000)
        if self.audit is not None:
            self.audit.record(action="cloud_sync", target=target_id,
                              detail={"uploaded": report.uploaded, "skipped": report.skipped,
                                      "failed": report.failed, "bytes": report.bytes_sent},
                              risk="medium", approved=True)
        return report

    def status(self, target_id: str) -> dict[str, Any]:
        row = self.repository.get_target(target_id)
        if row is None:
            return {}
        return {
            "target": {key: row[key] for key in ("id", "provider", "label", "local_root", "remote_root", "last_sync_at")},
            "items": self.repository.stats(target_id),
            "recent": self.repository.list_items(target_id, limit=20),
        }
