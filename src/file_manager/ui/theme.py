from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

# 深色基线（对齐 ChatGPT 桌面版观感）：顶栏/侧边栏 #1B1B1B，内容区 #181818，
# 卡片与输入 #242424/#2A2A2A，描边 #2E2E2E~#3D3D3D，正文 #FFFFFF，弱化 #9F9F9F。
COLORS = {
    "paper": "#181818",
    "sidebar": "#1B1B1B",
    "card": "#242424",
    "ink": "#FFFFFF",
    "muted": "#9F9F9F",
    "line": "#2E2E2E",
    "brand": "#2A54C4",
    "brand_press": "#1F419E",
    "brand_soft": "#26364F",
    "accent": "#7DA2F7",
    "success": "#9FD3A9",
    "amber": "#E5C07B",
    "amber_soft": "#3A2F1B",
    "error": "#EF9A9A",
    "error_soft": "#3A2224",
    "white": "#FFFFFF",
    "soft_gray": "#2A2A2A",
}

QSS = """
QWidget {
    color: #FFFFFF;
    font-size: 14px;
}
QMainWindow, QWidget#AppRoot, QWidget#Page {
    background: #181818;
}
QWidget#Sidebar {
    background: #1B1B1B;
    border-right: 1px solid #262626;
}
QFrame#Card, QFrame#PlanCard, QFrame#StatCard {
    background: #242424;
    border: 1px solid #333333;
    border-radius: 12px;
}
QFrame#SubtleCard {
    background: #202020;
    border: 1px solid #2A2A2A;
    border-radius: 10px;
}
QFrame#TitleBar {
    background: #1B1B1B;
    border: none;
}
QPushButton#TitleBarButton {
    background: transparent;
    border: none;
    border-radius: 6px;
    min-width: 32px;
    max-width: 32px;
    min-height: 32px;
    max-height: 32px;
}
QPushButton#TitleBarButton:hover {
    background: #2E2E2E;
}
QPushButton#TitleBarButton:pressed {
    background: #333333;
}
QPushButton#TitleBarButton:disabled {
    background: transparent;
}
QPushButton#WinButton, QPushButton#WinClose {
    background: transparent;
    border: none;
    border-radius: 0;
    min-width: 46px;
    max-width: 46px;
    min-height: 40px;
    max-height: 40px;
}
QPushButton#WinButton:hover {
    background: #2E2E2E;
}
QPushButton#WinClose:hover {
    background: #C42B1C;
}
QMenuBar#AppMenuBar {
    background: transparent;
    border: none;
    padding: 0;
    margin: 0;
}
QMenuBar#AppMenuBar::item {
    background: transparent;
    color: #B4B4B4;
    padding: 11px 10px;
    border-radius: 6px;
    font-size: 13px;
}
QMenuBar#AppMenuBar::item:selected {
    background: #2E2E2E;
    color: #FFFFFF;
}
QMenuBar#AppMenuBar::item:pressed {
    background: #333333;
    color: #FFFFFF;
}
QPushButton#SideActionButton {
    background: #242424;
    border: 1px solid #2E2E2E;
    border-radius: 10px;
    text-align: center;
    padding: 9px 12px;
    min-height: 22px;
    color: #FFFFFF;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#SideActionButton:hover {
    background: #2C2C2C;
    border-color: #3A3A3A;
}
QPushButton#SideActionButton:focus {
    background: #262626;
    border: 2px solid #7DA2F7;
}
QPushButton#NewTaskOption {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    text-align: left;
    padding: 7px 10px;
    min-height: 22px;
    color: #C9C9C9;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#NewTaskOption:hover {
    background: #2A2A2A;
    color: #FFFFFF;
}
QPushButton#NewTaskOption:focus {
    background: #2A2A2A;
    border: 1px solid #7DA2F7;
}
QFrame#NewTaskBody {
    background: #1F1F1F;
    border: 1px solid #2A2A2A;
    border-radius: 10px;
}

QPushButton#HeaderWorkspace {
    background: transparent;
    border: none;
    border-radius: 8px;
    text-align: left;
    padding: 0;
    min-height: 32px;
    max-height: 32px;
}
QPushButton#HeaderWorkspace:hover {
    background: #262626;
}
QPushButton#HeaderWorkspace:focus {
    background: #262626;
    border: 2px solid #7DA2F7;
}
QLabel#HeaderWorkspaceName {
    font-size: 13px;
    font-weight: 600;
    color: #D9D9D9;
}
QFrame#TopBar {
    background: #181818;
    border-bottom: 1px solid #232323;
}
QLabel#PageTitle {
    font-size: 24px;
    font-weight: 600;
    color: #FFFFFF;
}
QLabel#WelcomeTitle {
    font-size: 32px;
    font-weight: 700;
    color: #FFFFFF;
}
QLabel#RowTitle {
    font-size: 14px;
    font-weight: 600;
    color: #FFFFFF;
}
QFrame#SettingsDivider {
    background: #2A2A2A;
    border: none;
    height: 1px;
    max-height: 1px;
}
QWidget#SettingsNav {
    background: #1B1B1B;
    border-right: 1px solid #262626;
}
QCheckBox#Switch {
    spacing: 0;
}
QCheckBox#Switch::indicator {
    width: 42px;
    height: 24px;
    border-radius: 12px;
    background: #3A3A3A;
    border: 1px solid #4A4A4A;
}
QCheckBox#Switch::indicator:checked {
    background: #2A54C4;
    border: 1px solid #2A54C4;
}
QCheckBox#Switch::indicator:focus {
    border: 2px solid #7DA2F7;
}
QLabel#SectionTitle {
    font-size: 16px;
    font-weight: 600;
    color: #FFFFFF;
}
QLabel#CardTitle {
    font-size: 16px;
    font-weight: 600;
    color: #FFFFFF;
}
QLabel#Metric {
    font-size: 28px;
    font-weight: 700;
    color: #7DA2F7;
}
QLabel#Subtle, QLabel#Subtitle {
    color: #9F9F9F;
}
QLabel#BrandName {
    font-size: 15px;
    font-weight: 700;
    color: #FFFFFF;
}
QLabel#BrandSub {
    font-size: 11px;
    color: #8A8A8A;
}
QLabel#BrandPill {
    font-size: 9px;
    font-weight: 700;
    letter-spacing: 1px;
    color: #8E8E8E;
    border: 1px solid #333333;
    border-radius: 4px;
    padding: 1px 5px;
}
QLabel#WorkspaceCaption {
    font-size: 10px;
    color: #8A8A8A;
    font-weight: 600;
}
QLabel#WorkspaceArrow {
    font-size: 11px;
    color: #8A8A8A;
}
QLabel#NavSection {
    font-size: 10px;
    color: #767676;
    font-weight: 700;
    letter-spacing: 1px;
    padding: 6px 8px 0 8px;
}
QFrame#SidebarDivider {
    color: #2A2A2A;
}
QLabel#WorkspaceName {
    font-size: 13px;
    font-weight: 600;
    color: #FFFFFF;
}
QLabel#WorkspacePath {
    font-size: 11px;
    color: #8A8A8A;
}
QLabel#Mono {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    color: #C9C9C9;
}
QPushButton {
    min-height: 36px;
    padding: 0 16px;
    border-radius: 8px;
    border: 1px solid #3D3D3D;
    background: #2A2A2A;
    color: #FFFFFF;
    font-weight: 500;
}
QPushButton:hover {
    background: #333333;
    border-color: #4A4A4A;
}
QPushButton:pressed {
    background: #3A3A3A;
}
QPushButton:focus {
    border: 2px solid #7DA2F7;
}
QPushButton:disabled {
    color: #6F6F6F;
    background: #242424;
    border-color: #2E2E2E;
}
QPushButton#PrimaryButton {
    background: #FFFFFF;
    color: #171717;
    border: 1px solid #FFFFFF;
    min-height: 40px;
    padding: 0 20px;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background: #FFFFFF;
    border-color: #FFFFFF;
}
QPushButton#PrimaryButton:pressed {
    background: #D9D9D9;
}
QPushButton#PrimaryButton:focus {
    background: #FFFFFF;
    border: 2px solid #7DA2F7;
}
QPushButton#PrimaryButton:disabled {
    background: #3A3A3A;
    border-color: #3A3A3A;
    color: #6F6F6F;
}
QPushButton#SecondaryButton {
    background: #2A2A2A;
    border: 1px solid #3D3D3D;
    min-height: 40px;
}
QPushButton#SecondaryButton:hover {
    background: #333333;
}
QPushButton#SecondaryButton:focus {
    background: #333333;
    border: 2px solid #7DA2F7;
}
QPushButton#GhostButton {
    background: transparent;
    border: 1px solid transparent;
    color: #7DA2F7;
    padding: 0 10px;
}
QPushButton#GhostButton:hover {
    background: #262626;
}
QPushButton#GhostButton:focus {
    background: #262626;
    border: 2px solid #7DA2F7;
}
QPushButton#DangerButton {
    background: transparent;
    border: 1px solid #6B3A3D;
    color: #EF9A9A;
}
QPushButton#DangerButton:hover {
    background: #3A2224;
}
QPushButton#DangerButton:focus {
    background: #3A2224;
    border: 2px solid #EF9A9A;
}
QPushButton#AppearanceOption {
    text-align: left;
    padding: 14px 16px;
    border-radius: 12px;
    background: #242424;
    border: 1px solid #333333;
    color: #FFFFFF;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#AppearanceOption:hover {
    border-color: #4A4A4A;
    background: #2A2A2A;
}
QPushButton#AppearanceOption:checked {
    background: #26364F;
    border: 2px solid #7DA2F7;
}
QPushButton#AppearanceOption:focus {
    border: 2px solid #7DA2F7;
}
QPushButton#SuggestionChip {
    text-align: left;
    background: #242424;
    border: 1px solid #333333;
    border-radius: 9px;
    padding: 10px 12px;
    min-height: 38px;
    color: #C9C9C9;
}
QPushButton#SuggestionChip:hover {
    background: #2E2E2E;
    border-color: #3D3D3D;
}
QPushButton#SuggestionChip:focus {
    background: #2E2E2E;
    border: 2px solid #7DA2F7;
}
QPushButton#NavButton {
    background: transparent;
    border: none;
    border-radius: 8px;
    text-align: left;
    padding: 7px 12px;
    min-height: 22px;
    color: #B4B4B4;
    font-weight: 500;
}
QPushButton#NavButton:hover {
    background: #262626;
}
QPushButton#NavButton:focus {
    background: #262626;
    border: 2px solid #7DA2F7;
}
QPushButton#NavButton:checked {
    background: #2E2E2E;
    color: #FFFFFF;
    font-weight: 700;
}
QPushButton#NavButton:disabled {
    color: #565656;
}
QPushButton#WorkspaceSwitcher {
    text-align: left;
    padding: 9px 10px;
    min-height: 54px;
    background: #242424;
    border: 1px solid #333333;
    border-radius: 10px;
}
QPushButton#WorkspaceSwitcher:hover {
    border-color: #4A4A4A;
    background: #2A2A2A;
}
QPushButton#WorkspaceSwitcher:focus {
    border: 2px solid #7DA2F7;
    background: #2A2A2A;
}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox {
    background: #2A2A2A;
    border: 1px solid #3D3D3D;
    border-radius: 8px;
    padding: 8px 10px;
    selection-background-color: #3D5583;
    selection-color: #FFFFFF;
    min-height: 20px;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
    border: 2px solid #7DA2F7;
    padding: 7px 9px;
}
QLineEdit:disabled, QTextEdit:disabled, QComboBox:disabled {
    background: #242424;
    color: #6F6F6F;
}
QComboBox::drop-down {
    border: none;
    width: 26px;
}
QComboBox QAbstractItemView {
    background: #2A2A2A;
    border: 1px solid #3D3D3D;
    selection-background-color: #3D5583;
    selection-color: #FFFFFF;
    outline: 0;
}
QTableWidget {
    background: #202020;
    alternate-background-color: #242424;
    border: 1px solid #2E2E2E;
    border-radius: 10px;
    gridline-color: #2A2A2A;
    selection-background-color: #3D5583;
    selection-color: #FFFFFF;
}
QTableWidget:focus {
    border: 2px solid #7DA2F7;
}
QHeaderView::section {
    background: #242424;
    color: #9F9F9F;
    border: none;
    border-bottom: 1px solid #2E2E2E;
    padding: 9px 8px;
    font-weight: 600;
}
QTableWidget::item {
    padding: 8px;
    border-bottom: 1px solid #262626;
}
QScrollArea {
    border: none;
    background: transparent;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #3D3D3D;
    border-radius: 4px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background: #4A4A4A;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
}
QScrollBar::handle:horizontal {
    background: #3D3D3D;
    border-radius: 4px;
    min-width: 30px;
}
QScrollBar::handle:horizontal:hover {
    background: #4A4A4A;
}
QProgressBar {
    border: none;
    background: #2A2A2A;
    border-radius: 3px;
    max-height: 6px;
    min-height: 6px;
    text-align: center;
}
QProgressBar::chunk {
    background: #7DA2F7;
    border-radius: 3px;
}
QToolTip {
    background: #2E2E2E;
    color: #FFFFFF;
    border: 1px solid #3D3D3D;
    padding: 6px;
}
QTabWidget::pane {
    border: none;
    background: transparent;
}
QTabBar {
    background: transparent;
    border: none;
}
QTabBar::tab {
    background: transparent;
    color: #9F9F9F;
    padding: 8px 14px;
    border-bottom: 2px solid transparent;
    font-weight: 500;
}
QTabBar::tab:selected {
    color: #FFFFFF;
    border-bottom: 2px solid #7DA2F7;
    font-weight: 700;
}
QTabBar::tab:focus {
    color: #FFFFFF;
    background: #262626;
    border-bottom: 2px solid #7DA2F7;
}
QListWidget {
    background: #242424;
    border: 1px solid #333333;
    border-radius: 10px;
    padding: 4px;
}
QListWidget:focus {
    border: 2px solid #7DA2F7;
}
QListWidget::item {
    padding: 10px 8px;
    border-radius: 7px;
}
QListWidget::item:selected {
    background: #2E2E2E;
    color: #FFFFFF;
}
QMenu {
    background: #2A2A2A;
    border: 1px solid #3D3D3D;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 8px 24px 8px 10px;
    border-radius: 5px;
    color: #FFFFFF;
}
QMenu::item:selected {
    background: #383838;
}
QMenu::item:disabled {
    color: #6F6F6F;
}
QMenu::separator {
    height: 1px;
    background: #333333;
    margin: 5px 8px;
}
QSplitter::handle {
    background: transparent;
}

/* 整理页：对话式输入区 */
QFrame#DialogComposer {
    background: #2A2A2A;
    border: 1px solid #3D3D3D;
    border-radius: 18px;
}
QFrame#DialogComposer[focused="true"] {
    border: 1px solid #7DA2F7;
}
QFrame#DialogComposer QTextEdit#DialogInput {
    background: transparent;
    border: none;
    color: #FFFFFF;
    font-size: 15px;
    padding: 2px;
    selection-background-color: #3D5583;
    selection-color: #FFFFFF;
}
QFrame#DialogComposer QTextEdit#DialogInput:focus {
    border: none;
    background: transparent;
}
QFrame#DialogComposer QTextEdit#DialogInput:disabled {
    color: #6F6F6F;
    background: transparent;
}
QPushButton#DialogChip {
    min-height: 30px;
    padding: 0 13px;
    border-radius: 15px;
    background: #2E2E2E;
    border: 1px solid #3D3D3D;
    color: #C9C9C9;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#DialogChip:hover {
    background: #363636;
    border: 1px solid #4A4A4A;
}
QPushButton#DialogChip:focus {
    border: 1px solid #7DA2F7;
}
QPushButton#DialogChip:disabled {
    background: #262626;
    color: #6F6F6F;
}
QLabel#OrganizeEyebrow {
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 3px;
    color: #7DA2F7;
}
QLabel#OrganizeHeroTitle {
    font-size: 32px;
    font-weight: 600;
    letter-spacing: 1px;
    color: #FFFFFF;
}
QLabel#OrganizeHeroSub {
    font-size: 13px;
    color: #9F9F9F;
}
"""


