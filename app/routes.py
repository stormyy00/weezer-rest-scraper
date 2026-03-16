from fastapi import APIRouter, Depends, HTTPException
from typing import Dict, List, Optional
import logging
from datetime import datetime
import json
import uuid
import re
import asyncio
from concurrent.futures import ThreadPoolExecutor

from app.auth import verify_token
from app.memory import (
    get_all_events,
    get_all_raw_posts,
    get_stats,
    clear_all_data,
    get_all_discovered_orgs,
    add_discovered_org,
    update_org_status,
    get_all_organizations,
    add_organization,
    Organization,
    get_organization_by_handle,
)
from app.agent import execute_full_pipeline, execute_redis_pipeline
from app.config import Config
from app.scheduler import get_scheduler_status

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(verify_token)])


@router.get("/events")
async def get_events() -> List[Dict]:
    """
    Get all extracted events

    Returns:
        List of event dictionaries
    """
    return get_all_events()


@router.get("/raw-posts")
async def get_raw_posts() -> List[Dict]:
    """
    Get all raw Instagram posts

    Returns:
        List of raw post dictionaries
    """
    return get_all_raw_posts()


@router.post("/run")
async def trigger_pipeline(
    batch_size: Optional[int] = None,
    skip_ingestion: bool = True,
    start_from_org: Optional[str] = None
) -> Dict:
    """
    Manually trigger the agent pipeline (processes one batch)

    Query params:
        batch_size: Number of posts to process (default: Config.QUEUE_BATCH_SIZE=10)
        skip_ingestion: Skip Instagram scraping, only process existing queue (default: True)
        start_from_org: Resume Instagram scraping from this organization name (optional)

    Returns:
        Pipeline execution statistics
    """
    logger.info(
        f"Manual pipeline trigger requested "
        f"(batch_size={batch_size or 'default'}, skip_ingestion={skip_ingestion}, "
        f"start_from_org={start_from_org or 'None'})"
    )
    try:
        if Config.USE_REDIS_QUEUE:
            # Redis mode: enqueue jobs asynchronously
            result = await execute_redis_pipeline(
                skip_ingestion=skip_ingestion,
                start_from_org=start_from_org,
            )
            return {"success": True, "mode": "redis", "result": result}
        else:
            # Sync mode: run pipeline in thread pool
            loop = asyncio.get_event_loop()

            from functools import partial
            pipeline_func = partial(
                execute_full_pipeline,
                batch_size=batch_size,
                skip_ingestion=skip_ingestion,
                start_from_org=start_from_org
            )
            result = await loop.run_in_executor(None, pipeline_func)

            return {"success": True, "mode": "sync", "result": result}
    except Exception as e:
        logger.error(f"Pipeline execution failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/run-all")
async def trigger_full_queue_processing() -> Dict:
    """
    Process ALL pending posts in the queue (useful for seeding/backlog clearing)

    This endpoint processes posts in batches until the queue is empty.
    It runs in the background and returns immediately with queue stats.

    Returns:
        Current queue statistics and processing status
    """
    logger.info("Full queue processing requested")
    try:
        from app.queue_processor import QueueProcessor
        from app.ingest.instagram import ingest_instagram_posts

        # Get initial queue stats
        from app import db
        initial_stats = db.get_queue_stats()

        # Start background processing
        async def process_in_background():
            """Background task to process all pending posts"""
            try:
                logger.info("Starting background processing of all pending posts")

                # First, ingest any new Instagram posts
                posts_fetched = ingest_instagram_posts()
                logger.info(f"Ingested {posts_fetched} new posts")

                # Process all pending posts
                processor = QueueProcessor()
                result = processor.process_all_pending(batch_size=100)

                # Retry failed posts
                retry_result = processor.retry_failed_posts()

                logger.info(
                    f"Background processing complete: "
                    f"{result['total_completed']} completed, "
                    f"{result['total_failed']} failed, "
                    f"{retry_result['completed']} retries succeeded"
                )

            except Exception as e:
                logger.error(f"Background processing failed: {e}", exc_info=True)

        # Run in background without blocking
        asyncio.create_task(process_in_background())

        return {
            "success": True,
            "message": "Full queue processing started in background",
            "initial_queue_stats": initial_stats,
            "instructions": "Use GET /api/queue/stats to monitor progress"
        }

    except Exception as e:
        logger.error(f"Failed to start background processing: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/stats")
