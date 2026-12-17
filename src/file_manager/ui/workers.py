from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

WorkerFunction = Callable[[Callable[[str, str, Any], None], threading.Event], Any]


class FunctionWorker(QThread):
    progress = Signal(str, str, object)
    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(self, fn: WorkerFunction, parent=None):
        super().__init__(parent)
        self.fn = fn
        self.cancel_event = threading.Event()

    def run(self) -> None:
        def emit_progress(stage: str, detail: str = "", info: Any = None) -> None:
            self.progress.emit(stage, detail, info)

        try:
            result = self.fn(emit_progress, self.cancel_event)
        except Exception as exc:  # surfaced on the GUI thread
            self.failed.emit(exc)
        else:
            self.succeeded.emit(result)

    def cancel(self) -> None:
        self.cancel_event.set()


def start_worker(
    owner,
    fn: WorkerFunction,
    *,
    on_success: Callable[[Any], None] | None = None,
    on_error: Callable[[Exception], None] | None = None,
    on_progress: Callable[[str, str, Any], None] | None = None,
) -> FunctionWorker:
    worker = FunctionWorker(fn, owner)
    if not hasattr(owner, "_workers"):
        owner._workers = set()
    owner._workers.add(worker)
    if on_progress is not None:
        worker.progress.connect(on_progress)
    if on_success is not None:
        worker.succeeded.connect(on_success)
    if on_error is not None:
        worker.failed.connect(on_error)

    def cleanup() -> None:
        owner._workers.discard(worker)
        worker.deleteLater()

    worker.finished.connect(cleanup)
    worker.start()
    return worker

