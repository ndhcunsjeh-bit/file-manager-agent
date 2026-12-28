from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

from file_manager.config import (
    SETTING_SMS_ACCESS_KEY_ID,
    SETTING_SMS_PROVIDER,
    SETTING_SMS_SIGN_NAME,
    SETTING_SMS_TEMPLATE_CODE,
)
from file_manager.core.errors import AccountError, SettingsError
from file_manager.storage.repositories import SettingsRepository

ALIYUN_SMS_ENDPOINT = "https://dysmsapi.aliyuncs.com"
ALIYUN_SMS_API_VERSION = "2017-05-25"
PROVIDER_DEMO = "demo"
PROVIDER_ALIYUN = "aliyun"


@dataclass(frozen=True)
class SmsConfig:
    provider: str
    access_key_id: str
    sign_name: str
    template_code: str
    secret_configured: bool

    @property
    def complete(self) -> bool:
        return bool(
            self.access_key_id and self.sign_name and self.template_code and self.secret_configured
        )


def _percent_encode(value: str) -> str:
    """阿里云 RPC 签名要求的 RFC3986 编码：空格 %20、* %2A、~ 不编码。"""
    return quote(str(value), safe="~")


class SmsService:
    """验证码短信下发：演示模式不发送、明文码交给界面展示；阿里云模式真实下发。

    AccessKey Secret 只存 Windows 凭据管理器（与模型 API 密钥同一口径）；
    签名与模板使用阿里云控制台审核通过的验证码模板，模板变量名固定为 code。
    """

    def __init__(self, settings: SettingsRepository, credentials):
        self.settings = settings
        self.credentials = credentials

    # ------------------------------------------------------------ 配置
    def get_config(self) -> SmsConfig:
        provider = self.settings.get(SETTING_SMS_PROVIDER, PROVIDER_DEMO)
        if provider not in {PROVIDER_DEMO, PROVIDER_ALIYUN}:
            provider = PROVIDER_DEMO
        return SmsConfig(
            provider=provider,
            access_key_id=str(self.settings.get(SETTING_SMS_ACCESS_KEY_ID, "") or ""),
            sign_name=str(self.settings.get(SETTING_SMS_SIGN_NAME, "") or ""),
            template_code=str(self.settings.get(SETTING_SMS_TEMPLATE_CODE, "") or ""),
            secret_configured=bool(self.credentials.get()),
        )

    def save_config(
        self,
        *,
        provider: str,
        access_key_id: str,
        sign_name: str,
        template_code: str,
        access_key_secret: str | None = None,
        clear_secret: bool = False,
    ) -> SmsConfig:
        clean_provider = provider if provider in {PROVIDER_DEMO, PROVIDER_ALIYUN} else PROVIDER_DEMO
        clean_id = (access_key_id or "").strip()
        clean_sign = (sign_name or "").strip()
        clean_template = (template_code or "").strip()
        if clean_provider == PROVIDER_ALIYUN and not (clean_id and clean_sign and clean_template):
            raise SettingsError(
                "SMS_CONFIG_INCOMPLETE", "启用阿里云短信需填全 AccessKey ID、签名名称与模板代码"
            )
        if clear_secret:
            self.credentials.delete()
        elif access_key_secret is not None and access_key_secret.strip():
            self.credentials.set(access_key_secret.strip())
        self.settings.set(SETTING_SMS_PROVIDER, clean_provider)
        self.settings.set(SETTING_SMS_ACCESS_KEY_ID, clean_id)
        self.settings.set(SETTING_SMS_SIGN_NAME, clean_sign)
        self.settings.set(SETTING_SMS_TEMPLATE_CODE, clean_template)
        return self.get_config()

    def is_real(self) -> bool:
        config = self.get_config()
        return config.provider == PROVIDER_ALIYUN and config.complete

    # ------------------------------------------------------------ 下发
    def send_code(self, phone: str, code: str) -> None:
        config = self.get_config()
        if config.provider != PROVIDER_ALIYUN or not config.complete:
            raise AccountError(
                "ACCOUNT_SMS_NOT_CONFIGURED",
                "短信服务配置不完整，请到“设置 → 短信验证码”补全，或切回本地演示模式",
            )
        params = {
            "AccessKeyId": config.access_key_id,
            "Action": "SendSms",
            "Version": ALIYUN_SMS_API_VERSION,
            "Format": "JSON",
            "SignatureMethod": "HMAC-SHA1",
            "SignatureVersion": "1.0",
            "SignatureNonce": str(uuid.uuid4()),
            "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "PhoneNumbers": phone,
            "SignName": config.sign_name,
            "TemplateCode": config.template_code,
            "TemplateParam": json.dumps({"code": code}, separators=(",", ":")),
        }
        secret = self.credentials.get() or ""
        params["Signature"] = self._sign(params, secret)
        url = ALIYUN_SMS_ENDPOINT + "?" + "&".join(
            f"{_percent_encode(key)}={_percent_encode(value)}"
            for key, value in sorted(params.items())
        )
        try:
            payload = self._http_get(url)
        except Exception as exc:
            raise AccountError(
                "ACCOUNT_SMS_FAILED", f"短信请求失败：{exc.__class__.__name__}，请检查网络后重试"
            ) from exc
        if str(payload.get("Code")) != "OK":
            raise AccountError(
                "ACCOUNT_SMS_FAILED",
                f"阿里云返回 {payload.get('Code')}：{payload.get('Message')}",
            )

    def send_test_code(self, phone: str) -> str:
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.send_code(phone, code)
        return code

    # ------------------------------------------------------------ 阿里云签名
    @staticmethod
    def _sign(params: dict[str, str], secret: str) -> str:
        canonical = "&".join(
            f"{_percent_encode(key)}={_percent_encode(value)}"
            for key, value in sorted(params.items())
            if key != "Signature"
        )
        string_to_sign = "GET&" + _percent_encode("/") + "&" + _percent_encode(canonical)
        digest = hmac.new(
            (secret + "&").encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1
        ).digest()
        return base64.b64encode(digest).decode("ascii")

    @staticmethod
    def _http_get(url: str) -> dict:
        response = httpx.get(url, timeout=10.0)
        response.raise_for_status()
        return response.json()
