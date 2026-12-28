from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from file_manager import APP_SLUG, INTERNAL_DIR, MODULE_NAME


@dataclass(frozen=True)
class AppPaths:
    data_dir: Path
    db_path: Path
    log_dir: Path
    quarantine_dir: Path


def app_data_root() -> Path:
    override = os.environ.get("FILE_MANAGER_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / APP_SLUG
    return Path.home() / ".local" / "share" / APP_SLUG


def get_app_paths() -> AppPaths:
    data_dir = app_data_root()
    return AppPaths(
        data_dir=data_dir,
        db_path=data_dir / "data" / "file_manager.db",
        log_dir=data_dir / "logs",
        quarantine_dir=data_dir / "cache",
    )


def ensure_app_paths(paths: AppPaths | None = None) -> AppPaths:
    paths = paths or get_app_paths()
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    paths.db_path.parent.mkdir(parents=True, exist_ok=True)
    paths.log_dir.mkdir(parents=True, exist_ok=True)
    return paths


CREDENTIAL_SERVICE = f"{MODULE_NAME}.agent"
CREDENTIAL_USERNAME = "default"
CREDENTIAL_SMS_SERVICE = f"{MODULE_NAME}.sms"
CREDENTIAL_SMS_USERNAME = "aliyun"
SETTING_BASE_URL = "provider.base_url"
SETTING_MODEL = "provider.model"
SETTING_PROVIDER_NAME = "provider.name"
SETTING_MODEL_STATUS = "provider.status"
SETTING_MODEL_STATUS_MESSAGE = "provider.status_message"
SETTING_MODEL_LAST_TESTED_AT = "provider.last_tested_at"
SETTING_ONBOARDING_SEEN = "onboarding_seen"
SETTING_WELCOME_SCHEME = "ui.welcome_scheme"
SETTING_CLOSE_TO_TRAY = "ui.close_to_tray"
SETTING_TRAY_HINT_SEEN = "ui.tray_hint_seen"
SETTING_SESSION_USER = "account.session_user_id"
SETTING_SMS_PROVIDER = "sms.provider"
SETTING_SMS_ACCESS_KEY_ID = "sms.access_key_id"
SETTING_SMS_SIGN_NAME = "sms.sign_name"
SETTING_SMS_TEMPLATE_CODE = "sms.template_code"
SETTING_SHOT_AUTO_COLLECT = "screenshots.auto_collect"
SETTING_SHOT_RECOGNIZE = "screenshots.recognize"
SETTING_SHOT_SOURCES = "screenshots.sources"
INTERNAL_DIR_NAME = INTERNAL_DIR

SUPPORTED_EXTENSIONS = ("pdf", "pptx", "docx")
MAX_EXCERPT_CHARS = 1200
MAX_PARSE_FILE_BYTES = 100 * 1024 * 1024
PARSE_TIMEOUT_SECONDS = 10.0
MAX_PLAN_OPERATIONS = 50
MAX_SEARCH_PAGE_SIZE = 20
MAX_INSPECT_FILES = 10
MAX_DUPLICATE_FILES = 50
DEFAULT_MAX_MODEL_ROUNDS = 24
DEFAULT_MAX_TOOL_CALLS = 48
DEFAULT_PLANNING_TIMEOUT_SECONDS = 180.0
MAX_INVALID_OUTPUTS = 3
SCREENSHOT_EXTENSIONS = ("png", "jpg", "jpeg", "bmp", "gif", "webp")
SHOT_MAX_BYTES = 25 * 1024 * 1024
SHOT_MAX_EDGE = 1280
SHOT_MAX_PER_RUN = 20
SHOT_RECOGNIZE_TIMEOUT_SECONDS = 60.0
SHOT_THEMES = ("课程课件", "聊天记录", "网页浏览", "代码终端", "表格数据", "系统界面", "其他")
SHOT_FALLBACK_THEME = "未分类"



# ---------------------------------------------------------------------------
# v1.2.0 能力扩展：智能检索、清理、自动化、版本、云同步、知识库、远程控制
# ---------------------------------------------------------------------------

# 设置键
SETTING_EMBED_MODEL = "provider.embedding_model"
SETTING_EMBED_ENABLED = "search.embeddings_enabled"
SETTING_PRIVACY_MODE = "privacy.local_only"
SETTING_CATALOG_ROOTS = "catalog.roots"
SETTING_CATALOG_EXTENSIONS = "catalog.extra_extensions"
SETTING_OCR_ENABLED = "catalog.ocr_enabled"
SETTING_OCR_ENGINE = "catalog.ocr_engine"
SETTING_CONVERT_ENGINE = "convert.engine"
SETTING_CONVERT_OUTPUT = "convert.output_dir"
SETTING_SNAPSHOT_ROOT = "snapshot.store_dir"
SETTING_SNAPSHOT_AUTO = "snapshot.auto_before_action"
SETTING_SNAPSHOT_KEEP = "snapshot.keep_count"
SETTING_WATCH_INTERVAL = "watch.interval_seconds"
SETTING_AUTOMATION_ENABLED = "automation.enabled"
SETTING_REMOTE_ENABLED = "remote.enabled"
SETTING_REMOTE_HOST = "remote.host"
SETTING_REMOTE_PORT = "remote.port"
SETTING_REMOTE_LAN = "remote.allow_lan"
SETTING_CLOUD_TARGETS = "cloud.targets"
SETTING_TAG_AUTO = "tags.auto_enabled"
SETTING_KB_SCOPE = "knowledge.scope"
SETTING_SELFLEARN = "learning.enabled"

# 凭据（全部走 Windows 凭据管理器，不落库、不落日志）
CREDENTIAL_EMBED_SERVICE = f"{MODULE_NAME}.embeddings"
CREDENTIAL_REMOTE_SERVICE = f"{MODULE_NAME}.remote"
CREDENTIAL_REMOTE_USERNAME = "api_secret"


def remote_credential_username(target_id: str) -> str:
    return f"cloud.{target_id}"


# 目录索引（“指针目录”）支持的扩展名与分类
CATALOG_TEXT_EXTENSIONS = (
    "txt", "md", "markdown", "rst", "log", "csv", "tsv", "json", "jsonl",
    "xml", "yaml", "yml", "ini", "cfg", "conf", "toml", "env", "bat", "ps1",
    "sh", "py", "js", "ts", "jsx", "tsx", "html", "htm", "css", "sql", "java",
    "c", "h", "cpp", "cs", "go", "rs", "php", "rb", "vue", "srt", "vtt",
)
CATALOG_DOC_EXTENSIONS = ("pdf", "docx", "doc", "pptx", "ppt", "xlsx", "xls", "odt", "odp", "ods", "rtf", "epub")
CATALOG_IMAGE_EXTENSIONS = ("png", "jpg", "jpeg", "bmp", "gif", "webp", "tif", "tiff", "heic")
CATALOG_AUDIO_EXTENSIONS = ("mp3", "wav", "flac", "aac", "m4a", "ogg", "wma")
CATALOG_VIDEO_EXTENSIONS = ("mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v")
CATALOG_ARCHIVE_EXTENSIONS = ("zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso")

KIND_BY_EXTENSION: dict[str, str] = {}
for _ext in CATALOG_DOC_EXTENSIONS:
    KIND_BY_EXTENSION[_ext] = "document"
KIND_BY_EXTENSION.update({"xlsx": "spreadsheet", "xls": "spreadsheet", "csv": "spreadsheet", "tsv": "spreadsheet", "ods": "spreadsheet"})
KIND_BY_EXTENSION.update({"pptx": "slides", "ppt": "slides", "odp": "slides"})
KIND_BY_EXTENSION.update({"pdf": "pdf"})
for _ext in CATALOG_IMAGE_EXTENSIONS:
    KIND_BY_EXTENSION[_ext] = "image"
for _ext in CATALOG_AUDIO_EXTENSIONS:
    KIND_BY_EXTENSION[_ext] = "audio"
for _ext in CATALOG_VIDEO_EXTENSIONS:
    KIND_BY_EXTENSION[_ext] = "video"
for _ext in CATALOG_ARCHIVE_EXTENSIONS:
    KIND_BY_EXTENSION[_ext] = "archive"
for _ext in CATALOG_TEXT_EXTENSIONS:
    KIND_BY_EXTENSION.setdefault(_ext, "text")
KIND_BY_EXTENSION.setdefault("py", "code")
KIND_BY_EXTENSION.setdefault("js", "code")

CATALOG_ALL_EXTENSIONS = tuple(sorted(set(KIND_BY_EXTENSION)))

# 临时/缓存/垃圾文件识别
JUNK_FILE_NAMES = {
    "thumbs.db", "desktop.ini", ".ds_store", "ehthumbs.db", "iconcache.db",
    "~$lock", "swapfile.sys", "hiberfil.sys", "pagefile.sys",
}
JUNK_NAME_PREFIXES = ("~$", "._", "~tmp", "tmp_", "temp_")
JUNK_NAME_SUFFIXES = (".tmp", ".temp", ".bak", ".old", ".chk", ".dmp", ".part", ".crdownload", ".partial", " - 副本.txt")
JUNK_DIR_NAMES = {
    "node_modules", "__pycache__", ".cache", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".gradle", ".idea", "temp", "tmp", "cache", "cache2",
    "temporary internet files", "crashdumps", ".trash", "$recycle.bin",
    "pip-cache", "wheelhouse", ".terraform", "coverage", ".nyc_output",
}
JUNK_EXTENSIONS = ("tmp", "temp", "bak", "old", "dmp", "chk", "part", "crdownload", "partial", "etl", "log.old")

# 重复下载特征：Windows 浏览器/微信重复下载会追加 " (1)"、" - 副本"
DUPLICATE_DOWNLOAD_PATTERNS = (
    r"^(?P<base>.+?) \((?P<n>[1-9]\d{0,2})\)$",
    r"^(?P<base>.+?)[- ]副本$",
    r"^(?P<base>.+?)[- ]copy( \d+)?$",
)
DOWNLOAD_DIR_NAMES = {"downloads", "下载", "微信文件", "wechat files", "qq文件"}

# 检索与索引限额
CATALOG_MAX_FILE_BYTES = 200 * 1024 * 1024
CATALOG_MAX_TEXT_BYTES = 8 * 1024 * 1024
CATALOG_MAX_EXCERPT_CHARS = 4000
CATALOG_CHUNK_CHARS = 900
CATALOG_CHUNK_OVERLAP = 120
CATALOG_MAX_ENTRIES_PER_SCAN = 200000
SEARCH_MAX_RESULTS = 100
SEARCH_MAX_QUERY_CHARS = 300
EMBEDDING_DIM_LOCAL = 384
EMBEDDING_BATCH = 32
EMBEDDING_TIMEOUT_SECONDS = 60.0
BM25_K1 = 1.5
BM25_B = 0.75

# 相似图片
PHASH_SIMILAR_DISTANCE = 8
PHASH_MAX_IMAGES = 5000

# 快照
SNAPSHOT_MAX_FILE_BYTES = 512 * 1024 * 1024
SNAPSHOT_KEEP_DEFAULT = 20

# 自动化
AUTOMATION_MAX_RULES = 100
WATCH_POLL_INTERVAL_SECONDS = 20.0
WATCH_MAX_EVENTS_PER_POLL = 500
SCHEDULER_TICK_SECONDS = 30.0

# 云同步
CLOUD_CHUNK_BYTES = 4 * 1024 * 1024
CLOUD_TIMEOUT_SECONDS = 60.0
CLOUD_PROVIDERS = ("local", "webdav", "aliyun", "baidu", "s3")

# 远程控制
REMOTE_DEFAULT_HOST = "127.0.0.1"
REMOTE_DEFAULT_PORT = 8765
REMOTE_MAX_BODY_BYTES = 1 * 1024 * 1024
REMOTE_TOKEN_TTL_SECONDS = 7 * 24 * 3600

# 转换
CONVERT_SUPPORTED_TARGETS = ("pdf", "docx", "txt", "md", "png", "html")
CONVERT_TIMEOUT_SECONDS = 240.0

# 审计
AUDIT_MAX_DETAIL_CHARS = 4000
AUDIT_EXPORT_MAX_ROWS = 100000

# ---------------------------------------------------------------------------
# v1.3.0 智能截图管理：语义命名、多标签、实体、视觉特征、自动分组、
# 近似重复/连拍滚动合并、时效性清理、隔离区与后台实时管理
# ---------------------------------------------------------------------------

SETTING_SHOT_BACKGROUND = "screenshots.background_manager"
SETTING_SHOT_BACKGROUND_INTERVAL = "screenshots.background_interval_seconds"
SETTING_SHOT_AUTO_QUARANTINE = "screenshots.auto_quarantine_near_duplicates"
SETTING_SHOT_RENAME_SOURCE = "screenshots.rename_source"
SETTING_SHOT_SEMANTIC_NAMING = "screenshots.semantic_naming"
SETTING_SHOT_LOCAL_OCR = "screenshots.local_ocr"

SHOT_BACKGROUND_INTERVAL_DEFAULT = 15
SHOT_BACKGROUND_MIN_INTERVAL = 5
SHOT_BACKGROUND_MAX_PER_CYCLE = 40
SHOT_NEAR_DUPLICATE_DISTANCE = 8
SHOT_BURST_GAP_SECONDS = 120
SHOT_BURST_DISTANCE = 14
SHOT_LONG_RATIO = 2.2
SHOT_LARGE_BYTES = 2 * 1024 * 1024
SHOT_EPHEMERAL_GRACE_MINUTES = 10
SHOT_EPHEMERAL_QR_GRACE_HOURS = 24
SHOT_EPHEMERAL_POPUP_GRACE_HOURS = 24
SHOT_SEMANTIC_MAX_CHARS = 48
SHOT_MAX_ANALYZE_PER_RUN = 40

# 截图文库标签（内容类型），多标签
SCREENSHOT_TAGS = (
    "表格", "聊天记录", "网页", "代码", "报错信息", "发票", "地图", "证件",
    "文档", "邮件", "终端", "设置", "弹窗", "二维码", "验证码", "会议",
    "日程", "支付", "订单", "购物", "视频", "课件", "演示文稿", "社交媒体",
    "系统通知", "登录", "搜索", "图表", "扫描件",
)