# 首页切到「素白」配色时，外壳（顶栏 / 侧边栏 / 工作区头条）一起换浅色，
# 避免白画布外面套一圈黑框。只覆盖外壳，页面内部的深色 QSS 不受影响。
LIGHT_SHELL_QSS = """
QWidget#AppRoot {
    background: #F2F6FC;
}
QFrame#TitleBar {
    background: #F2F6FC;
    border-bottom: 1px solid #E1E8F3;
}
QPushButton#TitleBarButton:hover {
    background: #E4EBF8;
}
QPushButton#TitleBarButton:pressed {
    background: #D8E3F4;
}
QPushButton#WinButton:hover {
    background: #E4EBF8;
}
QPushButton#WinClose:hover {
    background: #D64541;
}
QMenuBar#AppMenuBar::item {
    color: #3D4B58;
}
QMenuBar#AppMenuBar::item:selected {
    background: #E4EBF8;
    color: #17222B;
}
QMenuBar#AppMenuBar::item:pressed {
    background: #D8E3F4;
    color: #17222B;
}
QWidget#Sidebar {
    background: #FFFFFF;
    border-right: 1px solid #E1E8F3;
}
QWidget#Sidebar QLabel#BrandName { color: #17222B; }
QWidget#Sidebar QLabel#BrandSub { color: #7A8894; }
QWidget#Sidebar QLabel#BrandPill { color: #6B7885; border-color: #D9E2EF; }
QWidget#Sidebar QLabel#WorkspaceCaption { color: #7A8894; }
QWidget#Sidebar QLabel#WorkspaceArrow { color: #7A8894; }
QWidget#Sidebar QLabel#NavSection { color: #7A8894; }
QWidget#Sidebar QLabel#WorkspaceName { color: #17222B; }
QWidget#Sidebar QLabel#WorkspacePath { color: #7A8894; }
QWidget#Sidebar QFrame#SidebarDivider { color: #E1E8F3; }
QWidget#Sidebar QPushButton#SideActionButton {
    background: #EDF2FA;
    border: 1px solid #DCE5F2;
    color: #17222B;
}
QWidget#Sidebar QPushButton#SideActionButton:hover {
    background: #E3EBF8;
    border-color: #CBD9EC;
}
QWidget#Sidebar QPushButton#SideActionButton:focus {
    border: 2px solid #3A6AE0;
}
QWidget#Sidebar QPushButton#NewTaskOption {
    color: #33414A;
}
QWidget#Sidebar QPushButton#NewTaskOption:hover {
    background: #F0F4FB;
}
QWidget#Sidebar QPushButton#NewTaskOption:focus {
    border: 1px solid #3A6AE0;
    background: #F0F4FB;
}
QWidget#Sidebar QFrame#NewTaskBody {
    background: #FAFCFE;
    border: 1px solid #E4EAF3;
}
QWidget#Sidebar QPushButton#WorkspaceSwitcher {
    background: #F6F9FE;
    border: 1px solid #DCE5F2;
}
QWidget#Sidebar QPushButton#WorkspaceSwitcher:hover {
    background: #EEF3FB;
    border-color: #C9D7EC;
}
QWidget#Sidebar QPushButton#NavButton {
    color: #33414A;
}
QWidget#Sidebar QPushButton#NavButton:hover {
    background: #F0F4FB;
}
QWidget#Sidebar QPushButton#NavButton:focus {
    background: #E7EEFB;
    border: 2px solid #3A6AE0;
}
QWidget#Sidebar QPushButton#NavButton:checked {
    background: #E4EBFC;
    color: #2A54C4;
}
QWidget#Sidebar QPushButton#NavButton:disabled {
    color: #A9B4C0;
}
QFrame#TopBar {
    background: #FFFFFF;
    border-bottom: 1px solid #E1E8F3;
}
QFrame#TopBar QLabel { color: #17222B; }
QFrame#TopBar QLabel#Subtle { color: #7A8894; }
QFrame#TopBar QLabel#HeaderWorkspaceName { color: #17222B; }
QPushButton#HeaderWorkspace:hover { background: #F0F4FB; }
QFrame#TopBar QPushButton#GhostButton { color: #2A54C4; }
QFrame#TopBar QPushButton#GhostButton:hover { background: #EDF2FA; }
"""


