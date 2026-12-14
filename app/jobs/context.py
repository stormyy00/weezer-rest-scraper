"""
Per-job context: logging, progress, items touched, and cancellation.

The runner sets `current_job` while a handler runs, so existing code (db.py,
queue_processor.py, ingest/*) can report items and log lines to the job without
passing the job around.
"""

import logging
import threading
from contextvars import ContextVar
from typing import Any, Dict, List, Optional

from app.jobs import store

current_job: ContextVar[Optional["JobContext"]] = ContextVar("current_job", default=None)

# Loggers whose records end up in the job log (everything under app.*)
_JOB_LOG_PREFIX = "app"
_LOG_FLUSH_EVERY = 25


class JobCancelled(Exception):
    """Raised at a checkpoint when someone asked to cancel the job."""


class JobPaused(Exception):
    """
    Raised by a handler to pause the job after a rate limit. The runner picks
    the cooldown and sets resume_at.

    made_progress: the handler finished some work since it last started or
    resumed, so the cooldown ladder starts over instead of climbing.
    """

    def __init__(self, reason: str, made_progress: bool = False, meta: Optional[Dict[str, Any]] = None):
        super().__init__(reason)
        self.reason = reason
        self.made_progress = made_progress
        self.meta = meta or {}


class JobContext:
    def __init__(self, job: Dict[str, Any]):
        self.job = job
        self.id: str = str(job["id"])
        self.params: Dict[str, Any] = job.get("params") or {}
        self.cursor: Dict[str, Any] = job.get("cursor") or {}
        self.counts: Dict[str, int] = dict(job.get("counts") or {})
        self.progress_current: int = job.get("progress_current") or 0
        self.progress_total: int = job.get("progress_total") or 0
        self._log_buffer: List[tuple] = []
        self._lock = threading.Lock()

    # ---- logging -------------------------------------------------------
    def log(self, message: str, level: str = "info") -> None:
        with self._lock:
            self._log_buffer.append((level, message[:4000]))
            should_flush = len(self._log_buffer) >= _LOG_FLUSH_EVERY
        if should_flush:
            self.flush_logs()

    def flush_logs(self) -> None:
        with self._lock:
            rows, self._log_buffer = self._log_buffer, []
        if rows:
            try:
                store.insert_logs(self.id, rows)
            except Exception:  # never let logging break a job
                logging.getLogger(__name__).exception("Failed to write job logs")

    # ---- progress / counts --------------------------------------------
    def bump(self, key: str, amount: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + amount

    def set_progress(self, current: int, total: Optional[int] = None) -> None:
        self.progress_current = current
        if total is not None:
            self.progress_total = total

    def save(self) -> None:
        """Persist progress, counts and cursor; also flushes logs."""
        self.flush_logs()
        store.update_job(
            self.id,
            progress_current=self.progress_current,
            progress_total=self.progress_total,
            counts=self.counts,
            cursor=self.cursor,
        )

    # ---- items ---------------------------------------------------------
    def item(
        self,
        kind: str,
        action: str,
        entity_id: Optional[str] = None,
        label: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        try:
            store.insert_item(self.id, kind, action, entity_id, label, detail)
        except Exception:
            logging.getLogger(__name__).exception("Failed to record job item")

    # ---- cancellation --------------------------------------------------
    def checkpoint(self) -> None:
        """Save progress and raise JobCancelled if a cancel was requested."""
        self.save()
        if store.is_cancel_requested(self.id):
            raise JobCancelled()


def record_item(kind: str, action: str, entity_id=None, label=None, detail=None) -> None:
    """Record an item on the running job, if any. Safe to call from anywhere."""
    ctx = current_job.get()
    if ctx is not None:
        ctx.item(kind, action, entity_id=entity_id, label=label, detail=detail)


def bump(key: str, amount: int = 1) -> None:
    ctx = current_job.get()
    if ctx is not None:
        ctx.bump(key, amount)


def current_job_id() -> Optional[str]:
    ctx = current_job.get()
    return ctx.id if ctx is not None else None


class JobLogHandler(logging.Handler):
    """Copies app.* log records into the running job's log (INFO and up)."""

    def __init__(self):
        super().__init__(level=logging.INFO)

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith(_JOB_LOG_PREFIX) or record.name.startswith("app.jobs.store"):
            return
        ctx = current_job.get()
        if ctx is None:
            return
        try:
            ctx.log(record.getMessage(), record.levelname.lower())
        except Exception:
            pass


_handler_installed = False


def install_log_handler() -> None:
    global _handler_installed
    if _handler_installed:
        return
    logging.getLogger().addHandler(JobLogHandler())
    app_logger = logging.getLogger(_JOB_LOG_PREFIX)
    if app_logger.level == logging.NOTSET:
        app_logger.setLevel(logging.INFO)  # job logs need INFO even if the root logger is quieter
    _handler_installed = True
