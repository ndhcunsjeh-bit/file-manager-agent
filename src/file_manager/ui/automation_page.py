"""自动化页：目录监控、自然语言规则、定时调度、运行记录与远程访问。

事件驱动的流水线在这里落地：监控目录 → 触发规则 → 生成动作 → （改动文件时）等待你确认 → 执行 → 审计。
"""

from __future__ import annotations

import json

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from file_manager.app_context import AppContext
from file_manager.core.errors import AppError
from file_manager.core.schemas import WorkspaceRecord
from file_manager.ui.widgets import Badge, Banner, SpinnerBar, make_button
from file_manager.ui.workers import start_worker

SCHEDULE_TEXT = {
    "daily": "每天", "weekly": "每周", "hourly": "每小时", "monthly": "每月", "interval": "固定间隔",
}


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


class AutomationPage(QWidget):
    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.caps = context.capabilities
        self.workspace: WorkspaceRecord | None = None
        self._rules: list[dict] = []
        self._folders: list[dict] = []
        self._timer: QTimer | None = None
        self._build_ui()

    # -- 骨架 ---------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        header = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("自动化")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "监控目录变化、按规则自动整理、定时任务与远程下发指令。会改动文件的动作默认需要你在下面点“确认执行”。"
        )
        subtitle.setObjectName("Subtitle")
        subtitle.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        self.watch_badge = Badge("监控未启动", "neutral")
        self.remote_badge = Badge("远程未开启", "neutral")
        header.addWidget(self.watch_badge, 0, Qt.AlignTop)
        header.addWidget(self.remote_badge, 0, Qt.AlignTop)
        root.addLayout(header)

        self.banner = Banner("", "info")
        root.addWidget(self.banner)
        self.progress = SpinnerBar()
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_rules(), "规则与流水线")
        self.tabs.addTab(self._tab_watch(), "目录监控")
        self.tabs.addTab(self._tab_remote(), "远程访问")
        root.addWidget(self.tabs, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(30000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tab_rules(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)
        hint = QLabel("用一句话描述规则，例如：“每天 20:00 整理下载文件夹”“每周一 09:00 创建一个快照”“当下载目录有新文件时把重复文件隔离”。")
        hint.setObjectName("Subtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        self.rule_input = QLineEdit()
        self.rule_input.setPlaceholderText("用自然语言描述一条规则…")
        self.rule_input.returnPressed.connect(self._create_rule)
        compile_button = make_button("先预览解析结果", "SecondaryButton")
        compile_button.clicked.connect(self._preview_rule)
        create_button = make_button("创建规则", "PrimaryButton")
        create_button.clicked.connect(self._create_rule)
        row.addWidget(self.rule_input, 1)
        row.addWidget(compile_button)
        row.addWidget(create_button)
        layout.addLayout(row)

        self.rule_table = QTableWidget(0, 6)
        self.rule_table.setHorizontalHeaderLabels(["启用", "名称", "触发", "动作", "需要确认", "上次运行"])
        self.rule_table.verticalHeader().setVisible(False)
        self.rule_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.rule_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.rule_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.rule_table.itemChanged.connect(self._toggle_rule)
        layout.addWidget(self.rule_table, 1)

        actions = QHBoxLayout()
        run_button = make_button("立即运行选中规则", "SecondaryButton")
        run_button.clicked.connect(self._run_rule)
        delete_button = make_button("删除选中规则", "GhostButton")
        delete_button.clicked.connect(self._delete_rule)
        refresh_button = make_button("刷新", "GhostButton")
        refresh_button.clicked.connect(self.refresh)
        actions.addWidget(run_button)
        actions.addWidget(delete_button)
        actions.addWidget(refresh_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.run_out = QPlainTextEdit()
        self.run_out.setReadOnly(True)
        self.run_out.setMaximumHeight(190)
        self.run_out.setPlaceholderText("运行记录与结果会显示在这里。")
        layout.addWidget(self.run_out)
        return page

    def _tab_watch(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)
        row = QHBoxLayout()
        add_button = make_button("添加监控目录…", "PrimaryButton")
        add_button.clicked.connect(self._add_folder)
        remove_button = make_button("移除选中", "GhostButton")
        remove_button.clicked.connect(self._remove_folder)
        poll_button = make_button("立即检查一次", "SecondaryButton")
        poll_button.clicked.connect(self._poll_now)
        self.watch_toggle = make_button("启动后台监控", "SecondaryButton")
        self.watch_toggle.clicked.connect(self._toggle_watch)
        row.addWidget(add_button)
        row.addWidget(remove_button)
        row.addWidget(poll_button)
        row.addWidget(self.watch_toggle)
        row.addStretch(1)
        layout.addLayout(row)
        self.folder_list = QListWidget()
        self.folder_list.setMaximumHeight(120)
        layout.addWidget(self.folder_list)
        self.event_table = QTableWidget(0, 4)
        self.event_table.setHorizontalHeaderLabels(["时间", "类型", "文件", "已处理"])
        self.event_table.verticalHeader().setVisible(False)
        self.event_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.event_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        layout.addWidget(self.event_table, 1)
        return page

    def _tab_remote(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)
        note = QLabel(
            "开启后本机监听一个 HTTP 接口，手机、微信机器人或快捷指令都能通过它查文件、触发整理。"
            "设备需要先配对，改动文件的指令会进入“待确认收件箱”，必须在这台电脑上点确认才会执行。"
        )
        note.setObjectName("Subtitle")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.remote_enabled = QCheckBox("开启远程访问")
        self.remote_enabled.toggled.connect(self._toggle_remote)
        self.remote_lan = QCheckBox("允许局域网访问")
        self.remote_port = QSpinBox()
        self.remote_port.setRange(1024, 65535)
        self.remote_port.setValue(8765)
        apply_button = make_button("应用", "SecondaryButton")
        apply_button.clicked.connect(self._apply_remote)
        secret_button = make_button("显示配对口令", "SecondaryButton")
        secret_button.clicked.connect(self._show_secret)
        pair_button = make_button("配对本机设备", "GhostButton")
        pair_button.clicked.connect(self._pair_local)
        row.addWidget(self.remote_enabled)
        row.addWidget(self.remote_lan)
        row.addWidget(QLabel("端口"))
        row.addWidget(self.remote_port)
        row.addWidget(apply_button)
        row.addWidget(secret_button)
        row.addWidget(pair_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.device_table = QTableWidget(0, 4)
        self.device_table.setHorizontalHeaderLabels(["设备", "权限", "最近使用", "启用"])
        self.device_table.verticalHeader().setVisible(False)
        self.device_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        layout.addWidget(self.device_table)
        command_row = QHBoxLayout()
        queue_button = make_button("查看待确认指令", "SecondaryButton")
        queue_button.clicked.connect(self._show_queue)
        approve_button = make_button("确认执行选中指令", "PrimaryButton")
        approve_button.clicked.connect(self._approve_command)
        command_row.addWidget(queue_button)
        command_row.addWidget(approve_button)
        command_row.addStretch(1)
        layout.addLayout(command_row)
        self.command_table = QTableWidget(0, 4)
        self.command_table.setHorizontalHeaderLabels(["指令 ID", "类型", "状态", "参数"])
        self.command_table.verticalHeader().setVisible(False)
        self.command_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.command_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        layout.addWidget(self.command_table, 1)
        self.remote_out = QPlainTextEdit()
        self.remote_out.setReadOnly(True)
        self.remote_out.setMaximumHeight(150)
        layout.addWidget(self.remote_out)
        return page

    # -- 数据 ---------------------------------------------------------------
    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        self.refresh()

    def refresh(self) -> None:
        self._load_rules()
        self._load_folders()
        self._load_remote()

    def _root(self) -> str | None:
        roots = self.caps.configured_roots()
        if roots:
            return roots[0]
        return self.workspace.root_path if self.workspace else None

    def _load_rules(self) -> None:
        self._rules = self.caps.list_rules()
        self.rule_table.blockSignals(True)
        self.rule_table.setRowCount(len(self._rules))
        for row, rule in enumerate(self._rules):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Checked if rule.get("enabled") else Qt.Unchecked)
            self.rule_table.setItem(row, 0, check)
            self.rule_table.setItem(row, 1, QTableWidgetItem(str(rule.get("name"))))
            trigger = str(rule.get("trigger_kind"))
            if trigger == "schedule":
                trigger += " · " + SCHEDULE_TEXT.get(str((rule.get("trigger") or {}).get("every")), "") + " " + str((rule.get("trigger") or {}).get("at") or "")
            self.rule_table.setItem(row, 2, QTableWidgetItem(trigger))
            self.rule_table.setItem(row, 3, QTableWidgetItem(str(rule.get("action_label"))))
            self.rule_table.setItem(row, 4, QTableWidgetItem("是" if rule.get("needs_approval") else "否（安全动作）"))
            self.rule_table.setItem(row, 5, QTableWidgetItem(str(rule.get("last_run_at") or "—")[:19].replace("T", " ")))
        self.rule_table.blockSignals(False)
        runs = self.caps.automation_runs(limit=15)
        self.run_out.setPlainText(
            "\n".join(
                str(run.get("started_at"))[:19].replace("T", " ") + "  " + str(run.get("status")).ljust(18)
                + str(run.get("summary"))
                for run in runs
            ) or "还没有运行记录。"
        )

    def _selected_rule(self) -> dict | None:
        row = self.rule_table.currentRow()
        if row < 0 or row >= len(self._rules):
            return None
        return self._rules[row]

    def _preview_rule(self) -> None:
        text = self.rule_input.text().strip()
        if not text:
            self.banner.set_message("请先输入一句规则描述。", "warn")
            return
        payload = self.caps.compile_rule(text, default_root=self._root())
        if not payload.get("ok"):
            self.run_out.setPlainText("无法解析：" + str(payload.get("error")) + "\n\n可用动作：\n"
                                      + "\n".join("  " + str(item.get("kind")) + " — " + str(item.get("label"))
                                                    + ("（需要模型）" if item.get("needs_model") else "")
                                                    for item in payload.get("available_actions") or []))
            return
        self.run_out.setPlainText("解析结果（确认后点“创建规则”）：\n" + _dump(payload.get("draft")))

    def _create_rule(self) -> None:
        text = self.rule_input.text().strip()
        if not text:
            return
        try:
            rule = self.caps.create_rule_from_text(text, default_root=self._root())
        except AppError as exc:
            self.banner.set_message(str(exc), "error")
            return
        self.rule_input.clear()
        self.banner.set_message(
            "已创建规则「" + str(rule.get("name")) + "」；"
            + ("改动文件的动作自动触发时只会生成待确认记录。" if rule.get("needs_approval") else "该动作安全，可自动执行。"),
            "success",
        )
        self._load_rules()

    def _toggle_rule(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.row()
        if row >= len(self._rules):
            return
        rule = self._rules[row]
        self.caps.toggle_rule(str(rule.get("id")), item.checkState() == Qt.Checked)
        self._load_rules()

    def _run_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            self.banner.set_message("请先选中一条规则。", "warn")
            return
        needs_approval = bool(rule.get("needs_approval"))
        approved = True
        if needs_approval:
            confirm = QMessageBox.question(
                self, "确认执行",
                "规则「" + str(rule.get("name")) + "」会执行 " + str(rule.get("action_label")) + "，可能改动文件。是否现在执行？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if confirm != QMessageBox.Yes:
                return
        self.progress.start()

        def work(progress, cancel):
            del progress, cancel
            return self.caps.run_rule(str(rule.get("id")), approved=approved)

        start_worker(self, work, on_success=self._run_done, on_error=self._fail)

    def _run_done(self, payload) -> None:
        self.progress.stop()
        self.run_out.setPlainText(_dump(payload))
        outcome = payload.get("outcome") or {}
        self.banner.set_message(
            str(outcome.get("summary") or payload.get("status") or "已执行"),
            "success" if payload.get("status") == "ok" else "warn",
        )
        self._load_rules()

    def _delete_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            return
        self.caps.delete_rule(str(rule.get("id")))
        self._load_rules()

    def _fail(self, exc: Exception) -> None:
        self.progress.stop()
        self.banner.set_message(str(exc), "error")

    # -- 监控 ---------------------------------------------------------------
    def _load_folders(self) -> None:
        self._folders = self.caps.watch_folders()
        self.folder_list.clear()
        for folder in self._folders:
            QListWidgetItem(
                ("✓ " if folder.get("enabled") else "✗ ") + str(folder.get("path"))
                + ("（含子目录）" if folder.get("recursive") else "（仅当前层）"),
                self.folder_list,
            )
        events = self.caps.watch_events(80)
        self.event_table.setRowCount(len(events))
        for row, event in enumerate(events):
            self.event_table.setItem(row, 0, QTableWidgetItem(str(event.get("created_at"))[:19].replace("T", " ")))
            self.event_table.setItem(row, 1, QTableWidgetItem(str(event.get("event_type"))))
            self.event_table.setItem(row, 2, QTableWidgetItem(str(event.get("path"))))
            self.event_table.setItem(row, 3, QTableWidgetItem("是" if event.get("handled") else "否"))
        running = self.caps.watch_running()
        self.watch_badge.setText("监控运行中" if running else "监控未启动")
        self.watch_badge.set_tone("success" if running else "neutral")
        self.watch_toggle.setText("停止后台监控" if running else "启动后台监控")

    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择要监控的目录")
        if not folder:
            return
        payload = self.caps.watch_add(folder)
        self.banner.set_message(
            "已开始监控 " + str(payload.get("path")) + "（基线 " + str(payload.get("baseline_files")) + " 个文件）。",
            "success",
        )
        self._load_folders()

    def _remove_folder(self) -> None:
        row = self.folder_list.currentRow()
        if row < 0 or row >= len(self._folders):
            return
        self.caps.watch_remove(str(self._folders[row].get("id")))
        self._load_folders()

    def _poll_now(self) -> None:
        payload = self.caps.watch_poll()
        self.banner.set_message(
            "检测到 " + str(payload.get("event_count")) + " 个变更，扫描 " + str(payload.get("scanned")) + " 个文件；"
            + "触发规则 " + str(len(payload.get("triggered_rules") or [])) + " 条。",
            "info",
        )
        if payload.get("triggered_rules"):
            self.run_out.setPlainText(_dump(payload.get("triggered_rules")))
        self._load_folders()
        self._load_rules()

    def _toggle_watch(self) -> None:
        if self.caps.watch_running():
            self.caps.watch_stop()
            self.banner.set_message("已停止后台监控。", "info")
        else:
            self.caps.watch_start()
            self.banner.set_message("后台监控已启动，每 " + str(int(self.caps.settings_repo.get("watch.interval_seconds", 20) or 20)) + " 秒检查一次。", "success")
        self._load_folders()

    def _tick(self) -> None:
        try:
            runs = self.caps.automation_tick()
        except Exception:
            return
        if runs:
            self._load_rules()
            self.banner.set_message("定时规则触发了 " + str(len(runs)) + " 次运行，请查看运行记录。", "info")

    # -- 远程 ---------------------------------------------------------------
    def _load_remote(self) -> None:
        status = self.caps.remote_status()
        self.remote_enabled.setChecked(bool(status.get("enabled")))
        self.remote_lan.setChecked(bool(status.get("allow_lan")))
        self.remote_port.setValue(int(status.get("port") or 8765))
        self.remote_badge.setText(("远程运行中 " + str(status.get("url"))) if status.get("running") else ("远程已开启（未监听）" if status.get("enabled") else "远程未开启"))
        self.remote_badge.set_tone("success" if status.get("running") else "neutral")
        devices = status.get("devices") or []
        self.device_table.setRowCount(len(devices))
        for row, device in enumerate(devices):
            self.device_table.setItem(row, 0, QTableWidgetItem(str(device.get("name"))))
            self.device_table.setItem(row, 1, QTableWidgetItem("、".join(device.get("scopes") or [])))
            self.device_table.setItem(row, 2, QTableWidgetItem(str(device.get("last_seen_at") or "—")[:19].replace("T", " ")))
            self.device_table.setItem(row, 3, QTableWidgetItem("是" if device.get("enabled") else "否"))
        self.remote_out.setPlainText(
            "接口地址：" + str(status.get("url")) + "\n"
            + "待确认指令：" + str(status.get("pending_commands")) + "\n"
            + "常用接口：POST /api/pair（配对）、POST /api/search（检索）、POST /api/command（下发指令）、GET /api/command/<id>（查结果）"
        )
        self._load_commands()

    def _load_commands(self) -> None:
        commands = self.caps.remote_pending()
        self._commands = commands
        self.command_table.setRowCount(len(commands))
        for row, command in enumerate(commands):
            self.command_table.setItem(row, 0, QTableWidgetItem(str(command.get("id"))))
            self.command_table.setItem(row, 1, QTableWidgetItem(str(command.get("kind"))))
            self.command_table.setItem(row, 2, QTableWidgetItem(str(command.get("status"))))
            self.command_table.setItem(row, 3, QTableWidgetItem(json.dumps(command.get("payload") or {}, ensure_ascii=False)[:200]))

    def _apply_remote(self) -> None:
        try:
            payload = self.caps.remote_set_config(
                enabled=self.remote_enabled.isChecked(),
                allow_lan=self.remote_lan.isChecked(),
                port=self.remote_port.value(),
            )
        except AppError as exc:
            self.banner.set_message(str(exc), "error")
            return
        if payload.get("enabled") and not self.caps.remote_status().get("running"):
            try:
                self.caps.remote_start()
            except AppError as exc:
                self.banner.set_message(str(exc), "error")
                return
        self.banner.set_message("远程访问设置已保存。", "success")
        self._load_remote()

    def _toggle_remote(self, checked: bool) -> None:
        del checked

    def _show_secret(self) -> None:
        try:
            secret = self.caps.remote_pairing_secret()
        except AppError as exc:
            self.banner.set_message(str(exc), "error")
            return
        QMessageBox.information(self, "配对口令", "在手机端调用 /api/pair 时携带该口令：\n\n" + secret)

    def _pair_local(self) -> None:
        name, ok = QInputDialog.getText(self, "配对设备", "设备名称：", text="我的手机")
        if not ok or not name:
            return
        try:
            secret = self.caps.remote_pairing_secret()
            payload = self.caps.remote_pair(name, secret)
        except AppError as exc:
            self.banner.set_message(str(exc), "error")
            return
        QMessageBox.information(self, "配对成功", "访问令牌（只显示一次）：\n\n" + str(payload.get("access_token")))
        self._load_remote()

    def _show_queue(self) -> None:
        self._load_commands()
        self.banner.set_message("已刷新待确认指令列表。", "info")

    def _approve_command(self) -> None:
        row = self.command_table.currentRow()
        commands = getattr(self, "_commands", [])
        if row < 0 or row >= len(commands):
            self.banner.set_message("请先选中一条待确认指令。", "warn")
            return
        command = commands[row]
        confirm = QMessageBox.question(
            self, "确认执行远程指令",
            "设备下发的指令：" + str(command.get("kind")) + "\n参数：" + json.dumps(command.get("payload") or {}, ensure_ascii=False)[:300]
            + "\n\n确认在这台电脑上执行？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return
        payload = self.caps.remote_approve(str(command.get("id")))
        self.remote_out.setPlainText(_dump(payload))
        self._load_remote()
