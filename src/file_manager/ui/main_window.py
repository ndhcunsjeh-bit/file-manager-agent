from __future__ import annotations

import sys

from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from file_manager import APP_NAME, __version__
from file_manager.app_context import AppContext
from file_manager.config import (
    SETTING_CLOSE_TO_TRAY,
    SETTING_TRAY_HINT_SEEN,
    SETTING_WELCOME_SCHEME,
)
from file_manager.core.errors import AppError, WorkspaceError
from file_manager.core.schemas import TaskRecord, WorkspaceRecord
from file_manager.indexing.scanner import ScanCancelled
from file_manager.logging_config import get_logger
from file_manager.services.workspace_service import ScanReport
from file_manager.ui.automation_page import AutomationPage
from file_manager.ui.history_page import HistoryPage
from file_manager.ui.library_page import LibraryPage
from file_manager.ui.login_dialog import LoginDialog
from file_manager.ui.organize_page import OrganizePage
from file_manager.ui.quarantine_page import QuarantinePage
from file_manager.ui.settings_page import SettingsPage
from file_manager.ui.screenshots_page import ScreenshotsPage
from file_manager.ui.smart_search_page import SmartSearchPage
from file_manager.ui.toolbox_page import ToolboxPage
from file_manager.ui.branding import app_icon
from file_manager.ui.theme import LIGHT_SHELL_QSS
from file_manager.ui.titlebar import FramelessMixin, TitleBar, frameless_active
from file_manager.ui.welcome_theme import DEFAULT_SCHEME
from file_manager.ui.widgets import Badge, BrandMark, ElidedLabel, NewTaskPanel
from file_manager.ui.welcome_page import WelcomePage
from file_manager.ui.workers import FunctionWorker, start_worker


