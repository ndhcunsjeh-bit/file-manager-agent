from __future__ import annotations

import logging

from file_manager import __version__
from file_manager.diagnostics import collect_self_check
from file_manager.logging_config import configure_logging
from file_manager.ui.theme import COLORS, QSS


def _contrast(first: str, second: str) -> float:
    def luminance(value: str) -> float:
        value = value.lstrip("#")
        channels = [int(value[index : index + 2], 16) / 255 for index in (0, 2, 4)]
        linear = [
            channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4
            for channel in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_frozen_self_check_runs_isolated_runtime_checks():
    report = collect_self_check()
    assert report["ok"] is True
    assert report["version"] == __version__ == "1.4.3"
    assert report["checks"]["qt"]["widgets"] is True
    assert report["checks"]["qt_image_reader"]["ok"] is True
    assert report["checks"]["qt_image_reader"]["format"] == "png"
    assert report["checks"]["credential_backend"]["ok"] is True
    assert report["checks"]["database"]["migrated"] is True
    assert report["checks"]["demo_scan"]["supported_files"] == 23
    parsers = report["checks"]["document_parsers"]
    assert parsers["ok"] is True
    for extension in ("pdf", "pptx", "docx"):
        assert parsers["status_by_extension"][extension]["parsed"] > 0
    # v1.2.0：能力层自检（目录索引、自然语言检索、快照与差异、审计哈希链）
    capabilities = report["checks"]["capabilities"]
    assert capabilities["ok"] is True
    assert capabilities["entries"] >= 3
    assert capabilities["search_hits"] >= 1
    assert capabilities["diff"]["modified"] == 1
    assert capabilities["audit"] >= 1
    assert capabilities["model_ready"] is False, "自检不得依赖真实模型"
    # v1.3.0：智能截图自检（收集 → 本地命名 → 近似重复 → 隔离 → 恢复）
    shots = report["checks"]["screenshot_intelligence"]
    assert shots["ok"] is True
    assert shots["collected"] == 2 and shots["named"] == 2
    assert shots["near_groups"] >= 1
    assert shots["quarantined"] == 1 and shots["restored"] == 1


def test_theme_keeps_visible_focus_and_aa_text_contrast():
    assert "* {\n    outline: 0;" not in QSS
    for selector in (
        "QPushButton#PrimaryButton:focus",
        "QPushButton#SecondaryButton:focus",
        "QPushButton#NavButton:focus",
        "QTableWidget:focus",
        "QListWidget:focus",
        "QLineEdit:focus",
    ):
        assert selector in QSS
    passing_pairs = [
        (COLORS["ink"], COLORS["paper"]),
        (COLORS["ink"], COLORS["card"]),
        (COLORS["muted"], COLORS["paper"]),
        (COLORS["muted"], COLORS["card"]),
        (COLORS["white"], COLORS["brand"]),
        (COLORS["white"], COLORS["brand_press"]),
        (COLORS["success"], COLORS["brand_soft"]),
        (COLORS["amber"], COLORS["amber_soft"]),
        (COLORS["error"], COLORS["error_soft"]),
    ]
    for foreground, background in passing_pairs:
        assert _contrast(foreground, background) >= 4.5
    # Disabled/hint states were darkened in round 3 to remain readable too.
    assert _contrast("#5A6B80", "#EAF0F9") >= 4.5
    assert _contrast("#1F419E", "#AEBCE4") >= 4.5
    assert _contrast("#4E5F76", "#EAF0F9") >= 4.5


def test_logging_rotates_and_redacts_secrets(tmp_path):
    log_path = configure_logging(tmp_path / "logs")
    logger = logging.getLogger("file_manager.test_rotation")
    padding = "x" * 1400
    for index in range(1800):
        logger.info(
            "rotation line=%s header=Bearer abc.def.ghi key=sk-1234567890abcdef %s",
            index,
            padding,
        )
    handlers = [handler for handler in logging.getLogger().handlers if getattr(handler, "_file_manager_handler", False)]
    for handler in handlers:
        handler.flush()
        handler.close()
        logging.getLogger().removeHandler(handler)
    rotated = sorted(path.name for path in (tmp_path / "logs").glob("app.log*"))
    assert "app.log" in rotated
    assert any(name.startswith("app.log.") for name in rotated)
    assert len(rotated) <= 4  # app.log + backupCount=3
    for name in rotated:
        text = (tmp_path / "logs" / name).read_text(encoding="utf-8")
        assert "abc.def.ghi" not in text
        assert "sk-1234567890abcdef" not in text
        assert "[REDACTED]" in text
        assert (tmp_path / "logs" / name).stat().st_size <= 2 * 1024 * 1024 + 4096
