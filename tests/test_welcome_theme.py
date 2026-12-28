from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from file_manager.ui.artwork import ASSET_DIR, HERO_FILES, hero_pixmap, scaled_hero
from file_manager.ui.settings_page import SettingsPage
from file_manager.ui.theme import apply_theme
from file_manager.ui.welcome_page import WelcomePage
from file_manager.ui.welcome_theme import DEFAULT_SCHEME, SCHEMES, page_stylesheet


def _luminance(value: str) -> float:
    value = value.lstrip("#")
    channels = [int(value[index : index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [
        channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    light, dark = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def test_two_schemes_offer_different_palettes_and_page_styles():
    dark, light = SCHEMES["dark"], SCHEMES["light"]
    assert DEFAULT_SCHEME in SCHEMES
    assert dark.label == "墨黑" and light.label == "素白"
    for attribute in ("title", "eyebrow", "subtitle", "card_bg", "card_border", "primary_bg"):
        assert getattr(dark, attribute) != getattr(light, attribute)
    for theme in (dark, light):
        sheet = page_stylesheet(theme)
        for selector in (
            "QWidget#Page QLabel#WelcomeTitle",
            "QWidget#Page QFrame#HeroCard",
            "QWidget#Page QPushButton#GhostButton:focus",
            "QWidget#Page QPushButton#PrimaryButton:focus",
        ):
            assert selector in sheet
        assert theme.title in sheet
        assert "SchemeChip" not in sheet


def test_welcome_text_keeps_aa_contrast_on_its_own_background():
    for theme in SCHEMES.values():
        assert _contrast(theme.title, theme.scrim) >= 7.0
        assert _contrast(theme.subtitle, theme.scrim) >= 4.5
        assert _contrast(theme.card_title, theme.card_base) >= 7.0
        assert _contrast(theme.card_body, theme.card_base) >= 4.5


def test_welcome_background_art_loads_for_both_schemes(qapp):
    for scheme, filename in HERO_FILES.items():
        path = ASSET_DIR / filename
        assert path.is_file(), f"缺少首页背景素材：{filename}"
        assert path.stat().st_size > 100_000
        pixmap = hero_pixmap(scheme)
        assert pixmap is not None and not pixmap.isNull()
        assert pixmap.width() > pixmap.height()
        scaled = scaled_hero(scheme, QSize(1064, 748), 1.0)
        assert scaled is not None
        assert (scaled.width(), scaled.height()) == (1064, 748)


def test_welcome_page_switches_scheme_without_losing_controls(qapp):
    page = WelcomePage()
    page.resize(1100, 760)
    page.show()
    for _ in range(3):
        qapp.processEvents()
    assert page.scheme == DEFAULT_SCHEME
    assert not hasattr(page, "scheme_buttons")  # 配色开关已挪到设置页
    page.set_scheme("light")
    assert page.scheme == "light"
    assert page.choose_button.isEnabled() and page.demo_button.isEnabled()
    shot = page.grab()
    assert not shot.isNull() and shot.width() == page.width()
    page.set_scheme("dark")
    assert page.scheme == "dark"
    page.close()
    qapp.processEvents()


def test_welcome_composer_submits_prompt(qapp):
    page = WelcomePage()
    page.resize(1100, 760)
    page.show()
    for _ in range(3):
        qapp.processEvents()
    seen: list[str] = []
    page.prompt_submitted.connect(seen.append)

    page.prompt.setPlainText("把上周的课件按课程归档")
    page.send_button.click()
    assert seen == ["把上周的课件按课程归档"]

    seen.clear()
    page.prompt.setPlainText("   ")
    page.send_button.click()
    assert seen == []

    page._use_preset("示例：把上周的课件按课程归档。")
    assert page.prompt.toPlainText().startswith("示例")
    QTest.keyClick(page.prompt, Qt.Key_Return)
    assert seen and seen[0].startswith("示例")

    page.close()
    qapp.processEvents()


def test_pending_landing_prompt_reaches_organize_input(make_context, tmp_path, qapp):
    from datetime import datetime, timedelta, timezone

    from file_manager.indexing.demo import create_or_reuse_demo_workspace
    from file_manager.ui.main_window import MainWindow

    sh = timezone(timedelta(hours=8), "CST")
    context = make_context()
    window = MainWindow(context)
    window.resize(1280, 800)
    window.show()
    for _ in range(3):
        qapp.processEvents()

    docs = tmp_path / "docs"
    docs.mkdir()
    demo = create_or_reuse_demo_workspace(
        now=datetime(2026, 12, 16, 14, 0, tzinfo=sh), destination_parent=docs
    ).root
    workspace = context.workspace_service.open_workspace(demo, is_demo=True)
    window._pending_prompt = "把上周的课件按课程归档"
    window._workspace_loaded(workspace, start_scan=False)
    for _ in range(3):
        qapp.processEvents()
    assert window.organize_page.input.toPlainText() == "把上周的课件按课程归档"
    assert window._pending_prompt == ""
    window.close()
    qapp.processEvents()


def test_settings_page_switches_appearance(make_context, qapp):
    page = SettingsPage(make_context())
    # v1.2 起“外观”不再是最后一节（后面追加了能力扩展相关分区），按标题定位
    titles = [page.section_title(index) for index in range(page.section_count())]
    assert "外观" in titles
    appearance_index = titles.index("外观")
    assert {"隐私模式与审计", "检索与识别", "版本与备份", "自动化与远程"} <= set(titles)
    page.set_section(appearance_index)
    assert page.section_stack.currentWidget() is not None
    for index in range(page.section_count()):
        page.set_section(index)
    page.set_section(appearance_index)
    page.set_appearance("light")
    assert page.appearance_buttons["light"].isChecked()
    assert not page.appearance_buttons["dark"].isChecked()
    seen: list[str] = []
    page.appearance_changed.connect(seen.append)
    page.appearance_buttons["dark"].click()
    assert seen == ["dark"]
    assert page.appearance_buttons["dark"].isChecked()
    assert "墨黑" in page.appearance_state.text()
    page.close()
    qapp.processEvents()
