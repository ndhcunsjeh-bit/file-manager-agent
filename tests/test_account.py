from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from file_manager.app_context import build_context
from file_manager.core.errors import AccountError
from file_manager.services.account_service import CODE_TTL_SECONDS
from file_manager.services.settings_service import MemoryCredentialStore
from file_manager.ui.login_dialog import LoginDialog
from file_manager.ui.main_window import MainWindow
from file_manager.ui.theme import apply_theme

PHONE = "13800001234"


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def test_register_login_and_session_persistence(make_context):
    ctx = make_context()
    service = ctx.account_service
    assert service.current_user() is None

    with pytest.raises(AccountError) as bad_phone:
        service.issue_verification_code("12345")
    assert bad_phone.value.code == "ACCOUNT_PHONE_INVALID"

    code = service.issue_verification_code(PHONE)
    assert len(code) == 6 and code.isdigit()

    wrong = "000000" if code != "000000" else "000001"
    with pytest.raises(AccountError) as bad_code:
        service.register(phone=PHONE, password="pass1234", code=wrong)
    assert bad_code.value.code == "ACCOUNT_CODE_INVALID"

    with pytest.raises(AccountError) as weak:
        service.register(phone=PHONE, password="123", code=code)
    assert weak.value.code == "ACCOUNT_PASSWORD_WEAK"

    user = service.register(phone=PHONE, password="pass1234", code=code, nickname="qianwenai")
    assert user.display_name == "qianwenai"
    assert service.current_user() == user

    with pytest.raises(AccountError) as dup:
        service.register(phone=PHONE, password="pass1234", code=code)
    assert dup.value.code == "ACCOUNT_PHONE_EXISTS"

    with pytest.raises(AccountError) as wrong_pw:
        service.login(phone=PHONE, password="nope1234")
    assert wrong_pw.value.code == "ACCOUNT_WRONG_PASSWORD"

    service.logout()
    assert service.current_user() is None
    again = service.login(phone=PHONE, password="pass1234")
    assert again.id == user.id

    # 会话写在 app_setting：同一数据库重开上下文仍保持登录
    reopened = build_context(paths=ctx.paths, credentials=MemoryCredentialStore())
    assert reopened.account_service.current_user() == user
    reopened.account_service.logout()
    assert reopened.account_service.current_user() is None


def test_verification_code_expiry_and_cooldown(make_context):
    service = make_context().account_service
    code = service.issue_verification_code(PHONE)
    with pytest.raises(AccountError) as cooldown:
        service.issue_verification_code(PHONE)
    assert cooldown.value.code == "ACCOUNT_CODE_COOLDOWN"

    service._codes[PHONE].expires_at -= CODE_TTL_SECONDS + 5
    with pytest.raises(AccountError) as expired:
        service.register(phone=PHONE, password="pass1234", code=code)
    assert expired.value.code == "ACCOUNT_CODE_EXPIRED"

    # 过期后冷却也应解除，可重新签发
    fresh = service.issue_verification_code(PHONE)
    assert len(fresh) == 6


def test_masked_phone_display_without_nickname(make_context):
    service = make_context().account_service
    code = service.issue_verification_code("13900008888")
    user = service.register(phone="13900008888", password="pass1234", code=code)
    assert user.display_name == "139****8888"


def test_login_dialog_register_and_window_account_button(make_context, qapp):
    ctx = make_context()
    window = MainWindow(ctx)
    window.show()
    qapp.processEvents()
    assert window.account_button.text() == "登录 / 注册"

    dialog = LoginDialog(ctx, window)
    dialog.logged_in.connect(window._login_succeeded)
    dialog._set_mode(1)
    dialog.reg_phone.setText(PHONE)
    dialog._request_code()
    issued = ctx.account_service._codes[PHONE].code
    assert issued in dialog.banner._label.text()
    assert dialog.code_button.isEnabled() is False

    dialog.reg_code.setText(issued)
    dialog.reg_password.setText("pass1234")
    dialog.reg_confirm.setText("pass1235")
    dialog._submit_register()
    assert dialog.result() != QDialog.Accepted  # 两次密码不一致不通过

    dialog.reg_confirm.setText("pass1234")
    dialog.reg_nickname.setText("qianwenai")
    dialog._submit_register()
    assert dialog.result() == QDialog.Accepted
    assert window.account_button.text().endswith("qianwenai")

    # 退出登录后回到登录入口；再用登录表单登录
    window._logout()
    assert window.account_button.text() == "登录 / 注册"

    second = LoginDialog(ctx, window)
    second.logged_in.connect(window._login_succeeded)
    second.login_phone.setText(PHONE)
    second.login_password.setText("nope1234")
    second._submit_login()
    assert second.result() != QDialog.Accepted
    second.login_password.setText("pass1234")
    second._submit_login()
    assert second.result() == QDialog.Accepted
    assert window.account_button.text().endswith("qianwenai")

    # 设置页仍可从账号菜单动作进入（模型配置在设置 → AI 服务）
    window._navigate("settings", settings_tab=0)
    qapp.processEvents()
    assert window.stack.currentWidget() is window.settings_page
    assert window.settings_page.section_title(0) == "AI 服务"
    window.close()
    qapp.processEvents()
