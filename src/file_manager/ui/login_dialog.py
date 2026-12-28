from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from file_manager import APP_NAME
from file_manager.app_context import AppContext
from file_manager.core.errors import AccountError
from file_manager.services.account_service import (
    CODE_RESEND_COOLDOWN_SECONDS,
    CODE_TTL_SECONDS,
    AccountUser,
)
from file_manager.ui.widgets import Banner, BrandMark, make_button


class LoginDialog(QDialog):
    """手机号账号入口：登录与注册同窗切换。

    验证码为本地演示码（未接短信服务）：点击“获取验证码”后直接在
    窗口内展示明文码，由本人填回，完成与真实短信相同的校验流程。
    """

    logged_in = Signal(object)

    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.context = context
        self._account = context.account_service
        self.setWindowTitle(f"登录 · {APP_NAME}")
        self.setModal(True)
        self.setFixedWidth(420)
        self._countdown = 0
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick_countdown)
        self._build_ui()

    # ---------------------------------------------------------------- 构建
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(12)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        brand_row.addWidget(BrandMark(30), 0, Qt.AlignVCenter)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel(f"{APP_NAME} · Agent")
        title.setObjectName("CardTitle")
        title_col.addWidget(title)
        brand_row.addLayout(title_col, 1)
        root.addLayout(brand_row)

        self.banner = Banner("", "info")
        root.addWidget(self.banner)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._login_form())
        self.stack.addWidget(self._register_form())
        root.addWidget(self.stack)

    def _login_form(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)
        self.login_phone = QLineEdit()
        self.login_phone.setPlaceholderText("手机号（11 位）")
        self.login_phone.setMaxLength(11)
        layout.addWidget(self.login_phone)
        self.login_password = QLineEdit()
        self.login_password.setPlaceholderText("密码")
        self.login_password.setEchoMode(QLineEdit.Password)
        self.login_password.returnPressed.connect(self._submit_login)
        layout.addWidget(self.login_password)
        self.login_button = make_button("登录", "PrimaryButton")
        self.login_button.clicked.connect(self._submit_login)
        layout.addWidget(self.login_button)
        switch = make_button("还没有账号？用手机号注册", "GhostButton")
        switch.clicked.connect(lambda: self._set_mode(1))
        layout.addWidget(switch)
        return page

    def _register_form(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)
        self.reg_phone = QLineEdit()
        self.reg_phone.setPlaceholderText("手机号（11 位）")
        self.reg_phone.setMaxLength(11)
        layout.addWidget(self.reg_phone)
        code_row = QHBoxLayout()
        code_row.setSpacing(8)
        self.reg_code = QLineEdit()
        self.reg_code.setPlaceholderText("6 位验证码")
        self.reg_code.setMaxLength(6)
        code_row.addWidget(self.reg_code, 1)
        self.code_button = make_button("获取验证码", "SecondaryButton")
        self.code_button.setFixedWidth(118)
        self.code_button.clicked.connect(self._request_code)
        code_row.addWidget(self.code_button)
        layout.addLayout(code_row)
        self.reg_password = QLineEdit()
        self.reg_password.setPlaceholderText("设置密码（6-32 位）")
        self.reg_password.setEchoMode(QLineEdit.Password)
        layout.addWidget(self.reg_password)
        self.reg_confirm = QLineEdit()
        self.reg_confirm.setPlaceholderText("再次输入密码")
        self.reg_confirm.setEchoMode(QLineEdit.Password)
        self.reg_confirm.returnPressed.connect(self._submit_register)
        layout.addWidget(self.reg_confirm)
        self.reg_nickname = QLineEdit()
        self.reg_nickname.setPlaceholderText("昵称（可选，留空显示脱敏手机号）")
        self.reg_nickname.setMaxLength(24)
        layout.addWidget(self.reg_nickname)
        self.register_button = make_button("注册并登录", "PrimaryButton")
        self.register_button.clicked.connect(self._submit_register)
        layout.addWidget(self.register_button)
        switch = make_button("已有账号？去登录", "GhostButton")
        switch.clicked.connect(lambda: self._set_mode(0))
        layout.addWidget(switch)
        return page

    # ---------------------------------------------------------------- 行为
    def _set_mode(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.banner.clear()

    def _request_code(self) -> None:
        phone = self.reg_phone.text().strip()
        try:
            code = self._account.issue_verification_code(phone)
        except AccountError as exc:
            self.banner.set_message(exc.message, "error")
            return
        if code is None:
            masked = f"{phone[:3]}****{phone[7:]}"
            self.banner.set_message(
                f"验证码已发送到 {masked}，{CODE_TTL_SECONDS // 60} 分钟内有效，请查收短信。",
                "success",
            )
            return
        self.banner.set_message(
            f"演示环境未接短信服务，本次验证码：{code}"
            f"（{CODE_TTL_SECONDS // 60} 分钟内有效），请填入上方验证码框。",
            "info",
        )
        self._countdown = CODE_RESEND_COOLDOWN_SECONDS
        self.code_button.setEnabled(False)
        self.code_button.setText(f"重新发送({self._countdown}s)")
        self._timer.start()

    def _tick_countdown(self) -> None:
        self._countdown -= 1
        if self._countdown <= 0:
            self._timer.stop()
            self.code_button.setEnabled(True)
            self.code_button.setText("获取验证码")
        else:
            self.code_button.setText(f"重新发送({self._countdown}s)")

    def _submit_login(self) -> None:
        try:
            user = self._account.login(
                phone=self.login_phone.text(),
                password=self.login_password.text(),
            )
        except AccountError as exc:
            self.banner.set_message(exc.message, "error")
            return
        self._finish(user)

    def _submit_register(self) -> None:
        if self.reg_password.text() != self.reg_confirm.text():
            self.banner.set_message("两次输入的密码不一致，请重新输入。", "error")
            return
        try:
            user = self._account.register(
                phone=self.reg_phone.text(),
                password=self.reg_password.text(),
                code=self.reg_code.text(),
                nickname=self.reg_nickname.text(),
            )
        except AccountError as exc:
            self.banner.set_message(exc.message, "error")
            return
        self._finish(user)

    def _finish(self, user: AccountUser) -> None:
        self.logged_in.emit(user)
        self.accept()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)
