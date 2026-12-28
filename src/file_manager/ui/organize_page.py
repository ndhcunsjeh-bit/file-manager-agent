from __future__ import annotations

import html
import json
import re
from pathlib import Path
from collections import defaultdict
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from file_manager.app_context import AppContext
from file_manager.core.errors import AppError, user_error
from file_manager.core.schemas import (
    AgentMessage,
    AgentStep,
    TaskRecord,
    ValidatedPlan,
    WorkspaceRecord,
)
from file_manager.services.execution_service import UndoOutcome
from file_manager.ui.plan_view import PlanView
from file_manager.ui.report_view import ReportView
from file_manager.ui.welcome_page import SendButton
from file_manager.ui.widgets import (
    Badge,
    Banner,
    Card,
    ElidedLabel,
    SpinnerBar,
    clear_layout,
    make_button,
)
from file_manager.ui.workers import FunctionWorker, start_worker

TOOL_LABELS = {
    "get_workspace_overview": "读取工作区概况",
    "list_courses": "查看已有课程归档",
    "search_files": "搜索候选文件",
    "inspect_files": "查看文件受控摘要",
    "find_exact_duplicates": "计算完整 SHA-256 并查找完全重复",
    "find_version_candidates": "查找疑似不同版本",
    "semantic_search": "语义检索文件",
    "search_file_content": "检索文件正文/OCR",
    "list_pointer_catalog": "查看目录骨架",
    "read_file_content": "读取文件内容摘要",
    "recommend_related_files": "推荐相关文件",
    "find_similar_images": "查找相似图片",
    "analyze_disk_usage": "分析空间占用",
    "find_junk_files": "查找临时/缓存/无效文件",
    "find_duplicate_downloads": "查找重复下载副本",
    "list_snapshots": "查看版本快照",
    "diff_snapshots": "对比快照差异",
    "get_inspection": "主动巡检文件体系",
    "get_audit_trail": "查询操作审计",
    "get_system_overview": "读取系统与能力总览",
    "list_automation_rules": "查看自动化规则",
    "get_conversion_capability": "查询格式转换能力",
    "search_knowledge_base": "检索本地知识库",
    "ask_user": "向你提出关键问题",
    "submit_plan": "提交结构化计划",
    "reply_to_user": "直接回复你",
    "report_out_of_scope": "说明当前能力范围",
}

def _parse_json(text: str | None) -> dict:
    if not text:
        return {}
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _short_time(iso_text: str | None) -> str:
    if not iso_text:
        return ""
    try:
        return datetime.fromisoformat(iso_text).astimezone().strftime("%H:%M")
    except Exception:
        return ""


