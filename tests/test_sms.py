from __future__ import annotations

import json
import os
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from file_manager.core.errors import AccountError
from file_manager.services.settings_service import MemoryCredentialStore
from file_manager.services.sms_service import SmsService
from file_manager.ui.login_dialog import LoginDialog
from file_manager.ui.settings_page import SettingsPage
from file_manager.ui.theme import apply_theme

PHONE = "13700007777"


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def _configure_aliyun(ctx):
    return ctx.sms_service.save_config(
        provider="aliyun",
        access_key_id="LTAItest",
        sign_name="课件整理",
        template_code="SMS_123456789",
        access_key_secret="test-secret",
    )


def _fake_ok(url: str) -> dict:
    del url
    return {"Code": "OK", "Message": "OK"}


def test_demo_mode_returns_code_for_in_window_display(make_context):
    ctx = make_context()
    assert ctx.sms_service.is_real() is False
    code = ctx.account_service.issue_verification_code(PHONE)
    assert code is not None and len(code) == 6


def test_aliyun_mode_sends_signed_request_and_hides_code(make_context, monkeypatch):
    ctx = make_context(sms_credentials=MemoryCredentialStore())
    _configure_aliyun(ctx)
    captured: dict[str, str] = {}

    def fake_http_get(url: str) -> dict:
        captured["url"] = url
        return _fake_ok(url)

    monkeypatch.setattr(SmsService, "_http_get", staticmethod(fake_http_get))
    assert ctx.sms_service.is_real() is True
    assert ctx.account_service.issue_verification_code(PHONE) is None

    query = parse_qs(urlparse(captured["url"]).query)
    assert query["Action"] == ["SendSms"]
    assert query["PhoneNumbers"] == [PHONE]
    assert query["SignName"] == ["课件整理"]
    assert query["TemplateCode"] == ["SMS_123456789"]
    assert query["AccessKeyId"] == ["LTAItest"]
    assert query["SignatureMethod"] == ["HMAC-SHA1"]
    assert query["Signature"]
    template_param = json.loads(query["TemplateParam"][0])
    assert len(template_param["code"]) == 6 and template_param["code"].isdigit()

    # 短信模式下发的验证码仍可正常完成注册
    user = ctx.account_service.register(
        phone=PHONE, password="pass1234", code=template_param["code"]
    )
    assert user.masked_phone == "137****7777"


def test_aliyun_failure_surfaces_as_account_error(make_context, monkeypatch):
    ctx = make_context(sms_credentials=MemoryCredentialStore())
    _configure_aliyun(ctx)

    def fake_http_get(url: str) -> dict:
        del url
        return {"Code": "isv.BUSINESS_LIMIT_CONTROL", "Message": "flow limit"}

    monkeypatch.setattr(SmsService, "_http_get", staticmethod(fake_http_get))
    with pytest.raises(AccountError) as exc:
        ctx.account_service.issue_verification_code(PHONE)
    assert exc.value.code == "ACCOUNT_SMS_FAILED"


def test_settings_sms_tab_saves_secret_and_switches_back(make_context, qapp):
    ctx = make_context(sms_credentials=MemoryCredentialStore())
    page = SettingsPage(ctx)
    titles = [page.section_title(i) for i in range(page.section_count())]
    assert titles[1] == "短信验证码"
    page.set_section(1)
    page.sms_provider_combo.setCurrentIndex(1)
    page.sms_key_id_input.setText("LTAItest")
    page.sms_secret_input.setText("test-secret")
    page.sms_sign_input.setText("课件整理")
    page.sms_template_input.setText("SMS_123456789")
    page._save_sms()
    assert ctx.sms_service.is_real() is True
    assert ctx.sms_service.credentials.get() == "test-secret"
    assert page.sms_status_badge.text() == "阿里云已配置"

    # 缺字段不允许启用阿里云
    page.sms_sign_input.clear()
    page._save_sms()
    assert "填全" in page.sms_result_banner._label.text()

    # 切回演示模式后验证码恢复窗内展示
    page.sms_sign_input.setText("课件整理")
    page.sms_provider_combo.setCurrentIndex(0)
    page._save_sms()
    assert ctx.sms_service.is_real() is False
    assert ctx.account_service.issue_verification_code(PHONE) is not None


def test_login_dialog_real_mode_banner_does_not_leak_code(make_context, monkeypatch, qapp):
    ctx = make_context(sms_credentials=MemoryCredentialStore())
    _configure_aliyun(ctx)
    monkeypatch.setattr(SmsService, "_http_get", staticmethod(_fake_ok))
    dialog = LoginDialog(ctx)
    dialog._set_mode(1)
    dialog.reg_phone.setText(PHONE)
    dialog._request_code()
    text = dialog.banner._label.text()
    assert "验证码已发送" in text and "137****7777" in text
    issued = ctx.account_service._codes[PHONE].code
    assert issued not in text
