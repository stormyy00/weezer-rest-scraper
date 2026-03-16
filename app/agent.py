import asyncio
import logging
from typing import Dict, Optional
from datetime import datetime

from app.config import Config
from app.ingest.instagram import ingest_instagram_posts
from app.extract.ocr import extract_ocr_text, OCRExtractor
from app.extract.vision import interpret_flyer_images
from app.extract.event_extractor import extract_event_from_post
from app.dedupe import check_duplicate
from app.memory import (
    get_all_raw_posts,
    add_event,
    get_stats,
    update_organization_stats,
)
from app import db

logger = logging.getLogger(__name__)


def execute_full_pipeline(
    batch_size: Optional[int] = None,
    skip_ingestion: bool = False,
    start_from_org: Optional[str] = None
) -> Dict:
    """
    Execute the complete agent pipeline

    Pipeline steps:
    1. Ingest Instagram posts (optional - can be skipped)
    2. For each post:
       a. Extract OCR text from images
       b. Get vision interpretation of images
       c. Extract structured event with LLM
       d. Check for duplicates
       e. Store event if not duplicate

    Args:
        batch_size: Number of posts to process (default: Config.QUEUE_BATCH_SIZE)
        skip_ingestion: If True, skip Instagram scraping and only process existing queue
        start_from_org: Organization name to resume Instagram scraping from (optional)

    Returns:
        Dict with pipeline results and stats
    """
    start_time = datetime.now()
    logger.info("=" * 60)
    logger.info("STARTING AGENT PIPELINE")
    logger.info("=" * 60)

    stats = {
        "start_time": start_time.isoformat(),
        "posts_fetched": 0,
        "posts_processed": 0,
        "events_extracted": 0,
        "non_events_skipped": 0,
        "events_stored": 0,
        "duplicates_found": 0,
        "errors": 0,
        "handles_processed": set(),  # Track which handles had posts processed
    }

    try:
        # STEP 1: Ingest Instagram posts (optional)
        if skip_ingestion:
            logger.info("Step 1: Skipping Instagram ingestion (skip_ingestion=True)")
            stats["posts_fetched"] = 0
        else:
            if start_from_org:
                logger.info(f"Step 1: Ingesting Instagram posts (resuming from '{start_from_org}')...")
            else:
                logger.info("Step 1: Ingesting Instagram posts...")
            posts_fetched = ingest_instagram_posts(start_from_org=start_from_org)
            stats["posts_fetched"] = posts_fetched
            logger.info(f"Fetched {posts_fetched} posts")

        # STEP 2: Process posts using queue system
        from app.queue_processor import QueueProcessor
        processor = QueueProcessor()

        # Use provided batch_size or fall back to config
        if batch_size is None:
            batch_size = Config.QUEUE_BATCH_SIZE

        logger.info(f"Step 2: Processing pending posts from queue (batch_size={batch_size})...")
        queue_stats = processor.process_queue(batch_size=batch_size)

        # Update stats
        stats["posts_processed"] = queue_stats.get("processed", 0)
        stats["events_extracted"] = queue_stats.get("events_extracted", 0)
        stats["events_stored"] = queue_stats.get("events_extracted", 0) - queue_stats.get("duplicates", 0)
        stats["non_events_skipped"] = queue_stats.get("non_events", 0)
        stats["duplicates_found"] = queue_stats.get("duplicates", 0)
        stats["errors"] = len(queue_stats.get("errors", []))
        stats["rate_limited"] = queue_stats.get("rate_limited", 0)

        # STEP 3: Retry failed posts
        logger.info("Step 3: Retrying previously failed posts...")
        retry_stats = processor.retry_failed_posts()

        # Update stats with retry results
        stats["retried"] = retry_stats.get("retried", 0)
        stats["retry_success"] = retry_stats.get("completed", 0)
        stats["retry_failed"] = retry_stats.get("still_failed", 0)

        # Track handles for organization stats update (from posts processed in THIS run)
        # The queue processor returns processed_handles from this batch
        if "processed_handles" in queue_stats:
            stats["handles_processed"].update(queue_stats.get("processed_handles", []))
        if "processed_handles" in retry_stats:
            stats["handles_processed"].update(retry_stats.get("processed_handles", []))

        # Final stats
        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()

        stats["end_time"] = end_time.isoformat()
        stats["duration_seconds"] = duration
        stats["memory_stats"] = get_stats()

        logger.info("=" * 60)
        logger.info("PIPELINE COMPLETE")
        logger.info(f"Duration: {duration:.2f}s")
        logger.info(
            f"Posts processed: {stats['posts_processed']} (fetched: {stats['posts_fetched']})"
        )
        logger.info(f"Events extracted: {stats['events_extracted']}")
        logger.info(f"Non-events skipped: {stats['non_events_skipped']}")
        logger.info(f"Events stored: {stats['events_stored']}")
        logger.info(f"Duplicates: {stats['duplicates_found']}")
        logger.info(f"Errors: {stats['errors']}")
        logger.info("=" * 60)

        # Update organization statistics ONLY for handles that had posts processed
        if stats['handles_processed']:
            logger.info(f"Updating organization statistics for {len(stats['handles_processed'])} handles...")
            update_organization_statistics(handles=stats['handles_processed'])
        else:
            logger.info("No posts processed, skipping organization statistics update")

        # Convert set to list for JSON serialization
        stats['handles_processed'] = list(stats['handles_processed'])

        return stats

    except Exception as e:
        logger.error(f"Pipeline failed: {e}", exc_info=True)
        stats["error"] = str(e)
        stats["end_time"] = datetime.now().isoformat()
        return stats

    finally:
        # Always cleanup temporary images, even if pipeline fails
        logger.info("Cleaning up temporary images...")
        try:
            ocr = OCRExtractor()
            ocr.cleanup_temp_images()
        except Exception as e:
            logger.error(f"Failed to cleanup temp images: {e}")