class TraceView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.container = QWidget()
        self.container.setObjectName("Page")
        self.layout_ = QVBoxLayout(self.container)
        self.layout_.setContentsMargins(2, 2, 10, 12)
        self.layout_.setSpacing(10)
        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll)
        self.show_empty()

    def show_empty(self) -> None:
        clear_layout(self.layout_)
        card = Card()
        card.body.setContentsMargins(24, 36, 24, 36)
        title = QLabel("调查轨迹")
        title.setObjectName("CardTitle")
        title.setAlignment(Qt.AlignCenter)
        body = QLabel(
            "这里记录模型每一次结构化决策、只读工具调用、观察结果和本地校验。\n"
            "不保存隐藏思维链、API 密钥或完整原始文档。"
        )
        body.setObjectName("Subtle")
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignCenter)
        card.body.addWidget(title)
        card.body.addWidget(body)
        self.layout_.addWidget(card)
        self.layout_.addStretch(1)

    def render_steps(self, steps: list[AgentStep]) -> None:
        clear_layout(self.layout_)
        if not steps:
            self.show_empty()
            return
        model_rounds = sum(1 for step in steps if step.step_kind == "model_response")
        read_tools = sum(
            1
            for step in steps
            if step.step_kind == "tool_call"
            and _parse_json(step.payload_json).get("name") in TOOL_LABELS
            and _parse_json(step.payload_json).get("name")
            not in {"ask_user", "submit_plan", "reply_to_user", "report_out_of_scope"}
        )
        header = Card(object_name="SubtleCard")
        header.body.setContentsMargins(16, 12, 16, 12)
        row = QHBoxLayout()
        title = QLabel("真实调查轨迹")
        title.setObjectName("SectionTitle")
        row.addWidget(title)
        row.addStretch(1)
        row.addWidget(Badge(f"{model_rounds} 轮模型决策", "neutral"))
        row.addWidget(Badge(f"{read_tools} 次只读调用", "brand"))
        header.body.addLayout(row)
        self.layout_.addWidget(header)

        results_by_call_id: dict[str, AgentStep] = {}
        for step in steps:
            if step.step_kind == "tool_result":
                call_id = _parse_json(step.payload_json).get("tool_call_id")
                if call_id:
                    results_by_call_id[str(call_id)] = step

        event_number = 0
        for step in steps:
            payload = _parse_json(step.payload_json)
            if step.step_kind == "tool_call":
                event_number += 1
                name = str(payload.get("name") or step.tool_name or "未知工具")
                title = TOOL_LABELS.get(name, f"未授权工具：{name}")
                if step.status == "ok":
                    status_text, tone = "完成", "brand"
                elif step.status == "rejected":
                    status_text, tone = "已拒绝", "error"
                else:
                    status_text, tone = "失败", "error"
                result_step = results_by_call_id.get(str(payload.get("tool_call_id") or ""))
                result_summary = self._result_summary(name, result_step)
                args_summary = self._args_summary(name, payload.get("arguments_raw", ""))
                if step.status != "ok":
                    error_text = payload.get("message") or payload.get("error_code") or "校验未通过"
                    result_summary = f"{payload.get('error_code', 'REJECTED')}：{error_text}"
                self.layout_.addWidget(
                    self._trace_item(event_number, title, status_text, tone, args_summary, result_summary)
                )
            elif step.step_kind == "validation" and step.status != "ok":
                event_number += 1
                errors = payload.get("errors") or []
                detail = "；".join(str(item) for item in errors[:6]) or "计划未通过本地语义校验"
                self.layout_.addWidget(
                    self._trace_item(
                        event_number,
                        "本地校验：计划未通过",
                        "已拒绝",
                        "error",
                        f"第 {step.plan_revision} 版候选计划",
                        detail,
                    )
                )
            elif step.step_kind == "model_response" and step.status != "ok":
                event_number += 1
                if payload.get("error_code"):
                    title = f"模型调用失败：{payload.get('error_code')}"
                    detail = "本次请求没有产生文件操作；任务已保留，可检查网络或设置后手动重试。"
                else:
                    title = "模型输出未采用"
                    detail = str(payload.get("reason") or "输出不符合工具调用约束")
                self.layout_.addWidget(
                    self._trace_item(
                        event_number,
                        title,
                        "失败" if payload.get("error_code") else "需纠正",
                        "error",
                        "模型响应未形成可执行观察" if payload.get("error_code") else "回复没有形成单个合法工具调用",
                        detail,
                    )
                )
        self.layout_.addStretch(1)

    def _trace_item(
        self,
        number: int,
        title: str,
        status_text: str,
        tone: str,
        args_summary: str,
        result_summary: str,
    ) -> QFrame:
        frame = Card(object_name="SubtleCard")
        frame.body.setContentsMargins(14, 11, 14, 11)
        frame.body.setSpacing(6)
        top = QHBoxLayout()
        index = QLabel(f"{number:02d}")
        index.setStyleSheet("font-family: Consolas; color: #8FB0FF; font-weight: 700;")
        name = QLabel(title)
        name.setStyleSheet("font-weight: 600;")
        name.setWordWrap(True)
        top.addWidget(index)
        top.addWidget(name, 1)
        top.addWidget(Badge(status_text, tone))
        frame.body.addLayout(top)
        if args_summary:
            args = QLabel(f"输入：{args_summary}")
            args.setObjectName("Subtle")
            args.setWordWrap(True)
            args.setTextInteractionFlags(Qt.TextSelectableByMouse)
            frame.body.addWidget(args)
        if result_summary:
            result = QLabel(f"观察：{result_summary}")
            result.setObjectName("Subtle")
            result.setWordWrap(True)
            result.setTextInteractionFlags(Qt.TextSelectableByMouse)
            frame.body.addWidget(result)
        return frame

    def _args_summary(self, name: str, raw: object) -> str:
        if not raw:
            return "无参数"
        try:
            args = json.loads(str(raw))
        except Exception:
            return str(raw)[:120]
        if not isinstance(args, dict):
            return str(args)[:120]
        if name == "search_files":
            parts = []
            preset = args.get("time_preset", "all")
            parts.append({"last_week": "时间=上周", "all": "时间=全部"}.get(preset, preset))
            if args.get("start_time") and args.get("end_time"):
                parts.append(f"{args['start_time']} ~ {args['end_time']}")
            if args.get("extensions"):
                parts.append("类型=" + "/".join(args["extensions"]))
            if args.get("scope"):
                parts.append("范围=" + str(args["scope"]))
            if args.get("cursor"):
                parts.append("下一页")
            return "，".join(parts)
        if name in {"inspect_files", "find_exact_duplicates", "find_version_candidates"}:
            count = len(args.get("file_ids", []))
            extra = f"，方面={'/'.join(args.get('aspects', []))}" if args.get("aspects") else ""
            return f"{count} 个 file_id{extra}"
        if name == "ask_user":
            return f"{len(args.get('questions', []))} 个问题"
        if name == "reply_to_user":
            return str(args.get("message", ""))[:120]
        if name == "submit_plan":
            return (
                f"第 {args.get('revision')} 版，{len(args.get('operations', []))} 项动作，"
                f"{len(args.get('unhandled', []))} 项未处理"
            )
        if name in {"semantic_search", "search_knowledge_base"}:
            return "查询：" + str(args.get("query") or args.get("question") or "")[:80]
        if name == "search_file_content":
            return "关键词：" + "、".join(str(item) for item in (args.get("keywords") or [])[:6])
        if name == "read_file_content":
            return "entry_id：" + str(args.get("entry_id", ""))[:40]
        if name == "list_pointer_catalog":
            return "目录：" + str(args.get("root") or "当前目录") + "，深度 " + str(args.get("depth", 1))
        if name == "report_out_of_scope":
            return str(args.get("explanation", ""))[:120]
        return "无参数"

    def _result_summary(self, name: str, step: AgentStep | None) -> str:
        if step is None:
            return ""
        payload = _parse_json(step.payload_json)
        if step.status != "ok":
            error = payload.get("error") or {}
            if isinstance(error, dict):
                return f"{error.get('code', 'ERROR')}：{error.get('message', '未返回合法观察')}"
            return "未返回合法观察"
        result = payload.get("result")
        if not isinstance(result, dict):
            return ""
        if name == "get_workspace_overview":
            return (
                f"索引 {result.get('indexed_present_count', 0)} 个受支持文件；"
                f"格式分布 {result.get('format_distribution', {})}"
            )
        if name == "list_courses":
            return f"已有 {result.get('count', 0)} 个课程文件夹"
        if name == "search_files":
            return (
                f"返回 {result.get('page_size', 0)} / {result.get('total_matching', 0)} 项"
                + ("，还有下一页" if result.get("next_cursor") else "")
            )
        if name == "inspect_files":
            return f"查看 {len(result.get('files', []))} 个文件的本地受控信息"
        if name == "find_exact_duplicates":
            return (
                f"发现 {len(result.get('duplicate_groups', []))} 组完全重复，"
                f"{len(result.get('hash_failures', []))} 项哈希失败"
            )
        if name == "find_version_candidates":
            return f"发现 {len(result.get('version_candidates', []))} 组疑似不同版本（仅提醒）"
        if name in {"semantic_search", "search_file_content"}:
            return f"返回 {len(result.get('results', []))} 条结果" + (f"（共 {result.get('total')} 条匹配）" if result.get("total") is not None else "")
        if name == "list_pointer_catalog":
            return f"目录骨架 {len(result.get('nodes', []))} 个节点"
        if name == "read_file_content":
            return "已读取正文摘要（" + str(len(result.get("text") or result.get("ocr_text") or "")) + " 字）"
        if name in {"get_inspection", "get_system_overview", "find_junk_files", "analyze_disk_usage", "find_similar_images"}:
            return "已返回结构化观察结果"
        if name == "search_knowledge_base":
            return f"召回 {len(result.get('contexts', []))} 个片段"
        if name == "ask_user":
            return "任务已进入等待回答"
        if name == "reply_to_user":
            return "已直接回复用户"
        if name == "submit_plan":
            return str(result.get("message", "计划已保存"))
        if name == "report_out_of_scope":
            return "已说明当前能力范围"
        return ""


