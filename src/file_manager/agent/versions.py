from __future__ import annotations

import re
import unicodedata

_SEPARATORS = re.compile(r"[\s_\-\(\)\[\]（）【】{}]+")
_TRAILING_DATE = re.compile(
    r"(?:[\s._-]*)(?:20\d{2}[\s._-]?(?:0?[1-9]|1[0-2])[\s._-]?(?:0?[1-9]|[12]\d|3[01])|20\d{2}年?(?:0?[1-9]|1[0-2])月?(?:0?[1-9]|[12]\d|3[01])日?)$"
)
_TRAILING_VERSION_PATTERNS = [
    re.compile(r"(?:^|[\s._-])(?:v|ver|version)\s*\d+(?:\.\d+)*$", re.IGNORECASE),
    re.compile(r"(?:^|[\s._-])(?:final|final\d*|draft\d*|rev(?:ision)?\d*)$", re.IGNORECASE),
    re.compile(r"(?:^|[\s._-])(?:最终版|最终稿|修改版|修改稿|修订版|修订稿|定稿|终稿|新版|旧版)$"),
    re.compile(r"(?:^|[\s._-])第?[0-9一二三四五六七八九十]+\s*版$"),
]


def normalize_version_basename(stem: str) -> str:
    """只移除名称末尾的版本标记，保留课程名、章节编号与主题词。"""

    value = unicodedata.normalize("NFKC", stem or "").casefold().strip()
    value = _SEPARATORS.sub(" ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    original = value
    while value:
        before = value
        value = _TRAILING_DATE.sub("", value).strip(" ._-")
        for pattern in _TRAILING_VERSION_PATTERNS:
            value = pattern.sub("", value).strip(" ._-")
        value = re.sub(r"\s+", " ", value)
        if value == before:
            break
    return value or original

