from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import QApplication

COLORS = {
    "paper": "#F4F1EA",
    "sidebar": "#EDE9DF",
    "card": "#FFFEFA",
    "ink": "#17222B",
    "muted": "#5C6870",
    "line": "#DAD5CA",
    "green": "#176B63",
    "green_press": "#0F514B",
    "green_soft": "#E3F0EC",
    "success": "#176E4A",
    "amber": "#A45B08",
    "amber_soft": "#FFF1D9",
    "error": "#B1373D",
    "error_soft": "#FCE8E8",
    "white": "#FFFFFF",
    "soft_gray": "#F1EFE9",
}

QSS = """
QWidget {
    color: #17222B;
    font-size: 14px;
}
QMainWindow, QWidget#AppRoot, QWidget#Page {
    background: #F4F1EA;
}
QWidget#Sidebar {
    background: #EDE9DF;
    border-right: 1px solid #DAD5CA;
}
QFrame#Card, QFrame#PlanCard, QFrame#StatCard {
    background: #FFFEFA;
    border: 1px solid #DAD5CA;
    border-radius: 12px;
}
QFrame#SubtleCard {
    background: #F8F6F0;
    border: 1px solid #E5E0D6;
    border-radius: 10px;
}
QFrame#TopBar {
    background: #F8F6F0;
    border-bottom: 1px solid #DAD5CA;
}
QLabel#PageTitle {
    font-size: 24px;
    font-weight: 600;
    color: #17222B;
}
QLabel#WelcomeTitle {
    font-size: 32px;
    font-weight: 700;
    color: #17222B;
}
QLabel#SectionTitle {
    font-size: 16px;
    font-weight: 600;
    color: #17222B;
}
QLabel#CardTitle {
    font-size: 16px;
    font-weight: 600;
    color: #17222B;
}
QLabel#Metric {
    font-size: 28px;
    font-weight: 700;
    color: #176B63;
}
QLabel#Subtle, QLabel#Subtitle {
    color: #5C6870;
}
QLabel#BrandName {
    font-size: 17px;
    font-weight: 700;
    color: #17222B;
}
QLabel#BrandSub {
    font-size: 11px;
    color: #5C6870;
}
QLabel#WorkspaceName {
    font-size: 13px;
    font-weight: 600;
    color: #17222B;
}
QLabel#WorkspacePath {
    font-size: 11px;
    color: #5C6870;
}
QLabel#Mono {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
}
QPushButton {
    min-height: 36px;
    padding: 0 16px;
    border-radius: 8px;
    border: 1px solid #CFC9BD;
    background: #FFFEFA;
    color: #17222B;
    font-weight: 500;
}
QPushButton:hover {
    background: #F7F4ED;
    border-color: #B8B1A4;
}
QPushButton:pressed {
    background: #EEE9DE;
}
QPushButton:focus {
    border: 2px solid #176B63;
}
QPushButton:disabled {
    color: #556068;
    background: #EFECE5;
    border-color: #DDD7CD;
}
QPushButton#PrimaryButton {
    background: #176B63;
    color: white;
    border: 1px solid #176B63;
    min-height: 40px;
    padding: 0 20px;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background: #0F514B;
    border-color: #0F514B;
}
QPushButton#PrimaryButton:pressed {
    background: #0B433E;
}
QPushButton#PrimaryButton:focus {
    background: #0F514B;
    border: 2px solid #0B433E;
}
QPushButton#PrimaryButton:disabled {
    background: #A7BFBA;
    border-color: #A7BFBA;
    color: #0B433E;
}
QPushButton#SecondaryButton {
    background: #FFFEFA;
    border: 1px solid #BEB7AA;
    min-height: 40px;
}
QPushButton#SecondaryButton:hover {
    background: #F4F1EA;
}
QPushButton#SecondaryButton:focus {
    background: #F7FBF9;
    border: 2px solid #176B63;
}
QPushButton#GhostButton {
    background: transparent;
    border: 1px solid transparent;
    color: #176B63;
    padding: 0 10px;
}
QPushButton#GhostButton:hover {
    background: #E3F0EC;
}
QPushButton#GhostButton:focus {
    background: #E3F0EC;
    border: 2px solid #176B63;
}
QPushButton#DangerButton {
    background: transparent;
    border: 1px solid #D9A8AA;
    color: #B1373D;
}
QPushButton#DangerButton:hover {
    background: #FCE8E8;
}
QPushButton#DangerButton:focus {
    background: #FCE8E8;
    border: 2px solid #B1373D;
}
QPushButton#SuggestionChip {
    text-align: left;
    background: #F8F6F0;
    border: 1px solid #DAD5CA;
    border-radius: 9px;
    padding: 10px 12px;
    min-height: 38px;
    color: #33414A;
}
QPushButton#SuggestionChip:hover {
    background: #E3F0EC;
    border-color: #9ABBB5;
}
QPushButton#SuggestionChip:focus {
    background: #E3F0EC;
    border: 2px solid #176B63;
}
QPushButton#NavButton {
    background: transparent;
    border: none;
    border-radius: 8px;
    text-align: left;
    padding: 9px 12px;
    min-height: 40px;
    color: #3F4C54;
    font-weight: 500;
}
QPushButton#NavButton:hover {
    background: #E3DED3;
}
QPushButton#NavButton:focus {
    background: #E8F3EF;
    border: 2px solid #176B63;
}
QPushButton#NavButton:checked {
    background: #E3F0EC;
    color: #0F514B;
    font-weight: 700;
}
QPushButton#WorkspaceSwitcher {
    text-align: left;
    padding: 9px 10px;
    min-height: 54px;
    background: #FFFEFA;
    border: 1px solid #D5D0C5;
    border-radius: 10px;
}
QPushButton#WorkspaceSwitcher:hover {
    border-color: #98B8B1;
    background: #F9F7F2;
}
QPushButton#WorkspaceSwitcher:focus {
    border: 2px solid #176B63;
    background: #F9F7F2;
}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox {
    background: #FFFEFA;
    border: 1px solid #CFC9BD;
    border-radius: 8px;
    padding: 8px 10px;
    selection-background-color: #B9D8D1;
    selection-color: #17222B;
    min-height: 20px;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
    border: 2px solid #176B63;
    padding: 7px 9px;
}
QLineEdit:disabled, QTextEdit:disabled, QComboBox:disabled {
    background: #EFECE5;
    color: #4E5D65;
}
QComboBox::drop-down {
    border: none;
    width: 26px;
}
QComboBox QAbstractItemView {
    background: #FFFEFA;
    border: 1px solid #CFC9BD;
    selection-background-color: #E3F0EC;
    selection-color: #17222B;
    outline: 0;
}
QTableWidget {
    background: #FFFEFA;
    alternate-background-color: #FAF8F3;
    border: 1px solid #DAD5CA;
    border-radius: 10px;
    gridline-color: #ECE7DE;
    selection-background-color: #E3F0EC;
    selection-color: #17222B;
}
QTableWidget:focus {
    border: 2px solid #176B63;
}
QHeaderView::section {
    background: #F1EEE6;
    color: #4B5860;
    border: none;
    border-bottom: 1px solid #DAD5CA;
    padding: 9px 8px;
    font-weight: 600;
}
QTableWidget::item {
    padding: 8px;
    border-bottom: 1px solid #EEEAE2;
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
    background: #C8C2B6;
    border-radius: 4px;
    min-height: 30px;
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
    background: #C8C2B6;
    border-radius: 4px;
    min-width: 30px;
}
QProgressBar {
    border: none;
    background: #E6E1D7;
    border-radius: 3px;
    max-height: 6px;
    min-height: 6px;
    text-align: center;
}
QProgressBar::chunk {
    background: #176B63;
    border-radius: 3px;
}
QToolTip {
    background: #17222B;
    color: #FFFEFA;
    border: none;
    padding: 6px;
}
QTabWidget::pane {
    border: none;
    background: transparent;
}
QTabBar::tab {
    background: transparent;
    color: #5C6870;
    padding: 8px 14px;
    border-bottom: 2px solid transparent;
    font-weight: 500;
}
QTabBar::tab:selected {
    color: #0F514B;
    border-bottom: 2px solid #176B63;
    font-weight: 700;
}
QTabBar::tab:focus {
    color: #0F514B;
    background: #F8F6F0;
    border-bottom: 2px solid #176B63;
}
QListWidget {
    background: #FFFEFA;
    border: 1px solid #DAD5CA;
    border-radius: 10px;
    padding: 4px;
}
QListWidget:focus {
    border: 2px solid #176B63;
}
QListWidget::item {
    padding: 10px 8px;
    border-radius: 7px;
}
QListWidget::item:selected {
    background: #E3F0EC;
    color: #17222B;
}
QMenu {
    background: #FFFEFA;
    border: 1px solid #CFC9BD;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 8px 24px 8px 10px;
    border-radius: 5px;
}
QMenu::item:selected {
    background: #E3F0EC;
}
QSplitter::handle {
    background: transparent;
}
"""


def apply_theme(app: QApplication) -> None:
    preferred = "Microsoft YaHei UI"
    families = set(QFontDatabase.families())
    family = preferred if preferred in families else app.font().family()
    font = QFont(family, 10)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)


def color(name: str) -> QColor:
    return QColor(COLORS[name])