def apply_theme(app: QApplication) -> None:
    preferred = "Microsoft YaHei UI"
    families = set(QFontDatabase.families())
    family = preferred if preferred in families else app.font().family()
    font = QFont(family, 10)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    app.setStyle("Fusion")
    palette = app.palette()
    roles = {
        QPalette.Window: "#181818",
        QPalette.WindowText: "#FFFFFF",
        QPalette.Base: "#2A2A2A",
        QPalette.AlternateBase: "#242424",
        QPalette.Text: "#FFFFFF",
        QPalette.PlaceholderText: "#8A8A8A",
        QPalette.Button: "#2A2A2A",
        QPalette.ButtonText: "#FFFFFF",
        QPalette.BrightText: "#FFFFFF",
        QPalette.Highlight: "#3D5583",
        QPalette.HighlightedText: "#FFFFFF",
        QPalette.Link: "#7DA2F7",
        QPalette.ToolTipBase: "#2E2E2E",
        QPalette.ToolTipText: "#FFFFFF",
        QPalette.Mid: "#333333",
        QPalette.Dark: "#262626",
        QPalette.Midlight: "#3D3D3D",
        QPalette.Light: "#3D3D3D",
        QPalette.Shadow: "#101010",
    }
    for role, hex_color in roles.items():
        palette.setColor(role, QColor(hex_color))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        palette.setColor(QPalette.Disabled, role, QColor("#6F6F6F"))
    app.setPalette(palette)
    app.setStyleSheet(QSS)


def color(name: str) -> QColor:
    return QColor(COLORS[name])
