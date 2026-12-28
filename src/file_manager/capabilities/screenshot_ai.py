"""智能截图管理的本地智能层（v1.3.0）。

设计原则与能力层一致：
- 本地优先：视觉特征（尺寸/版式/主色/明暗/感知哈希）、OCR 关键词标签、实体正则抽取、
  时效性判断、场景推断、语义命名兜底、相似/连拍分组、滚动长图合并全部端侧完成；
- 模型增强：配置视觉模型后，由模型给出语义名称、主题、OCR 文本、多标签、实体与场景，
  本模块负责与规则结果合并、清洗与兜底；
- 反馈闭环：人工纠正命名与标签会写入反馈，下一次命名/打标签时作为提示复用。
"""

from __future__ import annotations

import colorsys
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from file_manager.capabilities.search import parse_query as _parse_file_query
from file_manager.config import (
    SHOT_BURST_DISTANCE,
    SHOT_BURST_GAP_SECONDS,
    SHOT_EPHEMERAL_POPUP_GRACE_HOURS,
    SHOT_EPHEMERAL_QR_GRACE_HOURS,
    SHOT_LONG_RATIO,
    SHOT_NEAR_DUPLICATE_DISTANCE,
    SHOT_SEMANTIC_MAX_CHARS,
)

# ---------------------------------------------------------------------------
# 标签体系（多标签）
# ---------------------------------------------------------------------------

TAG_PRIORITY = (
    "聊天记录", "表格", "发票", "报错信息", "代码", "证件", "地图", "网页",
    "邮件", "会议", "日程", "支付", "订单", "购物", "课件", "演示文稿",
    "视频", "文档", "终端", "设置", "弹窗", "二维码", "验证码", "社交媒体",
    "系统通知", "登录", "搜索", "图表", "扫描件",
)

TAG_RULES: dict[str, tuple[str, ...]] = {
    "表格": ("excel", "xlsx", "xls", "工作表", "电子表格", "公式", "求和", "数据透视", "单元格", "sheet", "筛选", "预算表", "工资表", "报表", "统计表", "明细表", "成绩表", "费用表"),
    "聊天记录": ("微信", "wechat", "qq", "钉钉", "企业微信", "telegram", "slack", "聊天", "发送给", "语音通话", "撤回了一条消息", "文件传输助手", "消息记录"),
    "网页": ("http://", "https://", "www.", "浏览器", "chrome", "edge", "firefox", "百度一下", "网页", "收藏夹", "已复制链接"),
    "代码": ("def ", "class ", "function ", "import ", "const ", "return ", "traceback", "stack trace", "console.log", "git ", "npm ", "pip ", "public static void", "#include", "select * from", "py", "jsx"),
    "报错信息": ("error", "exception", "traceback", "报错", "错误", "异常", "失败", "崩溃", "cannot find", "not found", "undefined", "errno", "failed", "fatal", "无法找到", "找不到模块", "importerror", "typeerror", "syntaxerror", "referenceerror", "modulenotfounderror"),
    "发票": ("发票", "增值税", "发票代码", "发票号码", "购买方", "销售方", "价税合计", "税额", "开票日期", "电子发票"),
    "地图": ("地图", "导航", "高德", "百度地图", "腾讯地图", "路线", "公里", "公交", "地铁", "驾车", "步行"),
    "证件": ("身份证", "护照", "驾驶证", "行驶证", "社保卡", "居住证", "证件号码", "签发机关", "有效期限", "公民身份号码"),
    "文档": ("word", "docx", "文档", "参考文献", "摘要", "pdf", "第页"),
    "邮件": ("收件人", "发件人", "抄送", "主题", "outlook", "gmail", "foxmail", "邮件"),
    "终端": ("powershell", "cmd.exe", "bash", "zsh", "终端", "command prompt", "root@", "ssh "),
    "设置": ("设置", "preferences", "options", "常规", "高级设置", "通知", "账户设置"),
    "弹窗": ("弹窗", "提示框", "对话框", "dialog", "alert", "是否继续", "确定取消"),
    "二维码": ("二维码", "扫码", "扫一扫", "qr code"),
    "验证码": ("验证码", "校验码", "verification code", "动态码", "短信码"),
    "会议": ("会议", "腾讯会议", "zoom", "钉钉会议", "参会人", "共享屏幕", "会议号", "麦克风"),
    "日程": ("日程", "日历", "calendar", "待办", "截止", "安排"),
    "支付": ("支付", "付款", "收款", "转账", "余额", "账单", "已支付", "微信支付", "支付宝"),
    "订单": ("订单号", "订单编号", "订单详情", "待收货", "已发货", "物流", "快递"),
    "购物": ("淘宝", "京东", "拼多多", "购物车", "加入购物车", "立即购买", "销量", "优惠券"),
    "视频": ("播放", "暂停", "全屏", "清晰度", "bilibili", "哔哩哔哩", "爱奇艺", "腾讯视频", "弹幕", "进度条"),
    "课件": ("课件", "期末复习", "第一章", "第二章", "知识点", "考点", "讲义", "例题", "习题"),
    "演示文稿": ("powerpoint", "pptx", "幻灯片", "ppt"),
    "社交媒体": ("朋友圈", "微博", "抖音", "小红书", "关注", "点赞", "评论", "转发", "粉丝"),
    "系统通知": ("系统通知", "通知中心", "控制中心", "任务栏", "托盘"),
    "登录": ("登录", "注册", "忘记密码", "sign in", "log in", "password", "密码"),
    "搜索": ("搜索", "search", "搜索结果", "百度一下", "谷歌"),
    "图表": ("柱状图", "折线图", "饼图", "图表", "chart", "trend", "同比", "环比"),
    "扫描件": ("扫描", "scan", "pdf"),
}

THEME_TO_TAGS: dict[str, tuple[str, ...]] = {
    "课程课件": ("课件",),
    "聊天记录": ("聊天记录",),
    "网页浏览": ("网页",),
    "代码终端": ("代码", "终端"),
    "表格数据": ("表格",),
    "系统界面": (),
    "其他": (),
}

APP_LABELS = {
    "微信": "微信", "QQ": "QQ", "钉钉": "钉钉", "企业微信": "企业微信", "飞书": "飞书",
    "Excel": "Excel", "Word": "Word", "PowerPoint": "PowerPoint", "WPS": "WPS",
    "VS Code": "VS Code", "PyCharm": "PyCharm", "IntelliJ IDEA": "IntelliJ IDEA",
    "Chrome": "Chrome", "Edge": "Edge", "Firefox": "Firefox", "Windows 终端": "Windows 终端",
    "系统设置": "系统设置", "Outlook": "Outlook", "Photoshop": "Photoshop",
    "记事本": "记事本", "计算器": "计算器", "文件资源管理器": "文件资源管理器",
    "系统截图": "系统截图", "未知来源": "未知来源",
}
GENERIC_APPS = {"未知来源", "系统截图", ""}
GRID_APPS = {"Excel", "WPS", "PowerPoint", "Word"}
CODE_APPS = {"VS Code", "PyCharm", "IntelliJ IDEA", "Windows 终端"}

