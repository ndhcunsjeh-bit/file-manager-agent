from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from file_manager.app_context import AppContext
from file_manager.core.errors import AppError
from file_manager.core.schemas import WorkspaceRecord
from file_manager.services.execution_service import UndoOutcome
from file_manager.ui.widgets import Badge, Banner, Card, SpinnerBar, make_button
from file_manager.ui.workers import FunctionWorker, start_worker


def _local_time(value: str | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return value


class QuarantinePage(QWidget):
    changed = Signal()

    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self.items: list[dict] = []
        self._busy = False
        self._worker: FunctionWorker | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title = QLabel("隔离区")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "这里只列出经你确认后移入隔离区的完全重复副本。隔离是移动，不会删除内容；可逐项恢复到原位置。"
        )
        subtitle.setObjectName("Subtitle")
        subtitle.setWordWrap(True)
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)
        self.count_badge = Badge("0 项隔离", "neutral")
        header.addWidget(self.count_badge, 0, Qt.AlignTop)
        root.addLayout(header)

        self.banner = Banner("", "info")
        root.addWidget(self.banner)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["文件", "原位置", "隔离时间", "关联任务", "完整 SHA-256（前 12 位）"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.itemSelectionChanged.connect(self._update_detail)
        root.addWidget(self.table, 1)

        self.detail_card = Card()
        self.detail_title = QLabel("选择一项隔离记录查看详情")
        self.detail_title.setObjectName("SectionTitle")
        self.detail_title.setWordWrap(True)
        self.detail_body = QLabel("")
        self.detail_body.setObjectName("Subtle")
        self.detail_body.setWordWrap(True)
        self.detail_body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail_card.body.addWidget(self.detail_title)
        self.detail_card.body.addWidget(self.detail_body)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.restore_button = make_button("恢复到原位置", "PrimaryButton")
        self.restore_button.setEnabled(False)
        self.restore_button.clicked.connect(self._restore_clicked)
        self.open_button = make_button("打开隔离目录", "SecondaryButton")
        self.open_button.clicked.connect(self._open_quarantine_dir)
        self.refresh_button = make_button("刷新", "GhostButton")
        self.refresh_button.clicked.connect(self.refresh)
        actions.addWidget(self.restore_button)
        actions.addWidget(self.open_button)
        actions.addWidget(self.refresh_button)
        actions.addStretch(1)
        self.detail_card.body.addLayout(actions)
        self.progress_bar = SpinnerBar()
        self.progress_bar.setVisible(False)
        self.detail_card.body.addWidget(self.progress_bar)
        root.addWidget(self.detail_card)

    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        self.banner.clear()
        self.refresh()

    def refresh(self, select_operation_id: str | None = None) -> None:
        self.items = (
            self.context.execution_service.list_quarantined(self.workspace.id)
            if self.workspace is not None
            else []
        )
        self.count_badge.setText(f"{len(self.items)} 项隔离")
        self.count_badge.set_tone("amber" if self.items else "neutral")
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        target_row = 0
        for row, item in enumerate(self.items):
            self.table.insertRow(row)
            self.table.setRowHeight(row, 44)
            filename = item["original_rel_path"].rsplit("/", 1)[-1]
            values = [
                filename,
                item["original_rel_path"],
                _local_time(item.get("quarantined_at")),
                f"{item['task_id']} · {item['task_command']}",
                str(item.get("sha256") or "")[:12],
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                cell.setData(Qt.UserRole, item["operation_id"])
                self.table.setItem(row, column, cell)
            if select_operation_id and item["operation_id"] == select_operation_id:
                target_row = row
        for index, width in enumerate([200, 250, 140, 260]):
            self.table.setColumnWidth(index, width)
        self.table.blockSignals(False)
        if self.items:
            self.table.selectRow(target_row)
        else:
            self._update_detail()
        self.restore_button.setEnabled(bool(self.items) and not self._busy)
        self.refresh_button.setEnabled(not self._busy)

    def _selected_item(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.items):
            return None
        return self.items[row]

    def _update_detail(self) -> None:
        item = self._selected_item()
        if item is None:
            if not self.items:
                self.detail_title.setText("当前没有隔离文件")
                self.detail_body.setText(
                    "当你在计划预览中勾选并确认“隔离重复副本”后，完全重复且多余的副本会出现在这里。"
                    "它们只是被移动到工作区内的 .file_manager/quarantine/<task_id>/，不会被删除或自动过期。"
                )
            else:
                self.detail_title.setText("请选择一项隔离记录")
                self.detail_body.setText("")
            self.restore_button.setEnabled(False)
            return
        self.detail_title.setText(Path(item["original_rel_path"]).name)
        self.detail_body.setText(
            f"原位置：{item['original_rel_path']}\n"
            f"隔离位置：{item['quarantine_rel_path']}\n"
            f"保留项：{item.get('keep_rel_path') or '由完整 SHA-256 规则确定的保留副本'}\n"
            f"隔离时间：{_local_time(item.get('quarantined_at'))}\n"
            f"关联任务：{item['task_id']} · {item['task_command']}\n"
            f"完整 SHA-256：{item.get('sha256') or '—'}"
        )
        self.restore_button.setEnabled(not self._busy)

    def _restore_clicked(self) -> None:
        if self._busy:
            return
        item = self._selected_item()
        if item is None:
            return
        answer = QMessageBox.question(
            self,
            "恢复隔离文件",
            f"将把以下文件移回原位置：\n\n{item['original_rel_path']}\n\n"
            "若原位置已被占用，不会覆盖任何新文件，会如实报告失败。"
            "若隔离后被编辑，会先再次确认。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self._launch_restore(item["operation_id"], confirm_modified=False)

    def _launch_restore(self, operation_id: str, *, confirm_modified: bool) -> None:
        self._busy = True
        self.restore_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.progress_bar.start()
        self.banner.set_message("正在核对并恢复隔离文件，不会覆盖任何已有文件…", "info")
        self._worker = start_worker(
            self,
            lambda progress, event: self.context.execution_service.restore_quarantined(
                operation_id,
                confirm_modified=confirm_modified,
                progress=progress,
            ),
            on_success=lambda outcome, oid=operation_id: self._restore_finished(oid, outcome),
            on_error=self._restore_failed,
        )

    def _restore_finished(self, operation_id: str, outcome: object) -> None:
        self._busy = False
        self._worker = None
        self.progress_bar.stop()
        if isinstance(outcome, UndoOutcome) and outcome.requires_confirmation:
            details = "\n".join(
                f"• {item['current_rel_path']}" for item in outcome.edited_items
            )
            answer = QMessageBox.warning(
                self,
                "文件在隔离后被编辑",
                f"检测到以下文件内容在执行整理后被修改，哈希与隔离时不同：\n\n{details}\n\n"
                "继续恢复会把修改后的内容移回原位置；原位置仍需空闲。是否继续？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer == QMessageBox.Yes:
                self._launch_restore(operation_id, confirm_modified=True)
                return
            self.banner.set_message("已取消恢复，文件仍在隔离区，未被修改或删除。", "warn")
            self.refresh(select_operation_id=operation_id)
            return
        if isinstance(outcome, UndoOutcome):
            tone = "success" if outcome.status == "completed" else "error"
            self.banner.set_message(f"{outcome.message} 文件仍在或已回到可定位的真实位置。", tone)
            if outcome.status == "completed":
                self.changed.emit()
            self.refresh(select_operation_id=operation_id if outcome.status != "completed" else None)
            return
        self.refresh()

    def _restore_failed(self, exc: Exception) -> None:
        self._busy = False
        self._worker = None
        self.progress_bar.stop()
        if isinstance(exc, AppError):
            message = exc.message
        else:
            message = str(exc)
        self.banner.set_message(f"恢复没有完成：{message}。未覆盖任何已有文件，请刷新后重试。", "error")
        self.refresh()

    def _open_quarantine_dir(self) -> None:
        if self.workspace is None:
            return
        directory = Path(self.workspace.root_path) / ".file_manager" / "quarantine"
        if not directory.exists() or not directory.is_dir():
            self.banner.set_message("隔离目录尚未初始化，请刷新工作区或重新扫描。", "warn")
            return
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))
        if not opened:
            self.banner.set_message(f"无法打开隔离目录：{directory}", "warn")

