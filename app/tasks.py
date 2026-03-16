"""
arq task definitions for the event extraction pipeline.

Three tasks matching pipeline stages:
  - ingest_handle: Scrape one Instagram handle, enqueue extraction jobs
  - extract_post: OCR + LLM extraction for one raw post (concurrency=1 for Gemini rate limits)
  - store_event: R2 upload + PostgreSQL storage for one event
"""
import logging
import time
from datetime import datetime
from typing import Dict, Any, List, Optional

from arq import Retry

from app.config import Config
from app import db
from app.extract.ocr import extract_ocr_text
from app.extract.event_extractor import extract_event_from_post
from app.dedupe import check_duplicate
from app.memory import add_event, add_raw_post, Event
from app.exceptions import RateLimitError, TransientError, PermanentError

logger = logging.getLogger(__name__)


async def ingest_handle(ctx: dict, handle: str, org_name: str = ""):
    """
    Ingest posts from a single Instagram handle.
    Enqueues extract_post jobs for each new post found.
    """
    from app.ingest.instagram import InstagramIngester

    logger.info(f"[Redis] Ingesting handle: {handle}")

    ingester = InstagramIngester()
    posts = ingester.fetch_posts_from_handle(
        handle,
        max_posts=Config.MAX_POSTS_PER_HANDLE,
        days_back=Config.DAYS_BACK,
    )

    enqueued = 0
    for post in posts:
        add_raw_post(post)
        # Enqueue extraction job with the post data as stored in DB
        # We pass the post dict so the worker can process it independently
        post_dict = post.to_dict()
        await ctx["redis"].enqueue_job("extract_post", post_dict)
        enqueued += 1

    logger.info(f"[Redis] Handle {handle}: fetched {len(posts)} posts, enqueued {enqueued} for extraction")

    return {"handle": handle, "posts_fetched": len(posts), "jobs_enqueued": enqueued}