class MainWindow(FramelessMixin, QMainWindow):
    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self._night = False
        self._light_shell = False
        self._pending_prompt = ""
        self._workspace_busy = False
        self._scan_worker: FunctionWorker | None = None
        self._catalog_worker: FunctionWorker | None = None
        self._shot_boot_started = False
        self._scan_generation = 0
        self._nav_hist: list[str] = []
        self._nav_idx = -1
        self._sidebar_action: QAction | None = None
        self._current_user = None
        self._quit_requested = False
        self.tray = None
        self._tray_close_action = None
        self.setWindowTitle(f"{APP_NAME} · 个人文件管理助手")
        self.resize(1280, 800)
        self.setMinimumSize(1024, 700)
        self._build_ui()
        self._connect_pages()
        self._setup_tray()
        self._refresh_account_button()
        self._restore_initial_state()

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        self.setCentralWidget(root)
        shell = QVBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # 顶栏即菜单栏：侧边栏开关、前进后退、文件/编辑/视图/帮助，右侧窗口按钮
        self.titlebar = TitleBar(self)
        self.titlebar.toggle_button.clicked.connect(self._toggle_sidebar)
        self.titlebar.back_button.clicked.connect(self._nav_back)
        self.titlebar.forward_button.clicked.connect(self._nav_forward)
        if frameless_active():
            self.titlebar.min_button.clicked.connect(self.showMinimized)
            self.titlebar.max_button.clicked.connect(self._toggle_maximize)
            self.titlebar.close_button.clicked.connect(self.close)
        else:
            self.titlebar.hide_window_buttons()
        shell.addWidget(self.titlebar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        shell.addLayout(body, 1)

        # 左侧导航
        self.sidebar = sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(248)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 10, 12, 12)
        side.setSpacing(10)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        self.side_mark = BrandMark(26, ink="#FFFFFF")
        brand_row.addWidget(self.side_mark, 0, Qt.AlignVCenter)
        brand_name = QLabel(APP_NAME)
        brand_name.setObjectName("BrandName")
        brand_row.addWidget(brand_name, 0, Qt.AlignVCenter)
        side_badge = QLabel("AGENT")
        side_badge.setObjectName("BrandPill")
        brand_row.addWidget(side_badge, 0, Qt.AlignVCenter)
        brand_row.addStretch(1)
        side.addLayout(brand_row)

        self.new_task_panel = NewTaskPanel()
        self.new_task_panel.action_selected.connect(self._new_task_option)
        self.new_task_button = self.new_task_panel.header  # 兼容既有引用
        side.addWidget(self.new_task_panel)

        self.workspace_button = QPushButton()
        self.workspace_button.setObjectName("WorkspaceSwitcher")
        self.workspace_button.setCursor(Qt.PointingHandCursor)
        self.workspace_button.setToolTip("切换工作区或打开示例")
        ws_layout = QVBoxLayout(self.workspace_button)
        ws_layout.setContentsMargins(10, 7, 8, 7)
        ws_layout.setSpacing(1)
        ws_title_row = QHBoxLayout()
        ws_title_row.setSpacing(4)
        self.ws_caption = QLabel("当前工作区")
        self.ws_caption.setObjectName("WorkspaceCaption")
        ws_title_row.addWidget(self.ws_caption)
        ws_title_row.addStretch(1)
        arrow = QLabel("▾")
        arrow.setObjectName("WorkspaceArrow")
        ws_title_row.addWidget(arrow)
        ws_layout.addLayout(ws_title_row)
        self.ws_name_label = ElidedLabel("尚未选择")
        self.ws_name_label.setObjectName("WorkspaceName")
        self.ws_path_label = ElidedLabel("选择文件夹或示例", Qt.ElideMiddle)
        self.ws_path_label.setObjectName("WorkspacePath")
        for label in (self.ws_caption, self.ws_name_label, self.ws_path_label, arrow):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        ws_layout.addWidget(self.ws_name_label)
        ws_layout.addWidget(self.ws_path_label)
        self.workspace_button.clicked.connect(
            lambda checked=False: self._show_workspace_menu(self.workspace_button)
        )
        side.addWidget(self.workspace_button)

        nav_label = QLabel("工作区")
        nav_label.setObjectName("NavSection")
        side.addWidget(nav_label)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        for key, text in (
            ("organize", "整理"),
            ("library", "文件库"),
            ("search", "智能检索"),
            ("screenshots", "截图库"),
            ("toolbox", "工具箱"),
            ("automation", "自动化"),
            ("quarantine", "隔离区"),
            ("history", "整理记录"),
        ):
            button = QPushButton(text)
            button.setObjectName("NavButton")
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda checked=False, page=key: self._navigate(page))
            self.nav_group.addButton(button)
            self.nav_buttons[key] = button
            side.addWidget(button)
        side.addStretch(1)
        divider = QFrame()
        divider.setObjectName("SidebarDivider")
        divider.setFrameShape(QFrame.HLine)
        side.addWidget(divider)
        # 左下角账号入口：未登录显示「登录 / 注册」，登录后显示齿轮＋昵称；
        # 点击分别打开登录窗或账号菜单，设置页改由账号菜单与 Ctrl+, 进入
        self.account_button = QPushButton("登录 / 注册")
        self.account_button.setObjectName("NavButton")
        self.account_button.setCursor(Qt.PointingHandCursor)
        self.account_button.clicked.connect(self._account_clicked)
        side.addWidget(self.account_button)
        version = QLabel(f"v{__version__} · 智能管理版")
        version.setObjectName("BrandSub")
        version.setAlignment(Qt.AlignCenter)
        side.addWidget(version)
        body.addWidget(sidebar)

        self._shortcut_specs = (
            ("organize", "Ctrl+1"),
            ("library", "Ctrl+2"),
            ("search", "Ctrl+3"),
            ("screenshots", "Ctrl+4"),
            ("toolbox", "Ctrl+5"),
            ("automation", "Ctrl+6"),
            ("quarantine", "Ctrl+7"),
            ("history", "Ctrl+8"),
            ("settings", "Ctrl+,"),
        )
        self._nav_actions: dict[str, QAction] = {}
        for key, sequence in self._shortcut_specs:
            label = self.nav_buttons[key].text() if key in self.nav_buttons else "设置"
            action = QAction(label, self)
            action.setShortcut(QKeySequence(sequence))
            action.setShortcutContext(Qt.ApplicationShortcut)
            action.triggered.connect(lambda checked=False, page=key: self._navigate(page))
            self.addAction(action)
            self._nav_actions[key] = action
            if key in self.nav_buttons:
                self.nav_buttons[key].setToolTip(f"{label}（{sequence}）")
        self._build_menus()

        # 右侧主区域：工作区头条 + 页面栈
        main = QWidget()
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        self.topbar = topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(44)
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(16, 0, 16, 0)
        top_layout.setSpacing(10)
        self.workspace_header = QPushButton()
        self.workspace_header.setObjectName("HeaderWorkspace")
        self.workspace_header.setCursor(Qt.PointingHandCursor)
        self.workspace_header.setToolTip("切换工作区或打开示例")
        self.workspace_header.setMinimumWidth(280)
        self.workspace_header.setMaximumWidth(560)
        header_layout = QHBoxLayout(self.workspace_header)
        header_layout.setContentsMargins(8, 0, 8, 0)
        header_layout.setSpacing(4)
        self.top_workspace = ElidedLabel("未选择", Qt.ElideMiddle)
        self.top_workspace.setObjectName("HeaderWorkspaceName")
        self.top_workspace.setMinimumWidth(240)
        header_arrow = QLabel("⌄")
        header_arrow.setObjectName("WorkspaceArrow")
        header_layout.addWidget(self.top_workspace)
        header_layout.addWidget(header_arrow)
        for label in (self.top_workspace, header_arrow):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        top_layout.addWidget(self.workspace_header)
        top_layout.addStretch(1)
        self.index_badge = Badge("索引未扫描", "neutral")
        top_layout.addWidget(self.index_badge)
        main_layout.addWidget(topbar)

        self.stack = QStackedWidget()
        main_layout.addWidget(self.stack, 1)
        body.addWidget(main, 1)

        self.welcome_page = WelcomePage()
        self.welcome_page.set_scheme(self._stored_welcome_scheme())
        self.organize_page = OrganizePage(self.context)
        self.library_page = LibraryPage(self.context)
        self.search_page = SmartSearchPage(self.context)
        self.toolbox_page = ToolboxPage(self.context)
        self.automation_page = AutomationPage(self.context)
        self.screenshots_page = ScreenshotsPage(self.context)
        self.quarantine_page = QuarantinePage(self.context)
        self.history_page = HistoryPage(self.context)
        self.settings_page = SettingsPage(self.context)
        self.settings_page.set_appearance(self.welcome_page.scheme)
        self.pages = {
            "welcome": self.welcome_page,
            "organize": self.organize_page,
            "library": self.library_page,
            "search": self.search_page,
            "screenshots": self.screenshots_page,
            "toolbox": self.toolbox_page,
            "automation": self.automation_page,
            "quarantine": self.quarantine_page,
            "history": self.history_page,
            "settings": self.settings_page,
        }
        for page in self.pages.values():
            self.stack.addWidget(page)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self.titlebar.set_max_glyph(self.isMaximized())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._shot_boot_started:
            return
        self._shot_boot_started = True
        if "pytest" in sys.modules:
            return
        # 延后到首窗绘制之后，避免与启动争抢磁盘与 CPU
        QTimer.singleShot(2500, self._boot_screenshot_collect)

    def _boot_screenshot_collect(self) -> None:
        service = self.context.screenshot_service
        if service.background_enabled():
            # 后台实时管理开启时，由常驻线程按间隔自动收集、命名、打标签、分组
            service.start_background()
            self.screenshots_page._poll_background()
            return
        if service.auto_collect_enabled():
            self.screenshots_page.run_pipeline(auto=True)

    def _connect_pages(self) -> None:
        self.settings_page.appearance_changed.connect(self._appearance_changed)
        self.welcome_page.choose_folder_requested.connect(self._choose_folder)
        self.welcome_page.use_demo_requested.connect(self._use_demo)
        self.welcome_page.prompt_submitted.connect(self._welcome_prompt_submitted)
        self.welcome_page.privacy_requested.connect(
            lambda: self._navigate("settings", settings_tab=3)
        )
        self.settings_page.tray_preference_changed.connect(self._sync_tray_menu_action)
        self.settings_page.workspace_change_requested.connect(self._choose_folder)
        self.settings_page.demo_requested.connect(self._use_demo)
        self.settings_page.scan_requested.connect(self._start_scan)
        self.library_page.scan_requested.connect(self._start_scan)
        self.organize_page.settings_requested.connect(
            lambda: self._navigate("settings", settings_tab=0)
        )
        self.organize_page.history_requested.connect(lambda: self._navigate("history"))
        self.organize_page.task_updated.connect(self._task_updated)
        self.settings_page.index_cleared.connect(self._index_cleared)
        self.settings_page.history_cleared.connect(self._history_cleared)
        self.quarantine_page.changed.connect(self._quarantine_changed)

    def _stored_welcome_scheme(self) -> str:
        try:
            stored = self.context.settings_repo.get(SETTING_WELCOME_SCHEME, DEFAULT_SCHEME)
        except Exception:
            return DEFAULT_SCHEME
        return stored if stored in {"dark", "light"} else DEFAULT_SCHEME

    def _appearance_changed(self, key: str) -> None:
        self.welcome_page.set_scheme(key)
        on_welcome = self.stack.currentWidget() is self.welcome_page
        self._apply_shell_scheme(key != "light" if on_welcome else True)
        try:
            self.context.settings_repo.set(SETTING_WELCOME_SCHEME, key)
        except Exception:
            pass

    def _apply_shell_scheme(self, night: bool) -> None:
        """外壳跟随首页配色：墨黑配深色外壳，素白配浅色外壳。

        其余页面（文件库、整理记录等）仍是深色内容，切到这些页面时外壳
        自动回到深色，避免白框里套黑页面。
        """
        if night == self._night and self.styleSheet() == ("" if night else LIGHT_SHELL_QSS):
            self.side_mark.set_ink("#FFFFFF" if night else "#17222B")
            return
        self._night = night
        self._light_shell = not night
        self.setStyleSheet("" if night else LIGHT_SHELL_QSS)
        self.titlebar.set_light(self._light_shell)
        self.new_task_panel.set_light(self._light_shell)
        self.index_badge.set_surface(self._light_shell)
        self.side_mark.set_ink("#FFFFFF" if night else "#17222B")

    def _restore_initial_state(self) -> None:
        self.context.orchestrator.recover_interrupted_tasks()
        self._recovered_execution_count = self.context.execution_service.recover_interrupted_operations()
        workspace = self.context.workspace_repo.get_active()
        if workspace is None:
            self._show_welcome()
            return
        try:
            restored = self.context.workspace_service.activate(workspace.id)
        except AppError as exc:
            self._show_welcome(exc.message)
            return
        self._workspace_loaded(restored, start_scan=True)

    def _show_welcome(self, error: str = "") -> None:
        self.workspace = None
        self.stack.setCurrentWidget(self.welcome_page)
        self.nav_group.setExclusive(False)
        for key, button in self.nav_buttons.items():
            button.setChecked(False)
            # 截图库不依赖工作区，未选工作区时也可以直接进入
            # 截图库、智能检索、工具箱与自动化不依赖工作区，未选工作区也能进入
            button.setEnabled(key in {"screenshots", "search", "toolbox", "automation"})
        self.nav_group.setExclusive(True)
        self.ws_name_label.setText("尚未选择")
        self.ws_path_label.setText("选择文件夹或示例")
        self.top_workspace.setText("未选择")
        self.index_badge.setText("索引未扫描")
        self.index_badge.set_tone("neutral")
        self.welcome_page.set_busy(False)
        self._apply_shell_scheme(self.welcome_page.scheme != "light")
        self.welcome_page.choose_button.setFocus()
        self._record_nav("welcome")
        if error:
            self.welcome_page.show_error(error)
        else:
            self.welcome_page.banner.clear()

    def _workspace_loaded(self, workspace: WorkspaceRecord, *, start_scan: bool = True) -> None:
        if self._scan_worker is not None:
            self._scan_generation += 1
            self._scan_worker.cancel()
            self._scan_worker = None
        self.workspace = workspace
        self.welcome_page.set_busy(False)
        for page in (
            self.organize_page,
            self.library_page,
            self.quarantine_page,
            self.history_page,
            self.settings_page,
            self.search_page,
            self.toolbox_page,
            self.automation_page,
        ):
            page.set_workspace(workspace)
        if getattr(self, "_recovered_execution_count", 0):
            self.organize_page.banner.set_message(
                f"上次执行被意外中断，启动时已核对 {self._recovered_execution_count} 条文件操作账本；"
                "可确定的事实已归类，歧义项标为待人工核对，未自动覆盖或盲跑。",
                "warn",
            )
            self._recovered_execution_count = 0
        self.ws_name_label.setText(workspace.display_name + (" · 示例" if workspace.is_demo else ""))
        self.ws_path_label.setText(workspace.root_path)
        self.top_workspace.setText(workspace.display_name + (" · 虚构示例" if workspace.is_demo else ""))
        pending = self._pending_prompt
        self._pending_prompt = ""
        if pending:
            self.organize_page.input.setPlainText(pending)
        for key, button in self.nav_buttons.items():
            button.setEnabled(True)
        self._navigate("organize")
        self._update_index_badge()
        if start_scan:
            QTimer.singleShot(1500, self._start_scan)

    def _navigate(self, key: str, *, settings_tab: int | None = None) -> None:
        if key in {"organize", "library", "quarantine", "history"} and self.workspace is None:
            self._show_welcome()
            return
        self._activate_page(key, settings_tab=settings_tab)
        self._record_nav(key)

    def _activate_page(self, key: str, *, settings_tab: int | None = None) -> None:
        page = self.pages.get(key)
        if page is None:
            return
        self._apply_shell_scheme(
            True
            if page is not self.welcome_page
            else self.welcome_page.scheme != "light"
        )
        self.stack.setCurrentWidget(page)
        button = self.nav_buttons.get(key)
        if button is not None:
            button.setChecked(True)
        else:
            self.nav_group.setExclusive(False)
            for item in self.nav_buttons.values():
                item.setChecked(False)
            self.nav_group.setExclusive(True)
        if key == "settings":
            self.settings_page.refresh_workspace(self.workspace)
            if settings_tab is not None:
                self.settings_page.set_section(settings_tab)
        elif key == "library" and self.workspace is not None:
            self.library_page.refresh_data(preserve_selection=True)
        elif key == "search":
            self.search_page.refresh()
        elif key == "toolbox":
            self.toolbox_page.refresh()
        elif key == "automation":
            self.automation_page.refresh()
        elif key == "quarantine" and self.workspace is not None:
            self.quarantine_page.refresh()
        elif key == "history" and self.workspace is not None:
            self.history_page.refresh()
        elif key == "organize" and self.workspace is not None:
            self.organize_page.focus_input()

    def _record_nav(self, key: str) -> None:
        if 0 <= self._nav_idx < len(self._nav_hist) and self._nav_hist[self._nav_idx] == key:
            self._update_nav_arrows()
            return
        del self._nav_hist[self._nav_idx + 1:]
        self._nav_hist.append(key)
        self._nav_idx = len(self._nav_hist) - 1
        self._update_nav_arrows()

    def _update_nav_arrows(self) -> None:
        self.titlebar.set_nav_state(
            self._nav_idx > 0, 0 <= self._nav_idx < len(self._nav_hist) - 1
        )

    def _nav_back(self) -> None:
        if self._nav_idx <= 0:
            return
        self._nav_idx -= 1
        self._open_nav_entry(self._nav_hist[self._nav_idx])

    def _nav_forward(self) -> None:
        if self._nav_idx < 0 or self._nav_idx >= len(self._nav_hist) - 1:
            return
        self._nav_idx += 1
        self._open_nav_entry(self._nav_hist[self._nav_idx])

    def _open_nav_entry(self, key: str) -> None:
        if key == "welcome":
            self._show_welcome()
        else:
            self._activate_page(key)
        self._update_nav_arrows()

    # ------------------------------------------------------------ 托盘驻留
    def _setup_tray(self) -> None:
        """系统托盘图标：关窗可驻留后台，右键菜单恢复窗口或完全退出。"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = app_icon()
        if icon.isNull():
            return
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip(f"{APP_NAME} · 个人文件管理助手")
        menu = QMenu(self)
        show_action = menu.addAction("显示主窗口")
        show_action.triggered.connect(self._restore_from_tray)
        self._tray_close_action = QAction("关闭时最小化到托盘", menu)
        self._tray_close_action.setCheckable(True)
        self._tray_close_action.toggled.connect(self._tray_close_pref_toggled)
        menu.addAction(self._tray_close_action)
        menu.addSeparator()
        quit_action = menu.addAction("退出")
        quit_action.triggered.connect(self._quit_app)
        menu.aboutToShow.connect(self._sync_tray_menu_from_settings)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def _hide_to_tray_enabled(self) -> bool:
        if self.tray is None or not self.tray.isVisible():
            return False
        try:
            return bool(self.context.settings_repo.get(SETTING_CLOSE_TO_TRAY, True))
        except Exception:
            return True

    def _tray_hint_once(self) -> None:
        if self.tray is None:
            return
        try:
            seen = bool(self.context.settings_repo.get(SETTING_TRAY_HINT_SEEN, False))
        except Exception:
            seen = True
        if seen:
            return
        self.tray.showMessage(
            APP_NAME,
            "窗口已隐藏到系统托盘，应用仍在后台运行。双击托盘图标恢复窗口；"
            "右键可更改关闭行为或完全退出。",
            QSystemTrayIcon.Information,
            6000,
        )
        try:
            self.context.settings_repo.set(SETTING_TRAY_HINT_SEEN, True)
        except Exception:
            pass

    def _sync_tray_menu_from_settings(self) -> None:
        if self._tray_close_action is None:
            return
        enabled = bool(self.context.settings_repo.get(SETTING_CLOSE_TO_TRAY, True))
        self._tray_close_action.blockSignals(True)
        self._tray_close_action.setChecked(enabled)
        self._tray_close_action.blockSignals(False)

    def _sync_tray_menu_action(self, checked: bool) -> None:
        if self._tray_close_action is not None:
            self._tray_close_action.blockSignals(True)
            self._tray_close_action.setChecked(bool(checked))
            self._tray_close_action.blockSignals(False)

    def _tray_close_pref_toggled(self, checked: bool) -> None:
        try:
            self.context.settings_repo.set(SETTING_CLOSE_TO_TRAY, bool(checked))
        except Exception:
            return
        self.settings_page.tray_check.blockSignals(True)
        self.settings_page.tray_check.setChecked(bool(checked))
        self.settings_page.tray_check.blockSignals(False)

    def _quit_app(self) -> None:
        self._quit_requested = True
        self.close()

    # ------------------------------------------------------------ 账号与登录
    def _refresh_account_button(self) -> None:
        """按登录态同步左下角入口：未登录=登录/注册，已登录=齿轮＋昵称。"""
        user = self.context.account_service.current_user()
        self._current_user = user
        if user is None:
            self.account_button.setText("登录 / 注册")
            self.account_button.setToolTip("手机号＋密码登录或注册")
        else:
            self.account_button.setText(f"⚙\uFE0E {user.display_name}")
            self.account_button.setToolTip(f"已登录：{user.phone}\n点击打开账号菜单")

    def _account_clicked(self) -> None:
        if self._current_user is None:
            self._show_login_dialog()
            return
        self._show_account_menu()

    def _show_login_dialog(self) -> None:
        dialog = LoginDialog(self.context, self)
        dialog.logged_in.connect(self._login_succeeded)
        dialog.exec()

    def _login_succeeded(self, user) -> None:
        del user
        self._refresh_account_button()
        self.organize_page.refresh_greeting()

    def _show_account_menu(self) -> None:
        """登录后点击左下角：弹出账号菜单（顶部昵称，下设设置/帮助/退出登录）。"""
        user = self._current_user
        if user is None:
            return
        menu = QMenu(self)
        header = QWidget(menu)
        header.setStyleSheet("background: transparent;")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(12, 8, 12, 6)
        header_layout.setSpacing(1)
        name_label = QLabel(user.display_name)
        name_label.setStyleSheet("font-weight: 700; font-size: 14px; background: transparent;")
        phone_label = QLabel(user.masked_phone if user.nickname else user.phone)
        phone_label.setObjectName("Subtle")
        phone_label.setStyleSheet("background: transparent;")
        header_layout.addWidget(name_label)
        header_layout.addWidget(phone_label)
        header_action = QWidgetAction(menu)
        header_action.setDefaultWidget(header)
        menu.addAction(header_action)
        menu.addSeparator()
        settings_action = QAction("设置", menu)
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(lambda: self._navigate("settings"))
        menu.addAction(settings_action)
        help_menu = menu.addMenu("帮助")
        guide = help_menu.addAction("快速上手")
        guide.triggered.connect(self._quick_guide)
        logs = help_menu.addAction("打开日志目录")
        logs.triggered.connect(self._open_log_dir)
        help_menu.addSeparator()
        about = help_menu.addAction(f"关于{APP_NAME}")
        about.triggered.connect(self._about)
        menu.addSeparator()
        logout_action = QAction("退出登录", menu)
        logout_action.triggered.connect(self._logout)
        menu.addAction(logout_action)
        button = self.account_button
        origin = button.mapToGlobal(QPoint(0, 0))
        menu.exec(QPoint(origin.x(), origin.y() - menu.sizeHint().height()))

    def _logout(self) -> None:
        self.context.account_service.logout()
        self._refresh_account_button()
        self.organize_page.refresh_greeting()

    def _build_menus(self) -> None:
        bar = self.titlebar.menubar
        file_menu = bar.addMenu("文件")
        choose = file_menu.addAction("切换工作区…")
        choose.triggered.connect(self._choose_folder)
        demo = file_menu.addAction("用虚构示例体验")
        demo.triggered.connect(self._use_demo)
        file_menu.addSeparator()
        quit_action = file_menu.addAction("退出")
        quit_action.triggered.connect(self._quit_app)

        edit_menu = bar.addMenu("编辑")
        self._clear_input_action = edit_menu.addAction("清空整理输入")
        self._clear_input_action.triggered.connect(self._clear_organize_input)
        edit_menu.addSeparator()
        self._undo_action = edit_menu.addAction("撤销本次整理")
        self._undo_action.triggered.connect(
            lambda: self.organize_page.report_view.undo_requested.emit()
        )
        self._retry_action = edit_menu.addAction("重试未完成项")
        self._retry_action.triggered.connect(
            lambda: self.organize_page.report_view.retry_requested.emit()
        )
        edit_menu.aboutToShow.connect(self._sync_edit_menu)

        view_menu = bar.addMenu("视图")
        self._sidebar_action = view_menu.addAction("显示或隐藏侧边栏")
        self._sidebar_action.setCheckable(True)
        self._sidebar_action.setChecked(True)
        self._sidebar_action.setShortcut(QKeySequence("Ctrl+B"))
        self._sidebar_action.setShortcutContext(Qt.ApplicationShortcut)
        self._sidebar_action.triggered.connect(self._set_sidebar_visible_from_action)
        self.addAction(self._sidebar_action)
        view_menu.addSeparator()
        for key in ("organize", "library", "screenshots", "quarantine", "history", "settings"):
            view_menu.addAction(self._nav_actions[key])

        help_menu = bar.addMenu("帮助")
        guide = help_menu.addAction("快速上手")
        guide.triggered.connect(self._quick_guide)
        logs = help_menu.addAction("打开日志目录")
        logs.triggered.connect(self._open_log_dir)
        help_menu.addSeparator()
        about = help_menu.addAction(f"关于{APP_NAME}")
        about.triggered.connect(self._about)

    def _sync_edit_menu(self) -> None:
        self._clear_input_action.setEnabled(bool(self.organize_page.input.toPlainText()))
        self._undo_action.setEnabled(self.organize_page.report_view.undo_button.isEnabled())
        self._retry_action.setEnabled(self.organize_page.report_view.retry_button.isEnabled())

    def _clear_organize_input(self) -> None:
        self.organize_page.input.clear()

    def _set_sidebar_visible_from_action(self, checked: bool) -> None:
        self.sidebar.setVisible(checked)

    def _toggle_sidebar(self) -> None:
        visible = not self.sidebar.isVisible()
        self.sidebar.setVisible(visible)
        if self._sidebar_action is not None:
            self._sidebar_action.setChecked(visible)

    def _new_task(self) -> None:
        if self.workspace is None:
            self._show_welcome()
            return
        self._navigate("organize")

    def _new_task_option(self, key: str) -> None:
        """侧边栏「新建任务」展开后的两个入口。"""
        if key == "screenshots":
            self._navigate("screenshots")
            return
        self._new_task()

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _quick_guide(self) -> None:
        QMessageBox.information(
            self,
            "快速上手",
            "1. 文件 → 切换工作区，选择要管理的任意文件夹；或先用虚构示例体验完整流程。\n"
            "2. 整理页用自然语言和我多轮对话：找文件、问内容、整理归档、清理重复或删除到隔离区。模型只用只读工具调查，必要时追问，最后给出可执行计划或直接答复。\n"
            "3. 计划预览里逐项勾选，确认后才执行；任何情况下不会覆盖已有文件。\n"
            "4. 执行结果可撤销、可重试未完成项；隔离区可单项恢复；删除只是移入隔离区，可恢复。\n"
            "5. 智能检索可添加电脑上的任意文件夹作为索引目录；截图库可后台实时管理截图。",
        )

    def _open_log_dir(self) -> None:
        paths = getattr(self.context, "paths", None)
        if paths is None:
            return
        paths.log_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.log_dir)))

    def _about(self) -> None:
        QMessageBox.about(
            self,
            f"关于{APP_NAME}",
            f"{APP_NAME} · 个人文件管理助手 v{__version__}\n\n"
            "面向所有电脑文件的 Windows 桌面管理助手：多轮对话、只读调查、逐项审批、"
            "确定性执行、逆序撤销与隔离区恢复，并支持智能检索、截图管理、版本快照、自动化与云同步。\n"
            "界面采用单条顶栏形式：标题栏与菜单栏同栏，左侧导航、右侧工作区。",
        )

    def _check_workspace_switch_allowed(self) -> bool:
        task = self.organize_page.task
        if self.organize_page._busy or (task is not None and task.status in {"planning", "executing"}):
            QMessageBox.information(
                self,
                "任务仍在进行",
                "当前任务正在调查或执行已批准的操作。请先等待当前步骤结束，再切换工作区；不会强行中断或损坏文件。",
            )
            return False
        if task is not None and task.status in {"needs_input", "plan_ready"}:
            answer = QMessageBox.question(
                self,
                "切换工作区",
                "当前任务还在等待你的回答或查看计划。切换后它会保留在“整理记录”中，"
                "但当前会话将不再显示它。是否继续切换？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            return answer == QMessageBox.Yes
        return True

    def _show_workspace_menu(self, origin: QWidget | None = None) -> None:
        menu = QMenu(self)
        choose_action = QAction("选择文件夹…", menu)
        choose_action.triggered.connect(self._choose_folder)
        menu.addAction(choose_action)
        demo_action = QAction("用虚构示例体验", menu)
        demo_action.triggered.connect(self._use_demo)
        menu.addAction(demo_action)
        recent = self.context.workspace_repo.list_recent(8)
        if recent:
            menu.addSeparator()
            for workspace in recent:
                text = f"{workspace.display_name}  ·  {workspace.root_path}"
                if len(text) > 72:
                    text = text[:69] + "…"
                action = QAction(text, menu)
                action.setCheckable(True)
                action.setChecked(self.workspace is not None and workspace.id == self.workspace.id)
                action.triggered.connect(
                    lambda checked=False, workspace_id=workspace.id: self._switch_to_workspace(workspace_id)
                )
                menu.addAction(action)
        anchor = origin or self.workspace_button
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _welcome_prompt_submitted(self, text: str) -> None:
        """首页输入框的内容：先选定工作区，再原样带到整理会话里。"""
        self._pending_prompt = text.strip()
        self._choose_folder()
        if self.workspace is None and not self._workspace_busy:
            self._pending_prompt = ""

    def _choose_folder(self) -> None:
        if not self._check_workspace_switch_allowed():
            self._pending_prompt = ""
            return
        start_dir = str(Path.home() / "Documents")
        selected = QFileDialog.getExistingDirectory(self, "选择要管理的文件夹（工作区）", start_dir)
        if not selected:
            self._pending_prompt = ""
            return
        self._run_open_workspace(lambda: self.context.workspace_service.open_workspace(selected))

    def _use_demo(self) -> None:
        if not self._check_workspace_switch_allowed():
            return
        if self.stack.currentWidget() is self.welcome_page:
            typed = self.welcome_page.prompt.toPlainText().strip()
            if typed:
                self._pending_prompt = typed
        self._run_open_workspace(
            self.context.workspace_service.create_demo_workspace,
            demo=True,
        )

    def _switch_to_workspace(self, workspace_id: str) -> None:
        if not self._check_workspace_switch_allowed():
            return
        self._run_open_workspace(lambda: self.context.workspace_service.activate(workspace_id))

    def _run_open_workspace(self, fn, *, demo: bool = False) -> None:
        if self._workspace_busy:
            return
        self._workspace_busy = True
        self.workspace_button.setEnabled(False)
        on_welcome = self.stack.currentWidget() is self.welcome_page
        if on_welcome:
            self.welcome_page.set_busy(
                True,
                "正在生成虚构示例工作区，不会读取或覆盖你的已有文件…"
                if demo
                else "正在验证工作区并初始化本地目录…",
            )

        def task(progress, event):
            del progress, event
            return fn()

        start_worker(
            self,
            task,
            on_success=self._workspace_open_succeeded,
            on_error=self._workspace_open_failed,
        )

    def _workspace_open_succeeded(self, result) -> None:
        self._workspace_busy = False
        self.workspace_button.setEnabled(True)
        workspace: WorkspaceRecord
        if isinstance(result, tuple):
            demo_result, workspace = result
            note = demo_result.note
        else:
            workspace = result
            note = ""
        self._workspace_loaded(workspace, start_scan=True)
        if note:
            self.organize_page.banner.set_message(note, "info")

    def _workspace_open_failed(self, exc: Exception) -> None:
        self._workspace_busy = False
        self._pending_prompt = ""
        self.workspace_button.setEnabled(True)
        self.welcome_page.set_busy(False)
        if isinstance(exc, AppError):
            message = exc.message
        else:
            message = f"无法打开工作区：{exc}"
        if self.stack.currentWidget() is self.welcome_page:
            self.welcome_page.show_error(message)
        else:
            QMessageBox.warning(self, "工作区不可用", message)

    def _start_scan(self) -> None:
        if self.workspace is None or self._scan_worker is not None:
            return
        workspace = self.workspace
        self._scan_generation += 1
        generation = self._scan_generation
        self.library_page.set_scanning(True, "正在后台扫描工作区，窗口仍可正常操作…")
        self.index_badge.setText("正在扫描")
        self.index_badge.set_tone("amber")

        def task(progress, event):
            def scan_progress(item):
                progress(
                    "扫描工作区",
                    item.current_directory,
                    {
                        "directories": item.directories_seen,
                        "files": item.files_seen,
                        "supported": item.supported_seen,
                    },
                )

            try:
                return self.context.workspace_service.scan(
                    workspace,
                    progress=scan_progress,
                    cancel_check=event.is_set,
                )
            except ScanCancelled:
                return None

        self._scan_worker = start_worker(
            self,
            task,
            on_success=lambda report, g=generation: self._scan_succeeded(g, report),
            on_error=lambda exc, g=generation: self._scan_failed(g, exc),
            on_progress=lambda stage, detail, info, g=generation: self._scan_progress(
                g, stage, detail, info
            ),
        )

    def _scan_progress(self, generation: int, stage: str, detail: str, info) -> None:
        if generation != self._scan_generation:
            return
        del stage
        if isinstance(info, dict):
            message = (
                f"正在扫描：{detail} · 已查看 {info.get('directories', 0)} 个目录、"
                f"{info.get('files', 0)} 个条目，发现 {info.get('supported', 0)} 个受支持文件"
            )
        else:
            message = detail or "正在扫描工作区…"
        self.library_page.update_scan_progress(message)

    def _scan_succeeded(self, generation: int, report) -> None:
        if generation != self._scan_generation:
            return
        self._scan_worker = None
        if isinstance(report, ScanReport):
            self.library_page.apply_scan_report(report)
            self.settings_page.refresh_workspace(self.workspace)
            # 工作区扫描完成后，后台为"全部文件"建立智能检索目录索引（任意扩展名），
            # 这样对话里的语义检索就能看到工作区里的表格、图片、代码、压缩包等所有文件。
            QTimer.singleShot(300, self._auto_index_catalog)
        else:
            self.library_page.set_scanning(False)
        self._update_index_badge(report if isinstance(report, ScanReport) else None)

    def _auto_index_catalog(self) -> None:
        if self.workspace is None or self._catalog_worker is not None:
            return
        workspace = self.workspace
        root = workspace.root_path
        capabilities = self.context.capabilities

        def task(progress, event):
            del progress
            return capabilities.reindex(
                root=root, with_content=True, build_vectors=False, should_stop=event.is_set
            )

        def done(payload) -> None:
            del payload
            self._catalog_worker = None
            try:
                self.search_page.refresh()
            except Exception:
                pass

        def failed(exc) -> None:
            self._catalog_worker = None
            get_logger(__name__).warning("catalog auto reindex failed: %s", exc)

        self._catalog_worker = start_worker(self, task, on_success=done, on_error=failed)

    def _scan_failed(self, generation: int, exc: Exception) -> None:
        if generation != self._scan_generation:
            return
        self._scan_worker = None
        self.library_page.set_scanning(False)
        self.library_page.issue_banner.set_message(
            f"扫描没有完成：{exc}。当前索引保持不变，工作区文件没有被修改。", "error"
        )
        self.index_badge.setText("扫描失败")
        self.index_badge.set_tone("error")

    def _update_index_badge(self, report: ScanReport | None = None) -> None:
        if self.workspace is None:
            self.index_badge.setText("索引未扫描")
            self.index_badge.set_tone("neutral")
            return
        records = self.context.file_repo.list_all(self.workspace.id)
        present = sum(1 for record in records if record.presence == "present")
        if report is not None and report.issues:
            self.index_badge.setText(f"部分可读 · {present} 项")
            self.index_badge.set_tone("amber")
        elif self.context.workspace_repo.get_by_id(self.workspace.id).last_scan_at:
            self.index_badge.setText(f"已索引 {present} 项")
            self.index_badge.set_tone("brand")
        else:
            self.index_badge.setText("索引未扫描")
            self.index_badge.set_tone("neutral")

    def _task_updated(self, task: TaskRecord) -> None:
        del task
        if self.workspace is None:
            return
        self.quarantine_page.refresh()
        self.library_page.refresh_data(preserve_selection=True)
        self._update_index_badge()
        if self.stack.currentWidget() is self.history_page:
            self.history_page.refresh()
        self.settings_page.refresh_workspace(self.workspace)

    def _index_cleared(self) -> None:
        if self.workspace is not None:
            self.library_page.refresh_data(preserve_selection=False)
            self._update_index_badge()

    def _history_cleared(self) -> None:
        if self.workspace is None:
            return
        self.history_page.refresh()
        self.quarantine_page.refresh()
        self.organize_page.set_workspace(self.workspace)

    def _quarantine_changed(self) -> None:
        if self.workspace is None:
            return
        self.library_page.refresh_data(preserve_selection=True)
        self.history_page.refresh()
        self._update_index_badge()
        self.organize_page._reload_current_task()
        self.organize_page._render_task_state()

    def closeEvent(self, event) -> None:
        if not self._quit_requested and self._hide_to_tray_enabled():
            event.ignore()
            self.hide()
            self._tray_hint_once()
            return
        self.screenshots_page.stop_worker()
        if self.organize_page._busy:
            activity = getattr(self.organize_page, "_activity", None)
            if activity in {"executing", "retrying"}:
                answer = QMessageBox.question(
                    self,
                    "已批准的文件操作正在执行",
                    "关闭窗口会请求停止后续项：当前文件的原子操作完成后不再开始新项，"
                    "已成功项保留并可在下次打开时撤销。是否停止并关闭？",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    event.ignore()
                    return
                worker = self.organize_page._active_worker
                if worker is not None:
                    worker.cancel()
                    if not worker.wait(8000):
                        QMessageBox.information(
                            self,
                            "正在完成当前文件操作",
                            "当前项尚未原子完成，请稍等片刻再关闭窗口；账本会在重启后核对真实状态。",
                        )
                        event.ignore()
                        return
            elif activity == "undoing":
                QMessageBox.information(
                    self,
                    "撤销仍在进行",
                    "正在按逆序恢复文件，请等待当前撤销完成后再关闭窗口；原记录不会丢失。",
                )
                event.ignore()
                return
            else:
                if not self._handle_close_while_planning():
                    event.ignore()
                    return
        if self.settings_page._testing:
            QMessageBox.information(
                self,
                "连接测试仍在进行",
                "请等待连接测试结束或超时后再关闭窗口。",
            )
            event.ignore()
            return
        for worker in list(getattr(self, "_workers", ())):
            if worker.isRunning():
                worker.cancel()
                if not worker.wait(1800):
                    QMessageBox.information(
                        self,
                        "后台扫描仍在停止",
                        "后台扫描尚未完成收口，请稍等片刻再关闭窗口；没有文件被修改。",
                    )
                    event.ignore()
                    return
        if self._scan_worker is not None:
            self._scan_worker.cancel()
            self._scan_worker.wait(1500)
        event.accept()

    def _handle_close_while_planning(self) -> bool:
        if not self.organize_page._busy:
            return True
        if getattr(self.organize_page, "_activity", None) != "planning":
            return False
        answer = QMessageBox.question(
            self,
            "仍有任务在调查",
            "当前规划仍在进行。关闭窗口会中断本次只读调查，任务记录会保留，工作区文件不会被修改。是否关闭？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return False
        task_ids: set[str] = set()
        if self.organize_page.task is not None:
            task_ids.add(self.organize_page.task.id)
        if self.workspace is not None:
            task_ids.update(
                task.id
                for task in self.context.task_repo.list_for_workspace(self.workspace.id)
                if task.status == "planning"
            )
        for task_id in task_ids:
            self.context.orchestrator.cancel_task(task_id)
        worker = self.organize_page._active_worker
        if worker is not None:
            worker.cancel()
            if not worker.wait(3000):
                QMessageBox.information(
                    self,
                    "正在停止任务",
                    "模型请求仍在关闭中，任务尚未安全收口。请稍等片刻再关闭窗口。",
                )
                return False
        return True