async def get_statistics() -> Dict:
    """
    Get system statistics

    Returns:
        Statistics about stored data
    """
    return get_stats()


@router.get("/scheduler")
async def scheduler_status() -> Dict:
    """
    Get scheduler status

    Returns:
        Scheduler status and next run time
    """
    return get_scheduler_status()


@router.post("/clear")
async def clear_data() -> Dict:
    """
    Clear all stored data (useful for testing)

    Returns:
        Confirmation message
    """
    clear_all_data()
    logger.warning("All data cleared via API")
    return {"success": True, "message": "All data cleared"}


@router.post("/discover-orgs")
async def discover_organizations(request: Dict = None) -> Dict:
    """
    Scrape HighlanderLink to discover organizations and social links
    Saves to PostgreSQL with status=0 (pending approval)
    Uploads logos to R2

    Returns:
        Discovery results with statistics
    """
    logger.info("Organization discovery requested")
    try:
        from app.ingest.highlanderlink import discover_instagram_handles
        from app.db import (
            insert_organization,
            get_organization_by_handle,
            get_existing_profile_urls,
            get_organizations_missing_instagram,
            get_organizations_missing_profile_url,
            update_organization_profile_url,
            update_organization_instagram_details,
        )
        import json

        request = request or {}
        rescrape_missing = request.get("rescrape_missing") or []
        if not isinstance(rescrape_missing, list):
            raise HTTPException(
                status_code=400, detail="rescrape_missing must be a list"
            )

        allowed_rescrape = {"instagram", "profile_url"}
        invalid_rescrape = [
            item for item in rescrape_missing if item not in allowed_rescrape
        ]
        if invalid_rescrape:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid rescrape_missing values: {invalid_rescrape}",
            )

        rescrape_missing_set = set(rescrape_missing)

        def normalize_org_name(name: str) -> str:
            normalized = re.sub(r"[^\w\s]", "", name.lower())
            normalized = re.sub(r"\s+", " ", normalized)
            return normalized.strip()

        existing_profile_urls = set(get_existing_profile_urls())
        missing_instagram_orgs = []
        missing_profile_url_orgs = []
        rescrape_profile_urls = set()

        if "instagram" in rescrape_missing_set:
            missing_instagram_orgs = get_organizations_missing_instagram()
            rescrape_profile_urls = {
                org["profile_url"]
                for org in missing_instagram_orgs
                if org.get("profile_url")
            }

        if "profile_url" in rescrape_missing_set:
            missing_profile_url_orgs = get_organizations_missing_profile_url()

        skip_profile_urls = existing_profile_urls - rescrape_profile_urls

        # Run scraper
        discovered = await discover_instagram_handles(
            skip_profile_urls=skip_profile_urls
        )

        missing_instagram_by_url = {
            org["profile_url"]: org
            for org in missing_instagram_orgs
            if org.get("profile_url")
        }

        missing_profile_url_by_name = {}
        for org in missing_profile_url_orgs:
            normalized_name = normalize_org_name(org.get("name", ""))
            if normalized_name and normalized_name not in missing_profile_url_by_name:
                missing_profile_url_by_name[normalized_name] = org

        # Save to database
        saved_count = 0
        saved_with_instagram = 0

        for org_data in discovered:
            org_profile_url = org_data.profile_url

            if org_profile_url in existing_profile_urls:
                if org_profile_url in rescrape_profile_urls:
                    existing_org = missing_instagram_by_url.get(org_profile_url)
                    if existing_org and org_data.instagram_handle:
                        updated = update_organization_instagram_details(
                            existing_org["id"],
                            org_data.instagram_handle,
                            json.dumps(org_data.socials),
                            org_data.confidence,
                            1,
                        )
                        if updated:
                            logger.info(
                                "Updated Instagram handle for %s",
                                existing_org["name"],
                            )
                continue

            matched_missing_profile = False
            if (
                missing_profile_url_by_name
                and org_profile_url
                and org_profile_url not in existing_profile_urls
            ):
                normalized_name = normalize_org_name(org_data.name)
                match = missing_profile_url_by_name.get(normalized_name)
                if match:
                    if update_organization_profile_url(match["id"], org_profile_url):
                        logger.info("Backfilled profile_url for %s", match["name"])
                    matched_missing_profile = True
                    missing_profile_url_by_name.pop(normalized_name, None)

            if matched_missing_profile:
                continue

            # Check if org already exists
            existing = None
            if org_data.instagram_handle:
                existing = get_organization_by_handle(org_data.instagram_handle)
                if existing:
                    logger.info(
                        f"Org {org_data.instagram_handle} already exists, skipping"
                    )
                    continue

            # Prepare org data for database
            db_org = {
                "id": org_data.id,
                "name": org_data.name,
                "instagram_handle": org_data.instagram_handle,
                "socials": json.dumps(org_data.socials),
                "category": org_data.category,
                "profile_url": org_data.profile_url,
                "logo_url": org_data.logo_url,
                "bio": org_data.bio,
                "status": 1 if org_data.instagram_handle else 0,
                "confidence": org_data.confidence,
                "discovered_at": org_data.discovered_at,
                "total_posts": 0,
                "total_events": 0,
                "last_post_at": None,
                "last_scraped_at": None,
                "source": "discovered",
                "created_at": org_data.discovered_at,
                "updated_at": org_data.discovered_at,
            }

            insert_organization(db_org)
            saved_count += 1
            if org_data.instagram_handle:
                saved_with_instagram += 1
            logger.info(
                f"Saved {org_data.name} to database with status={db_org['status']}"
            )

        # Calculate stats
        with_instagram = [o for o in discovered if o.instagram_handle]
        without_instagram = [o for o in discovered if not o.instagram_handle]

        logger.info(
            f"Discovery complete: {len(discovered)} orgs scraped, "
            f"{saved_count} saved to DB"
        )

        return {
            "success": True,
            "total_orgs_scraped": len(discovered),
            "saved_to_database": saved_count,
            "with_instagram": len(with_instagram),
            "without_instagram": len(without_instagram),
            "new_handles": saved_with_instagram,
            "discovered_at": datetime.now().isoformat(),
        }

    except Exception as e:
        logger.error(f"Discovery failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/discovered-orgs")
