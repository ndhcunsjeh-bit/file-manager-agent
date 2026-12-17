from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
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
    QVBoxLayout,
    QWidget,
)

from file_manager import APP_NAME, __version__
from file_manager.app_context import AppContext
from file_manager.core.errors import AppError, WorkspaceError
from file_manager.core.schemas import TaskRecord, WorkspaceRecord
from file_manager.indexing.scanner import ScanCancelled
from file_manager.services.workspace_service import ScanReport
from file_manager.ui.history_page import HistoryPage
from file_manager.ui.library_page import LibraryPage
from file_manager.ui.organize_page import OrganizePage
from file_manager.ui.quarantine_page import QuarantinePage
from file_manager.ui.settings_page import SettingsPage
from file_manager.ui.widgets import Badge, BrandMark, ElidedLabel, make_button
from file_manager.ui.welcome_page import WelcomePage
from file_manager.ui.workers import FunctionWorker, start_worker


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self._workspace_busy = False
        self._scan_worker: FunctionWorker | None = None
        self._scan_generation = 0
        self.setWindowTitle(f"{APP_NAME} · 课件整理 Agent")
        self.resize(1280, 800)
        self.setMinimumSize(1024, 700)
        self._build_ui()
        self._connect_pages()
        self._refresh_model_badge()
        self._restore_initial_state()

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 左侧导航
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(216)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(16, 18, 16, 16)
        side.setSpacing(12)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        brand_row.addWidget(BrandMark(34))
        brand_text = QVBoxLayout()
        brand_text.setSpacing(0)
        brand_name = QLabel(APP_NAME)
        brand_name.setObjectName("BrandName")
        brand_sub = QLabel("课件整理 Agent")
        brand_sub.setObjectName("BrandSub")
        brand_text.addWidget(brand_name)
        brand_text.addWidget(brand_sub)
        brand_row.addLayout(brand_text, 1)
        side.addLayout(brand_row)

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
        self.ws_caption.setStyleSheet("font-size: 10px; color: #5C6870; font-weight: 600;")
        ws_title_row.addWidget(self.ws_caption)
        ws_title_row.addStretch(1)
        arrow = QLabel("▾")
        arrow.setStyleSheet("font-size: 11px; color: #5C6870;")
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
        self.workspace_button.clicked.connect(self._show_workspace_menu)
        side.addWidget(self.workspace_button)

        nav_label = QLabel("工作区")
        nav_label.setStyleSheet(
            "font-size: 10px; color: #526068; font-weight: 700; letter-spacing: 1px; padding: 6px 8px 0 8px;"
        )
        side.addWidget(nav_label)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        for key, text in (("organize", "整理"), ("library", "文件库"), ("quarantine", "隔离区"), ("history", "整理记录")):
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
        divider.setFrameShape(QFrame.HLine)
        divider.setStyleSheet("color: #D7D1C6;")
        side.addWidget(divider)
        settings_button = QPushButton("设置")
        settings_button.setObjectName("NavButton")
        settings_button.setCheckable(True)
        settings_button.setCursor(Qt.PointingHandCursor)
        settings_button.clicked.connect(lambda: self._navigate("settings"))
        self.nav_group.addButton(settings_button)
        self.nav_buttons["settings"] = settings_button
        side.addWidget(settings_button)
        version = QLabel(f"v{__version__} · 安全执行版")
        version.setObjectName("BrandSub")
        version.setAlignment(Qt.AlignCenter)
        side.addWidget(version)
        outer.addWidget(sidebar)

        self._shortcut_specs = (
            ("organize", "Ctrl+1"),
            ("library", "Ctrl+2"),
            ("quarantine", "Ctrl+3"),
            ("history", "Ctrl+4"),
            ("settings", "Ctrl+,"),
        )
        self._shortcuts: list[QShortcut] = []
        for key, sequence in self._shortcut_specs:
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ApplicationShortcut)
            shortcut.activated.connect(lambda page=key: self._navigate(page))
            self._shortcuts.append(shortcut)
            self.nav_buttons[key].setToolTip(f"{self.nav_buttons[key].text()}（{sequence}）")

        # 右侧主区域
        main = QWidget()
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(52)
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(24, 0, 24, 0)
        top_layout.setSpacing(10)
        eyebrow = QLabel("当前工作区")
        eyebrow.setObjectName("Subtle")
        top_layout.addWidget(eyebrow)
        self.top_workspace = ElidedLabel("未选择", Qt.ElideMiddle)
        self.top_workspace.setStyleSheet("font-weight: 600;")
        self.top_workspace.setMinimumWidth(140)
        top_layout.addWidget(self.top_workspace, 1)
        self.index_badge = Badge("索引未扫描", "neutral")
        top_layout.addWidget(self.index_badge)
        self.model_button = make_button("模型：未配置", "GhostButton")
        self.model_button.clicked.connect(lambda: self._navigate("settings", settings_tab=0))
        top_layout.addWidget(self.model_button)
        main_layout.addWidget(topbar)

        self.stack = QStackedWidget()
        main_layout.addWidget(self.stack, 1)
        outer.addWidget(main, 1)

        self.welcome_page = WelcomePage()
        self.organize_page = OrganizePage(self.context)
        self.library_page = LibraryPage(self.context)
        self.quarantine_page = QuarantinePage(self.context)
        self.history_page = HistoryPage(self.context)
        self.settings_page = SettingsPage(self.context)
        self.pages = {
            "welcome": self.welcome_page,
            "organize": self.organize_page,
            "library": self.library_page,
            "quarantine": self.quarantine_page,
            "history": self.history_page,
            "settings": self.settings_page,
        }
        for page in self.pages.values():
            self.stack.addWidget(page)

    def _connect_pages(self) -> None:
        self.welcome_page.choose_folder_requested.connect(self._choose_folder)
        self.welcome_page.use_demo_requested.connect(self._use_demo)
        self.welcome_page.privacy_requested.connect(
            lambda: self._navigate("settings", settings_tab=2)
        )
        self.settings_page.provider_changed.connect(self._refresh_model_badge)
        self.settings_page.workspace_change_requested.connect(self._choose_folder)
        self.settings_page.demo_requested.connect(self._use_demo)
        self.settings_page.scan_requested.connect(self._start_scan)
        self.library_page.scan_requested.connect(self._start_scan)
        self.organize_page.settings_requested.connect(
            lambda: self._navigate("settings", settings_tab=0)
        )
        self.organize_page.task_updated.connect(self._task_updated)
        self.settings_page.index_cleared.connect(self._index_cleared)
        self.settings_page.history_cleared.connect(self._history_cleared)
        self.quarantine_page.changed.connect(self._quarantine_changed)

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
        for button in self.nav_buttons.values():
            button.setChecked(False)
            button.setEnabled(button is self.nav_buttons["settings"])
        self.nav_group.setExclusive(True)
        self.ws_name_label.setText("尚未选择")
        self.ws_path_label.setText("选择文件夹或示例")
        self.top_workspace.setText("未选择")
        self.index_badge.setText("索引未扫描")
        self.index_badge.set_tone("neutral")
        self.welcome_page.set_busy(False)
        self.welcome_page.choose_button.setFocus()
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
        for key, button in self.nav_buttons.items():
            button.setEnabled(True)
        self._navigate("organize")
        self._update_index_badge()
        if start_scan:
            self._start_scan()

    def _navigate(self, key: str, *, settings_tab: int | None = None) -> None:
        if key in {"organize", "library", "quarantine", "history"} and self.workspace is None:
            self._show_welcome()
            return
        page = self.pages.get(key)
        if page is None:
            return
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
                self.settings_page.tabs.setCurrentIndex(settings_tab)
        elif key == "library" and self.workspace is not None:
            self.library_page.refresh_data(preserve_selection=True)
        elif key == "quarantine" and self.workspace is not None:
            self.quarantine_page.refresh()
        elif key == "history" and self.workspace is not None:
            self.history_page.refresh()
        elif key == "organize" and self.workspace is not None:
            self.organize_page.focus_input()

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

    def _show_workspace_menu(self) -> None:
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
        menu.exec(self.workspace_button.mapToGlobal(self.workspace_button.rect().bottomLeft()))

    def _choose_folder(self) -> None:
        if not self._check_workspace_switch_allowed():
            return
        start_dir = str(Path.home() / "Documents")
        selected = QFileDialog.getExistingDirectory(self, "选择课件工作区", start_dir)
        if not selected:
            return
        self._run_open_workspace(lambda: self.context.workspace_service.open_workspace(selected))

    def _use_demo(self) -> None:
        if not self._check_workspace_switch_allowed():
            return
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
        else:
            self.library_page.set_scanning(False)
        self._update_index_badge(report if isinstance(report, ScanReport) else None)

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
            self.index_badge.set_tone("green")
        else:
            self.index_badge.setText("索引未扫描")
            self.index_badge.set_tone("neutral")

    def _refresh_model_badge(self) -> None:
        stored = self.context.settings_service.get_provider_settings()
        mapping = {
            "unconfigured": ("模型：未配置", "neutral"),
            "configured_untested": ("模型：待测试", "amber"),
            "ok": ("模型：连接正常", "green"),
            "failed": ("模型：测试失败", "error"),
        }
        text, tone = mapping.get(stored.status, ("模型：未配置", "neutral"))
        self.model_button.setText(text)
        fg, bg, border = Badge._tones.get(tone, Badge._tones["neutral"])
        self.model_button.setStyleSheet(
            f"QPushButton {{ color: {fg}; background: transparent; border: 1px solid {border}; "
            "border-radius: 9px; min-height: 28px; padding: 0 10px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {bg}; }}"
        )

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