async def execute_redis_pipeline(
    skip_ingestion: bool = False,
    start_from_org: Optional[str] = None,
) -> Dict:
    """
    Execute the pipeline via Redis queues (arq).

    Instead of processing synchronously, enqueues ingestion jobs into Redis.
    Workers process posts asynchronously through: ingestion → extraction → storage.

    Returns immediately with job counts (processing happens in workers).
    """
    from arq.connections import create_pool, RedisSettings

    start_time = datetime.now()
    logger.info("=" * 60)
    logger.info("STARTING REDIS PIPELINE")
    logger.info("=" * 60)

    stats = {
        "start_time": start_time.isoformat(),
        "mode": "redis_async",
        "jobs_enqueued": 0,
        "handles": [],
    }

    try:
        redis = await create_pool(RedisSettings.from_dsn(Config.REDIS_URL))

        if skip_ingestion:
            # Enqueue extraction jobs for existing pending posts
            pending_posts = db.get_unprocessed_raw_posts(limit=Config.QUEUE_BATCH_SIZE)
            for post in pending_posts:
                await redis.enqueue_job("extract_post", dict(post))
                stats["jobs_enqueued"] += 1
            logger.info(f"Enqueued {stats['jobs_enqueued']} pending posts for extraction")
        else:
            # Enqueue ingestion jobs (one per handle)
            all_orgs = db.get_all_organizations(status=1)
            if not all_orgs:
                logger.warning("No approved organizations found")
                return stats

            # Handle start_from_org for resume
            start_idx = 0
            if start_from_org:
                for idx, org in enumerate(all_orgs):
                    if org["name"].lower() == start_from_org.lower():
                        start_idx = idx
                        break

            for org in all_orgs[start_idx:]:
                handle = org.get("instagram_handle")
                if not handle:
                    continue
                await redis.enqueue_job("ingest_handle", handle, org.get("name", ""))
                stats["handles"].append(handle)
                stats["jobs_enqueued"] += 1

            logger.info(f"Enqueued {stats['jobs_enqueued']} ingestion jobs")

        await redis.close()

        stats["end_time"] = datetime.now().isoformat()
        stats["duration_seconds"] = (datetime.now() - start_time).total_seconds()

        logger.info("=" * 60)
        logger.info(f"REDIS PIPELINE: {stats['jobs_enqueued']} jobs enqueued")
        logger.info("Processing will happen asynchronously in workers")
        logger.info("=" * 60)

        return stats

    except Exception as e:
        logger.error(f"Redis pipeline failed: {e}", exc_info=True)
        stats["error"] = str(e)
        stats["end_time"] = datetime.now().isoformat()
        return stats


def update_organization_statistics(handles: set[str] | None = None):
    """
    Update organization stats based on current RAW_POSTS and EVENTS

    Args:
        handles: Optional set of Instagram handles to update. If None, updates all organizations.
    """
    from collections import defaultdict

    logger.info("Updating organization statistics...")

    # Count posts per handle
    posts_by_handle = defaultdict(int)
    last_post_times = {}

    for stat in db.get_raw_post_stats():
        handle = stat["handle"]
        posts_by_handle[handle] = stat["total_posts"]
        last_post_times[handle] = stat["last_post_at"]

    # Count events per organization (organization field = Instagram handle)
    events_by_handle = defaultdict(int)
    for stat in db.get_event_stats():
        handle = stat["organization"]
        events_by_handle[handle] = stat["total_events"]

    # Get organizations to update
    if handles:
        # Only update specified handles
        organizations = []
        for handle in handles:
            org = db.get_organization_by_handle(handle)
            if org:
                organizations.append(org)
            else:
                logger.warning(f"No organization found for handle: {handle}")
    else:
        # Update all organizations (original behavior)
        organizations = db.get_all_organizations()

    # Update organization stats
    for org in organizations:
        handle = org["instagram_handle"]

        # Skip organizations without Instagram handles
        if not handle:
            continue

        total_posts = posts_by_handle.get(handle, 0)
        total_events = events_by_handle.get(handle, 0)
        last_post_at = last_post_times.get(handle)

        update_organization_stats(
            handle=handle,
            total_posts=total_posts,
            total_events=total_events,
            last_post_at=last_post_at,
        )

    logger.info(f"Updated stats for {len(organizations)} organizations")