OCR_NOISE = {
    "确定", "取消", "关闭", "保存", "打开", "文件", "编辑", "查看", "帮助", "窗口", "最小化",
    "最大化", "发送", "登录", "注册", "忘记密码", "搜索", "返回", "首页", "设置", "消息",
    "通讯录", "发现", "更多", "刷新", "复制", "粘贴", "删除", "重试", "提交", "是", "否",
    "ok", "cancel", "yes", "no", "close", "save", "open", "file", "edit", "view", "help",
    "send", "login", "search", "back", "home", "settings", "messages", "more", "refresh",
}
PERSON_STOPWORDS = {
    "注意", "提示", "系统", "消息", "文件", "图片", "链接", "时间", "地点", "会议", "主题",
    "内容", "备注", "说明", "结果", "状态", "错误", "警告", "名称", "金额", "合计", "总计",
    "日期", "订单", "发票", "电话", "地址", "邮箱", "网址", "账号", "密码", "姓名", "客户",
    "收件人", "发件人", "联系人", "原价", "现价", "优惠", "支付", "付款", "买家", "卖家",
}


@dataclass
class VisualInfo:
    width: int
    height: int
    orientation: str
    aspect_ratio: float
    brightness: str
    dominant_color: str
    color_style: str
    is_long: bool
    dhash: str
    ahash: str
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def area(self) -> int:
        return int(self.width or 0) * int(self.height or 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "orientation": self.orientation,
            "aspect_ratio": round(self.aspect_ratio, 3),
            "brightness": self.brightness,
            "dominant_color": self.dominant_color,
            "color_style": self.color_style,
            "is_long": self.is_long,
            "area": self.area,
            "dhash": self.dhash,
            "ahash": self.ahash,
            **self.extra,
        }


ENTITY_LABELS: dict[str, str] = {
    "date": "日期", "time": "时间", "amount": "金额", "person": "人名", "company": "公司",
    "order_no": "订单号", "invoice_no": "发票号", "url": "网址", "email": "邮箱",
    "phone": "电话", "verification_code": "验证码", "address": "地址", "project": "项目",
}


# ---------------------------------------------------------------------------
# 视觉特征分析（纯 Qt，无额外依赖）
# ---------------------------------------------------------------------------


def _hue_name(hue: float) -> str:
    if hue < 15 or hue >= 345:
        return "红"
    if hue < 45:
        return "橙"
    if hue < 70:
        return "黄"
    if hue < 165:
        return "绿"
    if hue < 195:
        return "青"
    if hue < 255:
        return "蓝"
    if hue < 290:
        return "紫"
    return "粉"


def analyze_visual(path: str | Path) -> VisualInfo | None:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, qBlue, qGreen, qRed
    except Exception:
        return None
    image = QImage(str(path))
    if image.isNull() or image.width() <= 0 or image.height() <= 0:
        return None
    width, height = image.width(), image.height()
    ratio = width / height
    if ratio > 1.15:
        orientation = "landscape"
    elif ratio < 0.87:
        orientation = "portrait"
    else:
        orientation = "square"
    is_long = (height / max(width, 1)) >= SHOT_LONG_RATIO

    sample = image.scaled(24, 24, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_RGB32)
    total = 0
    lum_sum = 0.0
    saturated = 0
    hue_buckets: dict[str, float] = {}
    for y in range(sample.height()):
        for x in range(sample.width()):
            pixel = sample.pixel(x, y)
            r, g, b = qRed(pixel) / 255.0, qGreen(pixel) / 255.0, qBlue(pixel) / 255.0
            h, s, v = colorsys.rgb_to_hsv(r, g, b)
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            lum_sum += lum
            total += 1
            if s > 0.25 and v > 0.2:
                saturated += 1
                name = _hue_name(h * 360.0)
                hue_buckets[name] = hue_buckets.get(name, 0.0) + (0.4 + s)
    mean_lum = (lum_sum / total) * 255.0 if total else 0.0
    brightness = "dark" if mean_lum < 70 else ("light" if mean_lum > 185 else "medium")
    saturated_ratio = saturated / total if total else 0.0
    color_style = "彩色" if saturated_ratio >= 0.12 else "单色"
    if hue_buckets:
        dominant_color = max(hue_buckets.items(), key=lambda item: item[1])[0]
    else:
        dominant_color = "黑" if mean_lum < 50 else ("白" if mean_lum > 200 else "灰")

    dhash = ahash = ""
    try:
        from file_manager.capabilities.images import perceptual_hashes

        hashes = perceptual_hashes(path)
        if hashes is not None:
            dhash, ahash = hashes.dhash, hashes.ahash
    except Exception:
        dhash = ahash = ""
    return VisualInfo(
        width=width,
        height=height,
        orientation=orientation,
        aspect_ratio=ratio,
        brightness=brightness,
        dominant_color=dominant_color,
        color_style=color_style,
        is_long=is_long,
        dhash=dhash,
        ahash=ahash,
        extra={
            "mean_luminance": round(mean_lum, 1),
            "saturated_ratio": round(saturated_ratio, 3),
            "has_transparency": bool(image.hasAlphaChannel()),
        },
    )


def estimate_compressed_size(path: str | Path, *, quality: int = 80) -> int | None:
    try:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
    except Exception:
        return None
    image = QImage(str(path))
    if image.isNull():
        return None
    array = QByteArray()
    buffer = QBuffer(array)
    buffer.open(QIODevice.WriteOnly)
    try:
        saved = image.save(buffer, "JPG", quality)
    finally:
        buffer.close()
    return int(array.size()) if saved else None


def hamming_hex(left: str, right: str) -> int:
    if not left or not right or len(left) != len(right):
        return 64
    try:
        return bin(int(left, 16) ^ int(right, 16)).count("1")
    except ValueError:
        return 64


def perceptual_distance(left: dict[str, Any], right: dict[str, Any]) -> int:
    """两张截图的感知距离：dHash 与 aHash 取较小值（对缩放/压缩更宽容）。"""
    candidates = []
    for key in ("dhash", "ahash"):
        a, b = str(left.get(key) or ""), str(right.get(key) or "")
        if a and b:
            candidates.append(hamming_hex(a, b))
    return min(candidates) if candidates else 64


# ---------------------------------------------------------------------------
# 来源应用与场景推断
# ---------------------------------------------------------------------------


