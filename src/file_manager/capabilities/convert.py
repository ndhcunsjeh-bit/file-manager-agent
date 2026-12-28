"""批量格式转换：Word/Excel/PPT ↔ PDF、PDF → 文本/Word、图片 → PDF、网页 → PDF。

引擎优先级：本机 LibreOffice（soffice，跨格式最稳）→ 本机 Microsoft Office（PowerShell COM）
→ 纯 Python 兜底（PDF 文本提取、docx 生成、图片合成 PDF）。
没有可用引擎时如实返回错误与安装建议，不伪造成功。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from file_manager.capabilities.pdf_tools import check_pdf, extract_text, images_to_pdf
from file_manager.config import CONVERT_SUPPORTED_TARGETS, CONVERT_TIMEOUT_SECONDS

OFFICE_EXTENSIONS = {
    "doc", "docx", "ppt", "pptx", "xls", "xlsx", "odt", "odp", "ods", "rtf", "wpd",
}
LIBRE_TARGETS = {
    "pdf": "pdf",
    "txt": "txt:Text",
    "html": "html",
    "csv": "csv",
    "docx": "docx",
    "pptx": "pptx",
    "xlsx": "xlsx",
}
_LO_PROG_DIRS = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
)


@dataclass
class ConvertResult:
    source: str
    target_format: str
    ok: bool
    output: str | None = None
    engine: str | None = None
    warning: str = ""
    error: str | None = None
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target_format": self.target_format,
            "ok": self.ok,
            "output": self.output,
            "engine": self.engine,
            "warning": self.warning,
            "error": self.error,
            "duration_ms": self.duration_ms,
        }


@dataclass
class BatchReport:
    target_format: str
    results: list[ConvertResult] = field(default_factory=list)

    @property
    def ok(self) -> int:
        return sum(1 for item in self.results if item.ok)

    @property
    def failed(self) -> int:
        return len(self.results) - self.ok

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_format": self.target_format,
            "total": len(self.results),
            "ok": self.ok,
            "failed": self.failed,
            "engines": sorted({item.engine for item in self.results if item.engine}),
            "results": [item.to_dict() for item in self.results],
        }


def detect_libreoffice() -> str | None:
    found = shutil.which("soffice") or shutil.which("soffice.exe")
    if found:
        return found
    for candidate in _LO_PROG_DIRS:
        if Path(candidate).exists():
            return candidate
    return None


def detect_ms_office() -> dict[str, str]:
    if os.name != "nt":
        return {}
    out: dict[str, str] = {}
    for prog_id, key in (("Word.Application", "doc"), ("Excel.Application", "xls"), ("PowerPoint.Application", "ppt")):
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id) as handle:
                value, _ = winreg.QueryValueEx(handle, "")
                if value:
                    out[key] = prog_id
        except Exception:
            continue
    return out


def detect_edge() -> str | None:
    candidates = (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    )
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    return shutil.which("msedge")


def engine_status() -> dict[str, Any]:
    libre = detect_libreoffice()
    office = detect_ms_office()
    edge = detect_edge()
    return {
        "libreoffice": {"available": bool(libre), "path": libre},
        "ms_office": {"available": bool(office), "components": sorted(office.values())},
        "edge_headless": {"available": bool(edge), "path": edge},
        "python_fallback": {
            "available": True,
            "supports": ["pdf->txt", "pdf->md", "pdf->docx", "image->pdf", "xlsx->csv", "docx->txt", "pptx->txt"],
        },
        "supported_targets": list(CONVERT_SUPPORTED_TARGETS),
    }


def _unique_target(out_dir: Path, stem: str, suffix: str) -> Path:
    target = out_dir / (stem + suffix)
    counter = 1
    while target.exists():
        target = out_dir / (stem + " (" + str(counter) + ")" + suffix)
        counter += 1
    return target


def _run(cmd: Sequence[str], *, timeout: float) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            list(cmd), capture_output=True, text=True, timeout=timeout, check=False,
            encoding="utf-8", errors="replace",
        )
        return completed.returncode, ((completed.stdout or "") + (completed.stderr or ""))[:1500]
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"
    except OSError as exc:
        return 125, type(exc).__name__ + ": " + str(exc)[:200]


class FormatConverter:
    def __init__(self, *, timeout: float = CONVERT_TIMEOUT_SECONDS, prefer: str | None = None):
        self.timeout = timeout
        self.prefer = prefer
        self._libre: str | None | bool = None
        self._office: dict[str, str] | None = None

    @property
    def libre(self) -> str | None:
        if self._libre is False or self._libre is None:
            self._libre = detect_libreoffice()
        return self._libre or None

    @property
    def office(self) -> dict[str, str]:
        if self._office is None:
            self._office = detect_ms_office()
        return self._office

    # -- 能力查询 -----------------------------------------------------------
    def plan(self, source: str | Path, target_format: str) -> dict[str, Any]:
        ext = Path(source).suffix.lstrip(".").casefold()
        target = target_format.lower().lstrip(".")
        if target not in CONVERT_SUPPORTED_TARGETS:
            return {"possible": False, "engine": None, "reason": "不支持的目标格式：" + target}
        if ext == target:
            return {"possible": False, "engine": None, "reason": "源文件已经是 " + target + " 格式"}
        if self.libre and (ext in OFFICE_EXTENSIONS or ext in {"html", "htm"}):
            return {"possible": True, "engine": "libreoffice", "reason": "LibreOffice 无头转换"}
        if ext == "pdf" and target in {"txt", "md", "docx"}:
            return {"possible": True, "engine": "python", "reason": "本地提取 PDF 文本层（扫描版 PDF 无文本层，需先 OCR）"}
        if ext in {"png", "jpg", "jpeg", "bmp", "webp", "tif", "tiff"} and target == "pdf":
            return {"possible": True, "engine": "python", "reason": "本地把图片合成 PDF"}
        if ext in {"docx", "pptx", "xlsx"} and target in {"txt", "md"}:
            return {"possible": True, "engine": "python", "reason": "本地解析 Office XML 提取文本"}
        if ext == "xlsx" and target == "csv":
            return {"possible": True, "engine": "python", "reason": "本地解析工作表导出 CSV"}
        if ext in {"html", "htm"} and target == "pdf" and detect_edge():
            return {"possible": True, "engine": "edge", "reason": "Edge 无头打印为 PDF"}
        if self.office and ext in OFFICE_EXTENSIONS and target == "pdf":
            return {"possible": True, "engine": "ms_office", "reason": "调用本机 Microsoft Office 导出 PDF"}
        return {
            "possible": False,
            "engine": None,
            "reason": "本机没有可用的转换引擎；安装 LibreOffice（推荐）或 Microsoft Office 后即可批量转换",
        }

    # -- 执行 ---------------------------------------------------------------
    def convert(self, source: str | Path, out_dir: str | Path, target_format: str) -> ConvertResult:
        started = time.perf_counter()
        src = Path(source).expanduser()
        ext = src.suffix.lstrip(".").casefold()
        target = target_format.lower().lstrip(".")
        out_root = Path(out_dir).expanduser()
        out_root.mkdir(parents=True, exist_ok=True)
        result = ConvertResult(source=str(src), target_format=target, ok=False)
        if not src.exists():
            result.error = "SOURCE_NOT_FOUND"
            return result
        plan = self.plan(src, target)
        if not plan["possible"]:
            result.error = plan["reason"]
            return result
        engine = plan["engine"]
        if self.prefer and self.prefer != "auto" and self._engine_ready(self.prefer):
            engine = self.prefer
        try:
            if engine == "libreoffice":
                return self._via_libre(src, out_root, target, result, started)
            if engine == "ms_office":
                return self._via_office(src, out_root, target, result, started)
            if engine == "edge":
                return self._via_edge(src, out_root, result, started)
            return self._via_python(src, out_root, target, result, started)
        except Exception as exc:
            result.error = type(exc).__name__ + ": " + str(exc)[:200]
            result.duration_ms = int((time.perf_counter() - started) * 1000)
            return result

    def _engine_ready(self, engine: str) -> bool:
        if engine == "python":
            return True
        if engine == "libreoffice":
            return bool(self.libre)
        if engine == "ms_office":
            return bool(self.office)
        if engine == "edge":
            return bool(detect_edge())
        return False

    def convert_many(self, sources: Iterable[str | Path], out_dir: str | Path, target_format: str) -> BatchReport:
        report = BatchReport(target_format=target_format.lower())
        for source in sources:
            report.results.append(self.convert(source, out_dir, target_format))
        return report

    def _finish(self, result: ConvertResult, started: float, output: Path | None, engine: str, warning: str = "") -> ConvertResult:
        result.engine = engine
        result.warning = warning
        result.duration_ms = int((time.perf_counter() - started) * 1000)
        if output is not None and output.exists():
            result.ok = True
            result.output = str(output)
        else:
            result.error = result.error or "转换未产出文件"
        return result

    def _via_libre(self, src: Path, out_root: Path, target: str, result: ConvertResult, started: float) -> ConvertResult:
        spec = LIBRE_TARGETS.get(target, target)
        cmd = [str(self.libre), "--headless", "--norestore", "--convert-to", spec, "--outdir", str(out_root), str(src)]
        code, output = _run(cmd, timeout=self.timeout)
        produced = out_root / (src.stem + "." + target)
        if not produced.exists():
            candidates = sorted(out_root.glob(src.stem + ".*"), key=lambda item: item.stat().st_mtime, reverse=True)
            produced = candidates[0] if candidates else produced
        if code != 0 and not produced.exists():
            result.error = "LibreOffice 退出码 " + str(code) + "：" + output[-300:]
            return self._finish(result, started, None, "libreoffice")
        return self._finish(result, started, produced if produced.exists() else None, "libreoffice",
                            "" if code == 0 else "LibreOffice 报告非零退出码，请检查输出")

    def _via_office(self, src: Path, out_root: Path, target: str, result: ConvertResult, started: float) -> ConvertResult:
        ext = src.suffix.lstrip(".").casefold()
        out_path = _unique_target(out_root, src.stem, "." + target)
        script = _office_ps_script(ext, str(src), str(out_path), target)
        with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as handle:
            handle.write(script)
            script_path = handle.name
        try:
            code, output = _run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path],
                timeout=self.timeout,
            )
        finally:
            try:
                os.unlink(script_path)
            except OSError:
                pass
        if not out_path.exists():
            result.error = "Office 转换失败（退出码 " + str(code) + "）：" + output[-300:]
            return self._finish(result, started, None, "ms_office")
        return self._finish(result, started, out_path, "ms_office")

    def _via_edge(self, src: Path, out_root: Path, result: ConvertResult, started: float) -> ConvertResult:
        edge = detect_edge()
        out_path = _unique_target(out_root, src.stem, ".pdf")
        code, output = _run(
            [str(edge), "--headless", "--disable-gpu", "--no-pdf-header-footer",
             "--print-to-pdf=" + str(out_path), src.as_uri()],
            timeout=self.timeout,
        )
        if not out_path.exists():
            result.error = "Edge 无头打印失败：" + output[-200:]
            return self._finish(result, started, None, "edge")
        return self._finish(result, started, out_path, "edge")

    def _via_python(self, src: Path, out_root: Path, target: str, result: ConvertResult, started: float) -> ConvertResult:
        ext = src.suffix.lstrip(".").casefold()
        if ext == "pdf" and target in {"txt", "md"}:
            payload = extract_text(src)
            if not payload.get("ok"):
                result.error = "PDF 无法读取：" + str(payload.get("error"))
                return self._finish(result, started, None, "python")
            health = check_pdf(src)
            text = payload.get("text") or ""
            if not text.strip():
                result.warning = "该 PDF 没有文本层（可能是扫描件），转换结果为空；请先做 OCR"
            if target == "md":
                text = "# " + src.stem + "\n\n" + text
            out_path = _unique_target(out_root, src.stem, "." + target)
            out_path.write_text(text, encoding="utf-8")
            result.warning = result.warning or ("共 " + str(health.pages) + " 页")
            return self._finish(result, started, out_path, "python", result.warning)
        if ext == "pdf" and target == "docx":
            payload = extract_text(src)
            if not payload.get("ok"):
                result.error = "PDF 无法读取：" + str(payload.get("error"))
                return self._finish(result, started, None, "python")
            out_path = _unique_target(out_root, src.stem, ".docx")
            warning = _pdf_to_docx(payload.get("text") or "", out_path, src.stem)
            return self._finish(result, started, out_path, "python", warning)
        if ext in {"png", "jpg", "jpeg", "bmp", "webp", "tif", "tiff"} and target == "pdf":
            out_path = _unique_target(out_root, src.stem, ".pdf")
            report = images_to_pdf([src], out_path)
            if not report.get("ok"):
                out_path.unlink(missing_ok=True)
                result.error = "图片合成 PDF 失败：" + str(report.get("error"))
                return self._finish(result, started, None, "python")
            return self._finish(result, started, out_path, "python")
        if ext in {"docx", "pptx"} and target in {"txt", "md"}:
            from file_manager.capabilities.content import ContentExtractor

            extracted = ContentExtractor().extract(src)
            if extracted.status == "failed":
                result.error = "无法解析源文件：" + str(extracted.error)
                return self._finish(result, started, None, "python")
            text = extracted.text or ""
            if target == "md":
                text = "# " + (extracted.title or src.stem) + "\n\n" + text
            out_path = _unique_target(out_root, src.stem, "." + target)
            out_path.write_text(text, encoding="utf-8")
            return self._finish(result, started, out_path, "python",
                                "正文被截断至索引上限" if (extracted.meta or {}).get("truncated") else "")
        if ext == "xlsx" and target == "csv":
            text = _xlsx_to_csv(src)
            if text is None:
                result.error = "无法解析工作簿"
                return self._finish(result, started, None, "python")
            out_path = _unique_target(out_root, src.stem, ".csv")
            out_path.write_text("\ufeff" + text, encoding="utf-8")
            return self._finish(result, started, out_path, "python", "已导出第一个工作表，带 UTF-8 BOM 便于 Excel 打开")
        result.error = "本地兜底引擎不支持 " + ext + " → " + target
        return self._finish(result, started, None, "python")


def _pdf_to_docx(text: str, out_path: Path, title: str) -> str:
    from docx import Document

    document = Document()
    document.core_properties.title = title
    document.add_heading(title, level=1)
    paragraphs = [line for line in text.split("\n")]
    for line in paragraphs[:5000]:
        document.add_paragraph(line)
    document.save(str(out_path))
    return "由 PDF 文本层重建，版式与原文件不完全一致" if text.strip() else "PDF 无文本层，生成的是空文档；建议先 OCR"


def _xlsx_to_csv(src: Path) -> str | None:
    import csv
    import io
    import re
    import zipfile
    from xml.etree import ElementTree

    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        with zipfile.ZipFile(src) as zf:
            shared: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ElementTree.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.iter(namespace + "si"):
                    shared.append("".join(node.text or "" for node in si.iter(namespace + "t")))
            sheets = sorted(
                (name for name in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", name)),
                key=lambda value: int(re.search(r"(\d+)", value).group(1)),
            )
            if not sheets:
                return None
            root = ElementTree.fromstring(zf.read(sheets[0]))
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            for row in root.iter(namespace + "row"):
                cells: list[str] = []
                for cell in row.iter(namespace + "c"):
                    inline = cell.find(namespace + "is/" + namespace + "t")
                    value_node = cell.find(namespace + "v")
                    if inline is not None and inline.text:
                        cells.append(inline.text)
                    elif value_node is not None and value_node.text:
                        if (cell.get("t") or "") == "s":
                            index = int(value_node.text or 0)
                            cells.append(shared[index] if 0 <= index < len(shared) else "")
                        else:
                            cells.append(value_node.text)
                    else:
                        cells.append("")
                writer.writerow(cells)
            return buffer.getvalue()
    except Exception:
        return None


def _office_ps_script(ext: str, src: str, out: str, target: str) -> str:
    src_ps = src.replace("'", "''")
    out_ps = out.replace("'", "''")
    if ext in {"doc", "docx", "rtf", "odt"}:
        return (
            "$ErrorActionPreference='Stop';\n"
            "$app = New-Object -ComObject Word.Application;\n"
            "$app.Visible = $false;\n"
            "try {\n"
            "  $doc = $app.Documents.Open('" + src_ps + "', $false, $true);\n"
            "  $doc.SaveAs([ref]'" + out_ps + "', [ref]17);\n"
            "  $doc.Close($false)\n"
            "} finally { $app.Quit() }\n"
        )
    if ext in {"ppt", "pptx", "odp"}:
        return (
            "$ErrorActionPreference='Stop';\n"
            "$app = New-Object -ComObject PowerPoint.Application;\n"
            "try {\n"
            "  $pres = $app.Presentations.Open('" + src_ps + "', $true, $false, $false);\n"
            "  $pres.SaveAs('" + out_ps + "', 32);\n"
            "  $pres.Close()\n"
            "} finally { $app.Quit() }\n"
        )
    return (
        "$ErrorActionPreference='Stop';\n"
        "$app = New-Object -ComObject Excel.Application;\n"
        "$app.Visible = $false;\n"
        "$app.DisplayAlerts = $false;\n"
        "try {\n"
        "  $wb = $app.Workbooks.Open('" + src_ps + "', 0, $true);\n"
        "  $wb.ExportAsFixedFormat(0, '" + out_ps + "');\n"
        "  $wb.Close($false)\n"
        "} finally { $app.Quit() }\n"
    )


def default_output_dir(source: str | Path) -> Path:
    return Path(source).expanduser().parent / "converted"
