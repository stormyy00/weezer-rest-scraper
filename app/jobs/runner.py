"""
Background job runner: one daemon thread that claims queued jobs from
`scrape_jobs` and runs them one at a time.

Jobs live in the database, so the queue survives restarts. A job that was
mid-run when the process died is marked failed on startup (it can't be
resumed safely); paused jobs (rate limits) pick up where they left off.
"""

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from app.config import Config
from app.jobs import store
from app.jobs.context import (
    JobCancelled,
    JobContext,
    JobPaused,
    current_job,
    install_log_handler,
)
from app.jobs.handlers import HANDLERS

logger = logging.getLogger(__name__)

JOB_LABELS = {
    "instagram": "Instagram scrape",
    "highlanderlink": "HighlanderLink discovery",
    "pipeline": "LLM pipeline",
    "retry": "Retry failed posts",
}


def _summary(counts: Dict[str, Any]) -> str:
    parts = [f"{k.replace('_', ' ')}: {v}" for k, v in counts.items() if isinstance(v, (int, float)) and v]
    return ", ".join(parts) if parts else "No changes"


class JobRunner:
    def __init__(self):
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.current_job_id: Optional[str] = None

    # ------------------------------------------------------------ control --
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        install_log_handler()
        try:
            interrupted = store.fail_interrupted_jobs()
            if interrupted:
                logger.warning(f"Marked {interrupted} interrupted job(s) as failed")
        except Exception as e:
            logger.error(f"Could not check for interrupted jobs (are the job tables migrated?): {e}")
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="job-runner", daemon=True)
        self._thread.start()
        logger.info("Job runner started")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        logger.info("Job runner stopped")

    def wake(self) -> None:
        """Check for work now instead of waiting for the next poll."""
        self._wake.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # --------------------------------------------------------------- loop --
    def _loop(self) -> None:
        while not self._stop.is_set():
            job = None
            try:
                job = store.claim_next_job()
            except Exception as e:
                logger.error(f"Job runner could not claim a job: {e}")
            if job is None:
                self._wake.wait(timeout=Config.JOB_POLL_SECONDS)
                self._wake.clear()
                continue
            self.run_job(job)

    def run_job(self, job: Dict[str, Any]) -> None:
        install_log_handler()
        ctx = JobContext(job)
        token = current_job.set(ctx)
        self.current_job_id = ctx.id
        label = JOB_LABELS.get(job["type"], job["type"])
        handler = HANDLERS.get(job["type"])
        try:
            if handler is None:
                raise ValueError(f"No handler for job type '{job['type']}'")
            logger.info(f"Job {ctx.id} ({label}) started")
            result = handler(ctx) or {}
            for key, value in result.items():
                if isinstance(value, (int, float)):
                    ctx.counts[key] = value
            ctx.save()

            failed = ctx.counts.get("posts_failed", 0) + ctx.counts.get("handles_failed", 0)
            status = "partial" if failed else "succeeded"
            store.update_job(
                ctx.id,
                status=status,
                finished_at=datetime.now(timezone.utc),
                cooldowns=0,
            )
            logger.info(f"Job {ctx.id} ({label}) {status}")
            ctx.flush_logs()
            if status == "partial":
                self._alert("job_partial", "warning", f"{label} finished with errors", _summary(ctx.counts), ctx.id)
            else:
                self._alert("job_succeeded", "info", f"{label} finished", _summary(ctx.counts), ctx.id)

        except JobPaused as p:
            self._pause(ctx, job, label, p)

        except JobCancelled:
            logger.info(f"Job {ctx.id} ({label}) cancelled")
            ctx.save()
            store.update_job(ctx.id, status="cancelled", finished_at=datetime.now(timezone.utc))

        except Exception as e:
            logger.error(f"Job {ctx.id} ({label}) failed: {e}", exc_info=True)
            try:
                ctx.save()
            except Exception:
                pass
            store.update_job(
                ctx.id,
                status="failed",
                error=str(e)[:2000],
                finished_at=datetime.now(timezone.utc),
            )
            self._alert("job_failed", "error", f"{label} failed", str(e)[:500], ctx.id)

        finally:
            ctx.flush_logs()
            current_job.reset(token)
            self.current_job_id = None

    # ------------------------------------------------------------ helpers --
    def _pause(self, ctx: JobContext, job: Dict[str, Any], label: str, p: JobPaused) -> None:
        cooldowns = Config.INSTAGRAM_COOLDOWNS
        used = 0 if p.made_progress else int(job.get("cooldowns") or 0)

        if used >= len(cooldowns):
            msg = (
                f"{p.reason}. Still blocked after {len(cooldowns)} cooldowns, giving up. "
                f"Start a new run later; it will not skip any handles."
            )
            logger.error(f"Job {ctx.id}: {msg}")
            ctx.flush_logs()
            store.update_job(ctx.id, status="failed", error=msg, finished_at=datetime.now(timezone.utc))
            self._alert("job_blocked", "error", f"{label} blocked by rate limit", msg, ctx.id, p.meta)
            return

        wait = cooldowns[used]
        resume_at = datetime.now(timezone.utc) + timedelta(seconds=wait)
        logger.warning(f"Job {ctx.id}: {p.reason}. Pausing {wait // 60} min, resuming at {resume_at.isoformat()}")
        ctx.flush_logs()
        store.update_job(ctx.id, status="paused", resume_at=resume_at, cooldowns=used + 1)
        self._alert(
            "rate_limited",
            "warning",
            f"{label} paused by rate limit",
            f"{p.reason}. Resuming in {wait // 60} min (cooldown {used + 1} of {len(cooldowns)}).",
            ctx.id,
            {**p.meta, "resume_at": resume_at.isoformat()},
        )

    @staticmethod
    def _alert(kind, severity, title, body, job_id, meta=None) -> None:
        try:
            store.create_alert(kind, title, body, severity=severity, job_id=job_id, meta=meta)
        except Exception as e:
            logger.error(f"Failed to create alert: {e}")


runner = JobRunner()


def enqueue(job_type: str, params=None, trigger="manual", requested_by=None) -> Dict[str, Any]:
    job = store.create_job(job_type, params or {}, trigger=trigger, requested_by=requested_by)
    runner.wake()
    return job