class ChatBubble(QFrame):
    """聊天气泡：用户消息为蓝色气泡；助手答复为无底框的纯文本（类似 DeepSeek），文件引用渲染为蓝色可点击链接。"""

    def __init__(self, text: str, role: str, kind: str, timestamp: str = "", payload: dict | None = None, parent=None, *, file_links=None, on_file_click=None):
        super().__init__(parent)
        payload = payload or {}
        is_error = bool(payload.get("is_error"))
        is_cancel = bool(payload.get("is_cancel"))
        plain_assistant = role == "assistant" and not is_error and kind in {"chat", "text"}
        self._file_links = list(file_links or [])
        self._link_map: dict[str, str] = {}
        self._on_file_click = on_file_click
        if role == "user":
            style = (
                "QFrame { background: #3556B8; border: 1px solid #3556B8; border-radius: 12px; }"
                "QLabel { color: #FFFFFF; background: transparent; border: none; }"
            )
        elif is_error:
            style = (
                "QFrame { background: #3A2224; border: 1px solid #6B3A3D; border-radius: 12px; }"
                "QLabel { color: #F2B8BA; background: transparent; border: none; }"
            )
        elif kind == "question":
            style = (
                "QFrame { background: #3A2F1B; border: 1px solid #6B5636; border-radius: 12px; }"
                "QLabel { color: #F0D9A6; background: transparent; border: none; }"
            )
        elif kind in {"plan_summary", "report"}:
            style = (
                "QFrame { background: #26364F; border: 1px solid #3D5583; border-radius: 12px; }"
                "QLabel { color: #C9D8F5; background: transparent; border: none; }"
            )
        else:
            # 助手普通答复：不要灰色底框，像 DeepSeek 一样直接显示在页面背景上
            style = (
                "QFrame { background: transparent; border: none; }"
                "QLabel { color: #E6E6E6; background: transparent; border: none; }"
            )
        self.setStyleSheet(style)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        layout = QVBoxLayout(self)
        if plain_assistant:
            layout.setContentsMargins(2, 6, 2, 6)
        else:
            layout.setContentsMargins(12, 9, 12, 8)
        layout.setSpacing(4)
        if role == "assistant" and kind in {"question", "plan_summary", "report"}:
            eyebrow = QLabel({
                "question": "需要你确认",
                "plan_summary": "整理计划",
                "report": "执行报告",
            }.get(kind, ""))
            eyebrow.setStyleSheet("font-size: 11px; font-weight: 700;")
            layout.addWidget(eyebrow)
        self.body_label = QLabel()
        self.body_label.setWordWrap(True)
        rendered, matched_keys = self._render_text_with_links(text) if (role == "assistant" and self._file_links) else (None, set())
        if rendered is not None and matched_keys:
            self.body_label.setTextFormat(Qt.RichText)
            self.body_label.setText(rendered)
            self.body_label.setTextInteractionFlags(Qt.TextBrowserInteraction)
            self.body_label.setOpenExternalLinks(False)
            self.body_label.linkActivated.connect(self._activate_link)
        else:
            self.body_label.setTextFormat(Qt.PlainText)
            self.body_label.setText(text)
            self.body_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.body_label.setMaximumWidth(600 if plain_assistant else 430)
        layout.addWidget(self.body_label)
        # 文本里没精确命中、但按内容匹配到的文件：以蓝色可点击文件链接列在答复下方
        unmatched = [link for link in self._file_links if link.get("key") not in matched_keys]
        for link in unmatched[:12]:
            display = str(link.get("display") or Path(str(link.get("path"))).name)
            button = QPushButton("📄 " + display)
            button.setObjectName("FileLinkButton")
            button.setCursor(Qt.PointingHandCursor)
            button.setStyleSheet(
                "QPushButton { color: #6EA8FF; background: transparent; border: none; text-align: left; "
                "padding: 2px 0; font-weight: 600; } QPushButton:hover { color: #9CC2FF; text-decoration: underline; }"
            )
            button.setToolTip("点击打开：" + str(link.get("path") or ""))
            button.clicked.connect(lambda checked=False, p=str(link.get("path") or ""): self._activate_path(p))
            layout.addWidget(button, 0, Qt.AlignLeft)
        if timestamp:
            time_label = QLabel(timestamp)
            time_label.setStyleSheet(
                "font-size: 10px; color: "
                + ("#B9C6E8" if role == "user" else "#8A8A8A")
                + ";"
            )
            time_label.setAlignment(Qt.AlignRight)
            layout.addWidget(time_label)

    def _render_text_with_links(self, text: str) -> tuple[str, set[str]]:
        """把答复里的文件名/相对路径替换为蓝色可点击链接（📄 文件名）。"""
        import html as _html
        import re as _re

        escaped = _html.escape(text or "")
        self._link_map = {}
        matched: set[str] = set()
        placeholders: dict[str, tuple[str, str]] = {}
        entries: list[tuple[str, dict]] = []
        for link in self._file_links:
            for token in link.get("tokens") or []:
                if token and len(str(token)) >= 3:
                    entries.append((str(token), link))
        entries.sort(key=lambda item: -len(item[0]))
        for token, link in entries:
            # 允许模型在扩展名/标点前后多写空格（如“（中文版） .pdf”），仍能匹配到真实文件
            token_pattern = "".join(
                (_re.escape(char) if char not in " ._-—:：/\\" else r"\s*" + _re.escape(char) + r"\s*")
                for char in token
            )
            pattern = _re.compile(token_pattern, _re.IGNORECASE)
            if not pattern.search(escaped):
                continue
            placeholder = "\x00FMLINK" + str(len(placeholders)) + "\x00"
            replaced, count = pattern.subn(placeholder, escaped, count=4)
            if not count:
                continue
            escaped = replaced
            href = "fmfile://" + str(len(placeholders))
            self._link_map[href] = str(link.get("path") or "")
            placeholders[placeholder] = (href, token)
            matched.add(str(link.get("key") or ""))
        for placeholder, (href, token) in placeholders.items():
            anchor = (
                '<a href="' + href + '" style="color:#6EA8FF; text-decoration:none; font-weight:600;">'
                + _html.escape("📄 " + token) + "</a>"
            )
            escaped = escaped.replace(placeholder, anchor)
        return escaped, matched

    def _activate_link(self, href: str) -> None:
        path = self._link_map.get(str(href))
        if path:
            self._activate_path(path)

    def _activate_path(self, path: str) -> None:
        if path and self._on_file_click is not None:
            self._on_file_click(path)


def _list_icon(color: str = "#C9C9C9") -> QIcon:
    """两条“圆点 + 横线”的列表图标（整理记录）。"""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidthF(2.2)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    for y in (10, 22):
        painter.drawEllipse(6, y - 2, 4, 4)
        painter.drawLine(16, y, 26, y)
    painter.end()
    return QIcon(pixmap)


def _panel_icon(color: str = "#C9C9C9") -> QIcon:
    """右侧带分栏的矩形图标（显示/隐藏计划与执行面板）。"""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidthF(2.0)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRoundedRect(5, 6, 22, 20, 3, 3)
    painter.drawLine(19, 7, 19, 25)
    painter.end()
    return QIcon(pixmap)


