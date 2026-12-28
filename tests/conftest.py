from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path

import pytest

from file_manager.app_context import AppContext, build_context
from file_manager.config import AppPaths
from file_manager.services.settings_service import MemoryCredentialStore


def set_mtime(path: Path, when: datetime | None) -> None:
    if when is None:
        return
    timestamp = when.timestamp()
    os.utime(path, (timestamp, timestamp))


def write_docx(path: Path, title: str, paragraphs: list[str], when: datetime | None = None) -> Path:
    from docx import Document

    path.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.core_properties.title = title
    document.add_heading(title, level=1)
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    document.save(str(path))
    set_mtime(path, when)
    return path


def write_pptx(path: Path, title: str, paragraphs: list[str], when: datetime | None = None) -> Path:
    from pptx import Presentation

    path.parent.mkdir(parents=True, exist_ok=True)
    presentation = Presentation()
    presentation.core_properties.title = title
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = title
    slide.placeholders[1].text = "\n".join(paragraphs)
    presentation.save(str(path))
    set_mtime(path, when)
    return path


def write_pdf(path: Path, text: str, when: datetime | None = None) -> Path:
    from file_manager.indexing.demo import _pdf_bytes

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_pdf_bytes(text))
    set_mtime(path, when)
    return path


def snapshot_tree(root: Path) -> list[tuple]:
    result = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            result.append((rel, "dir"))
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            stat = path.stat()
            result.append((rel, "file", stat.st_size, stat.st_mtime_ns, digest))
    return result


@pytest.fixture
def make_context(tmp_path: Path):
    def factory(**overrides) -> AppContext:
        data_root = tmp_path / "appdata"
        paths = AppPaths(
            data_dir=data_root,
            db_path=data_root / "data" / "test.db",
            log_dir=data_root / "logs",
            quarantine_dir=data_root / "cache",
        )
        credentials = overrides.pop("credentials", MemoryCredentialStore())
        sms_credentials = overrides.pop("sms_credentials", None)
        orchestrator_overrides = overrides.pop("orchestrator_overrides", None) or {}
        return build_context(
            paths=paths,
            credentials=credentials,
            sms_credentials=sms_credentials,
            orchestrator_overrides=orchestrator_overrides,
        )

    return factory


@pytest.fixture
def workspace_root(tmp_path: Path) -> Path:
    root = tmp_path / "课件工作区"
    root.mkdir()
    return root
