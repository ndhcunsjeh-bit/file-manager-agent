from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from file_manager.ui.widgets import Banner, BrandMark, Card, SpinnerBar, make_button


class WelcomePage(QWidget):
    choose_folder_requested = Signal()
    use_demo_requested = Signal()
    privacy_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(36, 28, 36, 28)
        outer.setSpacing(20)

        top = QHBoxLayout()
        top.addWidget(BrandMark(40))
        brand_col = QVBoxLayout()
        brand_col.setSpacing(0)
        name = QLabel("文件管理器")
        name.setObjectName("BrandName")
        sub = QLabel("课件整理 Agent · 安全执行版")
        sub.setObjectName("BrandSub")
        brand_col.addWidget(name)
        brand_col.addWidget(sub)
        top.addLayout(brand_col)
        top.addStretch(1)
        self.privacy_link = make_button("隐私与数据边界", "GhostButton")
        self.privacy_link.clicked.connect(self.privacy_requested)
        top.addWidget(self.privacy_link)
        outer.addLayout(top)

        outer.addItem(QSpacerItem(20, 14, QSizePolicy.Minimum, QSizePolicy.Fixed))
        hero = QVBoxLayout()
        hero.setSpacing(10)
        eyebrow = QLabel("先看清，再决定是否收好")
        eyebrow.setStyleSheet("color: #176B63; font-weight: 700; font-size: 13px;")
        title = QLabel("把上周的课件先整理成一份\n看得懂、能核对的计划。")
        title.setObjectName("WelcomeTitle")
        title.setWordWrap(True)
        subtitle = QLabel(
            "选择一个本地工作区，用自然语言说出整理要求。Agent 会先只读调查、必要时追问，"
            "再提交可核对的计划；只有你逐项勾选并确认后，本地执行器才会归档或隔离，且永不永久删除。"
        )
        subtitle.setObjectName("Subtitle")
        subtitle.setWordWrap(True)
        subtitle.setMaximumWidth(820)
        hero.addWidget(eyebrow)
        hero.addWidget(title)
        hero.addWidget(subtitle)
        outer.addLayout(hero)

        actions = QHBoxLayout()
        actions.setSpacing(12)
        self.choose_button = make_button("选择工作区文件夹", "PrimaryButton")
        self.choose_button.clicked.connect(self.choose_folder_requested)
        self.demo_button = make_button("用虚构示例体验", "SecondaryButton")
        self.demo_button.clicked.connect(self.use_demo_requested)
        actions.addWidget(self.choose_button)
        actions.addWidget(self.demo_button)
        actions.addStretch(1)
        outer.addLayout(actions)

        self.banner = Banner("", "warn")
        outer.addWidget(self.banner)
        self.progress = SpinnerBar()
        self.progress.setVisible(False)
        outer.addWidget(self.progress)
        self.busy_label = QLabel("")
        self.busy_label.setObjectName("Subtle")
        self.busy_label.setVisible(False)
        outer.addWidget(self.busy_label)

        cards = QHBoxLayout()
        cards.setSpacing(14)
        cards.addWidget(self._boundary_card(
            "01", "本地文件",
            "只扫描你授权的工作区内 PDF、PPTX、DOCX。跳过内部目录、链接、旧格式与其他文件。",
        ))
        cards.addWidget(self._boundary_card(
            "02", "云端模型",
            "只在发送任务或测试连接时访问你配置的服务；只发送必要相对路径、元数据、受控摘要与工具观察。",
        ))
        cards.addWidget(self._boundary_card(
            "03", "你的决定权",
            "模型只提出计划，不能直接写入。你勾选并确认后才会移动文件；结果可核对、可逆序撤销。",
        ))
        outer.addLayout(cards)
        outer.addStretch(1)

        footer = QLabel(
            "支持 Windows 10 22H2 / Windows 11 x64 · 示例文件全部为虚构课程资料 · "
            "未配置模型也可浏览文件库与历史"
        )
        footer.setObjectName("Subtle")
        footer.setWordWrap(True)
        outer.addWidget(footer)

    def _boundary_card(self, number: str, title: str, body: str) -> QFrame:
        card = Card()
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        number_label = QLabel(number)
        number_label.setStyleSheet(
            "color: #176B63; font-size: 12px; font-weight: 700; letter-spacing: 1px;"
        )
        title_label = QLabel(title)
        title_label.setObjectName("CardTitle")
        body_label = QLabel(body)
        body_label.setObjectName("Subtle")
        body_label.setWordWrap(True)
        body_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        card.body.addWidget(number_label)
        card.body.addWidget(title_label)
        card.body.addWidget(body_label)
        card.body.addStretch(1)
        return card

    def set_busy(self, busy: bool, message: str = "") -> None:
        self.choose_button.setEnabled(not busy)
        self.demo_button.setEnabled(not busy)
        if busy:
            self.progress.start()
            self.busy_label.setText(message)
            self.busy_label.setVisible(True)
        else:
            self.progress.stop()
            self.busy_label.clear()
            self.busy_label.setVisible(False)

    def show_error(self, message: str) -> None:
        self.banner.set_message(message, "error")

