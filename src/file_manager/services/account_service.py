from __future__ import annotations

import hashlib
import re
import secrets
import time
from dataclasses import dataclass

from file_manager.config import SETTING_SESSION_USER
from file_manager.core.errors import AccountError
from file_manager.storage.database import utc_now_iso
from file_manager.services.sms_service import SmsService
from file_manager.storage.repositories import SettingsRepository, UserRepository

PHONE_PATTERN = re.compile(r"^1[3-9]\d{9}$")
PASSWORD_MIN = 6
PASSWORD_MAX = 32
NICKNAME_MAX = 24
CODE_TTL_SECONDS = 300
CODE_RESEND_COOLDOWN_SECONDS = 60
CODE_MAX_ATTEMPTS = 5
PBKDF2_ROUNDS = 120_000


@dataclass(frozen=True)
class AccountUser:
    """登录态用户：只含展示信息，不含任何口令材料。"""

    id: str
    phone: str
    nickname: str

    @property
    def masked_phone(self) -> str:
        return f"{self.phone[:3]}****{self.phone[7:]}"

    @property
    def display_name(self) -> str:
        return self.nickname or self.masked_phone


@dataclass
class _IssuedCode:
    code: str
    issued_at: float
    expires_at: float
    attempts: int


def hash_password(password: str, salt_hex: str) -> str:
    """PBKDF2-SHA256 本地哈希：库中只存哈希与盐，不存、不记录明文密码。"""
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ROUNDS
    ).hex()


class AccountService:
    """本地账号：手机号 + 密码注册 / 登录。

    验证码为本地演示签发（未接入短信服务）：界面拿到明文码后直接展示给本人，
    但过期、错误次数、重发冷却都走真实校验。会话写入 app_setting，
    重启后保持登录；密码仅以 PBKDF2 哈希入库。
    """

    def __init__(
        self,
        users: UserRepository,
        settings: SettingsRepository,
        *,
        sms: "SmsService | None" = None,
        clock=time.monotonic,
    ):
        self.users = users
        self.settings = settings
        self.sms = sms
        self._clock = clock
        self._codes: dict[str, _IssuedCode] = {}

    # ------------------------------------------------------------ 验证码
    def issue_verification_code(self, phone: str) -> str | None:
        clean = (phone or "").strip()
        if not PHONE_PATTERN.match(clean):
            raise AccountError("ACCOUNT_PHONE_INVALID", "手机号格式不正确")
        now = self._clock()
        existing = self._codes.get(clean)
        if existing is not None and now - existing.issued_at < CODE_RESEND_COOLDOWN_SECONDS:
            raise AccountError("ACCOUNT_CODE_COOLDOWN", "验证码已发出，请倒计时结束后再试")
        code = f"{secrets.randbelow(1_000_000):06d}"
        self._codes[clean] = _IssuedCode(
            code=code, issued_at=now, expires_at=now + CODE_TTL_SECONDS, attempts=0
        )
        if self.sms is not None and self.sms.is_real():
            # 真实短信下发：界面不再展示明文码；发送失败会抛 AccountError
            self.sms.send_code(clean, code)
            return None
        return code

    def _consume_code(self, phone: str, code: str) -> None:
        entry = self._codes.get(phone)
        if entry is None:
            raise AccountError("ACCOUNT_CODE_REQUIRED", "请先点击“获取验证码”并输入 6 位码")
        if self._clock() > entry.expires_at:
            self._codes.pop(phone, None)
            raise AccountError("ACCOUNT_CODE_EXPIRED", "验证码已过期，请重新获取")
        if entry.code != (code or "").strip():
            entry.attempts += 1
            if entry.attempts >= CODE_MAX_ATTEMPTS:
                self._codes.pop(phone, None)
                raise AccountError("ACCOUNT_CODE_INVALID", "验证码错误次数过多，请重新获取")
            raise AccountError("ACCOUNT_CODE_INVALID", "验证码不正确")
        self._codes.pop(phone, None)

    # ------------------------------------------------------------ 注册与登录
    def register(
        self, *, phone: str, password: str, code: str, nickname: str = ""
    ) -> AccountUser:
        clean_phone = (phone or "").strip()
        if not PHONE_PATTERN.match(clean_phone):
            raise AccountError("ACCOUNT_PHONE_INVALID", "手机号格式不正确")
        self._check_password(password)
        clean_nick = (nickname or "").strip()
        if len(clean_nick) > NICKNAME_MAX:
            raise AccountError("ACCOUNT_NICKNAME_TOO_LONG", "昵称不超过 24 字")
        if self.users.get_by_phone(clean_phone) is not None:
            raise AccountError("ACCOUNT_PHONE_EXISTS", "该手机号已注册，可直接登录")
        self._consume_code(clean_phone, code)
        salt = secrets.token_hex(16)
        record = self.users.create(
            phone=clean_phone,
            nickname=clean_nick,
            password_hash=hash_password(password, salt),
            salt=salt,
            created_at=utc_now_iso(),
        )
        user = AccountUser(id=record.id, phone=record.phone, nickname=record.nickname)
        self._start_session(user)
        return user

    def login(self, *, phone: str, password: str) -> AccountUser:
        clean_phone = (phone or "").strip()
        record = (
            self.users.get_by_phone(clean_phone) if PHONE_PATTERN.match(clean_phone) else None
        )
        if record is None:
            raise AccountError("ACCOUNT_NOT_FOUND", "该手机号尚未注册，请先注册")
        expected = hash_password(password or "", record.salt)
        if not secrets.compare_digest(record.password_hash, expected):
            raise AccountError("ACCOUNT_WRONG_PASSWORD", "手机号或密码不正确")
        self.users.touch_login(record.id, utc_now_iso())
        user = AccountUser(id=record.id, phone=record.phone, nickname=record.nickname)
        self._start_session(user)
        return user

    def logout(self) -> None:
        self.settings.delete(SETTING_SESSION_USER)

    def current_user(self) -> AccountUser | None:
        user_id = self.settings.get(SETTING_SESSION_USER)
        if not user_id:
            return None
        record = self.users.get_by_id(str(user_id))
        if record is None:
            self.settings.delete(SETTING_SESSION_USER)
            return None
        return AccountUser(id=record.id, phone=record.phone, nickname=record.nickname)

    # ------------------------------------------------------------ 内部
    def _start_session(self, user: AccountUser) -> None:
        self.settings.set(SETTING_SESSION_USER, user.id)

    @staticmethod
    def _check_password(password: str) -> None:
        if (password or "") != (password or "").strip():
            raise AccountError("ACCOUNT_PASSWORD_WEAK", "密码首尾不能有空格")
        if not PASSWORD_MIN <= len(password or "") <= PASSWORD_MAX:
            raise AccountError(
                "ACCOUNT_PASSWORD_WEAK",
                f"密码长度需为 {PASSWORD_MIN}-{PASSWORD_MAX} 位",
            )
