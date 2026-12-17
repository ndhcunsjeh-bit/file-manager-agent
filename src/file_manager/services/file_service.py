from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from file_manager.core.path_guard import is_reparse_point, resolve_workspace_relative
from file_manager.core.schemas import FileRecord
from file_manager.indexing.parsers import ExtractionOutcome, TextExtractor
from file_manager.storage.repositories import FileRepository


def archived_course(rel_path: str) -> str | None:
    normalized = rel_path.replace("\\", "/")
    parts = normalized.split("/")
    if len(parts) >= 3 and parts[0].casefold() == "课程归档".casefold():
        return parts[1]
    return None


def course_suggestion(record: FileRecord) -> str:
    archived = archived_course(record.rel_path)
    if archived:
        return archived
    return record.course_guess or "未建议课程"


@dataclass(frozen=True)
class LibraryFilters:
    search: str = ""
    course: str = "all"
    presence: str = "all"
    archive: str = "all"
    parse_status: str = "all"


class FileLibraryService:
    def __init__(self, files: FileRepository, extractor: TextExtractor | None = None):
        self.files = files
        self.extractor = extractor or TextExtractor()

    def list_records(self, workspace_id: str) -> list[FileRecord]:
        return self.files.list_all(workspace_id)

    def query(self, workspace_id: str, filters: LibraryFilters) -> list[FileRecord]:
        records = self.files.list_all(workspace_id)
        needle = filters.search.strip().casefold()
        result: list[FileRecord] = []
        for record in records:
            if needle:
                haystack = " ".join(
                    filter(
                        None,
                        [record.rel_path, record.doc_title, record.course_guess, record.extension],
                    )
                ).casefold()
                if needle not in haystack:
                    continue
            if filters.course != "all" and course_suggestion(record) != filters.course:
                continue
            if filters.presence != "all" and record.presence != filters.presence:
                continue
            if filters.archive == "archived" and not record.is_archived:
                continue
            if filters.archive == "unarchived" and record.is_archived:
                continue
            if filters.parse_status != "all" and record.extract_status != filters.parse_status:
                continue
            result.append(record)
        return result

    def available_courses(self, workspace_id: str) -> list[str]:
        courses = {course_suggestion(record) for record in self.files.list_all(workspace_id)}
        courses.discard("未建议课程")
        return sorted(courses, key=str.casefold)

    def ensure_extracted(self, record: FileRecord, workspace_root: str | Path) -> FileRecord:
        if record.extract_status != "none":
            return record
        try:
            path = resolve_workspace_relative(workspace_root, record.rel_path, must_exist=True)
            if is_reparse_point(path) or not path.is_file():
                outcome = ExtractionOutcome("failed", title=Path(record.rel_path).stem, error="NOT_REGULAR_FILE")
            else:
                info = path.stat()
                if int(info.st_size) != record.size_bytes or int(info.st_mtime_ns) != record.mtime_ns:
                    return record.model_copy(
                        update={
                            "extract_status": "failed",
                            "extract_error": "FILE_CHANGED_SINCE_SCAN",
                            "doc_title": Path(record.rel_path).stem,
                            "text_excerpt": None,
                        }
                    )
                outcome = self.extractor.extract(path, record.extension)
        except Exception as exc:
            code = getattr(exc, "code", type(exc).__name__.upper())
            outcome = ExtractionOutcome("failed", title=Path(record.rel_path).stem, error=str(code)[:48])
        self.files.update_extract(
            record.id,
            status=outcome.status,
            title=outcome.title,
            excerpt=outcome.excerpt,
            error=outcome.error,
        )
        updated = self.files.get(record.id)
        return updated or record

