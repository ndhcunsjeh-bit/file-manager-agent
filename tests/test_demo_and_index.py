from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from conftest import write_docx, write_pdf, write_pptx
from file_manager.core.clock import last_week_range
from file_manager.indexing.demo import create_or_reuse_demo_workspace
from file_manager.indexing.parsers import TextExtractor
from file_manager.services.file_service import FileLibraryService, LibraryFilters

SH = timezone(timedelta(hours=8), "CST")
NOW = datetime(2026, 12, 16, 14, 0, tzinfo=SH)


def test_demo_workspace_has_controlled_samples_and_relative_mtimes(tmp_path):
    parent = tmp_path / "Documents"
    parent.mkdir()
    result = create_or_reuse_demo_workspace(now=NOW, destination_parent=parent)
    root = result.root
    assert root.name == "文件管理器示例"
    assert result.created and not result.reused
    assert (root / ".file_manager" / "demo_workspace.json").is_file()
    assert (root / ".file_manager" / "quarantine").is_dir()
    assert (root / "课程归档").is_dir()

    week = last_week_range(NOW)

    def mtime(rel: str) -> float:
        return (root / rel).stat().st_mtime

    assert mtime("边界/上周一零点_讲义.docx") == start_timestamp(week)
    assert mtime("边界/上周日末尾_讲义.docx") == end_timestamp(week) - 1
    assert mtime("边界/本周一零点_讲义.docx") == end_timestamp(week)
    assert mtime("边界/上周一前一刻_讲义.docx") == start_timestamp(week) - 1

    duplicate_paths = [
        root / "下载/第三章_极限与连续_讲义.docx",
        root / "下载/第三章_极限与连续_讲义(1).docx",
        root / "桌面/高数第三章_重复下载副本.docx",
    ]
    assert len({path.read_bytes() for path in duplicate_paths}) == 1
    assert len({path.stat().st_mtime_ns for path in duplicate_paths}) == 3

    archived = root / "课程归档/高等数学/期中复习提纲.docx"
    downloaded = root / "下载/期中复习提纲_新下载副本.docx"
    assert archived.read_bytes() == downloaded.read_bytes()
    assert (root / "下载/实验一_v1.pptx").read_bytes() != (root / "下载/实验一_v2.pptx").read_bytes()
    assert (root / "桌面/社团招新海报.png").is_file()
    assert (root / "桌面/旧版课件.ppt").is_file()

    # 再次调用复用带标记的示例，不覆盖
    before = duplicate_paths[0].stat().st_mtime_ns
    second = create_or_reuse_demo_workspace(now=NOW, destination_parent=parent)
    assert second.root == root
    assert second.reused and not second.created
    assert duplicate_paths[0].stat().st_mtime_ns == before


def start_timestamp(week) -> float:
    return week.start.timestamp()


def end_timestamp(week) -> float:
    return week.end.timestamp()


def test_demo_does_not_overwrite_non_demo_directory(tmp_path):
    parent = tmp_path / "Documents"
    occupied = parent / "文件管理器示例"
    occupied.mkdir(parents=True)
    sentinel = occupied / "我的真实资料.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    result = create_or_reuse_demo_workspace(now=NOW, destination_parent=parent)
    assert result.root == parent / "文件管理器示例-2"
    assert result.created
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert "已被占用" in result.note


def test_parsers_cover_three_formats_empty_encrypted_failed_and_limits(tmp_path):
    when = datetime(2026, 12, 8, 10, 0, tzinfo=SH)
    docx = write_docx(tmp_path / "a.docx", "高等数学 第三章", ["极限与连续。" * 200], when)
    pptx = write_pptx(tmp_path / "b.pptx", "数据结构 实验一", ["线性表与链表。"], when)
    pdf = write_pdf(tmp_path / "c.pdf", "Calculus Chapter 3 Limits and Continuity", when)
    extractor = TextExtractor()
    for path in (docx, pptx, pdf):
        outcome = extractor.extract(path)
        assert outcome.status == "parsed"
        assert outcome.title
        assert outcome.excerpt and len(outcome.excerpt) <= 1200
    assert extractor.extract(pdf).excerpt

    from file_manager.indexing.demo import _blank_pdf_bytes, _encrypted_pdf_bytes

    blank = tmp_path / "blank.pdf"
    blank.write_bytes(_blank_pdf_bytes())
    assert extractor.extract(blank).status == "empty"
    encrypted = tmp_path / "encrypted.pdf"
    encrypted.write_bytes(_encrypted_pdf_bytes())
    outcome = extractor.extract(encrypted)
    assert outcome.status == "failed"
    assert outcome.error == "ENCRYPTED"

    broken = tmp_path / "broken.docx"
    broken.write_bytes(b"not a docx")
    assert extractor.extract(broken).status == "failed"
    assert TextExtractor(max_bytes=3).extract(docx).status == "oversize"
    small = TextExtractor(max_chars=40).extract(docx)
    assert small.status == "parsed" and len(small.excerpt or "") <= 40


