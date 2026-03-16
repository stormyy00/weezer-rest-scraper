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
    Main agent pipeline - imports here to avoid circular dependencies.
    Routes to Redis queue or sync processing based on USE_REDIS_QUEUE flag.
    """
    if Config.USE_REDIS_QUEUE:
        import asyncio
        from app.agent import execute_redis_pipeline

        logger.info("=== Scheduled Redis pipeline starting ===")
        try:
            result = asyncio.run(execute_redis_pipeline())
            logger.info(f"=== Scheduled Redis pipeline: {result.get('jobs_enqueued', 0)} jobs enqueued ===")
        except Exception as e:
            logger.error(f"Scheduled Redis pipeline failed: {e}", exc_info=True)
    else:
        from app.agent import execute_full_pipeline

        logger.info("=== Scheduled agent pipeline starting ===")
        try:
            result = execute_full_pipeline()
            logger.info(f"=== Scheduled pipeline complete: {result} ===")
        except Exception as e:
            logger.error(f"Scheduled pipeline failed: {e}", exc_info=True)


def run_org_discovery():
    """
    Scheduled organization discovery job
    """
    from app.ingest.highlanderlink import discover_instagram_handles
    from app.memory import add_discovered_org

    logger.info("=== Scheduled org discovery starting ===")
    try:
        discovered = discover_instagram_handles()

        # Add to memory with "pending" status
        for org in discovered:
            add_discovered_org(org.to_dict())

        with_instagram = [o for o in discovered if o.instagram_handle]
        logger.info(f"Discovery complete: {len(discovered)} orgs, {len(with_instagram)} with Instagram")

    except Exception as e:
        logger.error(f"Scheduled discovery failed: {e}", exc_info=True)

def start_scheduler():
    """Start the background scheduler"""
    if scheduler.running:
        logger.warning("Scheduler already running")
        return

    # Job 1: Instagram pipeline (every 24 hours)
    scheduler.add_job(
        func=run_agent_pipeline,
        trigger=IntervalTrigger(hours=Config.SCHEDULER_INTERVAL_HOURS),
        id='agent_pipeline',
        name='Instagram Event Extraction Pipeline',
        replace_existing=True
    )

    # Job 2: Organization discovery (weekly)
    scheduler.add_job(
        func=run_org_discovery,
        trigger=IntervalTrigger(days=7),
        id='org_discovery',
        name='HighlanderLink Organization Discovery',
        replace_existing=True
        # Note: Will run weekly starting from first scheduled time (not immediately on startup)
    )

    scheduler.start()
    logger.info(
        f"Scheduler started with 2 jobs: instagram_pipeline ({Config.SCHEDULER_INTERVAL_HOURS}h), org_discovery (weekly)"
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
