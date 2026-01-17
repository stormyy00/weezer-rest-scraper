import logging
from typing import Dict
from datetime import datetime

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
        "non_events_skipped": 0,
        "events_stored": 0,
        "duplicates_found": 0,
        "errors": 0,
        "handles_processed": set(),  # Track which handles had posts processed
    }

    try:
        # STEP 1: Ingest Instagram posts
        logger.info("Step 1: Ingesting Instagram posts...")
        posts_fetched = ingest_instagram_posts()
        stats["posts_fetched"] = posts_fetched
        logger.info(f"Fetched {posts_fetched} posts")

        # STEP 2: Process each post (only unprocessed ones)
        from app.db import get_unprocessed_raw_posts
        raw_posts = get_unprocessed_raw_posts(limit=100)  # Process up to 100 unprocessed posts

        if not raw_posts:
            logger.info("No unprocessed posts found - all posts have been analyzed")
        else:
            logger.info(f"Step 2: Processing {len(raw_posts)} unprocessed posts...")

        for post in raw_posts:
            try:
                stats["posts_processed"] += 1
                post_id = post["id"]
                post_handle = post.get("handle")

                # Track which handles had posts processed for stats updates
                if post_handle:
                    stats["handles_processed"].add(post_handle)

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

                # Step 2c: Event extraction (without R2 upload yet)
                logger.info(f"  - Extracting event data with LLM")
                event = extract_event_from_post(post, ocr_texts, vision_results, upload_to_r2=False)

                if event is None:
                    logger.info(f"Post {post_id} is not an event or extraction failed")
                    # Mark as non-event in database
                    db.update_raw_post_is_event(post_id, is_event=False)
                    stats["non_events_skipped"] += 1
                    continue

                # Mark as event in database
                db.update_raw_post_is_event(post_id, is_event=True)
                stats["events_extracted"] += 1

                # Step 2d: Deduplication check
                is_duplicate, matching_id = check_duplicate(event)

                if is_duplicate:
                    logger.info(f"  - Event is duplicate of {matching_id}, skipping")
                    stats["duplicates_found"] += 1
                    continue

                # Step 2e: Upload images to R2 (only for non-duplicates)
                logger.info(f"  - Uploading flyer images to R2")
                from app.storage import upload_flyer_to_r2
                r2_image_urls = []
                for img_url in post.get("media_urls", []):
                    try:
                        r2_url = upload_flyer_to_r2(img_url, event.id)
                        r2_image_urls.append(r2_url)
                    except Exception as e:
                        logger.warning(f"Failed to upload {img_url} to R2: {e}")
                        r2_image_urls.append(img_url)  # Fallback to Instagram URL

                # Update event with R2 URLs
                if r2_image_urls:
                    event.image_urls = r2_image_urls

                # Step 2f: Store event
                add_event(event)
                stats["events_stored"] += 1
                logger.info(f"  - Event stored: {event.title}")

            except Exception as e:
                logger.error(f"Error processing post {post.get('id', 'unknown')}: {e}")
                stats["errors"] += 1
                continue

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
            f"Posts processed: {stats['posts_processed']}/{stats['posts_fetched']}"
        )
        logger.info(f"Events extracted: {stats['events_extracted']}")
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