def test_scan_indexes_only_supported_files_and_preserves_ids(make_context, tmp_path):
    parent = tmp_path / "docs"
    parent.mkdir()
    demo = create_or_reuse_demo_workspace(now=NOW, destination_parent=parent).root
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(demo, is_demo=True)
    report = ctx.workspace_service.scan(workspace)
    assert report.supported_seen == 23
    records = ctx.file_repo.list_all(workspace.id)
    assert len(records) == 23
    assert all(record.extension in {"pdf", "pptx", "docx"} for record in records)
    assert not any(".file_manager" in record.rel_path for record in records)
    assert not any(record.rel_path.endswith((".png", ".ppt", ".txt")) for record in records)
    assert any(record.is_archived for record in records)
    ids_before = {record.rel_path: record.id for record in records}

    # 未变化重扫，ID 保持
    ctx.workspace_service.scan(workspace)
    records_after = ctx.file_repo.list_all(workspace.id)
    assert {record.rel_path: record.id for record in records_after} == ids_before

    # 外部删除标为 missing，不物理删除索引
    removed_rel = "桌面/复习要点.docx"
    (demo / removed_rel).unlink()
    ctx.workspace_service.scan(workspace)
    removed = ctx.file_repo.get(ids_before[removed_rel])
    assert removed.presence == "missing"

    # 唯一元数据的外部移动保留 file_id
    old_rel = "桌面/第四章_导数与微分.pptx"
    new_rel = "桌面/移动后的第四章_导数与微分.pptx"
    original = demo / old_rel
    stat = original.stat()
    original.rename(demo / new_rel)
    # 不同文件系统扩展写入可能改 mtime；恢复原精确时间以触发位移匹配
    import os

    os.utime(demo / new_rel, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    ctx.workspace_service.scan(workspace)
    moved = ctx.file_repo.get(ids_before[old_rel])
    assert moved.rel_path == new_rel
    assert moved.presence == "present"


def test_library_filters_and_parsing_persists(make_context, tmp_path):
    from conftest import write_docx

    root = tmp_path / "workspace"
    root.mkdir()
    when = datetime(2026, 12, 9, 10, 0, tzinfo=SH)
    write_docx(root / "高数.docx", "高等数学 极限", ["课程：高等数学。"], when)
    write_docx(root / "数据结构.docx", "数据结构 线性表", ["课程：数据结构。"], when)
    write_docx(root / "课程归档/高等数学/已归档.docx", "高等数学 已归档", ["课程：高等数学。"], when)
    ctx = make_context()
    workspace = ctx.workspace_service.open_workspace(root)
    ctx.workspace_service.scan(workspace)
    service = ctx.file_service

    all_records = service.query(workspace.id, LibraryFilters())
    assert len(all_records) == 3
    assert len(service.query(workspace.id, LibraryFilters(search="线性表"))) == 0  # 尚未解析
    archived = service.query(workspace.id, LibraryFilters(archive="archived"))
    assert len(archived) == 1 and archived[0].is_archived
    unarchived = service.query(workspace.id, LibraryFilters(archive="unarchived"))
    assert len(unarchived) == 2

    first = next(record for record in all_records if record.rel_path == "高数.docx")
    parsed = service.ensure_extracted(first, root)
    assert parsed.extract_status == "parsed"
    assert "高等数学" in (parsed.text_excerpt or "")
    assert len(service.query(workspace.id, LibraryFilters(search="线性表"))) == 0
    assert len(service.query(workspace.id, LibraryFilters(search="极限"))) == 1
    ctx.file_repo.update_course_suggestion(parsed.id, "高等数学")
    assert len(service.query(workspace.id, LibraryFilters(course="高等数学"))) >= 1
    assert len(service.query(workspace.id, LibraryFilters(parse_status="none"))) == 2
    assert len(service.query(workspace.id, LibraryFilters(presence="missing"))) == 0

