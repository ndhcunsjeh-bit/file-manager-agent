"""截图收集、识别归档与检索的服务层测试。"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from file_manager.core.schemas import ModelReply
from file_manager.services.screenshot_service import default_screenshot_sources


class FakeVisionAdapter:
    class _Config:
        model_name = "fake-vision"

    def __init__(self, payload=None, error=None):
        self.payload = payload or {
            "theme": "课程课件",
            "title": "第三讲重点",
            "text": "第三章 数据结构 OCR 文字",
        }
        self.error = error
        self.config = self._Config()
        self.calls = 0

    def complete(self, messages, tools, *, timeout_seconds, tool_choice="auto"):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ModelReply(
            content=json.dumps(self.payload, ensure_ascii=False),
            tool_calls=[],
            raw_finish_reason="stop",
            usage={},
        )

    def close(self) -> None:
        pass


def make_png(path: Path, color=(30, 30, 30)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path)
    return path


def seed_sources(tmp_path: Path) -> Path:
    source = tmp_path / "Screenshots"
    make_png(source / "a.png")
    make_png(source / "b.png", (200, 20, 20))
    (source / "note.txt").write_text("not a screenshot", encoding="utf-8")
    return source


def test_collect_copies_and_skips_duplicates(make_context, tmp_path):
    context = make_context()
    service = context.screenshot_service
    source = seed_sources(tmp_path)
    service.set_sources([source])

    first = service.collect()
    assert first.scanned == 2
    assert first.new_count == 2
    second = service.collect()
    assert second.new_count == 0 and second.skipped == 2

    stats = service.stats()
    assert stats["total"] == 2 and stats["pending"] == 2
    inbox = context.paths.data_dir / "screenshots" / "_inbox"
    assert len(list(inbox.glob("*.png"))) == 2
    assert (source / "a.png").exists() and (source / "b.png").exists()


def test_recognize_archives_and_search(make_context, tmp_path):
    context = make_context()
    service = context.screenshot_service
    service.set_sources([seed_sources(tmp_path)])
    service.collect()

    report = service.recognize_and_archive(FakeVisionAdapter())
    assert report.processed == 2 and report.ok == 2

    store = context.paths.data_dir / "screenshots"
    assert len(list((store / "课程课件").glob("*.png"))) == 2
    assert not list((store / "_inbox").glob("*"))

    hits = service.search("数据结构")
    assert len(hits) == 2
    assert all(row["theme"] == "课程课件" for row in hits)
    assert all(row["title"] == "第三讲重点" for row in hits)
    assert len(service.search(theme="课程课件")) == 2
    assert len(service.search(theme="聊天记录")) == 0
    assert len(service.search("第三讲")) == 2
    assert service.stats()["pending"] == 0


def test_recognize_failure_falls_back_and_retries(make_context, tmp_path):
    context = make_context()
    service = context.screenshot_service
    service.set_sources([seed_sources(tmp_path)])
    service.collect()

    failed = service.recognize_and_archive(FakeVisionAdapter(error=RuntimeError("boom")))
    assert failed.failed == 2
    rows = service.search()
    assert all(row["recognize_status"] == "failed" for row in rows)
    assert all(row["theme"] == "未分类" for row in rows)
    store = context.paths.data_dir / "screenshots"
    assert len(list((store / "未分类").glob("*.png"))) == 2

    retried = service.recognize_and_archive(FakeVisionAdapter())
    assert retried.ok == 2
    assert len(list((store / "课程课件").glob("*.png"))) == 2
    assert not list((store / "未分类").glob("*"))


def test_without_adapter_skips_recognition(make_context, tmp_path):
    context = make_context()
    service = context.screenshot_service
    service.set_sources([seed_sources(tmp_path)])
    service.collect()
    report = service.recognize_and_archive(None)
    assert report.skipped == 2
    rows = service.search()
    assert all(row["recognize_status"] == "skipped" for row in rows)
    assert all(row["theme"] == "未分类" for row in rows)


def test_missing_library_copy_is_recreated_from_source_without_moving_original(make_context, tmp_path):
    context = make_context()
    service = context.screenshot_service
    source = seed_sources(tmp_path)
    service.set_sources([source])
    service.collect()
    inbox = context.paths.data_dir / "screenshots" / "_inbox"
    for copied in inbox.glob("*.png"):
        copied.unlink()

    report = service.recognize_and_archive(None)

    assert report.processed == 2 and report.skipped == 2
    rows = service.search("")
    assert len(rows) == 2
    assert all(item["recognize_status"] == "skipped" for item in rows)
    assert all((context.paths.data_dir / "screenshots" / item["stored_rel_path"]).is_file() for item in rows)
    assert (source / "a.png").exists() and (source / "b.png").exists()


def test_settings_roundtrip_and_default_sources(make_context, tmp_path):
    context = make_context()
    service = context.screenshot_service
    assert service.auto_collect_enabled() is True
    assert service.recognize_enabled() is True
    service.set_auto_collect(False)
    service.set_recognize(False)
    assert service.auto_collect_enabled() is False
    assert service.recognize_enabled() is False
    assert default_screenshot_sources()[0] == Path.home() / "Pictures" / "Screenshots"
    custom = tmp_path / "my-shots"
    service.set_sources([custom])
    assert service.sources() == [custom]
