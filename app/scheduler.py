from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from datetime import datetime
import logging

from app.config import Config

logger = logging.getLogger(__name__)

# Global scheduler instance
scheduler = BackgroundScheduler()

def run_agent_pipeline():
    """
    Main agent pipeline - imports here to avoid circular dependencies
    """
    from app.agent import execute_full_pipeline

    logger.info("=== Scheduled agent pipeline starting ===")
    try:
        result = execute_full_pipeline()
        logger.info(f"=== Scheduled pipeline complete: {result} ===")
    except Exception as e:
        logger.error(f"Scheduled pipeline failed: {e}", exc_info=True)

def start_scheduler():
    """Start the background scheduler"""
    if scheduler.running:
        logger.warning("Scheduler already running")
        return

    # Add job to run every N hours
    scheduler.add_job(
        func=run_agent_pipeline,
        trigger=IntervalTrigger(hours=Config.SCHEDULER_INTERVAL_HOURS),
        id='agent_pipeline',
        name='Instagram Event Extraction Pipeline',
        replace_existing=True,
        next_run_time=datetime.now()  # Run immediately on startup
    )

    scheduler.start()
    logger.info(
        f"Scheduler started - will run every {Config.SCHEDULER_INTERVAL_HOURS}h"
    )

def stop_scheduler():
    """Stop the background scheduler"""
    if not scheduler.running:
        return

    scheduler.shutdown()
    logger.info("Scheduler stopped")

def get_scheduler_status() -> dict:
    """Get scheduler status and next run time"""
    if not scheduler.running:
        return {"running": False}

    jobs = scheduler.get_jobs()
    if not jobs:
        return {"running": True, "jobs": []}

    job = jobs[0]
    return {
        "running": True,
        "job_id": job.id,
        "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None,
        "interval_hours": Config.SCHEDULER_INTERVAL_HOURS
    }
