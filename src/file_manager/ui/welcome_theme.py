"""首页（WelcomePage）的黑白两套配色。

两套方案共用同一张丝带线稿背景，只换配色与遮罩：
    dark  —— 「墨黑」：深墨底 + 冷白线，玻璃输入框，亮蓝主按钮
    light —— 「素白」：冷白底 + 石墨线，白色输入框，品牌蓝主按钮

配色在「设置 → 外观」里切换，不再放在首页右上角。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WelcomeScheme:
    key: str
    label: str
    hint: str
    base: str
    scrim: str
    scrim_stops: tuple[tuple[float, float], ...]
    bottom_start: float
    bottom_stops: tuple[tuple[float, float], ...]
    title: str
    eyebrow: str
    subtitle: str
    footer: str
    composer_bg: str
    composer_border: str
    composer_text: str
    composer_hint: str
    chip_bg: str
    chip_border: str
    chip_text: str
    chip_hover: str
    pill_bg: str
    pill_border: str
    pill_text: str
    card_bg: str
    card_base: str
    card_border: str
    card_number: str
    card_title: str
    card_body: str
    primary_bg: str
    primary_hover: str
    primary_text: str
    secondary_bg: str
    secondary_border: str
    secondary_text: str
    secondary_hover: str
    ghost_text: str
    ghost_hover: str
    brand_tile: str
    brand_page: str
    brand_fold: str
    brand_check: str
    mark_ink: str


DARK = WelcomeScheme(
    key="dark",
    label="墨黑",
    hint="深墨底 + 冷白线，适合投屏和夜间查看",
    base="#05080D",
    scrim="#04070B",
    scrim_stops=((0.0, 0.34), (0.36, 0.26), (0.68, 0.10), (1.0, 0.14)),
    bottom_start=0.56,
    bottom_stops=((0.0, 0.0), (1.0, 0.30)),
    title="#F3F8FB",
    eyebrow="#8FB0FF",
    subtitle="#ACBCC8",
    footer="#8DA0AC",
    composer_bg="rgba(11, 18, 28, 90%)",
    composer_border="rgba(255, 255, 255, 22%)",
    composer_text="#EDF4F9",
    composer_hint="#8092A1",
    chip_bg="rgba(255, 255, 255, 8%)",
    chip_border="rgba(255, 255, 255, 20%)",
    chip_text="#C9D8E3",
    chip_hover="rgba(255, 255, 255, 16%)",
    pill_bg="rgba(10, 17, 26, 58%)",
    pill_border="rgba(255, 255, 255, 18%)",
    pill_text="#B9C9D5",
    card_bg="rgba(9, 15, 22, 62%)",
    card_base="#0D151C",
    card_border="rgba(255, 255, 255, 16%)",
    card_number="#8FB0FF",
    card_title="#EEF4F8",
    card_body="#A0B2BF",
    primary_bg="#5C86F5",
    primary_hover="#7DA0FF",
    primary_text="#04102B",
    secondary_bg="rgba(255, 255, 255, 14%)",
    secondary_border="rgba(255, 255, 255, 34%)",
    secondary_text="#E8F1F6",
    secondary_hover="rgba(255, 255, 255, 17%)",
    ghost_text="#BACBD6",
    ghost_hover="rgba(255, 255, 255, 10%)",
    brand_tile="#5C86F5",
    brand_page="#061733",
    brand_fold="#C9DBFF",
    brand_check="#A9C4FF",
    mark_ink="#FFFFFF",
)

LIGHT = WelcomeScheme(
    key="light",
    label="素白",
    hint="冷白底 + 石墨线，适合白天和打印查看",
    base="#F2F6FC",
    scrim="#F2F6FC",
    scrim_stops=((0.0, 0.36), (0.36, 0.26), (0.68, 0.12), (1.0, 0.10)),
    bottom_start=0.56,
    bottom_stops=((0.0, 0.0), (1.0, 0.26)),
    title="#17222B",
    eyebrow="#3A6AE0",
    subtitle="#4F5D66",
    footer="#67757E",
    composer_bg="rgba(255, 255, 255, 96%)",
    composer_border="#D8E2F1",
    composer_text="#17222B",
    composer_hint="#8494A6",
    chip_bg="#F3F7FE",
    chip_border="#DCE5F2",
    chip_text="#33414A",
    chip_hover="#E7EEFB",
    pill_bg="rgba(255, 255, 255, 72%)",
    pill_border="#CCD8EA",
    pill_text="#3D4C63",
    card_bg="rgba(255, 255, 255, 94%)",
    card_base="#FFFFFF",
    card_border="#DDE5F1",
    card_number="#3A6AE0",
    card_title="#17222B",
    card_body="#5C6870",
    primary_bg="#3A6AE0",
    primary_hover="#2A54C4",
    primary_text="#FFFFFF",
    secondary_bg="rgba(255, 255, 255, 88%)",
    secondary_border="#B2C0D6",
    secondary_text="#17222B",
    secondary_hover="#EEF3FB",
    ghost_text="#3A6AE0",
    ghost_hover="#E4EBFC",
    brand_tile="#3A6AE0",
    brand_page="#FFFFFF",
    brand_fold="#E4EBFC",
    brand_check="#3A6AE0",
    mark_ink="#17222B",
)

SCHEMES: dict[str, WelcomeScheme] = {"dark": DARK, "light": LIGHT}
DEFAULT_SCHEME = "dark"


def scheme(key: str) -> WelcomeScheme:
    return SCHEMES.get(key, SCHEMES[DEFAULT_SCHEME])


def page_stylesheet(theme: WelcomeScheme) -> str:
    """只作用于首页的样式：用 QWidget#Page 前缀提高优先级，盖过全局 QSS。"""
    return f"""
QWidget#Page {{ background: transparent; }}
QWidget#Page QLabel#WelcomeTitle {{
    font-size: 36px;
    font-weight: 700;
    color: {theme.title};
}}
QWidget#Page QLabel#WelcomeEyebrow {{
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 3px;
    color: {theme.eyebrow};
}}
QWidget#Page QLabel#WelcomeSubtitle {{
    font-size: 14px;
    color: {theme.subtitle};
}}
QWidget#Page QLabel#WelcomeFooter {{
    font-size: 11px;
    color: {theme.footer};
}}
QWidget#Page QLabel#BrandName {{ color: {theme.title}; }}
QWidget#Page QLabel#HeroPill {{
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
    color: {theme.pill_text};
    background: {theme.pill_bg};
    border: 1px solid {theme.pill_border};
    border-radius: 9px;
    padding: 2px 9px;
}}
QWidget#Page QLabel#BrandSub {{ color: {theme.subtitle}; }}
QWidget#Page QLabel#Subtle {{ color: {theme.subtitle}; }}
QWidget#Page QFrame#Composer {{
    background: {theme.composer_bg};
    border: 1px solid {theme.composer_border};
    border-radius: 18px;
}}
QWidget#Page QFrame#Composer QPlainTextEdit#ComposerEdit {{
    background: transparent;
    border: none;
    color: {theme.composer_text};
    font-size: 15px;
    padding: 2px 2px;
    selection-background-color: {theme.primary_bg};
    selection-color: {theme.primary_text};
}}
QWidget#Page QFrame#Composer QPlainTextEdit#ComposerEdit:focus {{
    border: none;
    background: transparent;
}}
QWidget#Page QPushButton#ComposerChip {{
    min-height: 30px;
    padding: 0 13px;
    border-radius: 15px;
    background: {theme.chip_bg};
    border: 1px solid {theme.chip_border};
    color: {theme.chip_text};
    font-size: 12px;
    font-weight: 500;
}}
QWidget#Page QPushButton#ComposerChip:hover {{
    background: {theme.chip_hover};
}}
QWidget#Page QPushButton#ComposerChip:focus {{
    border: 2px solid {theme.eyebrow};
}}
QWidget#Page QPushButton#BoundaryChip {{
    min-height: 26px;
    padding: 0 12px;
    border-radius: 13px;
    background: {theme.pill_bg};
    border: 1px solid {theme.pill_border};
    color: {theme.pill_text};
    font-size: 11px;
}}
QWidget#Page QPushButton#BoundaryChip:hover {{
    background: {theme.chip_hover};
}}
QWidget#Page QPushButton#BoundaryChip:focus {{
    border: 2px solid {theme.eyebrow};
}}
QWidget#Page QLabel#HeroCardNumber {{
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 2px;
    color: {theme.card_number};
}}
QWidget#Page QLabel#HeroCardTitle {{
    font-size: 16px;
    font-weight: 700;
    color: {theme.card_title};
}}
QWidget#Page QLabel#HeroCardBody {{
    font-size: 12px;
    color: {theme.card_body};
}}
QWidget#Page QFrame#HeroCard {{
    background: {theme.card_bg};
    border: 1px solid {theme.card_border};
    border-radius: 14px;
}}
QWidget#Page QPushButton#PrimaryButton {{
    background: {theme.primary_bg};
    color: {theme.primary_text};
    border: 1px solid {theme.primary_bg};
    min-height: 42px;
    padding: 0 22px;
    font-weight: 700;
}}
QWidget#Page QPushButton#PrimaryButton:hover {{
    background: {theme.primary_hover};
    border-color: {theme.primary_hover};
}}
QWidget#Page QPushButton#PrimaryButton:focus {{
    background: {theme.primary_hover};
    border: 2px solid {theme.primary_text};
}}
QWidget#Page QPushButton#PrimaryButton:disabled {{
    background: {theme.card_bg};
    border-color: {theme.card_border};
    color: {theme.subtitle};
}}
QWidget#Page QPushButton#SecondaryButton {{
    background: {theme.secondary_bg};
    border: 1px solid {theme.secondary_border};
    color: {theme.secondary_text};
    min-height: 42px;
    padding: 0 18px;
}}
QWidget#Page QPushButton#SecondaryButton:hover {{
    background: {theme.secondary_hover};
}}
QWidget#Page QPushButton#SecondaryButton:focus {{
    border: 2px solid {theme.eyebrow};
}}
QWidget#Page QPushButton#GhostButton {{
    background: transparent;
    border: 1px solid transparent;
    color: {theme.ghost_text};
}}
QWidget#Page QPushButton#GhostButton:hover {{
    background: {theme.ghost_hover};
}}
QWidget#Page QPushButton#GhostButton:focus {{
    border: 2px solid {theme.eyebrow};
}}
"""


