from __future__ import annotations

import logging
import sys

from file_manager import APP_NAME, __version__
from file_manager.app_context import build_context
from file_manager.config import ensure_app_paths
from file_manager.logging_config import configure_logging


def run(argv: list[str] | None = None) -> int:
    paths = ensure_app_paths()
    configure_logging(paths.log_dir)
    logger = logging.getLogger(__name__)

    from PySide6.QtWidgets import QApplication, QMessageBox

    from file_manager.ui.main_window import MainWindow
    from file_manager.ui.theme import apply_theme

    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("FileManagerAgent")
    apply_theme(app)
    try:
        context = build_context(paths=paths)
    except Exception as exc:
        logger.exception("failed to initialize application context")
        QMessageBox.critical(
            None,
            "无法打开应用",
            f"本地数据库初始化失败：{exc}\n\n没有修改任何工作区文件。请检查本地数据目录权限后重试。",
        )
        return 1
    window = MainWindow(context)
    window.show()
    logger.info("application started version=%s", __version__)
    return app.exec()