def infer_source_app(source_path: str | Path, ocr_text: str = "") -> str:
    name = Path(str(source_path)).name.lower()
    text = (ocr_text or "").lower()
    # 先看截图里的应用品牌词，再看文件名前缀
    brand_rules = (
        ("微信", ("微信", "wechat", "文件传输助手", "朋友圈")),
        ("企业微信", ("企业微信", "wxwork")),
        ("QQ", ("qq", "腾讯qq")),
        ("钉钉", ("钉钉", "dingtalk")),
        ("飞书", ("飞书", "feishu", "lark")),
        ("Excel", ("excel", "xlsx", "工作簿", "数据透视")),
        ("PowerPoint", ("powerpoint", "ppt", "幻灯片")),
        ("Word", ("microsoft word", "word文档", "docx")),
        ("WPS", ("wps",)),
        ("VS Code", ("visual studio code", "vscode")),
        ("PyCharm", ("pycharm",)),
        ("IntelliJ IDEA", ("intellij",)),
        ("Chrome", ("google chrome", "chrome")),
        ("Edge", ("microsoft edge",)),
        ("Firefox", ("firefox",)),
        ("Windows 终端", ("powershell", "命令提示符", "windows terminal", "cmd.exe")),
        ("Outlook", ("outlook",)),
        ("Photoshop", ("photoshop",)),
        ("计算器", ("计算器",)),
        ("文件资源管理器", ("文件资源管理器", "此电脑")),
    )
    for app, keywords in brand_rules:
        if any(keyword in text for keyword in keywords):
            return app
    prefix_rules = (
        ("微信", ("微信图片", "wechat", "mmexport", "wx_camera")),
        ("QQ", ("qq图片", "qq截图", "qq_", "qq20")),
        ("钉钉", ("钉钉", "dingtalk")),
        ("企业微信", ("企业微信", "wxwork")),
        ("飞书", ("飞书", "lark")),
        ("Snipaste", ("snipaste",)),
        ("系统截图", ("screenshot", "屏幕截图", "snipping")),
    )
    for app, keywords in prefix_rules:
        if any(keyword in name for keyword in keywords):
            return app
    return "未知来源"


def infer_tags(
    ocr_text: str = "",
    *,
    title: str = "",
    semantic_name: str = "",
    theme: str = "",
    source_app: str = "",
    source_path: str = "",
    has_chart: bool | None = None,
    rejected: Sequence[str] = (),
) -> list[tuple[str, float, str]]:
    """按内容关键词打多标签，返回 [(tag, confidence, source)]，按置信度降序。"""
    haystack = " ".join([ocr_text or "", title or "", semantic_name or "", Path(str(source_path or "")).name, source_app or ""]).lower()
    scores: dict[str, float] = {}
    for theme_tag in THEME_TO_TAGS.get(theme or "", ()):
        scores[theme_tag] = max(scores.get(theme_tag, 0.0), 0.7)
    for tag, keywords in TAG_RULES.items():
        hits = [keyword for keyword in keywords if keyword and keyword in haystack]
        if hits:
            # 关键词越长、命中越多，置信度越高
            confidence = min(0.95, 0.62 + 0.08 * len(hits) + (0.05 if any(len(item) >= 4 for item in hits) else 0.0))
            scores[tag] = max(scores.get(tag, 0.0), confidence)
    if "确定" in haystack and "取消" in haystack:
        scores["弹窗"] = max(scores.get("弹窗", 0.0), 0.72)
    if has_chart:
        scores["图表"] = max(scores.get("图表", 0.0), 0.8)
    code_markers = ("traceback", ".py", "importerror", "typeerror", "syntaxerror", "referenceerror",
                    "modulenotfounderror", "cannot find module", "exception", "console.log", "def ", "function ")
    if "报错信息" in scores and any(marker in haystack for marker in code_markers):
        scores["代码"] = max(scores.get("代码", 0.0), 0.86)
    rejected_set = {str(item) for item in rejected or []}
    ordered = sorted(scores.items(), key=lambda item: (-item[1], TAG_PRIORITY.index(item[0]) if item[0] in TAG_PRIORITY else 99))
    return [(tag, round(score, 2), "rule") for tag, score in ordered if tag not in rejected_set and tag in TAG_PRIORITY][:10]


def infer_scene(
    tags: Sequence[str], source_app: str = "", ocr_text: str = "", entities: Sequence[dict[str, Any]] | None = None
) -> tuple[str, str, float]:
    """结合内容标签、来源应用与实体推断“当时在做什么”。"""
    tagset = set(tags)
    text = (ocr_text or "").lower()
    if "代码" in tagset and "报错信息" in tagset:
        return "调试代码", "含代码片段且出现报错信息", 0.86
    if "报错信息" in tagset and ("弹窗" in tagset or "确定" in text):
        return "处理报错弹窗", "截图里是错误提示弹窗", 0.8
    if "终端" in tagset and ("代码" in tagset or "error" in text or "报错信息" in tagset):
        return "调试代码", "终端里在运行/调试程序", 0.78
    if "会议" in tagset and "聊天记录" in tagset:
        return "开会沟通", "会议界面与聊天记录同时出现", 0.82
    if "会议" in tagset:
        return "开会中", "含会议界面/参会人/共享屏幕等元素", 0.82
    if "聊天记录" in tagset and "日程" in tagset:
        return "协调日程", "聊天里在约时间/确认日程", 0.7
    if "聊天记录" in tagset:
        app = source_app if source_app not in GENERIC_APPS else "即时通讯"
        return f"用{app}沟通", "聊天记录界面", 0.75
    if "表格" in tagset:
        return "处理表格数据", "表格/工作表界面", 0.82
    if "发票" in tagset or "支付" in tagset or "订单" in tagset:
        return "报销/付款", "含发票、支付或订单信息", 0.78
    if "购物" in tagset:
        return "网购比价", "电商商品/购物车界面", 0.72
    if "地图" in tagset:
        return "查路线", "地图/导航界面", 0.82
    if "证件" in tagset:
        return "登记证件信息", "身份证/护照等证件画面", 0.8
    if "证件" in tagset or "扫描件" in tagset:
        return "扫描/存档材料", "文档扫描件", 0.7
    if "代码" in tagset:
        return "编写代码", "代码编辑器界面", 0.78
    if "终端" in tagset:
        return "运行命令", "终端/命令行界面", 0.75
    if "课件" in tagset or "演示文稿" in tagset or "文档" in tagset:
        return "阅读/整理文档", "课件、演示文稿或文档界面", 0.72
    if "网页" in tagset or "搜索" in tagset:
        return "浏览网页/查资料", "浏览器或搜索结果页面", 0.72
    if "设置" in tagset:
        return "调整系统/应用设置", "设置界面", 0.68
    if "视频" in tagset:
        return "看视频", "视频播放器界面", 0.7
    if "邮件" in tagset:
        return "处理邮件", "邮件客户端界面", 0.75
    if "社交媒体" in tagset:
        return "刷社交媒体", "朋友圈/微博/小红书等界面", 0.68
    if source_app not in GENERIC_APPS:
        return f"使用{source_app}", "来源应用：" + source_app, 0.55
    return "日常截屏", "未识别到明确场景", 0.3


# ---------------------------------------------------------------------------
# 实体抽取（规则兜底；模型结果在服务层合并）
# ---------------------------------------------------------------------------

