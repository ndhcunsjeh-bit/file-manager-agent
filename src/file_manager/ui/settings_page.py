from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from file_manager import APP_NAME, __version__
from file_manager.app_context import AppContext
from file_manager.config import SETTING_CLOSE_TO_TRAY
from file_manager.core.errors import AccountError, SettingsError
from file_manager.core.schemas import ModelTestResult, StoredProviderSettings, WorkspaceRecord
from file_manager.ui import welcome_theme
from file_manager.ui.scheme_preview import SchemePreview
from file_manager.ui.widgets import (
    Badge,
    Banner,
    SpinnerBar,
    make_button,
)
from file_manager.ui.workers import FunctionWorker, start_worker

SECTION_SPECS: tuple[tuple[str, str], ...] = (
    ("AI 服务", "兼容模型端点、密钥与连接测试"),
    ("短信验证码", "本地演示或阿里云真实短信下发"),
    ("工作区", "当前工作区、虚构示例与索引刷新"),
    ("隐私与本地数据", "读取边界、本地数据去向与清理操作"),
    ("关于", "版本、技术栈与已知限制"),
    ("外观", "界面配色与窗口托盘行为"),
    ("隐私模式与审计", "本地优先开关、审计账本校验与导出"),
    ("检索与识别", "语义向量、图片 OCR 与索引目录"),
    ("版本与备份", "自动存档点、增量存储与保留策略"),
    ("自动化与远程", "目录监控、定时调度与远程访问配对"),
)
NAV_GROUPS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("服务与连接", (0, 1)),
    ("工作区与数据", (2, 3)),
    ("能力扩展", (6, 7, 8, 9)),
    ("关于与外观", (4, 5)),
)
INPUT_WIDTH = 360


def _wrap_label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


