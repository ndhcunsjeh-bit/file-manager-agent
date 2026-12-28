from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from file_manager.config import SETTING_CLOSE_TO_TRAY
from file_manager.ui.main_window import MainWindow
from file_manager.ui.settings_page import SettingsPage
from file_manager.ui.theme import apply_theme


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def _stub_tray(window) -> None:
    """offscreen 平台没有真实托盘：用桩对象验证关窗分支。"""
    window.tray = SimpleNamespace(
        showMessage=lambda *args, **kwargs: None,
        isVisible=lambda: True,
    )


def test_without_tray_close_behaves_as_before(make_context, qapp):
    ctx = make_context()
    window = MainWindow(ctx)
    window.show()
    qapp.processEvents()
    assert window.tray is None  # offscreen 无系统托盘
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted() is True


def test_close_hides_to_tray_and_preference_or_quit_overrides(make_context, qapp):
    ctx = make_context()
    window = MainWindow(ctx)
    window.show()
    qapp.processEvents()
    _stub_tray(window)

    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted() is False  # 被忽略：改为隐藏到托盘
    assert window.isHidden()
    assert window._quit_requested is False

    # 用户取消偏好后，关窗恢复直接退出
    ctx.settings_repo.set(SETTING_CLOSE_TO_TRAY, False)
    event2 = QCloseEvent()
    window.closeEvent(event2)
    assert event2.isAccepted() is True

    # 偏好开启但显式退出（文件菜单/托盘“退出”）仍直接关闭
    ctx.settings_repo.set(SETTING_CLOSE_TO_TRAY, True)
    window._quit_requested = True
    event3 = QCloseEvent()
    window.closeEvent(event3)
    assert event3.isAccepted() is True


def test_tray_hint_written_once(make_context, qapp):
    from file_manager.config import SETTING_TRAY_HINT_SEEN

    ctx = make_context()
    window = MainWindow(ctx)
    shown: list[str] = []
    window.tray = SimpleNamespace(
        showMessage=lambda *args, **kwargs: shown.append(args[1] if len(args) > 1 else ""),
        isVisible=lambda: True,
    )
    window._tray_hint_once()
    window._tray_hint_once()
    assert len(shown) == 1
    assert ctx.settings_repo.get(SETTING_TRAY_HINT_SEEN) is True


def test_settings_checkbox_and_tray_menu_stay_in_sync(make_context, qapp):
    ctx = make_context()
    page = SettingsPage(ctx)
    assert page.tray_check.isChecked() is True  # 默认驻留托盘
    page.tray_check.setChecked(False)
    assert ctx.settings_repo.get(SETTING_CLOSE_TO_TRAY) is False
    reopened = SettingsPage(ctx)
    assert reopened.tray_check.isChecked() is False

    window = MainWindow(ctx)
    _stub_tray(window)
    window._tray_close_action = SimpleNamespace(
        setChecked=lambda value: setattr(window, "_stub_checked", value),
        blockSignals=lambda value: None,
    )
    window._sync_tray_menu_action(True)
    assert window._stub_checked is True
