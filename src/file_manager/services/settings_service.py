from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

from file_manager.config import (
    CREDENTIAL_SERVICE,
    CREDENTIAL_USERNAME,
    SETTING_BASE_URL,
    SETTING_MODEL,
    SETTING_MODEL_LAST_TESTED_AT,
    SETTING_MODEL_STATUS,
    SETTING_MODEL_STATUS_MESSAGE,
    SETTING_PROVIDER_NAME,
)
from file_manager.core.errors import SettingsError
from file_manager.core.schemas import ModelTestResult, StoredProviderSettings
from file_manager.storage.database import utc_now_iso
from file_manager.storage.repositories import SettingsRepository


class CredentialStore(Protocol):
    def get(self) -> str | None: ...
    def set(self, secret: str) -> None: ...
    def delete(self) -> None: ...


class KeyringCredentialStore:
    def __init__(
        self,
        service: str = CREDENTIAL_SERVICE,
        username: str = CREDENTIAL_USERNAME,
    ):
        self.service = service
        self.username = username

    def get(self) -> str | None:
        try:
            import keyring

            return keyring.get_password(self.service, self.username)
        except Exception:
            return None

    def set(self, secret: str) -> None:
        try:
            import keyring

            keyring.set_password(self.service, self.username, secret)
        except Exception as exc:
            raise SettingsError(
                "KEYRING_ERROR",
                "无法写入 Windows 凭据管理器，请确认系统凭据服务可用后重试",
            ) from exc

    def delete(self) -> None:
        try:
            import keyring

            keyring.delete_password(self.service, self.username)
        except Exception:
            pass


class MemoryCredentialStore:
    def __init__(self, secret: str | None = None):
        self._secret = secret

    def get(self) -> str | None:
        return self._secret

    def set(self, secret: str) -> None:
        self._secret = secret

    def delete(self) -> None:
        self._secret = None


def validate_base_url(raw: str) -> str:
    value = (raw or "").strip().rstrip("/")
    if not value:
        raise SettingsError("INVALID_URL", "请填写模型服务的基础地址")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        raise SettingsError("INVALID_URL", "服务地址必须以 https:// 开头；本机回环地址可用 http://")
    if not parsed.hostname:
        raise SettingsError("INVALID_URL", "服务地址缺少主机名")
    if parsed.username or parsed.password:
        raise SettingsError("INVALID_URL", "不要把用户名或密码写进服务地址")
    if parsed.query or parsed.fragment:
        raise SettingsError("INVALID_URL", "基础地址不应包含查询参数或片段")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise SettingsError("INVALID_URL", "远端模型服务必须使用 HTTPS；只有本机回环地址可以使用 HTTP")
    try:
        port = parsed.port
        del port
    except ValueError as exc:
        raise SettingsError("INVALID_URL", "服务地址端口不合法") from exc
    return value


@dataclass(frozen=True)
class ResolvedProviderConfig:
    provider_name: str
    base_url: str
    model_name: str
    api_key: str


class SettingsService:
    def __init__(self, repository: SettingsRepository, credentials: CredentialStore | None = None):
        self.repository = repository
        self.credentials = credentials or KeyringCredentialStore()

    def get_provider_settings(self) -> StoredProviderSettings:
        provider_name = self.repository.get(SETTING_PROVIDER_NAME, "兼容服务")
        base_url = self.repository.get(SETTING_BASE_URL, "")
        model_name = self.repository.get(SETTING_MODEL, "")
        api_key_configured = bool(self.credentials.get())
        status = self.repository.get(SETTING_MODEL_STATUS, "unconfigured")
        complete = bool(base_url and model_name and api_key_configured)
        if not complete:
            status = "unconfigured"
        elif status == "unconfigured":
            status = "configured_untested"
        if status not in {"unconfigured", "configured_untested", "ok", "failed"}:
            status = "configured_untested"
        return StoredProviderSettings(
            provider_name=str(provider_name or "兼容服务"),
            base_url=str(base_url or ""),
            model_name=str(model_name or ""),
            api_key_configured=api_key_configured,
            status=status,
            status_message=str(self.repository.get(SETTING_MODEL_STATUS_MESSAGE, "") or ""),
            last_tested_at=self.repository.get(SETTING_MODEL_LAST_TESTED_AT),
        )

    def save_provider_settings(
        self,
        *,
        provider_name: str,
        base_url: str,
        model_name: str,
        api_key: str | None = None,
        clear_api_key: bool = False,
    ) -> StoredProviderSettings:
        clean_url = validate_base_url(base_url)
        clean_model = (model_name or "").strip()
        clean_provider = (provider_name or "兼容服务").strip() or "兼容服务"
        if not clean_model:
            raise SettingsError("INVALID_MODEL", "请填写模型名称")
        if len(clean_model) > 200 or len(clean_provider) > 80:
            raise SettingsError("INVALID_MODEL", "模型名称或服务名称过长")

        if clear_api_key:
            self.credentials.delete()
        elif api_key is not None and api_key.strip():
            self.credentials.set(api_key.strip())

        self.repository.set(SETTING_PROVIDER_NAME, clean_provider)
        self.repository.set(SETTING_BASE_URL, clean_url)
        self.repository.set(SETTING_MODEL, clean_model)
        key_configured = bool(self.credentials.get())
        if key_configured:
            self.repository.set(SETTING_MODEL_STATUS, "configured_untested")
            self.repository.set(SETTING_MODEL_STATUS_MESSAGE, "配置已保存，尚未测试连接")
            self.repository.delete(SETTING_MODEL_LAST_TESTED_AT)
        else:
            self.repository.set(SETTING_MODEL_STATUS, "unconfigured")
            self.repository.set(SETTING_MODEL_STATUS_MESSAGE, "尚未配置 API 密钥")
            self.repository.delete(SETTING_MODEL_LAST_TESTED_AT)
        return self.get_provider_settings()

    def mark_test_result(self, result: ModelTestResult) -> StoredProviderSettings:
        if result.ok:
            status = "ok"
        elif result.error_code == "MODEL_NOT_CONFIGURED":
            status = "unconfigured"
        else:
            status = "failed"
        tested_at = utc_now_iso()
        self.repository.set(SETTING_MODEL_STATUS, status)
        self.repository.set(SETTING_MODEL_STATUS_MESSAGE, result.message[:300])
        self.repository.set(SETTING_MODEL_LAST_TESTED_AT, tested_at)
        return self.get_provider_settings()

    def clear_api_key(self) -> StoredProviderSettings:
        self.credentials.delete()
        self.repository.set(SETTING_MODEL_STATUS, "unconfigured")
        self.repository.set(SETTING_MODEL_STATUS_MESSAGE, "已清除 API 密钥")
        self.repository.delete(SETTING_MODEL_LAST_TESTED_AT)
        return self.get_provider_settings()

    def resolve_ready_config(self) -> ResolvedProviderConfig:
        stored = self.get_provider_settings()
        if not stored.base_url or not stored.model_name or not stored.api_key_configured:
            raise SettingsError("MODEL_NOT_CONFIGURED", "请先在设置中配置兼容服务、模型名称和 API 密钥")
        secret = self.credentials.get()
        if not secret:
            raise SettingsError("MODEL_NOT_CONFIGURED", "未找到已保存的 API 密钥，请重新配置")
        return ResolvedProviderConfig(
            provider_name=stored.provider_name,
            base_url=validate_base_url(stored.base_url),
            model_name=stored.model_name,
            api_key=secret,
        )

    def is_ready(self) -> bool:
        try:
            self.resolve_ready_config()
            return True
        except SettingsError:
            return False