# 首页使用「墨黑」配色时，侧边栏与顶栏一起切换到夜色，避免亮色外框割裂深色画布。
NIGHT_SIDEBAR_QSS = """
QWidget#Sidebar {
    background: #0C141C;
    border-right: 1px solid #16222D;
}
QWidget#Sidebar QLabel#BrandName { color: #EDF4F8; }
QWidget#Sidebar QLabel#BrandSub { color: #7E8F9C; }
QWidget#Sidebar QLabel#BrandPill { color: #7E8F9C; border-color: #22303C; }
QWidget#Sidebar QLabel#WorkspaceCaption { color: #7E8F9C; }
QWidget#Sidebar QLabel#WorkspaceArrow { color: #7E8F9C; }
QWidget#Sidebar QLabel#NavSection { color: #6E8090; }
QWidget#Sidebar QLabel#WorkspaceName { color: #E4EDF3; }
QWidget#Sidebar QLabel#WorkspacePath { color: #8090A0; }
QWidget#Sidebar QFrame#SidebarDivider { color: #1B2A36; }
QWidget#Sidebar QPushButton#WorkspaceSwitcher {
    background: #111C26;
    border: 1px solid #1E2C38;
    color: #E4EDF3;
}
QWidget#Sidebar QPushButton#WorkspaceSwitcher:hover {
    background: #16232E;
    border-color: #2B4356;
}
QWidget#Sidebar QPushButton#WorkspaceSwitcher:focus {
    background: #16232E;
    border: 2px solid #7FA3FF;
}
QWidget#Sidebar QPushButton#NavButton { color: #A8B8C4; }
QWidget#Sidebar QPushButton#NavButton:hover { background: #16232E; }
QWidget#Sidebar QPushButton#NavButton:focus { background: #14243F; border: 2px solid #7FA3FF; }
QWidget#Sidebar QPushButton#NavButton:checked { background: #14243F; color: #8FB0FF; }
QWidget#Sidebar QPushButton#NavButton:disabled { color: #55646F; }
"""

NIGHT_TOPBAR_QSS = """
QFrame#TopBar {
    background: #0A1218;
    border-bottom: 1px solid #16222D;
}
QFrame#TopBar QLabel { color: #E7EEF3; }
QFrame#TopBar QLabel#Subtle { color: #7E8F9C; }
"""