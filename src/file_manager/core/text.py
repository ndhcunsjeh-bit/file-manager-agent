"""文本边界清洗：SQLite/JSON 无法保存孤立的 UTF-16 代理字符，入库前统一替换。"""

from __future__ import annotations

import re

_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def sanitize_unicode(value: object) -> str:
    """把文本中的孤立代理字符替换为 U+FFFD，保证可安全编码为 UTF-8。"""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    return _SURROGATE_RE.sub("\ufffd", text)