class OrganizePage(QWidget):
    settings_requested = Signal()
    task_updated = Signal(object)
    history_requested = Signal()

    def __init__(self, context: AppContext, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.workspace: WorkspaceRecord | None = None
        self.task: TaskRecord | None = None
        self.current_plan: ValidatedPlan | None = None
        self.current_report: dict | None = None
        self._busy = False
        self._activity: str | None = None
        self._active_worker: FunctionWorker | None = None
        self._submitted_text: str | None = None
        self._right_panel_forced: bool | None = None
        self._right_tabs_had_content = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        # 顶部只保留右上角两个图标按钮（类似 DeepSeek/Codex 的列表与面板开关）：
        # 列表 → 整理记录；分栏 → 显示/隐藏右侧计划与执行面板。
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        header.addStretch(1)
        self.history_button = self._icon_button(_list_icon(), "整理记录", self.history_requested.emit)
        self.panel_button = self._icon_button(_panel_icon(), "显示计划与执行面板", self._toggle_right_panel)
        header.addWidget(self.history_button)
        header.addWidget(self.panel_button)
        root.addLayout(header)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(10)
        root.addWidget(self.splitter, 1)

        # 左：会话
        left = Card()
        left.body.setContentsMargins(16, 14, 16, 14)
        left.body.setSpacing(10)
        # 空会话时不显示“整理对话 + 等待开始”这一行，只留标题和输入框
        self.conversation_header = QWidget()
        left_header = QHBoxLayout(self.conversation_header)
        left_header.setContentsMargins(0, 0, 0, 0)
        conversation_title = QLabel("整理对话")
        conversation_title.setObjectName("SectionTitle")
        left_header.addWidget(conversation_title)
        left_header.addStretch(1)
        self.stage_badge = Badge("等待开始", "neutral")
        left_header.addWidget(self.stage_badge)
        left.body.addWidget(self.conversation_header)

        self.chat_scroll = QScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.chat_container = QWidget()
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(2, 4, 6, 4)
        self.chat_layout.setSpacing(10)
        self.chat_scroll.setWidget(self.chat_container)
        left.body.addWidget(self.chat_scroll, 1)

        self.progress_bar = SpinnerBar()
        self.progress_bar.setVisible(False)
        left.body.addWidget(self.progress_bar)

        self.banner = Banner("", "info")
        left.body.addWidget(self.banner)

        self.composer = QFrame()
        self.composer.setObjectName("DialogComposer")
        self.composer.setProperty("focused", False)
        composer_box = QVBoxLayout(self.composer)
        composer_box.setContentsMargins(14, 12, 12, 10)
        composer_box.setSpacing(8)
        self.input = QTextEdit()
        self.input.setObjectName("DialogInput")
        self.input.setPlaceholderText("说说你想让我做些什么…")
        self.input.setFixedHeight(64)
        self.input.setAcceptRichText(False)
        self.input.setToolTip("Enter 发送 · Shift+Enter 换行")
        self.input.textChanged.connect(self._update_controls)
        self.input.installEventFilter(self)
        composer_box.addWidget(self.input)
        composer_bottom = QHBoxLayout()
        composer_bottom.setSpacing(8)
        composer_bottom.addStretch(1)
        self.send_button = SendButton()
        self.send_button.set_colors("#3A6AE0", "#2A54C4", "#FFFFFF")
        self.send_button.setToolTip("发送消息（Enter）")
        self.send_button.clicked.connect(self._primary_clicked)
        composer_bottom.addWidget(self.send_button, 0, Qt.AlignVCenter)
        composer_box.addLayout(composer_bottom)
        left.body.addWidget(self.composer)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.primary_button = make_button("发送要求", "PrimaryButton")
        self.primary_button.clicked.connect(self._primary_clicked)
        controls.addWidget(self.primary_button)
        self.cancel_button = make_button("停止本次整理", "DangerButton")
        self.cancel_button.clicked.connect(self._cancel_clicked)
        controls.addWidget(self.cancel_button)
        self.new_button = make_button("新建整理", "GhostButton")
        self.new_button.clicked.connect(self._new_task)
        controls.addWidget(self.new_button)
        self.settings_button = make_button("打开设置", "SecondaryButton")
        self.settings_button.clicked.connect(self.settings_requested)
        controls.addWidget(self.settings_button)
        controls.addStretch(1)
        left.body.addLayout(controls)
        self.primary_button.setVisible(False)
        self._install_enter_key()
        self.splitter.addWidget(left)

        # 右：计划 / 轨迹
        right = QWidget()
        self.right_panel = right
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(False)
        self.plan_view = PlanView()
        self.report_view = ReportView(interactive=True)
        self.trace_view = TraceView()
        self.tabs.addTab(self.plan_view, "计划预览")
        self.tabs.addTab(self.report_view, "执行结果")
        self.tabs.addTab(self.trace_view, "调查轨迹")
        right_layout.addWidget(self.tabs, 1)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 4)
        self.splitter.setStretchFactor(1, 6)
        self.splitter.setSizes([430, 650])
        self.right_panel.setVisible(False)
        self.splitter.setHandleWidth(0)
        self.plan_view.confirm_requested.connect(self._confirm_execute)
        self.plan_view.action_requested.connect(self._run_suggested_action)
        self.report_view.undo_requested.connect(self._undo_clicked)
        self.report_view.retry_requested.connect(self._retry_execution)
        self.report_view.open_archive_requested.connect(lambda: self._open_workspace_dir("archive"))
        self.report_view.open_quarantine_requested.connect(
            lambda: self._open_workspace_dir("quarantine")
        )
        self.report_view.new_task_requested.connect(self._new_task)

    @staticmethod
    def _icon_button(icon: QIcon, tooltip: str, slot) -> QPushButton:
        button = QPushButton()
        button.setFixedSize(32, 32)
        button.setIcon(icon)
        button.setIconSize(QSize(20, 20))
        button.setCursor(Qt.PointingHandCursor)
        button.setToolTip(tooltip)
        button.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 7px; padding: 5px; }"
            "QPushButton:hover { background: #2A2A2A; }"
            "QPushButton:pressed { background: #333333; }"
        )
        button.clicked.connect(slot)
        return button

    def _toggle_right_panel(self) -> None:
        self._right_panel_forced = self.right_panel.isHidden()
        if self._right_panel_forced and not (self.current_plan or self.current_report):
            # 没有计划/执行结果时，面板只展示调查轨迹，不展示“计划会显示在这里”的空状态
            self.tabs.setCurrentWidget(self.trace_view)
        self._sync_right_panel()

    def _sync_right_panel(self) -> None:
        """计划/执行面板：有内容时自动出现；纯聊天/已答复时隐藏（除非用户用右上角图标手动展开）。"""
        has_content = bool(self.current_plan or self.current_report)
        if has_content:
            show = self._right_panel_forced is not False
        else:
            show = self._right_panel_forced is True
        # 纯对话（没有计划/执行结果）时不显示“计划预览/执行结果”空状态页，只保留调查轨迹可手动查看
        try:
            self.tabs.setTabVisible(0, has_content)
            self.tabs.setTabVisible(1, has_content)
        except Exception:
            pass
        if has_content and not self._right_tabs_had_content:
            # 从纯对话切换到“有可执行计划/执行报告”时，自动选中对应标签页
            self.tabs.setCurrentWidget(self.report_view if self.current_report is not None else self.plan_view)
        self._right_tabs_had_content = has_content
        was_visible = not self.right_panel.isHidden()
        self.right_panel.setVisible(show)
        self.splitter.setHandleWidth(10 if show else 0)
        if show and has_content and not was_visible and self._right_panel_forced is None:
            self.splitter.setSizes([460, 760])
        if show and not has_content:
            self.tabs.setCurrentWidget(self.trace_view)
        self.panel_button.setToolTip("隐藏计划与执行面板" if show else "显示计划与执行面板")

    def _message_file_links(self, message: AgentMessage) -> list[dict]:
        """从助手答复里找出被提到的当前工作区文件（仅用于渲染蓝色可点击链接，不改动文本语义）。"""
        if message.role != "assistant" or message.kind not in {"chat", "text", "report", "plan_summary"}:
            return []
        if self.workspace is None:
            return []
        content = message.content or ""
        if not content.strip():
            return []
        root = Path(self.workspace.root_path)

        def norm(value: str) -> str:
            return re.sub(r"[\s《》〈〉()（）\[\]【】“”\"'·,，.。:：;；_\-—]+", "", (value or "").lower())

        norm_text = norm(content)
        candidates: dict[str, dict] = {}
        try:
            for record in self.context.file_repo.list_all(self.workspace.id):
                if record.presence != "present":
                    continue
                path = root / record.rel_path
                key = str(path.resolve()).casefold()
                candidates.setdefault(
                    key,
                    {
                        "key": key,
                        "display": record.rel_path,
                        "path": str(path),
                        "tokens": [record.rel_path, Path(record.rel_path).name],
                    },
                )
        except Exception:
            pass
        try:
            for entry in self.context.capabilities.catalog_repo.query(root_path=str(root), limit=2000):
                if not entry.present:
                    continue
                path = Path(entry.root_path) / entry.rel_path
                key = str(path.resolve()).casefold()
                candidates.setdefault(
                    key,
                    {
                        "key": key,
                        "display": entry.rel_path,
                        "path": str(path),
                        "tokens": [entry.rel_path, entry.name],
                    },
                )
        except Exception:
            pass
        if not candidates:
            # 目录索引尚未建立时的兜底：浅层扫描工作区文件名（跳过内部目录与依赖目录）
            try:
                for path in root.rglob("*"):
                    if len(candidates) >= 500:
                        break
                    if not path.is_file():
                        continue
                    if any(part in {".file_manager", ".git", "node_modules", "__pycache__", ".venv", "venv"} for part in path.parts):
                        continue
                    rel = path.relative_to(root).as_posix()
                    key = str(path.resolve()).casefold()
                    candidates.setdefault(
                        key,
                        {"key": key, "display": rel, "path": str(path), "tokens": [rel, path.name]},
                    )
            except Exception:
                pass
        matched: list[dict] = []
        for link in candidates.values():
            if not Path(link["path"]).exists():
                continue
            normalized_tokens = [norm(token) for token in link["tokens"] if len(norm(token)) >= 3]
            if any(token in norm_text for token in normalized_tokens):
                matched.append(link)
        matched.sort(key=lambda item: (-len(norm(item["display"])), str(item["display"])))
        return matched[:12]

    def _open_chat_file(self, path: str) -> None:
        target = Path(str(path))
        if not target.exists():
            self.banner.set_message("文件已不在原位置，可能已被移动或删除：" + str(target), "warn")
            return
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        if not opened:
            self.banner.set_message("无法用默认程序打开：" + str(target), "warn")

    def _install_enter_key(self) -> None:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication

        original_key_press = self.input.keyPressEvent

        def key_press(event):
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                if event.modifiers() & Qt.ShiftModifier:
                    original_key_press(event)
                else:
                    self._primary_clicked()
                return
            original_key_press(event)

        self.input.keyPressEvent = key_press  # type: ignore[method-assign]
        del QEvent, QApplication

    def eventFilter(self, watched, event) -> bool:
        from PySide6.QtCore import QEvent

        if watched is getattr(self, "_hero_panel", None):
            if event.type() == QEvent.Type.Resize:
                self._layout_hero()
            return super().eventFilter(watched, event)
        if watched is self.input and event.type() in (
            QEvent.Type.FocusIn,
            QEvent.Type.FocusOut,
        ):
            focused = event.type() == QEvent.Type.FocusIn
            if self.composer.property("focused") != focused:
                self.composer.setProperty("focused", focused)
                style = self.composer.style()
                style.unpolish(self.composer)
                style.polish(self.composer)
        return super().eventFilter(watched, event)

    def set_workspace(self, workspace: WorkspaceRecord | None) -> None:
        self.workspace = workspace
        self.task = None
        self.current_plan = None
        self.current_report = None
        self._busy = False
        self._activity = None
        self._active_worker = None
        self._right_panel_forced = None
        self.input.clear()
        self.banner.clear()
        self._render_chat()
        self._render_task_state()

    def focus_input(self) -> None:
        self.input.setFocus()

    def _messages(self) -> list[AgentMessage]:
        return self.context.task_repo.list_messages(self.task.id) if self.task else []

    def _steps(self) -> list[AgentStep]:
        return self.context.task_repo.list_steps(self.task.id) if self.task else []

    def _mode(self) -> str:
        if self._activity == "planning":
            return "planning"
        if self._activity in {"executing", "retrying"}:
            return "executing"
        if self._activity == "undoing":
            return "undoing"
        if self.task is None:
            return "new"
        if self.task.status == "needs_input":
            return "answer"
        if self.task.status == "plan_ready":
            return "adjust"
        has_execution = self.context.execution_service.has_execution(self.task.id)
        if self.task.status in {"completed", "partially_completed"}:
            payload = _parse_json(self.task.result_json)
            if self.task.status == "completed" and not has_execution and payload.get("kind") == "chat":
                return "chat"
            return "report"
        if self.task.status == "failed":
            if has_execution:
                return "report"
            if self.task.error_code == "MODEL_NOT_CONFIGURED":
                return "retry"
            # 规划失败/轮数上限/模型输出异常后，可以直接用自然语言继续说
            return "chat"
        if self.task.status == "cancelled":
            if has_execution:
                return "report"
            return "chat"
        if self.task.status == "planning":
            return "planning"
        if self.task.status == "executing":
            if self.context.execution_service.has_execution(self.task.id):
                return "report"
        return "new"

    def _primary_clicked(self) -> None:
        if self._busy:
            return
        mode = self._mode()
        if mode in {"report", "executing", "undoing"}:
            return
        if mode == "retry":
            self._retry_task()
            return
        text = self.input.toPlainText().strip()
        if not text:
            self.banner.set_message("请先输入你想让我做的事或回答。", "warn")
            return
        if self.workspace is None:
            self.banner.set_message("请先选择工作区。", "warn")
            return
        self._submitted_text = text
        self.banner.clear()
        if mode == "new":
            self._launch(
                lambda progress, event: self.context.orchestrator.start_new_task(
                    self.workspace.id,
                    text,
                    progress=progress,
                    cancel_event=event,
                ),
                initial_stage="理解要求",
                initial_detail="正在创建任务并理解你的要求",
                activity="planning",
            )
        elif mode == "answer":
            assert self.task is not None
            task_id = self.task.id
            self._launch(
                lambda progress, event: self.context.orchestrator.answer_clarification(
                    task_id,
                    text,
                    progress=progress,
                    cancel_event=event,
                ),
                initial_stage="继续调查",
                initial_detail="已收到回答，正在沿用同一任务上下文继续",
                activity="planning",
            )
        elif mode == "adjust":
            assert self.task is not None
            task_id = self.task.id
            self._launch(
                lambda progress, event: self.context.orchestrator.adjust_plan(
                    task_id,
                    text,
                    progress=progress,
                    cancel_event=event,
                ),
                initial_stage="修订计划",
                initial_detail="正在根据你的调整重新调查，旧计划将失效",
                activity="planning",
            )
        elif mode == "chat":
            assert self.task is not None
            task_id = self.task.id
            self._launch(
                lambda progress, event: self.context.orchestrator.continue_chat(
                    task_id,
                    text,
                    progress=progress,
                    cancel_event=event,
                ),
                initial_stage="继续思考",
                initial_detail="正在结合上文继续回答",
                activity="planning",
            )
        self.input.clear()

    def _retry_task(self) -> None:
        if self.task is None:
            return
        task_id = self.task.id
        self.banner.clear()
        self._launch(
            lambda progress, event: self.context.orchestrator.retry_task(
                task_id,
                progress=progress,
                cancel_event=event,
            ),
            initial_stage="重新规划",
            initial_detail="正在重试当前任务；规划阶段不会改动文件",
            activity="planning",
        )

    def _launch(
        self,
        fn,
        *,
        initial_stage: str,
        initial_detail: str,
        activity: str = "planning",
    ) -> None:
        self._busy = True
        self._activity = activity
        self.stage_badge.setText(initial_stage)
        self.stage_badge.set_tone("amber" if activity != "executing" else "amber")
        self.banner.set_message(initial_detail, "info")
        self.progress_bar.start()
        self._update_controls()
        self._active_worker = start_worker(
            self,
            fn,
            on_success=self._worker_succeeded,
            on_error=self._worker_failed,
            on_progress=self._worker_progress,
        )

    def _worker_progress(self, stage: str, detail: str, info) -> None:
        self.stage_badge.setText(stage)
        self.stage_badge.set_tone(
            "amber"
            if stage not in {"计划已就绪"}
            else "brand"
        )
        if isinstance(info, dict) and info.get("total"):
            total = int(info.get("total") or 0)
            processed = int(info.get("processed") or 0)
            if total > 0:
                self.progress_bar.setRange(0, total)
                self.progress_bar.setValue(max(0, min(total, processed)))
                self.progress_bar.setVisible(True)
            if "success" in info or "failed" in info or "remaining" in info:
                detail = (
                    f"{detail} · 成功 {int(info.get('success') or 0)} · "
                    f"失败 {int(info.get('failed') or 0)} · 剩余 {int(info.get('remaining') or 0)}"
                )
        tone = "warn" if "暂时" in stage or "重试" in detail else "info"
        self.banner.set_message(detail or stage, tone)

    def _worker_succeeded(self, result) -> None:
        activity = self._activity
        self._busy = False
        self._activity = None
        self._active_worker = None
        self._submitted_text = None
        self.progress_bar.stop()
        if isinstance(result, TaskRecord):
            self.task = result
            self.task_updated.emit(result)
        self._render_chat()
        self._render_task_state()
        if self.task and self.task.status == "plan_ready":
            self._right_panel_forced = None
            self.tabs.setCurrentIndex(0)
            self._sync_right_panel()
        elif self.task and self.context.execution_service.has_execution(self.task.id):
            self._right_panel_forced = None
            self.tabs.setCurrentIndex(1)
            self._sync_right_panel()
            tone = "success" if self.task.status == "completed" else (
                "warn" if self.task.status in {"partially_completed", "cancelled"} else "error"
            )
            if self.current_report:
                self.banner.set_message(self.current_report["conclusion"], tone)
            if activity == "executing":
                self.stage_badge.setText(self.current_report["title"] if self.current_report else "执行结束")
                self.stage_badge.set_tone(
                    "brand" if self.task.status == "completed" else (
                        "amber" if self.task.status == "partially_completed" else "error"
                    )
                )
        elif self.task and self.task.status in {"planning", "needs_input", "failed"}:
            self.tabs.setCurrentIndex(2)

    def _worker_failed(self, exc: Exception) -> None:
        self._busy = False
        self._activity = None
        self._active_worker = None
        self.progress_bar.stop()
        if self._submitted_text:
            self.input.setPlainText(self._submitted_text)
        self._submitted_text = None
        # 审批过期、重复点击等场景下，重新读取数据库里的真实任务状态。
        if self.task is not None:
            try:
                self.task = self.context.task_repo.get(self.task.id)
            except Exception:
                pass
        if isinstance(exc, AppError):
            message = exc.message
        else:
            message = f"操作没有完成：{exc}"
        self.banner.set_message(f"{message} 当前状态已刷新，未产生新的执行批次。", "error")
        self._render_chat()
        self._render_task_state()

    # ------------------------------------------------------------------
    # 审批确认、执行、撤销与重试
    # ------------------------------------------------------------------
    def _confirm_execute(self, selected_ids: list[str]) -> None:
        if self._busy or self.task is None or self.task.status != "plan_ready":
            return
        if not self.current_plan:
            self.banner.set_message("当前没有可确认的计划，请重新规划。", "warn")
            return
        selected = list(dict.fromkeys(selected_ids or []))
        valid_ids = {op.id for op in self.current_plan.operations}
        if not selected or any(item not in valid_ids for item in selected):
            self.banner.set_message("请至少勾选一项当前计划中的动作。", "warn")
            return
        task_id = self.task.id
        revision = self.current_plan.plan_revision
        digest = self.current_plan.plan_digest
        plan_ops = {op.id: op for op in self.current_plan.operations}

        def work(progress, event):
            progress(
                "保存审批",
                f"正在保存审批记录与操作账本：选中 {len(selected)} / {len(plan_ops)} 项，"
                f"未选 {len(plan_ops) - len(selected)} 项将跳过",
                None,
            )
            approval = self.context.approval_service.create_approval(
                task_id,
                selected,
                expected_plan_revision=revision,
                expected_plan_digest=digest,
            )
            return self.context.execution_service.execute_approval(
                approval.id,
                progress=progress,
                stop_event=event,
            )

        self._launch(
            work,
            initial_stage="开始执行",
            initial_detail="正在校准审批摘要并创建一次性执行批次…",
            activity="executing",
        )

    def _retry_execution(self) -> None:
        if self._busy or self.task is None:
            return
        task_id = self.task.id
        self._launch(
            lambda progress, event: self.context.execution_service.retry_unfinished(
                task_id,
                progress=progress,
                stop_event=event,
            ),
            initial_stage="重试未完成项",
            initial_detail="只重新校验并处理失败或未开始项；已成功项不会重复执行…",
            activity="retrying",
        )

    def _undo_clicked(self) -> None:
        if self._busy or self.task is None:
            return
        report = self.current_report or self.context.execution_service.build_report(self.task.id)
        if not report or not report.get("can_undo"):
            self.banner.set_message("当前没有可撤销的已执行动作。", "warn")
            return
        counts = report.get("counts", {})
        answer = QMessageBox.question(
            self,
            "撤销本次整理",
            f"将按执行逆序，把本次仍留在整理位置的 {counts.get('executed_now', 0)} 项文件恢复到原路径。\n\n"
            "• 原记录不会抹去，而是标记为“已恢复”，并新增撤销记录；\n"
            "• 原位置若已被占用不会覆盖，该项会报告撤销失败；\n"
            "• 若文件执行后被编辑，会显示哈希差异并再次询问；\n"
            "• 撤销完全在本地完成，不需要模型在线。\n\n是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            self.banner.set_message("已取消撤销，文件保持在当前位置。", "neutral")
            return
        self._launch_undo(confirm_modified=False)

    def _launch_undo(self, *, confirm_modified: bool) -> None:
        if self.task is None:
            return
        task_id = self.task.id
        self._busy = True
        self._activity = "undoing"
        self.stage_badge.setText("撤销整理")
        self.stage_badge.set_tone("amber")
        self.progress_bar.start()
        self.banner.set_message("正在按逆序核对并恢复文件，不会覆盖任何原位置新文件…", "info")
        self._update_controls()
        self._active_worker = start_worker(
            self,
            lambda progress, event: self.context.execution_service.undo_task(
                task_id,
                confirm_modified=confirm_modified,
                progress=progress,
            ),
            on_success=self._undo_succeeded,
            on_error=self._undo_failed,
            on_progress=self._worker_progress,
        )

    def _undo_succeeded(self, outcome: object) -> None:
        self._busy = False
        self._activity = None
        self._active_worker = None
        self.progress_bar.stop()
        if isinstance(outcome, UndoOutcome) and outcome.requires_confirmation:
            details = "\n".join(
                f"• {item['current_rel_path']}" for item in outcome.edited_items
            )
            answer = QMessageBox.warning(
                self,
                "文件在执行后被编辑",
                f"以下已整理文件的当前哈希与执行时不同：\n\n{details}\n\n"
                "继续撤销会把这些修改后的文件移回原位置；原位置被占用时仍不会覆盖。是否继续？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer == QMessageBox.Yes:
                self._launch_undo(confirm_modified=True)
                return
            self.banner.set_message(
                "检测到文件被编辑，尚未恢复任何文件；原记录与文件保持现状。", "warn"
            )
            self._reload_current_task()
            self._render_task_state()
            return
        if self.task is not None:
            self._reload_current_task()
            self.task_updated.emit(self.task)
        if isinstance(outcome, UndoOutcome):
            tone = "success" if outcome.status == "completed" else (
                "warn" if outcome.status == "partial" else "error"
            )
            self.banner.set_message(outcome.message, tone)
            self.stage_badge.setText(
                "撤销完成" if outcome.status == "completed" else (
                    "部分恢复" if outcome.status == "partial" else "撤销失败"
                )
            )
            self.stage_badge.set_tone("brand" if outcome.status == "completed" else tone)
        self._render_chat()
        self._render_task_state()
        self.tabs.setCurrentIndex(1)

    def _undo_failed(self, exc: Exception) -> None:
        self._busy = False
        self._activity = None
        self._active_worker = None
        self.progress_bar.stop()
        self._reload_current_task()
        message = exc.message if isinstance(exc, AppError) else str(exc)
        self.banner.set_message(f"撤销没有完成：{message}。没有覆盖任何新文件，原记录保留。", "error")
        self._render_chat()
        self._render_task_state()

    def _reload_current_task(self) -> None:
        if self.task is None:
            return
        try:
            self.task = self.context.task_repo.get(self.task.id)
        except Exception:
            pass

    def _open_workspace_dir(self, kind: str) -> None:
        if self.workspace is None:
            return
        root = Path(self.workspace.root_path)
        if kind == "archive":
            directory = root / "课程归档"
            label = "归档目录"
        else:
            directory = root / ".file_manager" / "quarantine"
            label = "隔离目录"
        if not directory.exists() or not directory.is_dir():
            self.banner.set_message(f"{label}尚未创建或不可用：{directory}", "warn")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            self.banner.set_message(f"无法打开{label}：{directory}", "warn")

    def _cancel_clicked(self) -> None:
        if self._activity in {"executing", "retrying"}:
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("正在完成当前项…")
            self.banner.set_message(
                "已请求停止后续：当前文件操作会原子完成，尚未开始的项不再开始；已成功项可在结果页撤销。",
                "warn",
            )
            if self._active_worker is not None:
                self._active_worker.cancel()
            return
        if self._activity == "undoing":
            return
        if self.task is None and not self._busy:
            return
        if self._busy:
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("正在停止…")
            if self._active_worker is not None:
                self._active_worker.cancel()
            task_ids: set[str] = set()
            if self.task is not None:
                task_ids.add(self.task.id)
            if self.workspace is not None:
                task_ids.update(
                    task.id
                    for task in self.context.task_repo.list_for_workspace(self.workspace.id)
                    if task.status == "planning"
                )
            for task_id in task_ids:
                self.context.orchestrator.cancel_task(task_id)
            return
        if self.task is not None and self.task.status in {"needs_input", "plan_ready"}:
            if self.task.status == "plan_ready":
                self.context.approval_service.reject_plan(self.task.id)
            result = self.context.orchestrator.cancel_task(self.task.id)
            self.task = result
            self.task_updated.emit(result)
            self.input.clear()
            self._render_chat()
            self._render_task_state()

    def _new_task(self) -> None:
        if self._busy:
            return
        self.task = None
        self.current_plan = None
        self.current_report = None
        self._activity = None
        self._right_panel_forced = None
        self.input.clear()
        self.banner.clear()
        self._render_chat()
        self._render_task_state()
        self.input.setFocus()

    def _render_chat(self) -> None:
        clear_layout(self.chat_layout)
        messages = self._messages()
        self.conversation_header.setVisible(bool(messages) or self.task is not None)
        if not messages:
            self.chat_layout.addWidget(self._empty_conversation())
            self.chat_layout.addStretch(1)
            return
        for message in messages:
            payload = _parse_json(message.payload_json)
            bubble = ChatBubble(
                message.content,
                message.role,
                message.kind,
                _short_time(message.created_at),
                payload,
                file_links=self._message_file_links(message),
                on_file_click=self._open_chat_file,
            )
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            if message.role == "user":
                row.addStretch(1)
                row.addWidget(bubble, 0, Qt.AlignRight)
            else:
                row.addWidget(bubble, 0, Qt.AlignLeft)
                row.addStretch(1)
            wrapper = QWidget()
            wrapper.setLayout(row)
            self.chat_layout.addWidget(wrapper)
        self.chat_layout.addStretch(1)
        QTimer.singleShot(
            0,
            lambda: self.chat_scroll.verticalScrollBar().setValue(
                self.chat_scroll.verticalScrollBar().maximum()
            ),
        )

    def _empty_conversation(self) -> QWidget:
        """空会话：只留一句居中的问题，其余说明都收进输入框提示。"""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 20, 4, 12)
        layout.setSpacing(0)
        layout.addStretch(1)
        title = QLabel(self._greeting_text())
        title.setObjectName("OrganizeHeroTitle")
        title.setAlignment(Qt.AlignCenter)
        title.setWordWrap(True)
        self._hero_title = title
        layout.addWidget(title)
        layout.addStretch(1)
        self._hero_panel = panel
        panel.installEventFilter(self)
        return panel

    def _greeting_text(self) -> str:
        """空会话问候：已登录显示“昵称，你想让我做些什么？”，未登录显示“你想让我做些什么？”。"""
        user = None
        try:
            user = self.context.account_service.current_user()
        except Exception:
            user = None
        if user is not None:
            name = str(getattr(user, "nickname", "") or "").strip() or str(getattr(user, "display_name", "") or "").strip()
            if name:
                return f"{name}，你想让我做些什么？"
        return "你想让我做些什么？"

    def refresh_greeting(self) -> None:
        """登录/退出登录后刷新空会话问候语。"""
        if self.task is None:
            self._render_chat()
            self._update_controls()
        elif getattr(self, "_hero_title", None) is not None:
            self._hero_title.setText(self._greeting_text())

    def _layout_hero(self) -> None:
        """空态只剩一行标题，交给布局自适应，这里不再手工算宽度。"""
        return

    # ------------------------------------------------------------ 工具箱动作建议
    def _plan_suggestions(self) -> list[dict]:
        """读取模型在本次计划修订里提出的工具箱动作建议（单独存放，不影响计划摘要）。"""
        if self.task is None or self.current_plan is None:
            return []
        try:
            return self.context.capabilities.suggestion_repo.list_for(
                self.task.id, self.current_plan.plan_revision
            )
        except Exception:
            return []

    def _run_suggested_action(self, suggestion: dict) -> None:
        caps = self.context.capabilities
        labels = caps.suggestion_labels()
        label = str(labels.get(suggestion.get("kind"), suggestion.get("kind")))
        try:
            preview = caps.run_suggestion(suggestion, confirmed=False)
        except AppError as exc:
            self.banner.set_message(exc.message if hasattr(exc, "message") else str(exc), "error")
            return
        except Exception as exc:
            self.banner.set_message("预览失败：" + str(exc), "error")
            return
        summary = json.dumps(preview, ensure_ascii=False, default=str)
        if len(summary) > 1200:
            summary = summary[:1200] + "…"
        answer = QMessageBox.question(
            self,
            "确认执行：" + label,
            "模型建议：" + str(suggestion.get("reason") or "") + "\n\n预览结果：\n" + summary
            + "\n\n确认执行吗？会改动文件的操作都可以撤销或从隔离目录恢复。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        suggestion_id = str(suggestion.get("id") or "")

        def work(progress, cancel):
            del progress, cancel
            return caps.run_suggestion(suggestion, confirmed=True)

        def done(payload):
            if suggestion_id:
                caps.suggestion_repo.mark(suggestion_id, "executed")
            text = json.dumps(payload, ensure_ascii=False, default=str)
            if len(text) > 900:
                text = text[:900] + "…"
            self.banner.set_message(label + " 已执行：" + text, "success" if payload.get("ok", True) else "warn")
            self._render_task_state()

        def fail(exc):
            if suggestion_id:
                caps.suggestion_repo.mark(suggestion_id, "failed")
            self.banner.set_message(label + " 执行失败：" + str(exc), "error")

        start_worker(self, work, on_success=done, on_error=fail)

    def _render_task_state(self) -> None:
        self.current_plan = None
        self.current_report = None
        if self.task is not None:
            if self.task.status == "plan_ready":
                self.current_plan = self.context.task_repo.get_validated_plan(
                    self.task.id, current_only=True
                )
            elif self.task.plan_revision > 0:
                self.current_plan = self.context.task_repo.get_validated_plan(
                    self.task.id, revision=self.task.plan_revision
                )
        if self.current_plan:
            self.plan_view.render_plan(
                self.current_plan,
                selectable=(self.task is not None and self.task.status == "plan_ready" and not self._busy),
                suggestions=self._plan_suggestions(),
                suggestion_labels=self.context.capabilities.suggestion_labels(),
            )
        else:
            self.plan_view.show_empty()
        if self.task is not None and self.context.execution_service.has_execution(self.task.id):
            self.current_report = self.context.execution_service.build_report(self.task.id)
        if self.current_report:
            self.report_view.render(
                self.current_report,
                interactive=not self._busy,
            )
        else:
            self.report_view.show_empty()
        if self.task is not None:
            self.trace_view.render_steps(self._steps())
        else:
            self.trace_view.show_empty()
        self._update_header_state()
        self._update_controls()
        self._sync_right_panel()

    def _update_header_state(self) -> None:
        if self._busy:
            return
        status = self.task.status if self.task else None
        has_report = bool(
            self.task is not None and self.context.execution_service.has_execution(self.task.id)
        )
        mapping = {
            None: ("等待开始", "neutral"),
            "plan_ready": ("计划就绪", "brand"),
            "needs_input": ("等待回答", "amber"),
            "failed": ("已安全停止", "error"),
            "cancelled": ("已停止", "neutral"),
            "planning": ("调查中", "amber"),
            "executing": ("执行中", "amber"),
            "completed": ("全部完成", "brand"),
            "partially_completed": ("部分完成", "amber"),
        }
        text, tone = mapping.get(status, ("等待开始", "neutral"))
        payload = _parse_json(self.task.result_json if self.task else None)
        if status == "cancelled":
            if has_report:
                text = "已停止后续"
                tone = "neutral"
            elif payload.get("out_of_scope"):
                text = "超出范围"
        if status == "completed" and payload.get("kind") == "chat":
            text = "已停止调查" if payload.get("limit_reached") else "已答复"
            tone = "amber" if payload.get("limit_reached") else "brand"
        if status == "completed" and self.current_report:
            text = self.current_report.get("title", text)
        elif status in {"partially_completed", "failed"} and has_report and self.current_report:
            text = self.current_report.get("title", text)
        elif status == "failed" and payload.get("recovered"):
            title, _detail = user_error(self.task.error_code if self.task else None)
            text = title
        self.stage_badge.setText(text)
        self.stage_badge.set_tone(tone)
        if status == "needs_input":
            self.banner.set_message("请回答上面的关键问题；回答后会沿用同一任务继续，文件不会改变。", "warn")
        elif status == "plan_ready":
            self.banner.set_message(
                "请核对右侧计划：逐项勾选允许执行的动作后点击“确认并执行选中的 N 项”；"
                "未勾选项保持原位。也可在下方输入调整要求重新规划，或取消本次计划。",
                "info",
            )
        elif status == "failed" and not has_report:
            title, detail = user_error(self.task.error_code if self.task else None)
            self.banner.set_message(
                f"{payload.get('title', title)}：{payload.get('message', detail)}",
                "error",
            )
        elif has_report and self.current_report and not self._busy:
            if status == "completed":
                tone = "success"
            elif status == "partially_completed":
                tone = "warn"
            elif status == "failed":
                tone = "error"
            else:
                tone = "neutral"
            self.banner.set_message(self.current_report.get("conclusion", ""), tone)
        elif status == "cancelled":
            if payload.get("out_of_scope"):
                self.banner.set_message("这是能力范围说明，没有修改文件。你可以继续追问，或换一个文件管理要求。", "neutral")
            else:
                self.banner.set_message("已停止本次整理，文件保持不变。可以输入新的要求重新开始。", "neutral")
        elif not self._busy:
            self.banner.clear()

    def _update_controls(self) -> None:
        mode = self._mode()
        has_text = bool(self.input.toPlainText().strip())
        if mode in {"planning", "executing", "undoing"}:
            self.input.setEnabled(False)
            self.primary_button.setEnabled(False)
            self.primary_button.setText(
                {"planning": "调查中…", "executing": "执行中…", "undoing": "撤销中…"}[mode]
            )
            self.cancel_button.setVisible(True)
            if mode == "executing":
                self.cancel_button.setEnabled(True)
                self.cancel_button.setText("停止后续")
                self.input.setPlaceholderText("正在执行已批准的文件操作；点击“停止后续”会在当前项完成后生效…")
            elif mode == "undoing":
                self.cancel_button.setVisible(False)
                self.input.setPlaceholderText("正在按逆序恢复文件，撤销不会中途开始第二项半移动…")
            else:
                self.cancel_button.setEnabled(True)
                self.cancel_button.setText("停止本次整理")
                self.input.setPlaceholderText("正在只读调查，工作区文件不会改变…")
            self.new_button.setVisible(False)
            self.settings_button.setVisible(False)
            self.progress_bar.setVisible(True)
            return
        self.progress_bar.stop()
        if mode == "report":
            self.input.setEnabled(False)
            self.primary_button.setEnabled(False)
            self.primary_button.setText("查看执行结果")
            self.input.setPlaceholderText("本次执行已结束；可在右侧“执行结果”查看去向、撤销或重试未完成项")
            self.cancel_button.setVisible(False)
            self.new_button.setVisible(True)
            self.new_button.setText("新建整理")
            self.settings_button.setVisible(False)
            return
        self.input.setEnabled(True)
        labels = {
            "new": ("发送消息", "说说你想让我做些什么…例如：找到上周的预算表、整理下载文件夹、清理重复文件"),
            "answer": ("回答并继续", "输入你对上面问题的回答…"),
            "adjust": ("提交调整并重新规划", "说明要改什么，例如：把这份课件归到另一门课…（会生成新修订，旧审批失效）"),
            "retry": ("重试当前任务", "当前任务已安全停止，可点击重试或新建整理"),
            "chat": ("发送消息", "继续追问，例如：把第二个删掉 / 再看上周的 / 只要文档…"),
        }
        label, placeholder = labels.get(mode, labels["new"])
        self.primary_button.setText(label)
        self.input.setPlaceholderText(placeholder)
        self.cancel_button.setVisible(mode in {"answer", "adjust"})
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("取消本次计划" if mode == "adjust" else "停止本次整理")
        self.new_button.setVisible(mode in {"retry", "chat"})
        self.settings_button.setVisible(
            mode == "retry"
            and self.task is not None
            and self.task.error_code == "MODEL_NOT_CONFIGURED"
        )
        if mode == "retry":
            self.input.setEnabled(False)
            self.primary_button.setEnabled(True)
        else:
            self.primary_button.setEnabled(has_text)
        self.send_button.setEnabled(self.primary_button.isEnabled())
        self.send_button.setToolTip(self.primary_button.text() or "发送消息")

