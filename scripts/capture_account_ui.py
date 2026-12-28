"""生成账号体系证据截图：未登录侧边栏、登录窗、注册验证码、登录后账号菜单。

用法：.\\.venv\\Scripts\\python.exe scripts\\capture_account_ui.py
只写临时数据目录与 evidence/screenshots，不触碰用户文件。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYTHONUTF8", "1")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from file_manager.app_context import build_context
from file_manager.config import AppPaths
from file_manager.services.settings_service import MemoryCredentialStore
from file_manager.ui.login_dialog import LoginDialog
from file_manager.ui.main_window import MainWindow
from file_manager.ui.theme import apply_theme

PHONE = "13800001234"
OUT = Path(__file__).resolve().parent.parent / "evidence" / "screenshots"


def process_events(app, rounds: int = 4) -> None:
    for _ in range(rounds):
        app.processEvents()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="fm_account_evidence_"))
    paths = AppPaths(
        data_dir=tmp,
        db_path=tmp / "data" / "evidence.db",
        log_dir=tmp / "logs",
        quarantine_dir=tmp / "cache",
    )
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    ctx = build_context(paths=paths, credentials=MemoryCredentialStore())
    window = MainWindow(ctx)
    window.resize(1280, 800)
    window.show()
    process_events(app)

    window.grab().save(str(OUT / "14_account_logged_out.png"))

    dialog = LoginDialog(ctx, window)
    dialog.logged_in.connect(window._login_succeeded)
    dialog.show()
    process_events(app)
    dialog.grab().save(str(OUT / "15_account_login_dialog.png"))

    dialog._set_mode(1)
    dialog.reg_phone.setText(PHONE)
    dialog._request_code()
    dialog.reg_password.setText("demo-pass-1234")
    dialog.reg_confirm.setText("demo-pass-1234")
    dialog.reg_nickname.setText("qianwenai")
    process_events(app)
    dialog.grab().save(str(OUT / "16_account_register_code.png"))
    dialog.reg_code.setText(ctx.account_service._codes[PHONE].code)

    dialog._submit_register()
    process_events(app)
    assert window.account_button.text().endswith("qianwenai")
    window.grab().save(str(OUT / "17_account_logged_in.png"))

    state: dict[str, bool] = {"done": False}

    def grab_menu() -> None:
        popup = QApplication.activePopupWidget()
        if popup is not None:
            process_events(app)
            popup.grab().save(str(OUT / "18_account_menu.png"))
            popup.close()
        state["done"] = True

    QTimer.singleShot(120, grab_menu)
    window._show_account_menu()  # 内部 exec 会等菜单关闭
    process_events(app)
    assert state["done"], "账号菜单没有被捕获"

    window._navigate("settings", settings_tab=1)
    process_events(app)
    window.grab().save(str(OUT / "19_settings_sms.png"))
    window._navigate("settings", settings_tab=5)
    process_events(app)
    window.grab().save(str(OUT / "20_settings_window_tray.png"))

    # 首页素白/墨黑与设置外观分区证据（新行式设置页）
    window._appearance_changed("light")
    window._show_welcome()
    process_events(app)
    window.grab().save(str(OUT / "12_welcome_light.png"))
    window._appearance_changed("dark")
    window._show_welcome()
    process_events(app)
    window.grab().save(str(OUT / "11_welcome_dark.png"))
    window._navigate("settings", settings_tab=5)
    process_events(app)
    window.grab().save(str(OUT / "13_settings_appearance.png"))
    window.close()
    process_events(app)
    print("saved:", ", ".join(sorted(p.name for p in OUT.glob("*account*"))))


if __name__ == "__main__":
    main()
