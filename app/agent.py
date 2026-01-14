import logging
from typing import Dict
from datetime import datetime

from app.ingest.instagram import ingest_instagram_posts
from app.extract.ocr import extract_ocr_text
from app.extract.vision import interpret_flyer_images
from app.extract.event_extractor import extract_event_from_post
from app.dedupe import check_duplicate
from app.memory import (
    get_all_raw_posts,
    add_event,
    get_stats,
    get_all_events,
    get_all_organizations,
    update_organization_stats
)

logger = logging.getLogger(__name__)

def execute_full_pipeline() -> Dict:
    """
    Execute the complete agent pipeline

    Pipeline steps:
    1. Ingest Instagram posts
    2. For each post:
       a. Extract OCR text from images
       b. Get vision interpretation of images
       c. Extract structured event with LLM
       d. Check for duplicates
       e. Store event if not duplicate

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
        "events_stored": 0,
        "duplicates_found": 0,
        "errors": 0
    }

    try:
        # STEP 1: Ingest Instagram posts
        logger.info("Step 1: Ingesting Instagram posts...")
        posts_fetched = ingest_instagram_posts()
        stats["posts_fetched"] = posts_fetched
        logger.info(f"Fetched {posts_fetched} posts")

        # STEP 2: Process each post
        raw_posts = get_all_raw_posts()
        logger.info(f"Step 2: Processing {len(raw_posts)} posts...")

        for post in raw_posts:
            try:
                stats["posts_processed"] += 1
                post_id = post["id"]

                logger.info(f"Processing post {post_id}...")

                # Skip if no images
                if not post.get("media_urls"):
                    logger.warning(f"No images in post {post_id}, skipping")
                    continue

                # Step 2a: OCR extraction
                logger.info(f"  - Running OCR on {len(post['media_urls'])} images")
                ocr_texts = extract_ocr_text(post["media_urls"])

                # Step 2b: Vision interpretation
                logger.info(f"  - Running vision interpretation")
                vision_results = interpret_flyer_images(post["media_urls"])

                # Step 2c: Event extraction
                logger.info(f"  - Extracting event data with LLM")
                event = extract_event_from_post(post, ocr_texts, vision_results)

                if event is None:
                    logger.warning(f"Failed to extract event from {post_id}")
                    continue

                stats["events_extracted"] += 1

                # Step 2d: Deduplication check
                is_duplicate, matching_id = check_duplicate(event)

                if is_duplicate:
                    logger.info(f"  - Event is duplicate of {matching_id}, skipping")
                    stats["duplicates_found"] += 1
                    continue

                # Step 2e: Store event
                add_event(event)
                stats["events_stored"] += 1
                logger.info(f"  - Event stored: {event.title}")

            except Exception as e:
                logger.error(f"Error processing post {post.get('id', 'unknown')}: {e}")
                stats["errors"] += 1
                continue

        # NEW: Update organization statistics after pipeline runs
        logger.info("Updating organization statistics...")
        update_organization_statistics()

        # Final stats
        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()

        stats["end_time"] = end_time.isoformat()
        stats["duration_seconds"] = duration
        stats["memory_stats"] = get_stats()

        logger.info("=" * 60)
        logger.info("PIPELINE COMPLETE")
        logger.info(f"Duration: {duration:.2f}s")
        logger.info(f"Posts processed: {stats['posts_processed']}/{stats['posts_fetched']}")
        logger.info(f"Events extracted: {stats['events_extracted']}")
        logger.info(f"Events stored: {stats['events_stored']}")
        logger.info(f"Duplicates: {stats['duplicates_found']}")
        logger.info(f"Errors: {stats['errors']}")
        logger.info("=" * 60)

        return stats

    except Exception as e:
        logger.error(f"Pipeline failed: {e}", exc_info=True)
        stats["error"] = str(e)
        stats["end_time"] = datetime.now().isoformat()
        return stats


def update_organization_statistics():
    """Update organization stats based on current RAW_POSTS and EVENTS"""
    from collections import defaultdict

    logger.info("Updating organization statistics...")

    # Count posts per handle
    posts_by_handle = defaultdict(int)
    last_post_times = {}

    for post in get_all_raw_posts():
        handle = post['handle']
        posts_by_handle[handle] += 1

        # Track most recent post time
        post_time = post.get('posted_at')
        if post_time:
            if handle not in last_post_times or post_time > last_post_times[handle]:
                last_post_times[handle] = post_time

    # Count events per club (club field = Instagram handle)
    events_by_handle = defaultdict(int)
    for event in get_all_events():
        handle = event['club']
        events_by_handle[handle] += 1

    # Update organization stats
    for org in get_all_organizations():
        handle = org['instagram_handle']
        total_posts = posts_by_handle.get(handle, 0)
        total_events = events_by_handle.get(handle, 0)
        last_post_at = last_post_times.get(handle)

        update_organization_stats(
            handle=handle,
            total_posts=total_posts,
            total_events=total_events,
            last_post_at=last_post_at
        )

    logger.info(f"Updated stats for {len(get_all_organizations())} organizations")
