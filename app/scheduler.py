from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from typing import Dict, List, Optional
import logging

from app.config import Config

logger = logging.getLogger(__name__)

# Global scheduler instance
scheduler = BackgroundScheduler()

# Scheduled entries create tracked jobs; the job runner does the actual work.
SCHEDULED_JOBS = {
    "agent_pipeline": {
        "name": "Instagram scrape + LLM pipeline",
        "job_type": "instagram",
        "params": {"run_pipeline": True},
        "trigger": lambda: IntervalTrigger(hours=Config.SCHEDULER_INTERVAL_HOURS),
        "interval": f"every {Config.SCHEDULER_INTERVAL_HOURS}h",
    },
    "org_discovery": {
        "name": "HighlanderLink organization discovery",
        "job_type": "highlanderlink",
        "params": {"discover_new": True, "rescrape_missing": []},
        "trigger": lambda: IntervalTrigger(days=7),
        "interval": "every 7 days",
    },
}


def enqueue_scheduled(schedule_id: str, trigger: str = "schedule") -> Optional[dict]:
    """Create a tracked job for a scheduled entry, unless one of that type is already active."""
    from app.jobs import store
    from app.jobs.runner import enqueue

    spec = SCHEDULED_JOBS[schedule_id]
    try:
        if store.has_active_job(spec["job_type"]):
            logger.info(f"Skipping scheduled '{schedule_id}': a {spec['job_type']} job is already active")
            return None
        job = enqueue(spec["job_type"], dict(spec["params"]), trigger=trigger)
        logger.info(f"Scheduled '{schedule_id}' queued job {job['id']}")
        return job
    except Exception as e:
        logger.error(f"Scheduled '{schedule_id}' could not queue a job: {e}", exc_info=True)
        return None


def run_agent_pipeline():
    enqueue_scheduled("agent_pipeline")


def run_org_discovery():
    enqueue_scheduled("org_discovery")


_FUNCS = {"agent_pipeline": run_agent_pipeline, "org_discovery": run_org_discovery}


def start_scheduler():
    """Start the background scheduler"""
    if scheduler.running:
        logger.warning("Scheduler already running")
        return

    for schedule_id, spec in SCHEDULED_JOBS.items():
        scheduler.add_job(
            func=_FUNCS[schedule_id],
            trigger=spec["trigger"](),
            id=schedule_id,
            name=spec["name"],
            replace_existing=True,
        )

    scheduler.start()
    logger.info(f"Scheduler started with {len(SCHEDULED_JOBS)} jobs")


def stop_scheduler():
    """Stop the background scheduler"""
    if not scheduler.running:
        return

    scheduler.shutdown()
    logger.info("Scheduler stopped")


def _describe(job) -> Dict:
    spec = SCHEDULED_JOBS.get(job.id, {})
    return {
        "id": job.id,
        "name": job.name,
        "job_type": spec.get("job_type"),
        "interval": spec.get("interval"),
        "paused": job.next_run_time is None,
        "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None,
    }


def list_scheduled_jobs() -> List[Dict]:
    if not scheduler.running:
        return []
    return [_describe(job) for job in scheduler.get_jobs()]


def get_scheduler_status() -> dict:
    """Scheduler status with every scheduled job (not just the first)."""
    return {
        "running": scheduler.running,
        "interval_hours": Config.SCHEDULER_INTERVAL_HOURS,
        "jobs": list_scheduled_jobs(),
    }


def pause_scheduled(schedule_id: str) -> Dict:
    """Pause a schedule. Note: pauses are in memory and reset when the scraper restarts."""
    job = scheduler.pause_job(schedule_id)
    return _describe(job)


def resume_scheduled(schedule_id: str) -> Dict:
    job = scheduler.resume_job(schedule_id)
    return _describe(job)
