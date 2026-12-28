from __future__ import annotations

import logging
import sys
import time

from file_manager import APP_NAME, __version__
from file_manager.app_context import build_context
from file_manager.config import ensure_app_paths
from file_manager.logging_config import configure_logging


def run(argv: list[str] | None = None) -> int:
    t0 = time.perf_counter()
    paths = ensure_app_paths()
    configure_logging(paths.log_dir)
    logger = logging.getLogger(__name__)

    from PySide6.QtWidgets import QApplication, QMessageBox

    from file_manager.ui import branding
    from file_manager.ui.main_window import MainWindow
    from file_manager.ui.theme import apply_theme

    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("FileManagerAgent")
    apply_theme(app)
    app.setWindowIcon(branding.app_icon())
    t1 = time.perf_counter()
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
    t2 = time.perf_counter()
    # 退出时优雅停止后台监控线程、截图后台管理线程与远程控制接口，避免残留监听端口
    app.aboutToQuit.connect(context.capabilities.shutdown)
    app.aboutToQuit.connect(context.screenshot_service.shutdown)
    window = MainWindow(context)
    t3 = time.perf_counter()
    window.show()
    if context.screenshot_service.background_enabled():
        context.screenshot_service.start_background()
    logger.info(
        "application started version=%s startup_ms: qt_theme=%.0f context=%.0f ui_build=%.0f show=%.0f",
        __version__,
        1000 * (t1 - t0),
        1000 * (t2 - t1),
        1000 * (t3 - t2),
        1000 * (time.perf_counter() - t3),
    )
    return app.exec()