class _Row(QWidget):
    """一条一条的设置行：左侧标题＋说明，右侧控件（参考桌面版设置形式）。"""

    def __init__(self, title: str, description: str = "", *, desc_label: QLabel | None = None, parent=None):
        super().__init__(parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(2, 12, 2, 12)
        outer.setSpacing(24)
        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        title_label = QLabel(title)
        title_label.setObjectName("RowTitle")
        title_label.setWordWrap(True)
        text_col.addWidget(title_label)
        if desc_label is not None:
            text_col.addWidget(desc_label)
        elif description:
            text_col.addWidget(_wrap_label(description, "Subtle"))
        outer.addLayout(text_col, 1)
        self.control = QHBoxLayout()
        self.control.setSpacing(8)
        outer.addLayout(self.control)

    def add(self, widget: QWidget) -> "_Row":
        self.control.addWidget(widget)
        return self


class SettingsPage(QWidget):
    provider_changed = Signal()
    workspace_change_requested = Signal()
    demo_requested = Signal()
    scan_requested = Signal()
    index_cleared = Signal()
    history_cleared = Signal()
    appearance_changed = Signal(str)
    tray_preference_changed = Signal(bool)

    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self._appearance_key = welcome_theme.DEFAULT_SCHEME
        self._testing = False
        self._test_worker: FunctionWorker | None = None
        self._build_ui()
        self.refresh_provider()
        self.refresh_sms()
        self.tray_check.blockSignals(True)
        self.tray_check.setChecked(
            bool(self.context.settings_repo.get(SETTING_CLOSE_TO_TRAY, True))
        )
        self.tray_check.blockSignals(False)

    # ---------------------------------------------------------------- 骨架
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        nav = QWidget()
        nav.setObjectName("SettingsNav")
        nav.setFixedWidth(216)
        nav_layout = QVBoxLayout(nav)
        nav_layout.setContentsMargins(12, 18, 12, 18)
        nav_layout.setSpacing(3)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self.section_buttons: dict[int, QPushButton] = {}
        for caption, indices in NAV_GROUPS:
            cap = QLabel(caption)
            cap.setObjectName("NavSection")
            nav_layout.addWidget(cap)
            nav_layout.addSpacing(2)
            for index in indices:
                button = QPushButton(SECTION_SPECS[index][0])
                button.setObjectName("NavButton")
                button.setCheckable(True)
                button.setCursor(Qt.PointingHandCursor)
                button.clicked.connect(
                    lambda checked=False, target=index: self.set_section(target)
                )
                self._nav_group.addButton(button)
                self.section_buttons[index] = button
                nav_layout.addWidget(button)
            nav_layout.addSpacing(10)
        nav_layout.addStretch(1)
        root.addWidget(nav)

        self.section_stack = QStackedWidget()
        for builder in (
            self._ai_section,
            self._sms_section,
            self._workspace_section,
            self._privacy_section,
            self._about_section,
            self._appearance_section,
            self._privacy_mode_section,
            self._search_section,
            self._snapshot_section,
            self._automation_section,
        ):
            self.section_stack.addWidget(builder())
        root.addWidget(self.section_stack, 1)
        self.set_section(0)

    def set_section(self, index: int) -> None:
        if not 0 <= index < len(SECTION_SPECS):
            return
        self.section_stack.setCurrentIndex(index)
        button = self.section_buttons[index]
        focused = QApplication.focusWidget()
        if focused is not None and focused is not button and focused in self.section_buttons.values():
            focused.clearFocus()
        button.setChecked(True)

    def section_title(self, index: int) -> str:
        return SECTION_SPECS[index][0]

    def section_count(self) -> int:
        return len(SECTION_SPECS)

    def _section_page(self, index: int) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("Page")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 22, 28, 24)
        layout.setSpacing(0)
        title, subtitle = SECTION_SPECS[index]
        head = QLabel(title)
        head.setObjectName("PageTitle")
        layout.addWidget(head)
        layout.addWidget(_wrap_label(subtitle, "Subtitle"))
        layout.addSpacing(16)
        scroll.setWidget(container)
        return scroll, layout

    @staticmethod
    def _divider() -> QFrame:
        line = QFrame()
        line.setObjectName("SettingsDivider")
        line.setFrameShape(QFrame.HLine)
        line.setFixedHeight(1)
        return line

    def _group(self, layout: QVBoxLayout, text: str) -> None:
        label = QLabel(text)
        label.setObjectName("SectionTitle")
        layout.addWidget(label)
        layout.addSpacing(2)
        layout.addWidget(self._divider())

    def _row(
        self,
        layout: QVBoxLayout,
        title: str,
        description: str = "",
        *,
        desc_label: QLabel | None = None,
    ) -> _Row:
        row = _Row(title, description, desc_label=desc_label)
        layout.addWidget(row)
        layout.addWidget(self._divider())
        return row

    @staticmethod
    def _input(placeholder: str = "", password: bool = False, width: int = INPUT_WIDTH) -> QLineEdit:
        edit = QLineEdit()
        edit.setFixedWidth(width)
        if placeholder:
            edit.setPlaceholderText(placeholder)
        if password:
            edit.setEchoMode(QLineEdit.Password)
            edit.setClearButtonEnabled(False)
        return edit

    # ---------------------------------------------------------------- 各分区
    def _ai_section(self) -> QWidget:
        scroll, layout = self._section_page(0)
        self._group(layout, "兼容 AI 服务")
        self.status_badge = Badge("未配置", "neutral")
        row = self._row(
            layout,
            "连接状态",
            "文件管理器只在你明确点击“测试连接”或发送整理任务时请求该服务；"
            "模型必须支持多轮结构化工具调用，普通聊天模型不能进入规划循环。",
        )
        row.add(self.status_badge)
        self.config_banner = Banner("", "info")
        layout.addWidget(self.config_banner)
        layout.addWidget(self._divider())

        self._group(layout, "连接参数")
        self.provider_input = self._input("例如：兼容服务 / 备用端点")
        self._row(layout, "配置名称", "仅在本机用于区分多个服务配置").add(self.provider_input)
        self.base_url_input = self._input("https://api.example.com/v1")
        self._row(layout, "基础地址", "OpenAI 兼容端点地址").add(self.base_url_input)
        self.model_input = self._input("例如：支持工具调用的模型名称")
        self._row(layout, "模型名称", "需支持多轮结构化工具调用").add(self.model_input)
        self.api_key_input = self._input("请输入 API 密钥", password=True)
        self._row(
            layout,
            "API 密钥",
            "只保存到 Windows 凭据管理器，不写入 SQLite、配置、日志或安装包；"
            "界面不回显已保存的密钥，留空保存时保留原密钥。",
        ).add(self.api_key_input)
        self.key_state_label = QLabel("尚未保存 API 密钥")
        self.key_state_label.setObjectName("Subtle")
        self._row(layout, "密钥状态").add(self.key_state_label)
        self.save_button = make_button("保存配置", "PrimaryButton")
        self.save_button.clicked.connect(lambda: self._save_provider(show_success=True))
        self.test_button = make_button("测试连接", "SecondaryButton")
        self.test_button.clicked.connect(self._test_connection)
        self.clear_key_button = make_button("清除密钥", "DangerButton")
        self.clear_key_button.clicked.connect(self._clear_key)
        row = self._row(layout, "保存与测试", "保存后建议点击“测试连接”，确认模型支持结构化工具调用")
        row.add(self.save_button)
        row.add(self.test_button)
        row.add(self.clear_key_button)
        self.test_progress = SpinnerBar()
        self.test_progress.setVisible(False)
        layout.addWidget(self.test_progress)
        self.test_result_banner = Banner("", "info")
        layout.addWidget(self.test_result_banner)

        self._group(layout, "连接测试会做什么")
        self._row(
            layout,
            "测试范围",
            "测试只发送最小提示和一个不访问文件的 connection_probe 工具，检查鉴权、模型可用性以及是否返回合法 JSON 工具调用；"
            "不会读取课件，也不会发送工作区文件名。",
        )
        layout.addStretch(1)
        return scroll

    def _sms_section(self) -> QWidget:
        scroll, layout = self._section_page(1)
        self._group(layout, "短信验证码服务")
        self.sms_status_badge = Badge("演示模式", "neutral")
        row = self._row(
            layout,
            "当前模式",
            "演示模式不发送短信，验证码直接在注册窗内展示；配置阿里云短信后改为真实下发。",
        )
        row.add(self.sms_status_badge)
        self.sms_banner = Banner("", "info")
        layout.addWidget(self.sms_banner)
        layout.addWidget(self._divider())

        self._group(layout, "阿里云短信参数")
        self.sms_provider_combo = QComboBox()
        self.sms_provider_combo.setFixedWidth(260)
        self.sms_provider_combo.addItems(["本地演示（窗内显示验证码）", "阿里云短信（真实下发）"])
        self._row(layout, "服务商", "切换后保存即生效；配置不完整时自动按演示模式处理").add(
            self.sms_provider_combo
        )
        self.sms_key_id_input = self._input("例如：LTAI5t…")
        self._row(layout, "AccessKey ID", "建议用 RAM 子账号，仅授 AliyunDysmsapiFullAccess").add(
            self.sms_key_id_input
        )
        self.sms_secret_input = self._input("已在凭据管理器保存；留空保持不变", password=True)
        self._row(
            layout,
            "AccessKey Secret",
            "只保存到 Windows 凭据管理器，不写入 SQLite、配置、日志或安装包；界面不回显已保存的密钥。",
        ).add(self.sms_secret_input)
        self.sms_sign_input = self._input("控制台审核通过的短信签名")
        self._row(layout, "签名名称", "阿里云控制台申请并审核通过的签名").add(self.sms_sign_input)
        self.sms_template_input = self._input("例如：SMS_123456789（模板变量为 code）")
        self._row(layout, "模板代码", "验证码模板的变量名固定为 code").add(self.sms_template_input)
        self.sms_key_state_label = QLabel("尚未保存 AccessKey Secret")
        self.sms_key_state_label.setObjectName("Subtle")
        self._row(layout, "密钥状态").add(self.sms_key_state_label)
        self.sms_test_phone_input = self._input("接收测试短信的手机号", width=200)
        self.sms_test_phone_input.setMaxLength(11)
        self.sms_test_button = make_button("发送测试短信", "SecondaryButton")
        self.sms_test_button.clicked.connect(self._send_test_sms)
        row = self._row(layout, "测试短信", "向指定手机号发送一条真实验证码短信（演示模式下不可用）")
        row.add(self.sms_test_phone_input)
        row.add(self.sms_test_button)
        self.sms_save_button = make_button("保存配置", "PrimaryButton")
        self.sms_save_button.clicked.connect(self._save_sms)
        self.sms_clear_secret_button = make_button("清除密钥", "DangerButton")
        self.sms_clear_secret_button.clicked.connect(self._clear_sms_secret)
        row = self._row(layout, "保存与清理", "短信按条计费，签名/模板审核与发送频率限制以阿里云控制台为准")
        row.add(self.sms_save_button)
        row.add(self.sms_clear_secret_button)
        self.sms_result_banner = Banner("", "info")
        layout.addWidget(self.sms_result_banner)
        layout.addStretch(1)
        return scroll

    def _workspace_section(self) -> QWidget:
        scroll, layout = self._section_page(2)
        self._group(layout, "当前工作区")
        self.workspace_name_label = QLabel("尚未选择工作区")
        self.workspace_name_label.setObjectName("CardTitle")
        self._row(layout, "名称").add(self.workspace_name_label)
        self.workspace_path_label = QLabel("—")
        self.workspace_path_label.setObjectName("Mono")
        self.workspace_path_label.setWordWrap(True)
        self.workspace_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.workspace_path_label.setMaximumWidth(520)
        self._row(layout, "路径").add(self.workspace_path_label)
        self.workspace_info_label = QLabel("")
        self.workspace_info_label.setObjectName("Subtle")
        self.workspace_info_label.setWordWrap(True)
        self._row(layout, "扫描与初始化", desc_label=self.workspace_info_label)
        change = make_button("更换工作区文件夹", "PrimaryButton")
        change.clicked.connect(self.workspace_change_requested.emit)
        demo = make_button("生成 / 打开虚构示例", "SecondaryButton")
        demo.clicked.connect(self.demo_requested.emit)
        refresh = make_button("刷新索引", "SecondaryButton")
        refresh.clicked.connect(self.scan_requested.emit)
        row = self._row(layout, "操作", "更换文件夹、生成虚构示例或重新扫描索引")
        row.add(change)
        row.add(demo)
        row.add(refresh)

        self._group(layout, "工作区会初始化哪些目录")
        self._row(
            layout,
            "初始化边界",
            "选择工作区后，应用会在该文件夹内创建“课程归档”和“.file_manager/quarantine”空目录。"
            "这是工作区初始化，不会移动或删除任何现有课件。规划阶段只读；只有你勾选并确认后，"
            "执行器才会把选中的归档/隔离动作限制在这个根目录内完成，且不提供永久删除。",
        )
        layout.addStretch(1)
        return scroll

    def _privacy_section(self) -> QWidget:
        scroll, layout = self._section_page(3)
        self._group(layout, "数据边界")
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
            self._row(layout, title, body)

        self._group(layout, "本地数据清理（独立操作，均需二次确认）")
        self.data_banner = Banner("", "info")
        layout.addWidget(self.data_banner)
        layout.addWidget(self._divider())
        self.clear_index_button = make_button("清空文件索引…", "DangerButton")
        self.clear_index_button.clicked.connect(self._clear_index_clicked)
        self._row(
            layout,
            "清空文件索引",
            "只删除当前工作区的 file_index 索引记录，不删除任何课件、归档或隔离文件；之后可点击“刷新索引”重新扫描重建。",
        ).add(self.clear_index_button)
        self.clear_history_button = make_button("清空整理历史…", "DangerButton")
        self.clear_history_button.clicked.connect(self._clear_history_clicked)
        self._row(
            layout,
            "清空整理历史",
            "只删除当前工作区的任务、会话、工具步骤、审批与文件操作账本，不改动文件索引或工作区文件。"
            "隔离区中的物理文件仍保留在磁盘，但清空后应用不再保留其恢复记录；请先恢复需要保留的隔离副本。",
        ).add(self.clear_history_button)
        layout.addStretch(1)
        return scroll

    def _about_section(self) -> QWidget:
        scroll, layout = self._section_page(4)
        self._group(layout, "版本与交付")
        version_badge = Badge(f"v{__version__} · 多轮对话与安全管理", "brand")
        self._row(layout, "当前版本", f"{APP_NAME} · 个人文件管理助手").add(version_badge)
        self._row(
            layout,
            "支持系统",
            "Windows 10 22H2 及以上、Windows 11，x64。",
        )
        self._row(
            layout,
            "技术栈",
            "Python 3.12 / PySide6 / SQLite / Pydantic / OpenAI 兼容工具调用。",
        )
        self._row(
            layout,
            "交付形态",
            "按用户安装的 Windows 桌面版，不要求预装 Python、Office 或数据库。",
        )
        self._group(layout, "应用简介")
        self._row(
            layout,
            "定位",
            "面向电脑上所有文件的 Windows 桌面个人文件管理助手：支持多轮对话查找文件、整理归档、清理重复、"
            "删除到隔离区（可恢复）、智能检索、截图管理、版本快照、自动化与云同步。模型用受控只读工具调查真实文件并提交可核对计划或直接答复；"
            "用户逐项勾选确认后，由本地确定性执行器归档、隔离、报告、重试与撤销，所有事实由账本计算。",
        )
        self._group(layout, "已知限制")
        self._row(
            layout,
            "边界清单",
            "• 不提供永久删除；隔离只是移动到工作区 .file_manager/quarantine/<task_id>/，不会自动过期清理。\n"
            "• 疑似不同版本只提醒，不自动隔离或判断应保留哪个版本；内容不同绝不当作完全重复。\n"
            "• 需要用户自行提供兼容模型服务与网络；未配置或离线时只可使用文件库、示例、历史和已批准任务。\n"
            "• 图片 OCR 需配置视觉模型或本机安装 Tesseract；对话删除计划覆盖工作区索引里的 PDF/PPTX/DOCX，其它类型在工具箱/截图清理里隔离；加密、损坏、超限文件会如实标为受限。\n"
            "• 模型仅参与规划，不参与执行计数、授权或撤销；执行、撤销与报告在离线时仍可完成。\n"
            "• 归档移动与隔离共享工作区所在卷；同卷原子重命名，目标被占用时不覆盖并如实报错。\n"
            "• 安装包未使用商业代码签名证书，部分电脑首次运行可能显示未知发布者提示；应用本身按当前用户安装，不请求管理员权限。",
        )
        layout.addStretch(1)
        return scroll

    def _appearance_section(self) -> QWidget:
        scroll, layout = self._section_page(5)
        self._group(layout, "视觉风格")
        self.appearance_preview = SchemePreview()
        self.appearance_preview.set_scheme(self._appearance_key)
        layout.addWidget(self.appearance_preview)
        layout.addWidget(self._divider())
        self.appearance_group = QButtonGroup(self)
        self.appearance_group.setExclusive(True)
        self.appearance_buttons: dict[str, QWidget] = {}
        row = self._row(
            layout,
            "颜色模式",
            "首页背景、侧边栏与顶栏的明暗会一起切换；选择后立即生效，并记住到下次启动。",
        )
        for key in ("dark", "light"):
            theme = welcome_theme.scheme(key)
            option = make_button(f"{theme.label}配色\n{theme.hint}", "AppearanceOption")
            option.setCheckable(True)
            option.setCursor(Qt.PointingHandCursor)
            option.setFixedWidth(286)
            option.setMinimumHeight(64)
            option.clicked.connect(
                lambda checked=False, name=key: self._appearance_clicked(name)
            )
            self.appearance_group.addButton(option)
            self.appearance_buttons[key] = option
            row.add(option)
        self.appearance_state = _wrap_label("", "Subtle")
        self.appearance_state.setFixedWidth(430)
        self._row(layout, "当前使用").add(self.appearance_state)
        self.tray_check = QCheckBox("")
        self.tray_check.setObjectName("Switch")
        self.tray_check.setCursor(Qt.PointingHandCursor)
        self.tray_check.setFixedSize(46, 26)
        self.tray_check.toggled.connect(self._tray_preference_toggled)
        self._row(
            layout,
            "窗口与托盘",
            "点关闭（×）后最小化到系统托盘，应用继续在后台运行；取消勾选则关闭窗口直接退出（与文件菜单“退出”一致）。"
            "驻留托盘时图标右键可“显示主窗口”或“退出”，双击图标也会恢复窗口；后台驻留不读取、不修改任何课件。",
        ).add(self.tray_check)
        self._row(
            layout,
            "说明",
            "墨黑配色覆盖首页、侧边栏与顶栏；整理、文件库、隔离区等操作页保持浅色，"
            "以保证表格、计划勾选与对比度不受深色影响。切换只改变显示，不读取或修改任何课件。",
        )
        layout.addStretch(1)
        return scroll

    # ---------------------------------------------------------------- 行为
    def set_appearance(self, key: str) -> None:
        theme = welcome_theme.scheme(key)
        self._appearance_key = theme.key
        for name, button in self.appearance_buttons.items():
            button.setChecked(name == theme.key)
        self.appearance_state.setText(f"{theme.label}配色 · {theme.hint}")
        self.appearance_preview.set_scheme(theme.key)

    def _tray_preference_toggled(self, checked: bool) -> None:
        try:
            self.context.settings_repo.set(SETTING_CLOSE_TO_TRAY, bool(checked))
        except Exception:
            return
        self.tray_preference_changed.emit(bool(checked))

    def _appearance_clicked(self, key: str) -> None:
        self.set_appearance(key)
        self.appearance_changed.emit(key)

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
            "ok": ("连接正常", "brand"),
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

    def refresh_sms(self) -> None:
        config = self.context.sms_service.get_config()
        self.sms_provider_combo.setCurrentIndex(1 if config.provider == "aliyun" else 0)
        self.sms_key_id_input.setText(config.access_key_id)
        self.sms_sign_input.setText(config.sign_name)
        self.sms_template_input.setText(config.template_code)
        self.sms_secret_input.clear()
        if config.provider == "demo":
            self.sms_status_badge.setText("演示模式")
            self.sms_status_badge.set_tone("neutral")
            self.sms_banner.set_message("演示模式：验证码直接在注册窗内展示，不发送真实短信。", "neutral")
        elif config.complete:
            self.sms_status_badge.setText("阿里云已配置")
            self.sms_status_badge.set_tone("brand")
            self.sms_banner.set_message(
                "真实下发已启用：注册验证码将发送短信到手机号，不再在窗内展示明文。", "success"
            )
        else:
            self.sms_status_badge.setText("配置不完整")
            self.sms_status_badge.set_tone("amber")
            self.sms_banner.set_message("已选阿里云但配置不完整，补全前仍按演示模式在窗内展示验证码。", "warn")
        self.sms_key_state_label.setText(
            "AccessKey Secret 已保存，界面不回显" if config.secret_configured else "尚未保存 AccessKey Secret"
        )

    def _save_sms(self) -> None:
        try:
            self.context.sms_service.save_config(
                provider="aliyun" if self.sms_provider_combo.currentIndex() == 1 else "demo",
                access_key_id=self.sms_key_id_input.text(),
                sign_name=self.sms_sign_input.text(),
                template_code=self.sms_template_input.text(),
                access_key_secret=self.sms_secret_input.text() or None,
            )
        except SettingsError as exc:
            self.sms_result_banner.set_message(exc.message, "error")
            return
        self.sms_result_banner.set_message("短信服务配置已保存。", "success")
        self.refresh_sms()

    def _send_test_sms(self) -> None:
        phone = self.sms_test_phone_input.text().strip()
        if not (len(phone) == 11 and phone.isdigit()):
            self.sms_result_banner.set_message("请先填写 11 位手机号再发送测试短信。", "error")
            return
        try:
            self.context.sms_service.send_test_code(phone)
        except AccountError as exc:
            self.sms_result_banner.set_message(exc.message, "error")
            return
        self.sms_result_banner.set_message("测试短信已提交发送，请留意手机上的验证码短信。", "success")

    def _clear_sms_secret(self) -> None:
        config = self.context.sms_service.get_config()
        self.context.sms_service.save_config(
            provider=config.provider,
            access_key_id=config.access_key_id,
            sign_name=config.sign_name,
            template_code=config.template_code,
            clear_secret=True,
        )
        self.sms_result_banner.set_message("AccessKey Secret 已清除。", "success")
        self.refresh_sms()

    def refresh_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        enabled = workspace is not None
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
            f"已清空 {cleared} 条整理历史。索引、归档与隔离文件仍保留在本地；已完成任务不能从历史中查看。", "success",
        )
        self.refresh_workspace(self.workspace)
        self.history_cleared.emit()


    # ------------------------------------------------- v1.2 能力扩展分区
    def _privacy_mode_section(self) -> QWidget:
        scroll, layout = self._section_page(6)
        self._group(layout, "本地隐私模式")
        self.privacy_toggle = QCheckBox("开启本地隐私模式（禁止一切出网请求）")
        self.privacy_toggle.toggled.connect(self._privacy_toggled)
        self._row(
            layout,
            "隐私模式",
            "开启后，语义向量、模型问答、云同步与远程访问全部被拒绝执行，"
            "只保留本地解析、索引、检索、去重、快照与转换；断网也能完整工作。",
        ).add(self.privacy_toggle)
        self.privacy_state = QLabel("")
        self.privacy_state.setObjectName("Subtle")
        self.privacy_state.setWordWrap(True)
        self._row(layout, "当前状态").add(self.privacy_state)
        self.privacy_banner = Banner("", "info")
        layout.addWidget(self.privacy_banner)

        self._group(layout, "操作审计")
        self.audit_state = QLabel("")
        self.audit_state.setObjectName("Subtle")
        self.audit_state.setWordWrap(True)
        self._row(
            layout,
            "审计账本",
            "每一次移动、清理、转换、快照、回滚、同步与远程指令都会记录到本地审计日志，"
            "并同步写入哈希链 JSONL 账本；任何中间篡改都会导致校验失败。",
        ).add(self.audit_state)
        verify_button = make_button("校验账本完整性", "SecondaryButton")
        verify_button.clicked.connect(self._verify_audit)
        export_button = make_button("导出审计日志…", "SecondaryButton")
        export_button.clicked.connect(self._export_audit)
        self._row(layout, "校验与导出", "导出为 JSON 或 CSV，可交给下游自动化使用").add(verify_button).add(export_button)

        self._group(layout, "清空扩展索引")
        clear_button = make_button("清空目录索引与知识库", "DangerButton")
        clear_button.clicked.connect(self._clear_catalog)
        self._row(
            layout,
            "目录索引",
            "只删除本地目录索引、分块、向量与标签数据；不会删除你的任何文件、快照或审计日志。",
        ).add(clear_button)
        layout.addStretch(1)
        self.refresh_privacy()
        return scroll

    def _search_section(self) -> QWidget:
        scroll, layout = self._section_page(7)
        self._group(layout, "语义向量")
        self.embed_enabled = QCheckBox("启用向量语义检索（推荐）")
        self.embed_model = self._input("留空则复用上面的模型名称")
        self._row(
            layout,
            "向量模型",
            "使用 OpenAI 兼容的 /embeddings 接口；未配置或隐私模式开启时自动降级为本地离线向量，检索仍可用。",
        ).add(self.embed_enabled).add(self.embed_model)
        self.embed_state = QLabel("")
        self.embed_state.setObjectName("Subtle")
        self.embed_state.setWordWrap(True)
        self._row(layout, "当前后端").add(self.embed_state)

        self._group(layout, "内容识别")
        self.ocr_enabled = QCheckBox("允许对图片做 OCR（识别图片内文字）")
        self.ocr_engine = QComboBox()
        self.ocr_engine.addItem("自动（本机 Tesseract 优先，其次视觉模型）", "auto")
        self.ocr_engine.addItem("仅本机 Tesseract", "tesseract")
        self.ocr_engine.addItem("仅视觉模型（需要模型 API）", "model")
        self._row(
            layout,
            "图片文字识别",
            "OCR 让“图片里的文字”也能被搜到；本机装有 Tesseract（含 chi_sim 语言包）时完全离线。",
        ).add(self.ocr_enabled).add(self.ocr_engine)

        self._group(layout, "索引目录")
        self.catalog_roots = QLabel("")
        self.catalog_roots.setObjectName("Subtle")
        self.catalog_roots.setWordWrap(True)
        self.catalog_roots.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._row(layout, "已索引目录", "在“智能检索”页可以添加或移除；工作区会自动加入").add(self.catalog_roots)
        save_button = make_button("保存检索与识别设置", "PrimaryButton")
        save_button.clicked.connect(self._save_search_settings)
        add_root = make_button("添加索引目录…", "SecondaryButton")
        add_root.clicked.connect(self._add_catalog_root)
        self._row(layout, "操作").add(save_button).add(add_root)
        self.search_banner = Banner("", "info")
        layout.addWidget(self.search_banner)
        layout.addStretch(1)
        self.refresh_search_settings()
        return scroll

    def _snapshot_section(self) -> QWidget:
        scroll, layout = self._section_page(8)
        self._group(layout, "版本快照与备份")
        self.snapshot_auto = QCheckBox("执行改动前自动创建 pre-action 存档点")
        self.snapshot_keep = QComboBox()
        for value in (5, 10, 20, 50, 100):
            self.snapshot_keep.addItem("保留最近 " + str(value) + " 个", value)
        self.snapshot_keep.setCurrentIndex(2)
        self._row(
            layout,
            "自动存档",
            "快照使用内容寻址存储：同一份内容只落盘一次，多次快照之间自动增量，"
            "回滚前还会再建一个 pre-restore 存档点，被覆盖的当前版本不会丢失。",
        ).add(self.snapshot_auto).add(self.snapshot_keep)
        self.snapshot_dir = self._input("留空使用应用数据目录下的 snapshots")
        pick_button = make_button("选择…", "GhostButton")
        pick_button.clicked.connect(self._pick_snapshot_dir)
        self._row(layout, "存储位置", "可以指到移动硬盘或 NAS 挂载点，实现异地增量备份").add(self.snapshot_dir).add(pick_button)
        self.snapshot_state = QLabel("")
        self.snapshot_state.setObjectName("Subtle")
        self.snapshot_state.setWordWrap(True)
        self._row(layout, "当前占用").add(self.snapshot_state)
        save_button = make_button("保存快照设置", "PrimaryButton")
        save_button.clicked.connect(self._save_snapshot_settings)
        self._row(layout, "操作").add(save_button)
        self.snapshot_banner = Banner("", "info")
        layout.addWidget(self.snapshot_banner)
        layout.addStretch(1)
        self.refresh_snapshot_settings()
        return scroll

    def _automation_section(self) -> QWidget:
        scroll, layout = self._section_page(9)
        self._group(layout, "目录监控与自动化")
        self.automation_enabled = QCheckBox("启用自动化规则调度")
        self.watch_interval = QComboBox()
        for value in (10, 20, 60, 300, 900):
            self.watch_interval.addItem("每 " + str(value) + " 秒检查一次", value)
        self.watch_interval.setCurrentIndex(1)
        self._row(
            layout,
            "调度与轮询",
            "监控使用轮询而不是系统通知，进程重启后可以用持久化状态补齐离线期间的变更；"
            "会改动文件的规则自动触发时只生成待确认记录。",
        ).add(self.automation_enabled).add(self.watch_interval)

        self._group(layout, "远程访问")
        self.remote_enabled = QCheckBox("开启本机远程控制接口")
        self.remote_lan = QCheckBox("允许局域网访问（默认只监听 127.0.0.1）")
        self.remote_port = self._input("8765")
        self._row(
            layout,
            "远程接口",
            "开启后手机、微信机器人或快捷指令可以通过配对令牌查文件、触发整理；"
            "改动文件的指令一律进入待确认收件箱，必须在这台电脑上确认。",
        ).add(self.remote_enabled).add(self.remote_lan).add(self.remote_port)
        self.remote_state = QLabel("")
        self.remote_state.setObjectName("Subtle")
        self.remote_state.setWordWrap(True)
        self.remote_state.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._row(layout, "状态").add(self.remote_state)
        save_button = make_button("保存自动化与远程设置", "PrimaryButton")
        save_button.clicked.connect(self._save_automation_settings)
        secret_button = make_button("显示配对口令", "SecondaryButton")
        secret_button.clicked.connect(self._show_pairing_secret)
        rotate_button = make_button("更换配对口令", "GhostButton")
        rotate_button.clicked.connect(self._rotate_pairing_secret)
        self._row(layout, "设备配对", "口令用于手机端调用 /api/pair；更换后旧口令立即失效").add(secret_button).add(rotate_button)
        self.automation_banner = Banner("", "info")
        layout.addWidget(self.automation_banner)
        layout.addStretch(1)
        self.refresh_automation_settings()
        return scroll

    # ------------------------------------------------- 能力扩展分区逻辑
    @property
    def caps(self):
        return self.context.capabilities

    def refresh_privacy(self) -> None:
        enabled = bool(self.caps.privacy_mode())
        self.privacy_toggle.blockSignals(True)
        self.privacy_toggle.setChecked(enabled)
        self.privacy_toggle.blockSignals(False)
        self.privacy_state.setText(
            "已开启：所有出网请求都会被拒绝，语义检索降级为本地离线向量，模型问答与云同步不可用。"
            if enabled
            else "未开启：语义向量、模型问答与云同步可用；密钥仍只保存在 Windows 凭据管理器。"
        )
        summary = self.caps.audit_summary()
        self.audit_state.setText(
            "审计记录 " + str(summary.get("total", 0)) + " 条；最近一次 " + str(summary.get("last_at") or "—")
        )

    def _privacy_toggled(self, checked: bool) -> None:
        payload = self.caps.set_privacy_mode(checked)
        self.refresh_privacy()
        self.privacy_banner.set_message(
            "已开启本地隐私模式，所有出网请求被拒绝。" if checked else "已关闭隐私模式，出网能力恢复。",
            "success",
        )
        del payload

    def _verify_audit(self) -> None:
        payload = self.caps.audit_verify()
        self.privacy_banner.set_message(
            str(payload.get("message")) + "（校验 " + str(payload.get("checked")) + " 条）",
            "success" if payload.get("ok") else "error",
        )

    def _export_audit(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        target, _ = QFileDialog.getSaveFileName(self, "导出审计日志", "audit.json", "JSON (*.json);;CSV (*.csv)")
        if not target:
            return
        fmt = "csv" if target.lower().endswith(".csv") else "json"
        payload = self.caps.audit_export(target, fmt=fmt)
        self.privacy_banner.set_message("已导出 " + str(payload.get("rows")) + " 条记录到 " + str(payload.get("output")), "success")

    def _clear_catalog(self) -> None:
        answer = QMessageBox.question(
            self,
            "清空目录索引与知识库",
            "将删除本地目录索引、分块、向量与标签数据。\n\n不会删除你的任何文件、快照、审计日志或整理历史。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        removed = self.caps.catalog_repo.clear()
        self.caps.embedding_repo.clear()
        self.caps.tag_repo.clear()
        self.privacy_banner.set_message("已清空 " + str(removed) + " 条目录索引记录。", "success")
        self.refresh_search_settings()

    def refresh_search_settings(self) -> None:
        repo = self.caps.settings_repo
        from file_manager.config import SETTING_EMBED_ENABLED, SETTING_EMBED_MODEL, SETTING_OCR_ENABLED, SETTING_OCR_ENGINE

        self.embed_enabled.setChecked(bool(repo.get(SETTING_EMBED_ENABLED, True)))
        self.embed_model.setText(str(repo.get(SETTING_EMBED_MODEL, "") or ""))
        self.ocr_enabled.setChecked(bool(repo.get(SETTING_OCR_ENABLED, True)))
        engine = str(repo.get(SETTING_OCR_ENGINE, "auto") or "auto")
        index = self.ocr_engine.findData(engine)
        self.ocr_engine.setCurrentIndex(index if index >= 0 else 0)
        status = self.caps.embeddings.status()
        backend = status.get("backend") or {}
        self.embed_state.setText(
            "向量后端：" + str(backend.get("name")) + ("（远端）" if backend.get("remote") else "（本地离线）")
            + "；已存向量 " + str(status.get("vectors")) + " 条；" + str(status.get("note") or "")
        )
        roots = self.caps.configured_roots()
        self.catalog_roots.setText("\n".join(roots) if roots else "（尚未添加索引目录）")

    def _save_search_settings(self) -> None:
        from file_manager.config import SETTING_EMBED_ENABLED, SETTING_EMBED_MODEL, SETTING_OCR_ENABLED, SETTING_OCR_ENGINE

        repo = self.caps.settings_repo
        repo.set(SETTING_EMBED_ENABLED, self.embed_enabled.isChecked())
        repo.set(SETTING_EMBED_MODEL, self.embed_model.text().strip())
        repo.set(SETTING_OCR_ENABLED, self.ocr_enabled.isChecked())
        repo.set(SETTING_OCR_ENGINE, self.ocr_engine.currentData())
        self.caps.ocr = self.caps._build_ocr(None)
        self.caps.indexer.extractor.ocr = self.caps.ocr
        self.refresh_search_settings()
        self.search_banner.set_message("检索与识别设置已保存。", "success")

    def _add_catalog_root(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        folder = QFileDialog.getExistingDirectory(self, "选择要索引的目录")
        if not folder:
            return
        try:
            self.caps.add_root(folder)
        except Exception as exc:
            self.search_banner.set_message(str(exc), "error")
            return
        self.refresh_search_settings()
        self.search_banner.set_message("已添加索引目录；到“智能检索”页点“重建索引”即可开始检索。", "success")

    def refresh_snapshot_settings(self) -> None:
        from file_manager.config import SETTING_SNAPSHOT_AUTO, SETTING_SNAPSHOT_KEEP, SETTING_SNAPSHOT_ROOT

        repo = self.caps.settings_repo
        self.snapshot_auto.setChecked(bool(repo.get(SETTING_SNAPSHOT_AUTO, True)))
        keep = int(repo.get(SETTING_SNAPSHOT_KEEP, 20) or 20)
        index = self.snapshot_keep.findData(keep)
        self.snapshot_keep.setCurrentIndex(index if index >= 0 else 2)
        self.snapshot_dir.setText(str(repo.get(SETTING_SNAPSHOT_ROOT, "") or ""))
        stats = self.caps.snapshot_stats()
        self.snapshot_state.setText(
            "快照 " + str(stats.get("snapshots")) + " 个；去重后内容块 " + str(stats.get("blobs"))
            + " 个，占用 " + str(stats.get("blob_bytes_text")) + "；存储位置 " + str(stats.get("store_root"))
        )

    def _pick_snapshot_dir(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        folder = QFileDialog.getExistingDirectory(self, "选择快照存储目录")
        if folder:
            self.snapshot_dir.setText(folder)

    def _save_snapshot_settings(self) -> None:
        from file_manager.config import SETTING_SNAPSHOT_AUTO, SETTING_SNAPSHOT_KEEP, SETTING_SNAPSHOT_ROOT

        repo = self.caps.settings_repo
        repo.set(SETTING_SNAPSHOT_AUTO, self.snapshot_auto.isChecked())
        repo.set(SETTING_SNAPSHOT_KEEP, int(self.snapshot_keep.currentData()))
        value = self.snapshot_dir.text().strip()
        if value:
            repo.set(SETTING_SNAPSHOT_ROOT, value)
        else:
            repo.delete(SETTING_SNAPSHOT_ROOT)
        self.refresh_snapshot_settings()
        self.snapshot_banner.set_message("快照设置已保存；新的存储位置会在下次创建快照时生效。", "success")

    def refresh_automation_settings(self) -> None:
        from file_manager.config import (
            SETTING_AUTOMATION_ENABLED,
            SETTING_REMOTE_ENABLED,
            SETTING_REMOTE_LAN,
            SETTING_REMOTE_PORT,
            SETTING_WATCH_INTERVAL,
        )

        repo = self.caps.settings_repo
        self.automation_enabled.setChecked(bool(repo.get(SETTING_AUTOMATION_ENABLED, True)))
        interval = int(repo.get(SETTING_WATCH_INTERVAL, 20) or 20)
        index = self.watch_interval.findData(interval)
        self.watch_interval.setCurrentIndex(index if index >= 0 else 1)
        status = self.caps.remote_status()
        self.remote_enabled.setChecked(bool(status.get("enabled")))
        self.remote_lan.setChecked(bool(status.get("allow_lan")))
        self.remote_port.setText(str(status.get("port") or 8765))
        self.remote_state.setText(
            ("监听中：" + str(status.get("url"))) if status.get("running")
            else ("已开启但尚未监听（保存后启动）" if status.get("enabled") else "未开启")
            + "；已配对设备 " + str(len(status.get("devices") or [])) + " 个；待确认指令 " + str(status.get("pending_commands")) + " 条"
        )

    def _save_automation_settings(self) -> None:
        from file_manager.config import SETTING_AUTOMATION_ENABLED, SETTING_WATCH_INTERVAL

        repo = self.caps.settings_repo
        repo.set(SETTING_AUTOMATION_ENABLED, self.automation_enabled.isChecked())
        repo.set(SETTING_WATCH_INTERVAL, int(self.watch_interval.currentData()))
        try:
            self.caps.remote_set_config(
                enabled=self.remote_enabled.isChecked(),
                allow_lan=self.remote_lan.isChecked(),
                port=int(self.remote_port.text().strip() or 8765),
            )
            if self.remote_enabled.isChecked():
                self.caps.remote_start()
        except Exception as exc:
            self.automation_banner.set_message(str(exc), "error")
            return
        self.refresh_automation_settings()
        self.automation_banner.set_message("自动化与远程设置已保存。", "success")

    def _show_pairing_secret(self) -> None:
        try:
            secret = self.caps.remote_pairing_secret()
        except Exception as exc:
            self.automation_banner.set_message(str(exc), "error")
            return
        QMessageBox.information(self, "配对口令", "手机端调用 /api/pair 时携带：\n\n" + secret)

    def _rotate_pairing_secret(self) -> None:
        try:
            secret = self.caps.remote_pairing_secret(rotate=True)
        except Exception as exc:
            self.automation_banner.set_message(str(exc), "error")
            return
        self.automation_banner.set_message("已更换配对口令，旧口令立即失效。", "success")
        QMessageBox.information(self, "新的配对口令", secret)
