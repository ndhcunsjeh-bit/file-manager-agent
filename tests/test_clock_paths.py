from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from file_manager.core.clock import last_week_range
from file_manager.core.errors import WorkspaceError
from file_manager.core.path_guard import (
    is_protected_workspace,
    relative_path_key,
    relative_path_key as key,
    resolve_workspace_relative,
    safe_archive_target,
    safe_quarantine_target,
    split_relative_path,
    validate_course_name,
    validate_workspace,
)


SH = timezone(timedelta(hours=8), "CST")


@pytest.mark.parametrize(
    ("now", "start", "end"),
    [
        (
            datetime(2026, 12, 16, 14, 0, tzinfo=SH),
            datetime(2026, 12, 7, 0, 0, tzinfo=SH),
            datetime(2026, 12, 14, 0, 0, tzinfo=SH),
        ),
        # 周一零点：本周刚开始，上周应为前一周完整七天
        (
            datetime(2026, 12, 14, 0, 0, tzinfo=SH),
            datetime(2026, 12, 7, 0, 0, tzinfo=SH),
            datetime(2026, 12, 14, 0, 0, tzinfo=SH),
        ),
        # 周日末尾
        (
            datetime(2026, 12, 20, 23, 59, 59, tzinfo=SH),
            datetime(2026, 12, 7, 0, 0, tzinfo=SH),
            datetime(2026, 12, 14, 0, 0, tzinfo=SH),
        ),
        # 跨年
        (
            datetime(2027, 1, 1, 9, 0, tzinfo=SH),
            datetime(2026, 12, 21, 0, 0, tzinfo=SH),
            datetime(2026, 12, 28, 0, 0, tzinfo=SH),
        ),
        # 闰年 2 月
        (
            datetime(2028, 3, 1, 12, 0, tzinfo=SH),
            datetime(2028, 2, 21, 0, 0, tzinfo=SH),
            datetime(2028, 2, 28, 0, 0, tzinfo=SH),
        ),
    ],
)
def test_last_week_bounds(now, start, end):
    value = last_week_range(now)
    assert value.start == start
    assert value.end == end
    assert value.start.weekday() == 0
    assert (value.end - value.start).days == 7


def test_last_week_inclusive_start_exclusive_end():
    now = datetime(2026, 12, 16, 14, 0, tzinfo=SH)
    week = last_week_range(now)
    assert week.contains(int(week.start.timestamp() * 1_000_000_000))
    assert not week.contains(int(week.end.timestamp() * 1_000_000_000))


def test_rejects_root_and_system_directories(tmp_path):
    if os_name_windows():
        assert is_protected_workspace("C:\\")
        assert is_protected_workspace(Path("C:\\Windows"))
        assert is_protected_workspace(Path("C:\\Program Files"))
        with pytest.raises(WorkspaceError) as exc:
            validate_workspace("C:\\")
        assert exc.value.code == "WORKSPACE_PROTECTED"
    else:
        assert is_protected_workspace("/")
    ordinary = tmp_path / "正常课件"
    ordinary.mkdir()
    assert validate_workspace(ordinary) == ordinary.resolve()


def os_name_windows() -> bool:
    import os

    return os.name == "nt"


def test_validate_workspace_rejects_missing_file(tmp_path):
    with pytest.raises(WorkspaceError) as exc:
        validate_workspace(tmp_path / "不存在")
    assert exc.value.code == "WORKSPACE_INVALID"
    file_path = tmp_path / "a.pdf"
    file_path.write_bytes(b"x")
    with pytest.raises(WorkspaceError):
        validate_workspace(file_path)


@pytest.mark.parametrize("value", ["../逃逸.pdf", "..\\逃逸.pdf", "/etc/passwd", "C:\\Windows\\x.pdf", "a/../../b.pdf"])
def test_relative_path_traversal_rejected(value):
    with pytest.raises(WorkspaceError):
        split_relative_path(value)


def test_resolve_workspace_relative_blocks_escape_and_symlink(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    inside = root / "课程" / "a.pdf"
    inside.parent.mkdir()
    inside.write_bytes(b"x")
    assert resolve_workspace_relative(root, "课程/a.pdf") == inside.resolve()
    with pytest.raises(WorkspaceError):
        resolve_workspace_relative(root, "../outside.pdf")
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"x")
    try:
        (root / "link.pdf").symlink_to(outside, target_is_directory=False)
    except OSError:
        return
    with pytest.raises(WorkspaceError):
        resolve_workspace_relative(root, "link.pdf")


@pytest.mark.parametrize(
    "name",
    [
        "",
        "   ",
        "..\\..\\Windows",
        "../../Windows",
        "CON",
        "nul.txt",
        "COM1",
        "高等数学:第一章",
        "高等数学.",
        ".hidden",
        "a/b",
        "a*b",
    ],
)
def test_bad_course_names_rejected(name):
    with pytest.raises(WorkspaceError):
        validate_course_name(name)


def test_valid_course_names_keep_semantics():
    assert validate_course_name("  高等数学（上） ") == "高等数学（上）"
    assert validate_course_name("高等数学 ") == "高等数学"
    assert validate_course_name("数据结构-实验") == "数据结构-实验"
    assert validate_course_name("创新创业基础 2026") == "创新创业基础 2026"


def test_archive_and_quarantine_targets_stay_inside(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    target = safe_archive_target(root, "高等数学", "第三章.pptx")
    assert target.is_relative_to(root / "课程归档" / "高等数学")
    quarantine = safe_quarantine_target(root, "task_123", "下载/a.pdf")
    assert quarantine.as_posix().endswith(".file_manager/quarantine/task_123/下载/a.pdf")
    with pytest.raises(WorkspaceError):
        safe_archive_target(root, "..", "a.pdf")


def test_relative_path_key_case_insensitive_but_unicode_safe():
    assert relative_path_key("课程归档\\高等数学\\A.PDF") == relative_path_key("课程归档/高等数学/a.pdf")
    assert relative_path_key("高等数学/第三章.pdf") != relative_path_key("高等数学/第四章.pdf")