DATE_YMD = re.compile(r"(?<!\d)(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
DATE_MD = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日")
TIME_HM = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)")
CURRENCY_PREFIX = re.compile(r"(?:¥|￥|\$|RMB|CNY)\s?([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.IGNORECASE)
CURRENCY_SUFFIX = re.compile(r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s?(万元|亿元|元|美元|USD)", re.IGNORECASE)
URL_RE = re.compile(r"""https?://[^\s，。；;）)】\]\"'<>]+""")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
ORDER_RE = re.compile(r"(?:订单号|订单编号|交易号|流水号|运单号|快递单号|物流单号|单号|订单)\s*[:：#]?\s*([A-Za-z0-9][A-Za-z0-9\-]{5,31})")
INVOICE_RE = re.compile(r"(?:发票号码|发票代码|发票号)\s*[:：#]?\s*(\d{6,24})")
OTP_RE = re.compile(r"(?:验证码|校验码|动态码|verification\s*code|otp)\s*(?:是|为|[:：])?\s*(\d{4,8})", re.IGNORECASE)
COMPANY_RE = re.compile(
    r"[\u4e00-\u9fa5A-Za-z0-9（）()·]{2,28}?(?:股份有限公司|有限责任公司|有限公司|集团|银行|大学|学院|医院|研究院|事务所|商贸|商店|超市)"
)
PERSON_LABEL_RE = re.compile(r"(?:姓名|联系人|客户|收件人|发件人|参会人|主讲人|演讲人|申请人|经办人)\s*[:：]\s*([\u4e00-\u9fa5]{2,4})")
CHAT_LINE_RE = re.compile(r"^\s*([\u4e00-\u9fa5]{2,4})\s*[:：]", re.MULTILINE)
PROJECT_RE = re.compile(r"(?:项目名称|项目名|项目)\s*[:：]\s*([\u4e00-\u9fa5A-Za-z0-9\-_]{2,24})")
ADDRESS_RE = re.compile(r"(?:地址|住址|收货地址)\s*[:：]\s*([^\n]{4,60})")
COMPANY_PREFIX_NOISE = ("购买方名称", "销售方名称", "名称", "购买方", "销售方", "单位名称", "单位", "公司名称", "开票方", "收款方", "付款方", "纳税人识别号", "抬头")


def _fmt_number(value: float) -> str:
    text = ("%.2f" % value).rstrip("0").rstrip(".")
    return text or "0"


def _money_to_number(raw: str, unit: str = "元") -> str:
    try:
        number = float(raw.replace(",", ""))
    except ValueError:
        return raw
    if unit in ("万元",):
        number *= 10000
    elif unit in ("亿元",):
        number *= 100000000
    return _fmt_number(number)


def extract_entities(text: str) -> list[dict[str, Any]]:
    """从 OCR 文本里抽取结构化实体；返回去重后的列表，每项含 kind/value/normalized/confidence/source。"""
    source = text or ""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, value: str, normalized: str | None = None, confidence: float = 0.8) -> None:
        value = (value or "").strip().strip("，。,.;；:：")
        if not value:
            return
        key = (kind, value)
        if key in seen:
            return
        seen.add(key)
        out.append(
            {
                "kind": kind,
                "value": value[:200],
                "normalized": (normalized or value)[:200],
                "confidence": confidence,
                "source": "rule",
            }
        )

    for match in DATE_YMD.finditer(source):
        try:
            year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
            if 1 <= month <= 12 and 1 <= day <= 31:
                add("date", match.group(0), "%04d-%02d-%02d" % (year, month, day), 0.88)
        except ValueError:
            continue
    for match in DATE_MD.finditer(source):
        month, day = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            add("date", match.group(0), "%02d-%02d" % (month, day), 0.7)
    for match in TIME_HM.finditer(source):
        add("time", match.group(0), "%02d:%02d" % (int(match.group(1)), int(match.group(2))), 0.7)
    for match in CURRENCY_PREFIX.finditer(source):
        raw = match.group(1)
        prefix = match.group(0).strip()[0]
        if prefix in ("$",):
            add("amount", match.group(0), "USD:" + _fmt_number(float(raw.replace(",", ""))), 0.85)
        else:
            add("amount", match.group(0), _money_to_number(raw, "元"), 0.86)
    for match in CURRENCY_SUFFIX.finditer(source):
        unit = match.group(2)
        normalized = _money_to_number(match.group(1), unit)
        if unit in ("美元", "USD"):
            normalized = "USD:" + normalized
        add("amount", match.group(0), normalized, 0.88)
    for match in URL_RE.finditer(source):
        add("url", match.group(0).rstrip(".,;；。，）)"), match.group(0).rstrip(".,;；。，）)").lower(), 0.9)
    for match in EMAIL_RE.finditer(source):
        add("email", match.group(0), match.group(0).lower(), 0.9)
    for match in PHONE_RE.finditer(source):
        add("phone", match.group(0), match.group(0), 0.85)
    for match in ORDER_RE.finditer(source):
        add("order_no", match.group(1), match.group(1).upper(), 0.84)
    for match in INVOICE_RE.finditer(source):
        add("invoice_no", match.group(1), match.group(1), 0.86)
    for match in OTP_RE.finditer(source):
        add("verification_code", match.group(1), match.group(1), 0.9)
    for match in COMPANY_RE.finditer(source):
        value = match.group(0)
        for prefix in COMPANY_PREFIX_NOISE:
            if value.startswith(prefix) and len(value) > len(prefix) + 3:
                value = value[len(prefix):]
                break
        value = value.lstrip("：:，,。. 、")
        if len(value) >= 4:
            add("company", value, value, 0.78)
    for match in PERSON_LABEL_RE.finditer(source):
        name = match.group(1)
        if name not in PERSON_STOPWORDS:
            add("person", name, name, 0.82)
    chat_names = 0
    for match in CHAT_LINE_RE.finditer(source):
        name = match.group(1)
        if name in PERSON_STOPWORDS or chat_names >= 4:
            continue
        add("person", name, name, 0.62)
        chat_names += 1
    for match in PROJECT_RE.finditer(source):
        add("project", match.group(1), match.group(1), 0.8)
    for match in ADDRESS_RE.finditer(source):
        add("address", match.group(1), match.group(1), 0.7)
    return out


def merge_entities(*groups: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        for item in group or []:
            kind = str(item.get("kind") or "").strip()
            value = str(item.get("value") or "").strip()
            if not kind or not value:
                continue
            key = (kind, value.casefold())
            if key in seen:
                continue
            seen.add(key)
            merged.append(
                {
                    "kind": kind,
                    "value": value[:200],
                    "normalized": str(item.get("normalized") or value)[:200],
                    "confidence": float(item.get("confidence") or 0.8),
                    "source": str(item.get("source") or "rule"),
                }
            )
            if len(merged) >= 80:
                return merged
    return merged


# ---------------------------------------------------------------------------
# 时效性判断（一次性验证码 / 临时弹窗 / 过期二维码）
# ---------------------------------------------------------------------------


def parse_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment


def detect_ephemeral(
    ocr_text: str = "",
    *,
    tags: Sequence[str] = (),
    entities: Sequence[dict[str, Any]] = (),
    captured_at: Any = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    tagset = set(tags or ())
    text = (ocr_text or "").lower()
    has_code = any(item.get("kind") == "verification_code" for item in entities or ())
    if has_code or "验证码" in tagset:
        return {
            "kind": "otp",
            "reason": "一次性验证码/动态码，通常几分钟内失效，过期后无需保留",
            "confidence": 0.92,
        }
    captured = parse_dt(captured_at)
    age_hours = None
    if captured is not None:
        age_hours = ((now or datetime.now().astimezone()) - captured).total_seconds() / 3600.0
    if "二维码" in tagset:
        time_words = ("过期", "失效", "重新获取", "有效期", "刷新", "请在", "限时")
        if any(word in text for word in time_words) or (age_hours is not None and age_hours >= SHOT_EPHEMERAL_QR_GRACE_HOURS):
            return {
                "kind": "expired_qr",
                "reason": "限时二维码/扫码截图，可能已经过期",
                "confidence": 0.82 if any(word in text for word in time_words) else 0.55,
            }
    important = {"amount", "company", "order_no", "invoice_no"}
    has_important = any(item.get("kind") in important for item in entities or ())
    if "弹窗" in tagset and not has_important:
        if age_hours is not None and age_hours >= SHOT_EPHEMERAL_POPUP_GRACE_HOURS:
            return {
                "kind": "temp_popup",
                "reason": "一次性弹窗/提示，通常无需长期保留",
                "confidence": 0.5,
            }
    return None


# ---------------------------------------------------------------------------
# 语义命名（模型优先，本地兜底；结合人工纠正反馈）
# ---------------------------------------------------------------------------

_FILENAME_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_GENERIC_TITLES = {"", "截图", "截屏", "屏幕截图", "screenshot", "image", "未命名", "新建图像", "未分类", "其他", "snipping"}


def sanitize_name(value: str, *, max_chars: int = SHOT_SEMANTIC_MAX_CHARS) -> str:
    text = _FILENAME_BAD.sub(" ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" .。-_")
    text = text[:max_chars].strip(" .。-_")
    return text or "截图"


def is_generic_title(title: str) -> bool:
    value = str(title or "").strip().lower()
    if value in _GENERIC_TITLES:
        return True
    return bool(re.match(r"^(screenshot|screen shot|屏幕截图|微信截图|qq截图|截图)[_\-\s]?\d", value))


def _meaningful_ocr_lines(ocr_text: str) -> list[str]:
    lines: list[str] = []
    for raw in (ocr_text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip(" \t|•·")
        if not line or len(line) < 2 or len(line) > 80:
            continue
        lowered = line.lower()
        if lowered in OCR_NOISE:
            continue
        if re.fullmatch(r"[\d\s.,:：%￥¥$/\-]+", line):
            continue
        lines.append(line)
    return lines


def _strip_speaker_prefix(line: str) -> str:
    match = re.match(r"^\s*[\u4e00-\u9fa5A-Za-z0-9]{2,4}\s*[:：]\s*(.+)$", line)
    if match:
        tail = match.group(1).strip()
        if len(tail) >= 2:
            return tail
    return line.strip()


def _chat_topic(ocr_text: str) -> str:
    """从聊天截图里取一条短主题：去掉说话人前缀，再截到第一个语气/结构词。"""
    for line in _meaningful_ocr_lines(ocr_text):
        if re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9]{2,4}\s*[:：]\s*", line):
            continue
        tail = _strip_speaker_prefix(line)
        if not tail or tail.lower() in OCR_NOISE:
            continue
        head = re.split(r"[，。；,.;:：!?！？\s]", tail, maxsplit=1)[0]
        head = re.split(r"(?:里|的|了|吗|呢|吧|啊|呀)", head, maxsplit=1)[0]
        candidate = sanitize_name(head or tail, max_chars=12)
        if len(candidate) >= 2:
            return candidate
    return ""


def extract_topic(
    ocr_text: str = "",
    *,
    title: str = "",
    project: str | None = None,
    entities: Sequence[dict[str, Any]] = (),
    person_only: bool = False,
) -> str:
    if project:
        return sanitize_name(project, max_chars=18)
    if person_only:
        for item in entities:
            if item.get("kind") == "person" and item.get("value"):
                return str(item["value"])[:12]
    if title and not is_generic_title(title):
        return sanitize_name(title, max_chars=18)
    for line in _meaningful_ocr_lines(ocr_text):
        cleaned = _strip_speaker_prefix(line)
        if cleaned:
            return sanitize_name(cleaned, max_chars=18)
    for item in entities:
        if item.get("kind") in {"company", "person", "invoice_no", "order_no", "project"} and item.get("value"):
            return sanitize_name(str(item["value"]), max_chars=18)
    return ""


def _apply_feedback_name(
    hints: dict[str, Any] | None, *, ocr_text: str, title: str, tags: Sequence[str]
) -> str | None:
    """如果人工纠正过的语义名里的关键片段出现在当前截图里，沿用用户的命名习惯。"""
    if not hints:
        return None
    haystack = " ".join([ocr_text or "", title or "", " ".join(tags or ())]).lower()
    for item in hints.get("name_corrections") or []:
        corrected = str(item.get("corrected") or "").strip()
        if not corrected:
            continue
        for segment in re.split(r"[-—–_·\s]+", corrected):
            if len(segment) >= 2 and segment.lower() in haystack and not segment.isdigit():
                return sanitize_name(corrected)
    return None


def build_local_semantic_name(
    *,
    title: str = "",
    ocr_text: str = "",
    tags: Sequence[str] = (),
    entities: Sequence[dict[str, Any]] = (),
    source_app: str = "未知来源",
    captured_at: Any = None,
    project: str | None = None,
    hints: dict[str, Any] | None = None,
    max_chars: int = SHOT_SEMANTIC_MAX_CHARS,
) -> str:
    """本地规则生成有意义的名字；模型可用时优先使用模型给出的语义名。"""
    tags_list = [tag for tag in tags if tag]
    from_feedback = _apply_feedback_name(hints, ocr_text=ocr_text, title=title, tags=tags_list)
    if from_feedback:
        return sanitize_name(from_feedback, max_chars=max_chars)
    app = source_app if source_app in APP_LABELS else "未知来源"
    app_known = app not in GENERIC_APPS
    captured = parse_dt(captured_at)
    primary = next((tag for tag in TAG_PRIORITY if tag in tags_list), "")
    person = next((str(item["value"]) for item in entities if item.get("kind") == "person" and item.get("value")), "")
    company = next((str(item["value"]) for item in entities if item.get("kind") == "company" and item.get("value")), "")
    topic = extract_topic(ocr_text, title=title, project=project, entities=entities)
    # 聊天主题可能需要取冒号后的内容；若 topic 是 "张三" 之类人名，则保留下方组合逻辑会避免重复
    parts: list[str] = []

    if "聊天记录" in tags_list:
        if app == "微信":
            parts.append("微信聊天")
        elif app_known and app not in {"系统截图"}:
            parts.append(app + "聊天")
        else:
            parts.append("聊天记录")
        chat_topic = _chat_topic(ocr_text)
        if person:
            parts.append(person)
        if chat_topic and chat_topic not in parts and chat_topic != person:
            parts.append(chat_topic)
        elif not chat_topic and topic and topic not in parts and topic != person:
            parts.append(topic)
        if len(parts) == 1:
            parts.append(captured.strftime("%m-%d") if captured else "对话")
    elif "报错信息" in tags_list:
        head = topic or "错误提示"
        if app_known and app not in {"系统截图"}:
            parts = [head, app + "报错截图"]
        else:
            parts = ["报错弹窗", head]
    elif "表格" in tags_list:
        base = topic or "表格"
        if app in {"Excel", "WPS"}:
            parts = [base, app + "截图"]
        elif base.endswith("表") or "表" in base:
            parts = [base + "截图"]
        else:
            parts = [base + "-表格截图"]
            parts = ["-".join(parts)]
    elif "发票" in tags_list:
        parts = ["发票", company or topic or "扫描件"]
    elif "证件" in tags_list:
        parts = ["证件", topic or "扫描件"]
    elif "地图" in tags_list:
        parts = ["地图", topic or "路线"]
    elif "网页" in tags_list:
        parts = ["网页", topic or "浏览记录"]
    elif "代码" in tags_list:
        parts = ["代码", topic or "片段"]
        if app in CODE_APPS:
            parts.append(app)
    elif "会议" in tags_list:
        parts = ["会议", topic or (captured.strftime("%m-%d") if captured else "记录")]
    elif "演示文稿" in tags_list:
        parts = [topic or "幻灯片", app if app_known and app != "系统截图" else "演示文稿"]
    else:
        base = topic or primary or (app if app_known and app != "系统截图" else "截图")
        parts = [base]
        suffix = ""
        if app_known and app != "系统截图" and app not in base and app != primary:
            suffix = app
        elif primary and primary not in base:
            suffix = primary
        if suffix:
            parts.append(suffix)
        if len(parts) == 1 and parts[0] == "截图":
            parts.append(captured.strftime("%Y%m%d-%H%M") if captured else "记录")
    raw = "-".join(part for part in parts if part)
    raw = re.sub(r"-{2,}", "-", raw)
    return sanitize_name(raw, max_chars=max_chars)


# ---------------------------------------------------------------------------
# 自然语言查询解析（截图场景：上周/报错弹窗/有发票金额/深色/横图/含图表…）
# ---------------------------------------------------------------------------

TAG_SYNONYMS: dict[str, tuple[str, ...]] = {
    "报错信息": ("报错弹窗", "错误弹窗", "报错截图", "报错信息", "错误提示", "报错", "错误", "异常", "崩溃", "error", "exception"),
    "发票": ("电子发票", "增值税发票", "发票", "开票"),
    "表格": ("电子表格", "表格数据", "excel", "表格"),
    "聊天记录": ("聊天记录", "微信聊天", "qq聊天", "聊天对话", "对话记录", "聊天"),
    "网页": ("网页截图", "网页", "浏览器", "网站"),
    "代码": ("代码片段", "源代码", "源码", "代码"),
    "地图": ("地图", "导航", "路线"),
    "证件": ("身份证", "护照", "驾驶证", "社保卡", "证件"),
    "二维码": ("二维码", "扫码", "qr"),
    "验证码": ("验证码", "动态码", "校验码", "otp"),
    "会议": ("腾讯会议", "视频会议", "会议", "开会"),
    "日程": ("日程表", "日程", "日历", "待办"),
    "支付": ("付款截图", "支付截图", "付款", "支付", "转账", "收款"),
    "订单": ("订单号", "订单详情", "订单"),
    "购物": ("淘宝", "京东", "拼多多", "购物车", "购物"),
    "视频": ("视频截图", "视频", "播放器"),
    "课件": ("课件", "讲义", "复习资料"),
    "演示文稿": ("幻灯片", "演示文稿", "ppt", "powerpoint"),
    "文档": ("word", "文档", "pdf"),
    "邮件": ("邮件", "邮箱", "收件箱"),
    "终端": ("命令行", "终端", "powershell", "cmd", "bash"),
    "设置": ("设置界面", "系统设置", "设置"),
    "弹窗": ("弹窗", "对话框", "提示框", "弹出"),
    "系统通知": ("系统通知", "通知"),
    "社交媒体": ("朋友圈", "微博", "抖音", "小红书"),
    "登录": ("登录页", "登录界面", "登录"),
    "扫描件": ("扫描件", "扫描"),
}

ENTITY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "amount": ("有金额", "带金额", "金额", "多少钱", "花了多少", "消费金额", "价格"),
    "date": ("有日期", "带日期", "日期"),
    "order_no": ("订单号", "订单编号", "运单号", "快递单号", "单号"),
    "invoice_no": ("发票号码", "发票代码", "发票号"),
    "url": ("网址", "链接", "url", "网站地址"),
    "email": ("邮箱地址", "电子邮箱", "邮箱", "email"),
    "phone": ("手机号", "电话号码", "电话", "phone"),
    "person": ("联系人", "人名", "姓名"),
    "company": ("公司名称", "公司名", "公司"),
    "verification_code": ("验证码", "动态码", "校验码"),
    "address": ("地址", "住址"),
}

VISUAL_PHRASES: tuple[tuple[str, Any, tuple[str, ...]], ...] = (
    ("has_face", False, ("无人脸", "不含人脸", "没有人脸")),
    ("has_face", True, ("含人脸", "有人脸", "带人脸", "人脸", "头像")),
    ("has_chart", False, ("无图表", "不含图表")),
    ("has_chart", True, ("含图表", "有图表", "带图表", "柱状图", "折线图", "饼图", "图表")),
    ("has_qr", True, ("有二维码", "带二维码", "含二维码")),
    ("is_long", True, ("滚动截图", "长截图", "截长图", "长图")),
    ("brightness", "dark", ("深色背景", "深色", "暗色", "夜间模式", "黑色背景", "黑底")),
    ("brightness", "light", ("浅色背景", "浅色", "亮色", "白色背景", "白底")),
    ("orientation", "landscape", ("横图", "横向", "横屏")),
    ("orientation", "portrait", ("竖图", "竖向", "竖屏")),
    ("orientation", "square", ("方图", "正方形")),
)
COLOR_WORDS: dict[str, tuple[str, ...]] = {
    "红": ("红色", "红底", "红的"),
    "橙": ("橙色", "橘色"),
    "黄": ("黄色", "黄底"),
    "绿": ("绿色", "绿底"),
    "青": ("青色",),
    "蓝": ("蓝色", "蓝底", "蓝调"),
    "紫": ("紫色", "紫底"),
    "粉": ("粉色", "粉红"),
    "黑": ("黑色", "黑底"),
    "白": ("白色", "白底"),
    "灰": ("灰色", "灰底"),
}
SCENE_SYNONYMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("调试", ("调试代码时", "调试代码", "调试时", "调试")),
    ("开会", ("开会时", "开会中", "开会", "会议时")),
    ("报销", ("报销时", "报销")),
    ("表格", ("处理表格时", "做表格时", "处理表格")),
    ("文档", ("看文档时", "阅读文档")),
    ("网页", ("查资料时", "浏览网页时")),
)
SHOT_NOISE_PHRASES = (
    "那张有", "这张有", "找一下", "帮我找", "帮我", "找找", "看看", "给我", "请问",
    "屏幕截图", "截图", "截屏", "那张", "这张", "那个", "这个", "一张", "一个", "图片", "画面",
    "显示", "当时", "时候", "拍的", "截的", "有没有", "哪些", "哪个", "什么", "定位", "搜索", "查找",
    "的图", "图", "里", "中", "一下", "关于", "有关", "记录", "内容",
)
SHOT_NOISE_WORDS = {
    "截图", "截屏", "图片", "图", "那张", "这张", "当时", "时候", "显示", "一下", "的", "了", "有", "带",
    "包含", "那张有", "这张有", "在", "是", "我", "把", "请", "帮", "帮我", "找", "找一下", "看", "看看",
    "里", "中", "上", "和", "与", "或", "那个", "这个", "一张", "一个", "记录", "内容", "画面", "的图", "拍的",
    "截的", "定位", "搜索", "查找", "哪些", "哪个", "什么", "有没有", "吗", "呢", "吧", "啊", "呀",
}


@dataclass
class ScreenshotQuery:
    raw: str
    keywords: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    entity_kinds: list[str] = field(default_factory=list)
    scenes: list[str] = field(default_factory=list)
    brightness: str | None = None
    orientation: str | None = None
    is_long: bool | None = None
    has_face: bool | None = None
    has_chart: bool | None = None
    has_qr: bool | None = None
    colors: list[str] = field(default_factory=list)
    mtime_from: int | None = None
    mtime_to: int | None = None
    time_label: str = ""
    explain: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "keywords": self.keywords,
            "tags": self.tags,
            "entity_kinds": self.entity_kinds,
            "scenes": self.scenes,
            "brightness": self.brightness,
            "orientation": self.orientation,
            "is_long": self.is_long,
            "has_face": self.has_face,
            "has_chart": self.has_chart,
            "has_qr": self.has_qr,
            "colors": self.colors,
            "mtime_from": self.mtime_from,
            "mtime_to": self.mtime_to,
            "time_label": self.time_label,
            "explain": self.explain,
        }


def _strip_phrases(text: str, phrases: Iterable[str]) -> str:
    working = text
    for phrase in sorted({p for p in phrases if p}, key=len, reverse=True):
        if phrase in working.lower():
            working = re.sub(re.escape(phrase), " ", working, flags=re.IGNORECASE)
    return working


def parse_screenshot_query(raw: str, *, now: datetime | None = None) -> ScreenshotQuery:
    text = (raw or "").strip()
    query = ScreenshotQuery(raw=text)
    if not text:
        return query
    lowered = text.lower()
    working = text

    matched_tag_phrases: list[str] = []
    for tag, synonyms in TAG_SYNONYMS.items():
        hits = [syn for syn in synonyms if syn.lower() in lowered]
        if hits:
            query.tags.append(tag)
            matched_tag_phrases.extend(hits)
    matched_tag_phrases.sort(key=len, reverse=True)
    working = _strip_phrases(working, matched_tag_phrases)

    matched_entity_phrases: list[str] = []
    for kind, synonyms in ENTITY_SYNONYMS.items():
        hits = [syn for syn in synonyms if syn.lower() in working.lower()]
        if hits:
            query.entity_kinds.append(kind)
            matched_entity_phrases.extend(hits)
    matched_entity_phrases.sort(key=len, reverse=True)
    working = _strip_phrases(working, matched_entity_phrases)

    for attr, value, phrases in VISUAL_PHRASES:
        hits = [phrase for phrase in phrases if phrase.lower() in working.lower()]
        if hits:
            if attr in {"has_face", "has_chart", "has_qr", "is_long"}:
                setattr(query, attr, value)
            else:
                setattr(query, attr, value)
            working = _strip_phrases(working, hits)

    for color, words in COLOR_WORDS.items():
        hits = [word for word in words if word in working]
        if hits:
            if color not in query.colors:
                query.colors.append(color)
            working = _strip_phrases(working, hits)

    for scene, phrases in SCENE_SYNONYMS:
        hits = [phrase for phrase in phrases if phrase.lower() in working.lower()]
        if hits:
            if scene not in query.scenes:
                query.scenes.append(scene)
            working = _strip_phrases(working, hits)

    working = _strip_phrases(working, SHOT_NOISE_PHRASES)
    parsed = _parse_file_query(working, now=now)
    query.mtime_from = parsed.mtime_from
    query.mtime_to = parsed.mtime_to
    query.time_label = parsed.time_label
    keywords: list[str] = []
    for keyword in parsed.keywords:
        cleaned = str(keyword).strip()
        if not cleaned or len(cleaned) > 24:
            continue
        if cleaned.lower() in SHOT_NOISE_WORDS:
            continue
        if all(char in SHOT_NOISE_WORDS for char in cleaned):
            continue
        if cleaned not in keywords:
            keywords.append(cleaned)
    query.keywords = keywords[:10]

    if query.time_label:
        query.explain.append("时间：" + query.time_label)
    if query.tags:
        query.explain.append("标签：" + "、".join(query.tags))
    if query.entity_kinds:
        query.explain.append("实体：" + "、".join(query.entity_kinds))
    visual_bits = []
    for attr, label in (("brightness", "明暗"), ("orientation", "版式"), ("is_long", "长图"),
                        ("has_face", "人脸"), ("has_chart", "图表"), ("has_qr", "二维码")):
        value = getattr(query, attr)
        if value is not None:
            visual_bits.append(label + "=" + str(value))
    if query.colors:
        visual_bits.append("主色=" + "、".join(query.colors))
    if visual_bits:
        query.explain.append("视觉：" + "；".join(visual_bits))
    if query.scenes:
        query.explain.append("场景：" + "、".join(query.scenes))
    return query


# ---------------------------------------------------------------------------
# 相似 / 连拍 / 滚动截图合并 / 最佳版本
# ---------------------------------------------------------------------------


def group_near_duplicates(items: Sequence[dict[str, Any]], *, threshold: int = SHOT_NEAR_DUPLICATE_DISTANCE) -> list[list[dict[str, Any]]]:
    """按感知哈希把近似重复的截图分组（并查集），返回长度 >= 2 的组。"""
    usable = [item for item in items if item.get("dhash") or item.get("ahash")]
    count = len(usable)
    parent = list(range(count))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for i in range(count):
        left = usable[i]
        for j in range(i + 1, count):
            right = usable[j]
            if left.get("orientation") and right.get("orientation") and left["orientation"] != right["orientation"]:
                continue
            if perceptual_distance(left, right) <= threshold:
                union(i, j)
    buckets: dict[int, list[dict[str, Any]]] = {}
    for index, item in enumerate(usable):
        buckets.setdefault(find(index), []).append(item)
    groups = [group for group in buckets.values() if len(group) >= 2]
    groups.sort(key=lambda group: (-len(group), min(str(item.get("id")) for item in group)))
    return groups


def best_version(items: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """保留最佳版本：分辨率最高（像素面积）→ 文件体积更大 → 时间更早（原始版本）。"""
    if not items:
        return None

    def key(item: dict[str, Any]) -> tuple:
        area = int(item.get("width") or 0) * int(item.get("height") or 0)
        if area <= 0:
            area = int(item.get("area") or 0)
        captured = float(item.get("captured_ts") or 0.0)
        return (area, int(item.get("size_bytes") or 0), -captured)

    return max(items, key=key)


def burst_groups(
    records: Sequence[dict[str, Any]],
    *,
    gap_seconds: int = SHOT_BURST_GAP_SECONDS,
    threshold: int = SHOT_BURST_DISTANCE,
) -> list[dict[str, Any]]:
    """连拍 / 滚动截图分组：时间上连续，且视觉相似或同为长图。"""
    ordered = sorted(
        [item for item in records if item.get("captured_ts") and (item.get("dhash") or item.get("ahash"))],
        key=lambda item: float(item["captured_ts"]),
    )
    groups: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []

    def flush() -> None:
        if len(current) >= 2:
            scroll_like = False
            best_distance = 64
            for index in range(len(current) - 1):
                left, right = current[index], current[index + 1]
                distance = perceptual_distance(left, right)
                best_distance = min(best_distance, distance)
                if bool(left.get("is_long")) and bool(right.get("is_long")):
                    scroll_like = True
                elif distance <= threshold and (
                    (left.get("height") or 0) >= (left.get("width") or 1) * 1.6
                    or (right.get("height") or 0) >= (right.get("width") or 1) * 1.6
                ):
                    scroll_like = True
            groups.append(
                {
                    "items": list(current),
                    "ids": [item["id"] for item in current],
                    "start": min(float(item["captured_ts"]) for item in current),
                    "end": max(float(item["captured_ts"]) for item in current),
                    "scroll_like": scroll_like,
                    "min_distance": best_distance,
                }
            )

    for item in ordered:
        if not current:
            current = [item]
            continue
        prev = current[-1]
        gap = float(item["captured_ts"]) - float(prev["captured_ts"])
        similar = perceptual_distance(prev, item) <= threshold
        both_long = bool(prev.get("is_long")) and bool(item.get("is_long"))
        if gap <= gap_seconds and (similar or both_long):
            current.append(item)
        else:
            flush()
            current = [item]
    flush()
    return groups


def _row_signatures(image: Any, target_width: int = 48) -> tuple[list[list[int]], float]:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, qGray

    height, width = image.height(), image.width()
    scaled_h = max(4, int(round(height * target_width / max(width, 1))))
    scaled = image.scaled(target_width, scaled_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(
        QImage.Format_Grayscale8
    )
    rows: list[list[int]] = []
    for y in range(scaled.height()):
        rows.append([qGray(scaled.pixel(x, y)) for x in range(scaled.width())])
    return rows, scaled.height() / max(height, 1)


def _find_overlap_rows(prev_rows: list[list[int]], next_rows: list[list[int]]) -> tuple[int, float]:
    """寻找上一张底部与下一张顶部重合的行数：返回 (重合的行数, 平均像素差)。"""
    hs1, hs2 = len(prev_rows), len(next_rows)
    if hs1 < 4 or hs2 < 4:
        return 0, 99.0
    max_overlap = min(int(min(hs1, hs2) * 0.8), hs2, hs1)
    if max_overlap < 4:
        return 0, 99.0
    last = prev_rows[-1]
    best_k, best_diff = 0, 99.0
    for row_index in range(0, max_overlap):
        row = next_rows[row_index]
        if sum(abs(a - b) for a, b in zip(last, row)) / len(last) > 14:
            continue
        overlap = row_index + 1
        total = 0
        count = 0
        for offset in range(overlap):
            a = prev_rows[hs1 - overlap + offset]
            b = next_rows[offset]
            total += sum(abs(x - y) for x, y in zip(a, b))
            count += len(a)
        mean = total / max(count, 1)
        if mean <= 9.0 and (
            mean < best_diff - 0.5 or (abs(mean - best_diff) <= 0.5 and overlap > best_k)
        ):
            best_k, best_diff = overlap, mean
    return best_k, best_diff


def merge_vertical_images(paths: Sequence[str | Path], output_path: str | Path) -> dict[str, Any]:
    """把同一会话里连续截取的滚动截图纵向拼接；相邻图自动检测重叠区域并裁掉重复部分。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    images = []
    for raw in paths:
        image = QImage(str(raw))
        if image.isNull():
            raise ValueError("无法读取图片：" + Path(str(raw)).name)
        images.append(image)
    if not images:
        raise ValueError("没有可合并的图片")
    if len(images) == 1:
        raise ValueError("至少需要两张截图才能合并")
    signatures = [_row_signatures(image) for image in images]
    overlaps: list[int] = []
    for index in range(1, len(images)):
        prev_rows, prev_scale = signatures[index - 1]
        next_rows, next_scale = signatures[index]
        overlap_rows, _diff = _find_overlap_rows(prev_rows, next_rows)
        if overlap_rows > 0:
            scale = (prev_scale + next_scale) / 2.0
            overlap_px = int(round(overlap_rows / max(scale, 1e-6)))
            overlap_px = min(overlap_px, images[index - 1].height() - 1, images[index].height() - 1)
        else:
            overlap_px = 0
        overlaps.append(overlap_px)
    out_width = max(image.width() for image in images)
    out_height = sum(image.height() for image in images) - sum(overlaps)
    if out_height > 32000:
        raise ValueError("合并后高度超过 32000 像素，请分批合并")
    output = QImage(out_width, max(1, out_height), QImage.Format_RGB32)
    output.fill(QColor(255, 255, 255))
    painter = QPainter(output)
    try:
        y = 0
        painter.drawImage(0, 0, images[0])
        y += images[0].height()
        for index in range(1, len(images)):
            y -= overlaps[index - 1]
            painter.drawImage(0, y, images[index])
            y += images[index].height()
    finally:
        painter.end()
    target = Path(str(output_path))
    target.parent.mkdir(parents=True, exist_ok=True)
    if not output.save(str(target), "PNG"):
        raise OSError("保存合并结果失败")
    return {
        "ok": True,
        "output": str(target),
        "width": out_width,
        "height": out_height,
        "inputs": len(images),
        "overlaps": overlaps,
        "size_bytes": target.stat().st_size,
    }
