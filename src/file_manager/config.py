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
SETTING_BASE_URL = "provider.base_url"
SETTING_MODEL = "provider.model"
SETTING_PROVIDER_NAME = "provider.name"
SETTING_MODEL_STATUS = "provider.status"
SETTING_MODEL_STATUS_MESSAGE = "provider.status_message"
SETTING_MODEL_LAST_TESTED_AT = "provider.last_tested_at"
SETTING_ONBOARDING_SEEN = "onboarding_seen"
INTERNAL_DIR_NAME = INTERNAL_DIR

SUPPORTED_EXTENSIONS = ("pdf", "pptx", "docx")
MAX_EXCERPT_CHARS = 1200
MAX_PARSE_FILE_BYTES = 100 * 1024 * 1024
PARSE_TIMEOUT_SECONDS = 10.0
MAX_PLAN_OPERATIONS = 50
MAX_SEARCH_PAGE_SIZE = 20
MAX_INSPECT_FILES = 10
MAX_DUPLICATE_FILES = 50
DEFAULT_MAX_MODEL_ROUNDS = 10
DEFAULT_MAX_TOOL_CALLS = 24
DEFAULT_PLANNING_TIMEOUT_SECONDS = 180.0
MAX_INVALID_OUTPUTS = 3

