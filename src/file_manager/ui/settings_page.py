from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from file_manager import APP_NAME, __version__
from file_manager.app_context import AppContext
from file_manager.core.errors import SettingsError
from file_manager.core.schemas import ModelTestResult, StoredProviderSettings, WorkspaceRecord
from file_manager.ui.widgets import (
    Badge,
    Banner,
    Card,
    SpinnerBar,
    clear_layout,
    make_button,
)
from file_manager.ui.workers import FunctionWorker, start_worker


def _wrap_label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


class SettingsPage(QWidget):
    provider_changed = Signal()
    workspace_change_requested = Signal()
    demo_requested = Signal()
    scan_requested = Signal()
    index_cleared = Signal()
    history_cleared = Signal()

    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self._testing = False
        self._test_worker: FunctionWorker | None = None
        self._build_ui()
        self.refresh_provider()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title = QLabel("设置")
        title.setObjectName("PageTitle")
        subtitle = QLabel("模型连接、工作区、隐私边界与版本信息")
        subtitle.setObjectName("Subtitle")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        root.addLayout(title_col)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._ai_tab(), "AI 服务")
        self.tabs.addTab(self._workspace_tab(), "工作区")
        self.tabs.addTab(self._privacy_tab(), "隐私与本地数据")
        self.tabs.addTab(self._about_tab(), "关于")
        root.addWidget(self.tabs, 1)

    def _scroll_page(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("Page")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(2, 14, 10, 16)
        layout.setSpacing(14)
        scroll.setWidget(container)
        return scroll, layout

    def _ai_tab(self) -> QWidget:
        scroll, layout = self._scroll_page()
        intro = Card()
        row = QHBoxLayout()
        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        heading = QLabel("兼容 AI 服务")
        heading.setObjectName("SectionTitle")
        description = _wrap_label(
            "文件管理器只在你明确点击“测试连接”或发送整理任务时请求该服务。"
            "模型必须支持多轮结构化工具调用；普通聊天模型不能进入规划循环。",
            "Subtle",
        )
        text_col.addWidget(heading)
        text_col.addWidget(description)
        row.addLayout(text_col, 1)
        self.status_badge = Badge("未配置", "neutral")
        row.addWidget(self.status_badge, 0, Qt.AlignTop)
        intro.body.addLayout(row)
        self.config_banner = Banner("", "info")
        intro.body.addWidget(self.config_banner)
        layout.addWidget(intro)

        form_card = Card()
        form_card.body.addWidget(_wrap_label("连接参数", "SectionTitle"))
        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.provider_input = QLineEdit()
        self.provider_input.setPlaceholderText("例如：兼容服务 / 备用端点")
        form.addRow("配置名称", self.provider_input)
        self.base_url_input = QLineEdit()
        self.base_url_input.setPlaceholderText("https://api.example.com/v1")
        form.addRow("基础地址", self.base_url_input)
        self.model_input = QLineEdit()
        self.model_input.setPlaceholderText("例如：支持工具调用的模型名称")
        form.addRow("模型名称", self.model_input)
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.Password)
        self.api_key_input.setClearButtonEnabled(False)
        form.addRow("API 密钥", self.api_key_input)
        form_card.body.addLayout(form)
        key_note = _wrap_label(
            "API 密钥只保存到 Windows 凭据管理器，不写入 SQLite、配置、日志或安装包；"
            "界面不回显已保存的密钥。留空保存时保留原密钥。",
            "Subtle",
        )
        form_card.body.addWidget(key_note)
        self.key_state_label = QLabel("尚未保存 API 密钥")
        self.key_state_label.setObjectName("Subtle")
        form_card.body.addWidget(self.key_state_label)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.save_button = make_button("保存配置", "PrimaryButton")
        self.save_button.clicked.connect(lambda: self._save_provider(show_success=True))
        self.test_button = make_button("测试连接", "SecondaryButton")
        self.test_button.clicked.connect(self._test_connection)
        self.clear_key_button = make_button("清除密钥", "DangerButton")
        self.clear_key_button.clicked.connect(self._clear_key)
        btn_row.addWidget(self.save_button)
        btn_row.addWidget(self.test_button)
        btn_row.addWidget(self.clear_key_button)
        btn_row.addStretch(1)
        form_card.body.addLayout(btn_row)
        self.test_progress = SpinnerBar()
        self.test_progress.setVisible(False)
        form_card.body.addWidget(self.test_progress)
        self.test_result_banner = Banner("", "info")
        form_card.body.addWidget(self.test_result_banner)
        layout.addWidget(form_card)

        boundary = Card(object_name="SubtleCard")
        boundary.body.addWidget(_wrap_label("连接测试会做什么", "SectionTitle"))
        boundary.body.addWidget(
            _wrap_label(
                "测试只发送最小提示和一个不访问文件的 connection_probe 工具，检查鉴权、模型可用性以及是否返回合法 JSON 工具调用；"
                "不会读取课件，也不会发送工作区文件名。",
                "Subtle",
            )
        )
        layout.addWidget(boundary)
        layout.addStretch(1)
        return scroll

    def _workspace_tab(self) -> QWidget:
        scroll, layout = self._scroll_page()
        self.workspace_card = Card()
        self.workspace_card.body.addWidget(_wrap_label("当前工作区", "SectionTitle"))
        self.workspace_name_label = QLabel("尚未选择工作区")
        self.workspace_name_label.setObjectName("CardTitle")
        self.workspace_path_label = QLabel("—")
        self.workspace_path_label.setObjectName("Mono")
        self.workspace_path_label.setWordWrap(True)
        self.workspace_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.workspace_info_label = QLabel("")
        self.workspace_info_label.setObjectName("Subtle")
        self.workspace_info_label.setWordWrap(True)
        self.workspace_card.body.addWidget(self.workspace_name_label)
        self.workspace_card.body.addWidget(self.workspace_path_label)
        self.workspace_card.body.addWidget(self.workspace_info_label)
        ws_actions = QHBoxLayout()
        change = make_button("更换工作区文件夹", "PrimaryButton")
        change.clicked.connect(self.workspace_change_requested.emit)
        demo = make_button("生成 / 打开虚构示例", "SecondaryButton")
        demo.clicked.connect(self.demo_requested.emit)
        refresh = make_button("刷新索引", "SecondaryButton")
        refresh.clicked.connect(self.scan_requested.emit)
        ws_actions.addWidget(change)
        ws_actions.addWidget(demo)
        ws_actions.addWidget(refresh)
        ws_actions.addStretch(1)
        self.workspace_card.body.addLayout(ws_actions)
        layout.addWidget(self.workspace_card)
        note = Card(object_name="SubtleCard")
        note.body.addWidget(_wrap_label("工作区会初始化哪些目录", "SectionTitle"))
        note.body.addWidget(
            _wrap_label(
                "选择工作区后，应用会在该文件夹内创建“课程归档”和“.file_manager/quarantine”空目录。"
                "这是工作区初始化，不会移动或删除任何现有课件。规划阶段只读；只有你勾选并确认后，"
                "执行器才会把选中的归档/隔离动作限制在这个根目录内完成，且不提供永久删除。",
                "Subtle",
            )
        )
        layout.addWidget(note)
        layout.addStretch(1)
        return scroll

    def _privacy_tab(self) -> QWidget:
        scroll, layout = self._scroll_page()
        sections = [
            (
                "读取哪些本地文件",
                "只索引工作区内扩展名为 PDF、PPTX、DOCX 的普通文件，跳过 .file_manager、链接/目录联接、隐藏系统项、旧格式与其他文件。"
                "正文只按需在本地读取前部并截断到 1200 字，不保存原始二进制或全文。",
            ),
            (
                "本地数据写到哪里",
                f"业务数据库：{self.context.paths.db_path}\n诊断日志：{self.context.paths.log_dir}\n"
                "API 密钥：Windows 凭据管理器。日志轮转且不记录密钥、Authorization 头、原始文档或无关正文。",
            ),
            (
                "会向模型发送什么",
                "只有在你点击测试连接或发送任务时，才访问已配置的模型端点。规划时最多发送任务要求、工具 schema、"
                "工作区概况、候选相对路径、元数据、按需短摘要、哈希结论和可见会话；不发送原始文件字节或 API 密钥给模型内容。",
            ),
            (
                "审批与安全执行边界",
                "规划阶段仍没有任何写工具，模型不能授权或执行写入。只有你在计划预览中逐项勾选并确认后，"
                "一次性审批才绑定计划摘要与选中集合；执行器逐项复检来源、目标、大小、mtime 与完整 SHA-256，"
                "先写 executing 账本再原子移动，成功后写 executed。未勾选项记为已跳过并保持原位。",
            ),
            (
                "隔离、撤销与不删除",
                "归档目标固定在工作区“课程归档/<课程>/”；完全重复副本隔离到 .file_manager/quarantine/<task_id>/ 下，"
                "隔离是移动而非删除，不提供永久删除或自动到期清理。疑似不同版本只提醒，绝不自动隔离。"
                "撤销只恢复仍可确认的成功项，不覆盖新占用；整理后被编辑的文件需再次确认；撤销离线也可用。",
            ),
            (
                "离线与遥测",
                "应用不上传遥测、不使用统计服务，也不在启动时自动请求模型。网络不可用时本地文件库与历史仍可使用，"
                "已批准的执行、结果报告、撤销与重试未完成项完全在本地运行；规划任务错误会如实保留并允许手动重试。",
            ),
        ]
        for title, body in sections:
            card = Card()
            card.body.addWidget(_wrap_label(title, "SectionTitle"))
            card.body.addWidget(_wrap_label(body, "Subtle"))
            layout.addWidget(card)

        manage = Card()
        manage.body.addWidget(_wrap_label("本地数据清理（独立操作，均需二次确认）", "SectionTitle"))
        self.data_banner = Banner("", "info")
        manage.body.addWidget(self.data_banner)
        manage.body.addWidget(
            _wrap_label(
                "清空文件索引：只删除当前工作区的 file_index 索引记录，不删除任何课件、归档或隔离文件；"
                "之后可点击“刷新索引”重新扫描重建。",
                "Subtle",
            )
        )
        self.clear_index_button = make_button("清空文件索引…", "DangerButton")
        self.clear_index_button.clicked.connect(self._clear_index_clicked)
        manage.body.addWidget(self.clear_index_button, 0, Qt.AlignLeft)
        manage.body.addWidget(
            _wrap_label(
                "清空整理历史：只删除当前工作区的任务、会话、工具步骤、审批与文件操作账本，不改动文件索引或工作区文件。"
                "隔离区中的物理文件仍保留在磁盘，但清空后应用不再保留其恢复记录；请先恢复需要保留的隔离副本。",
                "Subtle",
            )
        )
        self.clear_history_button = make_button("清空整理历史…", "DangerButton")
        self.clear_history_button.clicked.connect(self._clear_history_clicked)
        manage.body.addWidget(self.clear_history_button, 0, Qt.AlignLeft)
        layout.addWidget(manage)
        layout.addStretch(1)
        return scroll

    def _about_tab(self) -> QWidget:
        scroll, layout = self._scroll_page()
        hero = Card()
        hero.body.addWidget(_wrap_label(f"{APP_NAME} {__version__}", "PageTitle"))
        hero.body.addWidget(Badge(f"v{__version__} · 完整体验与安全执行", "green"))
        hero.body.addWidget(
            _wrap_label(
                "面向大学生的 Windows 桌面课件整理 Agent。模型用受控只读工具调查真实文件并提交可核对计划；"
                "用户逐项勾选确认后，由本地确定性执行器归档、隔离、报告、重试与撤销，所有事实由账本计算。",
                "Subtle",
            )
        )
        layout.addWidget(hero)
        info = Card()
        info.body.addWidget(_wrap_label("当前版本信息", "SectionTitle"))
        info.body.addWidget(
            _wrap_label(
                f"版本：{__version__}\n支持系统：Windows 10 22H2 及以上、Windows 11，x64\n"
                "技术栈：Python 3.12 / PySide6 / SQLite / Pydantic / OpenAI 兼容工具调用\n"
                "交付形态：按用户安装的 Windows 桌面版，不要求预装 Python、Office 或数据库",
                "Subtle",
            )
        )
        layout.addWidget(info)
        limits = Card()
        limits.body.addWidget(_wrap_label("已知限制", "SectionTitle"))
        limits.body.addWidget(
            _wrap_label(
                "• 不提供永久删除；隔离只是移动到工作区 .file_manager/quarantine/<task_id>/，不会自动过期清理。\n"
                "• 疑似不同版本只提醒，不自动隔离或判断应保留哪个版本；内容不同绝不当作完全重复。\n"
                "• 需要用户自行提供兼容模型服务与网络；未配置或离线时只可使用文件库、示例、历史和已批准任务。\n"
                "• 不支持 OCR，扫描件或图片正文不会识别；加密、损坏、超限文件会如实标为受限。\n"
                "• 模型仅参与规划，不参与执行计数、授权或撤销；执行、撤销与报告在离线时仍可完成。\n"
                "• 归档移动与隔离共享工作区所在卷；同卷原子重命名，目标被占用时不覆盖并如实报错。\n"
                "• 安装包未使用商业代码签名证书，部分电脑首次运行可能显示未知发布者提示；应用本身按当前用户安装，不请求管理员权限。",
                "Subtle",
            )
        )
        layout.addWidget(limits)
        layout.addStretch(1)
        return scroll

    def refresh_provider(self) -> None:
        stored = self.context.settings_service.get_provider_settings()
        self._apply_provider_settings(stored)

    def _apply_provider_settings(self, stored: StoredProviderSettings) -> None:
        self.provider_input.setText(stored.provider_name)
        self.base_url_input.setText(stored.base_url)
        self.model_input.setText(stored.model_name)
        self.api_key_input.clear()
        if stored.api_key_configured:
            self.api_key_input.setPlaceholderText("已在凭据管理器保存；留空保持不变")
            self.key_state_label.setText("API 密钥：已保存，界面不回显")
            self.clear_key_button.setEnabled(True)
        else:
            self.api_key_input.setPlaceholderText("请输入 API 密钥")
            self.key_state_label.setText("尚未保存 API 密钥")
            self.clear_key_button.setEnabled(False)
        status_map = {
            "unconfigured": ("未配置", "neutral"),
            "configured_untested": ("已配置 · 尚未测试", "amber"),
            "ok": ("连接正常", "green"),
            "failed": ("测试失败", "error"),
        }
        text, tone = status_map.get(stored.status, ("未配置", "neutral"))
        self.status_badge.setText(text)
        self.status_badge.set_tone(tone)
        if stored.status == "ok":
            self.config_banner.set_message(stored.status_message or "连接测试成功，模型支持工具调用。", "success")
        elif stored.status == "failed":
            self.config_banner.set_message(stored.status_message or "上次测试失败，请检查配置。", "error")
        elif stored.status == "configured_untested":
            self.config_banner.set_message(stored.status_message or "配置已保存，尚未测试连接。", "warn")
        else:
            self.config_banner.set_message("尚未配置完整。未配置时仍可使用本地文件库与示例，但发送任务不会伪造模型回复。", "neutral")
        self.test_button.setEnabled(not self._testing)

    def _save_provider(self, *, show_success: bool) -> bool:
        api_key = self.api_key_input.text().strip() or None
        try:
            stored = self.context.settings_service.save_provider_settings(
                provider_name=self.provider_input.text(),
                base_url=self.base_url_input.text(),
                model_name=self.model_input.text(),
                api_key=api_key,
            )
        except SettingsError as exc:
            self.config_banner.set_message(exc.message, "error")
            return False
        self._apply_provider_settings(stored)
        if show_success:
            self.config_banner.set_message("配置已保存。建议点击“测试连接”确认模型支持结构化工具调用。", "success")
        self.test_result_banner.clear()
        self.provider_changed.emit()
        return True

    def _clear_key(self) -> None:
        stored = self.context.settings_service.clear_api_key()
        self._apply_provider_settings(stored)
        self.config_banner.set_message("已从系统凭据管理器清除 API 密钥。", "neutral")
        self.test_result_banner.clear()
        self.provider_changed.emit()

    def _test_connection(self) -> None:
        if self._testing:
            return
        if not self._save_provider(show_success=False):
            return
        self._testing = True
        self.test_button.setEnabled(False)
        self.test_button.setText("测试中…")
        self.save_button.setEnabled(False)
        self.test_progress.start()
        self.test_result_banner.set_message("正在向已配置服务发送最小工具调用测试，不会读取任何课件…", "info")
        self._test_worker = start_worker(
            self,
            lambda progress, event: self.context.orchestrator.test_connection(),
            on_success=self._test_finished,
            on_error=self._test_error,
        )

    def _test_finished(self, result: object) -> None:
        self._testing = False
        self._test_worker = None
        self.test_progress.stop()
        self.test_button.setEnabled(True)
        self.test_button.setText("测试连接")
        self.save_button.setEnabled(True)
        if isinstance(result, ModelTestResult):
            tone = "success" if result.ok else "error"
            self.test_result_banner.set_message(result.message, tone)
            self._apply_provider_settings(self.context.settings_service.get_provider_settings())
            self.provider_changed.emit()

    def _test_error(self, exc: Exception) -> None:
        self._testing = False
        self._test_worker = None
        self.test_progress.stop()
        self.test_button.setEnabled(True)
        self.test_button.setText("测试连接")
        self.save_button.setEnabled(True)
        self.test_result_banner.set_message(f"测试过程发生问题：{exc}", "error")

    def refresh_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        enabled = workspace is not None
        if hasattr(self, "clear_index_button"):
            self.clear_index_button.setEnabled(enabled)
            self.clear_history_button.setEnabled(enabled)
        if workspace is None:
            self.workspace_name_label.setText("尚未选择工作区")
            self.workspace_path_label.setText("—")
            self.workspace_info_label.setText("请先在欢迎页选择工作区或使用虚构示例。")
            return
        current = self.context.workspace_repo.get_by_id(workspace.id) or workspace
        self.workspace_name_label.setText(current.display_name + (" · 虚构示例" if current.is_demo else ""))
        self.workspace_path_label.setText(current.root_path)
        if current.last_scan_at:
            try:
                scanned = datetime.fromisoformat(current.last_scan_at).astimezone().strftime("%Y-%m-%d %H:%M")
            except Exception:
                scanned = current.last_scan_at
        else:
            scanned = "尚未扫描"
        records = self.context.file_repo.list_all(current.id)
        present = sum(1 for record in records if record.presence == "present")
        self.workspace_info_label.setText(
            f"最近扫描：{scanned} · 已索引 {present} 个受支持文件 · "
            "工作区内的“课程归档”和“.file_manager/quarantine”已初始化；审批后才可能发生归档或隔离移动。"
        )

    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        if hasattr(self, "data_banner"):
            self.data_banner.clear()
        self.refresh_workspace(workspace)

    def _clear_index_clicked(self) -> None:
        if self.workspace is None:
            return
        count = self.context.file_repo.count_for_workspace(self.workspace.id)
        answer = QMessageBox.question(
            self,
            "清空文件索引",
            f"将删除当前工作区的 {count} 条索引记录。\n\n"
            "只清理本地数据库中的 file_index，不会删除工作区内的任何课件、课程归档或隔离文件。"
            "整理历史与操作账本保留；之后可点击“刷新索引”重新扫描。\n\n是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            self.data_banner.set_message("已取消清空索引，索引与文件没有变化。", "neutral")
            return
        try:
            deleted = self.context.maintenance_service.clear_index(self.workspace.id)
        except SettingsError as exc:
            self.data_banner.set_message(exc.message, "error")
            return
        except Exception as exc:  # noqa: BLE001
            message = exc.message if hasattr(exc, "message") else str(exc)
            self.data_banner.set_message(f"清空索引失败：{message}", "error")
            return
        self.data_banner.set_message(
            f"已清空 {deleted} 条索引记录。工作区文件、归档和隔离文件均未删除。", "success"
        )
        self.refresh_workspace(self.workspace)
        self.index_cleared.emit()

    def _clear_history_clicked(self) -> None:
        if self.workspace is None:
            return
        tasks = self.context.task_repo.list_for_workspace(self.workspace.id, limit=1000)
        answer = QMessageBox.question(
            self,
            "清空整理历史",
            f"将删除当前工作区的 {len(tasks)} 条整理历史（任务、会话、工具轨迹、审批与操作账本）。\n\n"
            "不会删除文件索引、课程归档或隔离区中的物理文件。"
            "但清空后隔离区中的文件不再有应用内恢复记录，仍可在隔离目录中手动找到。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            self.data_banner.set_message("已取消清空历史，整理记录与文件没有变化。", "neutral")
            return
        try:
            cleared = self.context.maintenance_service.clear_history(self.workspace.id)
        except Exception as exc:  # noqa: BLE001
            message = exc.message if hasattr(exc, "message") else str(exc)
            self.data_banner.set_message(f"清空历史失败：{message}", "error")
            return
        self.data_banner.set_message(
            f"已清空 {cleared} 条整理历史。索引、归档与隔离文件仍保留在本地；已完成任务不能从历史中查看。",
            "success",
        )
        self.refresh_workspace(self.workspace)
        self.history_cleared.emit()