async def extract_post(ctx: dict, post_data: Dict[str, Any]):
    """
    Run OCR + LLM extraction on a single raw post.
    If event found and not duplicate, enqueues store_event job.

    Runs at concurrency=1 to respect Gemini rate limits.
    """
    post_id = post_data["id"]
    attempt = ctx.get("job_try", 1)

    logger.info(f"[Redis] Extracting post {post_id} (attempt {attempt})")

    # Update PostgreSQL status
    db.update_post_status(post_id, "processing")

    try:
        # Skip if no images
        if not post_data.get("media_urls"):
            db.update_post_status(post_id, "completed", error_message="No images")
            db.update_raw_post_is_event(post_id, is_event=False)
            return {"post_id": post_id, "result": "no_images"}

        # Step 1: OCR
        try:
            ocr_texts = extract_ocr_text(post_data["media_urls"])
        except Exception as e:
            logger.error(f"OCR failed for {post_id}: {e}")
            raise TransientError(f"OCR extraction failed: {e}")

        # Step 2: LLM extraction (respects LLM_API_DELAY internally)
        vision_results = {}
        event, evidence = extract_event_from_post(
            post_data, ocr_texts, vision_results, upload_to_r2=False
        )

        # Not an event
        if event is None:
            logger.info(f"[Redis] Post {post_id} is not an event")
            db.update_raw_post_is_event(post_id, is_event=False, evidence=evidence)
            db.update_post_status(post_id, "completed")
            return {"post_id": post_id, "result": "not_event"}

        # Mark as event
        db.update_raw_post_is_event(post_id, is_event=True, evidence=evidence)

        # Step 3: Dedup
        is_duplicate, matching_id = check_duplicate(event)
        if is_duplicate:
            logger.info(f"[Redis] Post {post_id} is duplicate of {matching_id}")
            db.update_post_status(post_id, "completed", error_message=f"Duplicate of {matching_id}")
            return {"post_id": post_id, "result": "duplicate", "matching_id": matching_id}

        # Enqueue storage job (R2 upload + DB insert)
        event_dict = event.to_dict()
        media_urls = post_data.get("media_urls", [])
        await ctx["redis"].enqueue_job("store_event", event_dict, media_urls, post_id)

        db.update_post_status(post_id, "completed")
        logger.info(f"[Redis] Post {post_id} → event '{event.title}' enqueued for storage")
        return {"post_id": post_id, "result": "event_enqueued", "title": event.title}

    except RateLimitError as e:
        retry_delay = _get_retry_delay(attempt)
        logger.warning(f"[Redis] Rate limited on {post_id}, retry in {retry_delay}s")
        db.update_post_status(
            post_id, "rate_limited",
            error_message=str(e),
            increment_attempts=True,
            retry_after_seconds=retry_delay,
        )
        raise Retry(defer=retry_delay)

    except TransientError as e:
        if attempt >= Config.QUEUE_MAX_ATTEMPTS:
            logger.error(f"[Redis] Max attempts for {post_id}: {e}")
            db.update_post_status(
                post_id, "failed",
                error_message=f"Max attempts: {e}",
                increment_attempts=True,
            )
            return {"post_id": post_id, "result": "permanently_failed"}

        retry_delay = _get_retry_delay(attempt)
        logger.warning(f"[Redis] Transient error on {post_id} (attempt {attempt}): {e}")
        db.update_post_status(
            post_id, "failed",
            error_message=str(e),
            increment_attempts=True,
            retry_after_seconds=retry_delay,
        )
        raise Retry(defer=retry_delay)

    except PermanentError as e:
        logger.error(f"[Redis] Permanent error on {post_id}: {e}")
        db.update_post_status(
            post_id, "failed",
            error_message=f"Permanent: {e}",
            increment_attempts=True,
        )
        return {"post_id": post_id, "result": "permanent_error"}

    except Exception as e:
        # Unknown errors — treat as transient
        if attempt >= Config.QUEUE_MAX_ATTEMPTS:
            logger.error(f"[Redis] Unknown error, max attempts for {post_id}: {e}", exc_info=True)
            db.update_post_status(
                post_id, "failed",
                error_message=f"Unknown error (max attempts): {e}",
                increment_attempts=True,
            )
            return {"post_id": post_id, "result": "permanently_failed"}

        retry_delay = _get_retry_delay(attempt)
        logger.warning(f"[Redis] Unknown error on {post_id} (attempt {attempt}): {e}")
        db.update_post_status(
            post_id, "failed",
            error_message=f"Unknown error: {e}",
            increment_attempts=True,
            retry_after_seconds=retry_delay,
        )
        raise Retry(defer=retry_delay)


async def store_event(ctx: dict, event_data: Dict[str, Any], media_urls: List[str], post_id: str):
    """
    Upload flyer images to R2 and store event in PostgreSQL.
    """
    from app.storage import upload_flyer_to_r2

    event = Event(**event_data)
    logger.info(f"[Redis] Storing event '{event.title}' ({event.id})")

    # Upload to R2
    r2_urls = []
    for img_url in media_urls:
        try:
            r2_url = upload_flyer_to_r2(img_url, event.id)
            r2_urls.append(r2_url)
        except Exception as e:
            logger.warning(f"[Redis] R2 upload failed for {img_url}: {e}")
            r2_urls.append(img_url)  # Fallback to original URL

    if r2_urls:
        event.image_urls = r2_urls

    add_event(event)
    logger.info(f"[Redis] Event stored: {event.title} ({len(r2_urls)} images)")

    return {"event_id": event.id, "title": event.title, "r2_uploads": len(r2_urls)}


def _get_retry_delay(attempt: int) -> int:
    """Get retry delay for the given attempt number (1-indexed from arq)."""
    idx = min(attempt - 1, len(Config.RETRY_DELAYS) - 1)
    return Config.RETRY_DELAYS[idx]
