"""
One function per job type. Each takes a JobContext, does the work, and returns
a dict of numeric results that the runner merges into the job's counts.

Handlers call ctx.checkpoint() between units of work so cancels take effect and
progress shows up in the admin panel while the job runs.
"""

import logging
import time
from typing import Any, Callable, Dict, List

from app.config import Config
from app.exceptions import InstagramRateLimitError
from app.jobs.context import JobContext, JobPaused
from app.jobs import store

logger = logging.getLogger(__name__)


# ------------------------------------------------------------ instagram ----
def _resolve_handles(params: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Handles to scrape: the ones asked for, or every approved org with a handle."""
    from app import db

    requested = [h.lstrip("@").strip() for h in params.get("handles") or [] if h and h.strip()]
    if requested:
        targets = []
        for handle in requested:
            org = db.get_organization_by_handle(handle)
            targets.append(
                {"handle": handle, "org_id": org["id"] if org else None, "name": org["name"] if org else f"@{handle}"}
            )
        return targets

    orgs = [o for o in db.get_all_organizations(status=1) if o.get("instagram_handle")]
    orgs.sort(key=lambda o: (o.get("name") or "").lower())
    targets = [{"handle": o["instagram_handle"], "org_id": o["id"], "name": o["name"]} for o in orgs]

    # Legacy resume-by-name support (POST /run?start_from_org=...)
    start_from = (params.get("start_from_org") or "").lower()
    if start_from:
        for i, t in enumerate(targets):
            if t["name"].lower() == start_from:
                return targets[i:]
        logger.warning(f"Organization '{params['start_from_org']}' not found, starting from the beginning")
    return targets


def run_instagram(ctx: JobContext) -> Dict[str, Any]:
    from app.ingest.instagram import InstagramIngester, handle_delay
    from app.memory import add_raw_post

    params = ctx.params
    if "handles" not in ctx.cursor:
        ctx.cursor = {"handles": _resolve_handles(params), "next_index": 0}
        logger.info(f"Instagram job: {len(ctx.cursor['handles'])} handles to fetch")
    else:
        logger.info(
            f"Instagram job resuming at handle {ctx.cursor['next_index'] + 1} of {len(ctx.cursor['handles'])}"
        )

    targets = ctx.cursor["handles"]
    start = ctx.cursor.get("next_index", 0)
    ctx.set_progress(start, len(targets))
    ctx.save()

    max_posts = int(params.get("max_posts") or Config.MAX_POSTS_PER_HANDLE)
    days_back = int(params.get("days_back") or Config.DAYS_BACK)
    ingester = InstagramIngester()
    made_progress = False

    for i in range(start, len(targets)):
        ctx.checkpoint()
        target = targets[i]
        handle, label = target["handle"], target["name"]

        if i > start:
            time.sleep(handle_delay())

        logger.info(f"Fetching @{handle} [{label}] ({i + 1}/{len(targets)})")
        failed_before = ctx.counts.get("handles_failed", 0)
        try:
            posts = ingester.fetch_posts_from_handle(handle, max_posts=max_posts, days_back=days_back)
        except InstagramRateLimitError as e:
            ctx.item("organization", "rate_limited", target["org_id"], label, str(e))
            ctx.bump("rate_limits")
            ctx.cursor["next_index"] = i  # resume AT this handle, not after it
            ctx.save()
            raise JobPaused(
                f"Instagram rate limit at @{handle}",
                made_progress=made_progress,
                meta={"handle": handle, "organization_id": target["org_id"], "position": i + 1, "total": len(targets)},
            )

        for post in posts:
            add_raw_post(post)
        if ctx.counts.get("handles_failed", 0) == failed_before:  # failures already recorded an item
            ctx.bump("posts_fetched", len(posts))
            ctx.bump("handles_scraped")
            ctx.item("organization", "scraped", target["org_id"], label, f"@{handle}: {len(posts)} posts")
        made_progress = True
        ctx.cursor["next_index"] = i + 1
        ctx.set_progress(i + 1)

    ctx.save()

    if params.get("run_pipeline"):
        child = store.create_job(
            "pipeline",
            {"whole_queue": True, "retry_failed": True},
            trigger=ctx.job.get("trigger") or "manual",
            requested_by=ctx.job.get("requested_by"),
            parent_job_id=ctx.id,
        )
        logger.info(f"Queued LLM pipeline job {child['id']} for the fetched posts")

    return {}


# ------------------------------------------------------------- pipeline ----
def run_pipeline(ctx: JobContext) -> Dict[str, Any]:
    """OCR + LLM extraction over pending posts, then retry failed ones."""
    from app.queue_processor import QueueProcessor
    from app.agent import update_organization_statistics
    from app.extract.ocr import OCRExtractor

    params = ctx.params
    batch_size = int(params.get("batch_size") or Config.QUEUE_BATCH_SIZE)
    whole_queue = bool(params.get("whole_queue"))
    processor = QueueProcessor()
    handles: set = set()

    try:
        from app import db

        pending = db.get_queue_stats()["by_status"].get("pending", {}).get("count", 0)
        ctx.set_progress(0, pending if whole_queue else min(batch_size, pending))
        ctx.save()

        done = 0
        while True:
            ctx.checkpoint()
            stats = processor.process_queue(batch_size=batch_size)
            processed = stats.get("processed", 0)
            done += processed
            handles.update(stats.get("processed_handles", []) or [])
            ctx.bump("duplicates", stats.get("duplicates", 0))
            ctx.bump("non_events", stats.get("non_events", 0))
            ctx.set_progress(done)
            if not whole_queue or processed == 0:
                break

        if params.get("retry_failed", True):
            ctx.checkpoint()
            retry = processor.retry_failed_posts()
            ctx.bump("retried", retry.get("retried", 0))
            ctx.bump("retry_succeeded", retry.get("completed", 0))
            handles.update(retry.get("processed_handles", []) or [])

        if handles:
            update_organization_statistics(handles=handles)
    finally:
        try:
            OCRExtractor().cleanup_temp_images()
        except Exception as e:
            logger.error(f"Failed to clean up temp images: {e}")

    return {}


# ---------------------------------------------------------------- retry ----
def run_retry(ctx: JobContext) -> Dict[str, Any]:
    from app.queue_processor import QueueProcessor
    from app.agent import update_organization_statistics

    result = QueueProcessor().retry_failed_posts()
    ctx.bump("retried", result.get("retried", 0))
    ctx.bump("retry_succeeded", result.get("completed", 0))
    ctx.bump("retry_still_failed", result.get("still_failed", 0))
    if result.get("processed_handles"):
        update_organization_statistics(handles=set(result["processed_handles"]))
    return {}


# ------------------------------------------------------- highlanderlink ----
def run_highlanderlink(ctx: JobContext) -> Dict[str, Any]:
    from app.jobs.discovery import run_discovery

    result = run_discovery(
        rescrape_missing=ctx.params.get("rescrape_missing") or [],
        discover_new=ctx.params.get("discover_new", True),
    )
    return {
        "orgs_scraped": result["total_orgs_scraped"],
        "orgs_created": result["saved_to_database"],
        "orgs_updated": result["updated"],
        "new_handles": result["new_handles"],
    }


HANDLERS: Dict[str, Callable[[JobContext], Dict[str, Any]]] = {
    "instagram": run_instagram,
    "pipeline": run_pipeline,
    "retry": run_retry,
    "highlanderlink": run_highlanderlink,
}