async def get_discovered_orgs(
    status: Optional[int] = None, has_instagram: Optional[bool] = None
) -> List[Dict]:
    """
    Get list of discovered organizations from database

    Query params:
        status: Filter by status (-1: rejected, 0: pending, 1: approved)
        has_instagram: Filter orgs with/without Instagram

    Returns:
        List of discovered organizations
    """
    from app.db import get_all_organizations

    # Get orgs from database, default to pending (status=0) if not specified
    if status is None:
        status = 0  # Default to pending organizations

    orgs = get_all_organizations(status=status)

    # Additional filtering
    if has_instagram is not None:
        orgs = [
            o for o in orgs if (o.get("instagram_handle") is not None) == has_instagram
        ]

    return orgs


@router.post("/approve-handles")
async def approve_instagram_handles(request: Dict) -> Dict:
    """
    Approve discovered Instagram handles
    Updates status from 0 (pending) to 1 (approved) in database

    Body:
        org_ids: List[str] - Organization IDs to approve

    Returns:
        Update confirmation
    """
    try:
        from app.db import update_organization_status, get_all_organizations

        org_ids = request.get("org_ids", [])
        if not org_ids:
            raise HTTPException(status_code=400, detail="org_ids required")

        # Get pending orgs from database
        pending_orgs = get_all_organizations(status=0)
        to_approve = [o for o in pending_orgs if o["id"] in org_ids]

        if not to_approve:
            raise HTTPException(
                status_code=404, detail="No matching pending orgs found"
            )

        # Update org status to 1 (approved) in database
        approved_count = 0
        for org_id in org_ids:
            if update_organization_status(org_id, 1):
                approved_count += 1

        logger.info(f"Approved {approved_count} orgs")

        return {
            "success": True,
            "approved_count": approved_count,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Approval failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/reject-handles")
async def reject_instagram_handles(request: Dict) -> Dict:
    """
    Reject discovered organizations (mark as rejected)

    Body:
        org_ids: List[str] - Organization IDs to reject

    Returns:
        Rejection confirmation
    """
    org_ids = request.get("org_ids", [])
    if not org_ids:
        raise HTTPException(status_code=400, detail="org_ids required")

    rejected_count = 0
    for org_id in org_ids:
        if update_org_status(org_id, -1):
            rejected_count += 1

    logger.info(f"Rejected {rejected_count} orgs")

    return {"success": True, "rejected_count": rejected_count}


@router.get("/organizations")
async def get_organizations(
    has_posts: Optional[bool] = None,
    has_events: Optional[bool] = None,
    source: Optional[str] = None,
) -> List[Dict]:
    """
    Get all tracked organizations with their stats

    Query params:
        has_posts: Filter orgs with/without posts
        has_events: Filter orgs with/without events
        source: Filter by source ("discovered" or "manual")

    Returns:
        List of organizations with metadata and stats
    """
    orgs = get_all_organizations()

    # Apply filters
    if has_posts is not None:
        orgs = [o for o in orgs if (o["total_posts"] > 0) == has_posts]

    if has_events is not None:
        orgs = [o for o in orgs if (o["total_events"] > 0) == has_events]

    if source:
        orgs = [o for o in orgs if o["source"] == source]

    # Sort by total_events descending (most active first)
    orgs.sort(key=lambda o: o["total_events"], reverse=True)

    return orgs


@router.get("/queue/stats")
async def get_queue_stats() -> Dict:
    """
    Get processing queue statistics

    Returns:
        Statistics about posts in different processing states
    """
    from app import db
    return db.get_queue_stats()


@router.get("/queue/failed")
async def get_failed_posts(limit: int = 50) -> List[Dict]:
    """
    Get posts that failed processing

    Query params:
        limit: Maximum number of posts to return (default: 50)

    Returns:
        List of failed posts with error details
    """
    from app import db
    return db.get_posts_by_status("failed", limit)


@router.get("/queue/rate-limited")
async def get_rate_limited_posts(limit: int = 50) -> List[Dict]:
    """
    Get posts that were rate-limited

    Query params:
        limit: Maximum number of posts to return (default: 50)

    Returns:
        List of rate-limited posts with retry information
    """
    from app import db
    return db.get_posts_by_status("rate_limited", limit)


@router.post("/queue/retry")
async def retry_failed_posts() -> Dict:
    """
    Manually retry failed and rate-limited posts

    Returns:
        Retry statistics and results
    """
    logger.info("Manual retry of failed posts requested")
    try:
        from app.queue_processor import QueueProcessor
        processor = QueueProcessor()
        result = await asyncio.get_event_loop().run_in_executor(
            None, processor.retry_failed_posts
        )
        return {"success": True, "result": result}
    except Exception as e:
        logger.error(f"Retry failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/queue/reset/{post_id}")
async def reset_post_status(post_id: str) -> Dict:
    """
    Reset a post status to pending for reprocessing

    Path params:
        post_id: Raw post ID to reset

    Returns:
        Success confirmation
    """
    from app import db
    success = db.update_post_status(post_id, "pending", error_message=None)

    if not success:
        raise HTTPException(status_code=404, detail=f"Post {post_id} not found")

    logger.info(f"Reset post {post_id} to pending status")
    return {"success": True, "post_id": post_id, "new_status": "pending"}


# --- Redis Queue Monitoring Endpoints ---


@router.get("/queue/redis-status")
async def get_redis_queue_status() -> Dict:
    """
    Get Redis queue status: connection health, worker info, and queue depths.
    Only available when USE_REDIS_QUEUE=true.
    """
    if not Config.USE_REDIS_QUEUE:
        return {"enabled": False, "message": "Redis queue is not enabled (USE_REDIS_QUEUE=false)"}

    try:
        from arq.connections import create_pool, RedisSettings

        redis = await create_pool(RedisSettings.from_dsn(Config.REDIS_URL))

        # Get queue info from arq
        all_job_results = await redis.all_job_results()

        # Categorize jobs
        jobs_by_status = {"complete": 0, "in_progress": 0, "deferred": 0}
        recent_results = []
        for job in all_job_results:
            if job.success:
                jobs_by_status["complete"] += 1
            elif job.result is None:
                jobs_by_status["in_progress"] += 1
            else:
                jobs_by_status["deferred"] += 1

            recent_results.append({
                "job_id": job.job_id,
                "function": job.function,
                "success": job.success,
                "finish_time": job.finish_time.isoformat() if job.finish_time else None,
                "queue_name": job.queue_name,
            })

        # Get queued job count
        queued_jobs = await redis.queued_jobs()
        queued_count = len(queued_jobs) if queued_jobs else 0

        await redis.close()

        return {
            "enabled": True,
            "connected": True,
            "queued_jobs": queued_count,
            "job_results": jobs_by_status,
            "recent_results": recent_results[-20:],  # Last 20 results
        }

    except Exception as e:
        logger.error(f"Failed to get Redis status: {e}")
        return {
            "enabled": True,
            "connected": False,
            "error": str(e),
        }
