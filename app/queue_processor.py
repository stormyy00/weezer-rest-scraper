"""
Queue-based post processor with rate limiting and retry logic
"""
import logging
import time
from typing import Dict, Any, Optional, List
from datetime import datetime

from app.config import Config
from app import db
from app.extract.ocr import extract_ocr_text
# from app.extract.vision import interpret_flyer_images
from app.extract.event_extractor import extract_event_from_post, EventExtractor
from app.dedupe import check_duplicate
from app.memory import add_event
from app.exceptions import RateLimitError, TransientError, PermanentError

logger = logging.getLogger(__name__)


class QueueProcessor:
    """Process posts from queue with status tracking and retry logic"""

    def __init__(self):
        self.max_attempts = Config.QUEUE_MAX_ATTEMPTS
        self.retry_delays = Config.RETRY_DELAYS

    def process_queue(self, batch_size: Optional[int] = None) -> Dict[str, Any]:
        """
        Process pending posts in batches with rate limiting

        Args:
            batch_size: Number of posts to process (default: Config.QUEUE_BATCH_SIZE)

        Returns:
            Dict with processing statistics
        """
        if batch_size is None:
            batch_size = Config.QUEUE_BATCH_SIZE

        logger.info(f"Processing queue with batch size {batch_size}")

        stats = {
            "processed": 0,
            "completed": 0,
            "failed": 0,
            "rate_limited": 0,
            "errors": [],
            "processed_handles": set(),  # Track handles processed in this batch
            "events_extracted": 0,  # Number of actual events found
            "non_events": 0,  # Number of posts that aren't events
            "duplicates": 0,  # Number of duplicate events found
        }

        # Get pending posts
        pending_posts = db.get_unprocessed_raw_posts(limit=batch_size)

        if not pending_posts:
            logger.info("No pending posts to process")
            return stats

        logger.info(f"Found {len(pending_posts)} pending posts to process")

        # Check if batch extraction is enabled
        if Config.ENABLE_BATCH_EXTRACTION:
            logger.info("Batch extraction is ENABLED")
            # Process in batches of BATCH_EXTRACTION_SIZE (default 5)
            batch_extraction_size = Config.BATCH_EXTRACTION_SIZE

            for i in range(0, len(pending_posts), batch_extraction_size):
                batch = pending_posts[i:i+batch_extraction_size]

                # Track handles for this batch
                for post in batch:
                    stats["processed"] += 1
                    if post.get("handle"):
                        handles = post["handle"]
                        if isinstance(handles, list):
                            stats["processed_handles"].update(handles)
                        else:
                            stats["processed_handles"].add(handles)

                # Process batch
                try:
                    success_flags = self.process_batch_posts(batch, stats=stats)

                    for success in success_flags:
                        if success:
                            stats["completed"] += 1
                        else:
                            stats["failed"] += 1

                except Exception as e:
                    logger.error(f"Unexpected error processing batch: {e}")
                    stats["errors"].append(str(e))
                    stats["failed"] += len(batch)
        else:
            logger.info("Batch extraction is DISABLED, using single post processing")
            # Original single post processing
            for post in pending_posts:
                try:
                    stats["processed"] += 1
                    post_id = post["id"]

                    # Track which handle(s) this post belongs to
                    if post.get("handle"):
                        handles = post["handle"]
                        if isinstance(handles, list):
                            stats["processed_handles"].update(handles)
                        else:
                            # Backward compatibility: handle as string
                            stats["processed_handles"].add(handles)

                    # Process the post (pass stats to track events vs non-events)
                    success = self.process_single_post(post, stats=stats)

                    if success:
                        stats["completed"] += 1
                    else:
                        stats["failed"] += 1

                except Exception as e:
                    logger.error(f"Unexpected error processing post {post.get('id', 'unknown')}: {e}")
                    stats["errors"].append(str(e))
                    stats["failed"] += 1

        logger.info(
            f"Queue processing complete: {stats['completed']} completed, "
            f"{stats['failed']} failed, {stats['rate_limited']} rate-limited"
        )

        # Convert set to list for JSON serialization
        stats["processed_handles"] = list(stats["processed_handles"])

        return stats

    def process_batch_posts(
        self,
        posts: List[Dict[str, Any]],
        stats: Optional[Dict[str, Any]] = None
    ) -> List[bool]:
        """
        Process batch of up to 5 posts with single LLM call

        Args:
            posts: List of raw post dictionaries from database
            stats: Optional stats dict for tracking

        Returns:
            List of success booleans (same length as input)
        """
        batch_size = len(posts)
        logger.info(f"Processing batch of {batch_size} posts")

        # Mark all as processing
        for post in posts:
            db.update_post_status(post["id"], "processing")

        try:
            # Step 1: Batch OCR extraction
            logger.info(f"  - Running OCR on batch ({sum(len(p.get('media_urls', [])) for p in posts)} total images)")
            ocr_results_batch = []
            for post in posts:
                if not post.get("media_urls"):
                    ocr_results_batch.append({})
                else:
                    try:
                        ocr_texts = extract_ocr_text(post["media_urls"])
                        ocr_results_batch.append(ocr_texts)
                    except Exception as e:
                        logger.error(f"OCR extraction failed for {post['id']}: {e}")
                        ocr_results_batch.append({})

            # Step 2: Prepare vision results (empty for now)
            vision_results_batch = [[] for _ in posts]

            # Step 3: Batch event extraction
            logger.info(f"  - Extracting events with batched LLM call")

            # Format posts_data for batch extractor
            posts_data = []
            for post in posts:
                handles = post.get("handle")
                if isinstance(handles, str):
                    handles = [handles]
                elif not isinstance(handles, list):
                    handles = []

                posted_at_raw = post.get("posted_at")
                if isinstance(posted_at_raw, datetime):
                    posted_at = posted_at_raw
                elif isinstance(posted_at_raw, str):
                    posted_at = datetime.fromisoformat(posted_at_raw)
                else:
                    posted_at = datetime.fromisoformat(str(posted_at_raw))

                posts_data.append({
                    "post_id": post["id"],
                    "organization_handles": handles,
                    "caption": post.get("caption", ""),
                    "posted_at": posted_at,
                    "post_url": post["raw"]["post_url"],
                    "image_urls": post.get("media_urls", []),
                })

            # Call batch extractor
            extractor = EventExtractor()
            try:
                events, evidence_list = extractor.extract_events_batch(
                    posts_data=posts_data,
                    ocr_results_batch=ocr_results_batch,
                    vision_results_batch=vision_results_batch
                )
            except RateLimitError as e:
                # If batch extraction hit rate limit, mark ALL posts as rate_limited
                logger.warning(f"Batch LLM call rate limited: {e}")
                for post in posts:
                    retry_delay = self._calculate_retry_delay(post.get("attempts", 0))
                    db.update_post_status(
                        post["id"],
                        "rate_limited",
                        error_message=str(e),
                        increment_attempts=True,
                        retry_after_seconds=retry_delay
                    )
                if stats:
                    stats["rate_limited"] += batch_size
                return [False] * batch_size
            except Exception as e:
                # If batch extraction completely failed, mark all as failed
                logger.error(f"Batch extraction failed: {e}")
                for post in posts:
                    retry_delay = self._calculate_retry_delay(post.get("attempts", 0))
                    db.update_post_status(
                        post["id"],
                        "failed",
                        error_message=f"Batch extraction failed: {e}",
                        increment_attempts=True,
                        retry_after_seconds=retry_delay
                    )
                return [False] * batch_size

            # Step 4: Process each result individually
            success_flags = []
            for post, event, evidence, ocr_texts in zip(posts, events, evidence_list, ocr_results_batch):
                post_id = post["id"]

                try:
                    # Handle no images
                    if not post.get("media_urls"):
                        db.update_post_status(post_id, "completed", error_message="No images")
                        db.update_raw_post_is_event(post_id, is_event=False)
                        if stats:
                            stats["non_events"] += 1
                        success_flags.append(True)
                        continue

                    # Handle non-event
                    if event is None:
                        logger.info(f"Post {post_id} is not an event")
                        db.update_raw_post_is_event(post_id, is_event=False, evidence=evidence)
                        db.update_post_status(post_id, "completed")
                        if stats:
                            stats["non_events"] += 1
                        success_flags.append(True)
                        continue

                    # Mark as event
                    db.update_raw_post_is_event(post_id, is_event=True, evidence=evidence)
                    if stats:
                        stats["events_extracted"] += 1

                    # Deduplication
                    is_duplicate, matching_id = check_duplicate(event)
                    if is_duplicate:
                        logger.info(f"  - Event is duplicate of {matching_id}")
                        db.update_post_status(post_id, "completed", error_message=f"Duplicate of {matching_id}")
                        if stats:
                            stats["duplicates"] += 1
                        success_flags.append(True)
                        continue

                    # Upload to R2
                    logger.info(f"  - Uploading flyer images for {post_id}")
                    from app.storage import upload_flyer_to_r2
                    r2_image_urls = []
                    for img_url in post.get("media_urls", []):
                        try:
                            r2_url = upload_flyer_to_r2(img_url, event.id)
                            r2_image_urls.append(r2_url)
                        except Exception as e:
                            logger.warning(f"Failed to upload {img_url}: {e}")
                            r2_image_urls.append(img_url)

                    if r2_image_urls:
                        event.image_urls = r2_image_urls

                    # Store event
                    add_event(event)
                    logger.info(f"  - Event stored: {event.title}")
                    db.update_post_status(post_id, "completed")
                    success_flags.append(True)

                except Exception as e:
                    logger.error(f"Failed to process individual result for {post_id}: {e}")
                    # Mark this specific post as failed
                    retry_delay = self._calculate_retry_delay(post.get("attempts", 0))
                    db.update_post_status(
                        post_id,
                        "failed",
                        error_message=str(e),
                        increment_attempts=True,
                        retry_after_seconds=retry_delay
                    )
                    success_flags.append(False)

            return success_flags

        except Exception as e:
            # Unexpected error at batch level
            logger.error(f"Unexpected batch processing error: {e}")
            for post in posts:
                retry_delay = self._calculate_retry_delay(post.get("attempts", 0))
                db.update_post_status(
                    post["id"],
                    "failed",
                    error_message=f"Batch processing error: {e}",
                    increment_attempts=True,
                    retry_after_seconds=retry_delay
                )
            return [False] * batch_size

    def process_single_post(self, post: Dict[str, Any], stats: Optional[Dict[str, Any]] = None) -> bool:
        """
        Process a single post through the full pipeline

        Args:
            post: Raw post dictionary from database

        Returns:
            True if successfully processed, False otherwise
        """
        post_id = post["id"]
        logger.info(f"Processing post {post_id}")

        # Mark as processing
        db.update_post_status(post_id, "processing")

        try:
            # Skip if no images
            if not post.get("media_urls"):
                logger.warning(f"No images in post {post_id}, marking as completed")
                db.update_post_status(post_id, "completed", error_message="No images to process")
                db.update_raw_post_is_event(post_id, is_event=False)
                return True

            # Step 1: OCR extraction
            logger.info(f"  - Running OCR on {len(post['media_urls'])} images")
            try:
                ocr_texts = extract_ocr_text(post["media_urls"])
            except Exception as e:
                logger.error(f"OCR extraction failed for {post_id}: {e}")
                raise TransientError(f"OCR extraction failed: {e}")

            vision_results = {}
            # Step 2: Vision interpretation
            # logger.info(f"  - Running vision interpretation")
            # try:
            #     vision_results = interpret_flyer_images(post["media_urls"])
            # except RateLimitError as e:
            #     logger.warning(f"Vision API rate limited for {post_id}: {e}")
            #     # Mark as rate limited and set retry delay
            #     retry_delay = self._calculate_retry_delay(post.get("attempts", 0))
            #     db.update_post_status(
            #         post_id,
            #         "rate_limited",
            #         error_message=str(e),
            #         increment_attempts=True,
            #         retry_after_seconds=retry_delay
            #     )
            #     return False
            # except Exception as e:
            #     logger.error(f"Vision interpretation failed for {post_id}: {e}")
            #     raise TransientError(f"Vision interpretation failed: {e}")

            # Step 3: Event extraction
            logger.info(f"  - Extracting event data with LLM")
            try:
                event, evidence = extract_event_from_post(post, ocr_texts, vision_results, upload_to_r2=False)
            except RateLimitError as e:
                logger.warning(f"LLM API rate limited for {post_id}: {e}")
                # Mark as rate limited and set retry delay
                retry_delay = self._calculate_retry_delay(post.get("attempts", 0))
                db.update_post_status(
                    post_id,
                    "rate_limited",
                    error_message=str(e),
                    increment_attempts=True,
                    retry_after_seconds=retry_delay
                )
                return False
            except Exception as e:
                logger.error(f"Event extraction failed for {post_id}: {e}")
                raise TransientError(f"Event extraction failed: {e}")

            # Check if post is an event
            if event is None:
                logger.info(f"Post {post_id} is not an event or extraction failed")
                db.update_raw_post_is_event(post_id, is_event=False, evidence=evidence)
                db.update_post_status(post_id, "completed")
                if stats:
                    stats["non_events"] += 1
                return True

            # Mark as event in database
            db.update_raw_post_is_event(post_id, is_event=True, evidence=evidence)
            if stats:
                stats["events_extracted"] += 1

            # Step 4: Deduplication check
            is_duplicate, matching_id = check_duplicate(event)

            if is_duplicate:
                logger.info(f"  - Event is duplicate of {matching_id}, skipping")
                db.update_post_status(post_id, "completed", error_message=f"Duplicate of {matching_id}")
                if stats:
                    stats["duplicates"] += 1
                return True

            # Step 5: Upload images to R2 (only for non-duplicates)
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

            # Step 6: Store event
            add_event(event)
            logger.info(f"  - Event stored: {event.title}")

            # Mark as completed
            db.update_post_status(post_id, "completed")
            return True

        except RateLimitError as e:
            # Already handled above, but catch here just in case
            logger.warning(f"Rate limit error for {post_id}: {e}")
            retry_delay = self._calculate_retry_delay(post.get("attempts", 0))
            db.update_post_status(
                post_id,
                "rate_limited",
                error_message=str(e),
                increment_attempts=True,
                retry_after_seconds=retry_delay
            )
            return False

        except PermanentError as e:
            # Permanent error - don't retry
            logger.error(f"Permanent error processing {post_id}: {e}")
            db.update_post_status(
                post_id,
                "failed",
                error_message=f"Permanent error: {e}",
                increment_attempts=True
            )
            return False

        except TransientError as e:
            # Transient error - retry with backoff
            attempt_num = post.get("attempts", 0)
            if attempt_num >= self.max_attempts - 1:
                logger.error(f"Max attempts reached for {post_id}, marking as failed")
                db.update_post_status(
                    post_id,
                    "failed",
                    error_message=f"Max attempts exceeded: {e}",
                    increment_attempts=True
                )
                return False
            else:
                logger.warning(f"Transient error for {post_id} (attempt {attempt_num + 1}): {e}")
                retry_delay = self._calculate_retry_delay(attempt_num)
                db.update_post_status(
                    post_id,
                    "failed",
                    error_message=str(e),
                    increment_attempts=True,
                    retry_after_seconds=retry_delay
                )
                return False

        except Exception as e:
            # Unknown error - treat as transient and retry
            logger.error(f"Unknown error processing {post_id}: {e}", exc_info=True)
            attempt_num = post.get("attempts", 0)
            if attempt_num >= self.max_attempts - 1:
                logger.error(f"Max attempts reached for {post_id}, marking as failed")
                db.update_post_status(
                    post_id,
                    "failed",
                    error_message=f"Unknown error (max attempts): {e}",
                    increment_attempts=True
                )
                return False
            else:
                retry_delay = self._calculate_retry_delay(attempt_num)
                db.update_post_status(
                    post_id,
                    "failed",
                    error_message=f"Unknown error: {e}",
                    increment_attempts=True,
                    retry_after_seconds=retry_delay
                )
                return False

    def retry_failed_posts(self) -> Dict[str, Any]:
        """
        Retry posts that failed but haven't exceeded max attempts

        Returns:
            Dict with retry statistics
        """
        logger.info("Retrying failed posts")

        stats = {
            "retried": 0,
            "completed": 0,
            "still_failed": 0,
            "processed_handles": set(),  # Track handles processed during retry
        }

        # Get eligible failed posts
        failed_posts = db.get_failed_posts_for_retry(
            max_attempts=self.max_attempts,
            limit=Config.QUEUE_BATCH_SIZE
        )

        if not failed_posts:
            logger.info("No failed posts eligible for retry")
            return stats

        logger.info(f"Found {len(failed_posts)} failed posts to retry")

        for post in failed_posts:
            try:
                stats["retried"] += 1
                post_id = post["id"]

                # Track which handle(s) this post belongs to
                if post.get("handle"):
                    handles = post["handle"]
                    if isinstance(handles, list):
                        stats["processed_handles"].update(handles)
                    else:
                        # Backward compatibility: handle as string
                        stats["processed_handles"].add(handles)

                # Reset status to pending and let queue processor handle it
                db.update_post_status(post_id, "pending")

                # Process the post
                success = self.process_single_post(post)

                if success:
                    stats["completed"] += 1
                else:
                    stats["still_failed"] += 1

            except Exception as e:
                logger.error(f"Error retrying post {post.get('id', 'unknown')}: {e}")
                stats["still_failed"] += 1

        logger.info(
            f"Retry complete: {stats['retried']} retried, "
            f"{stats['completed']} succeeded, {stats['still_failed']} still failed"
        )

        # Convert set to list for JSON serialization
        stats["processed_handles"] = list(stats["processed_handles"])

        return stats

    def process_all_pending(self, batch_size: Optional[int] = None) -> Dict[str, Any]:
        """
        Process ALL pending posts in the queue, in batches

        This keeps processing batches until no more pending posts remain.
        Useful for initial seeding or clearing backlog.

        Args:
            batch_size: Number of posts per batch (default: Config.QUEUE_BATCH_SIZE)

        Returns:
            Dict with aggregate statistics across all batches
        """
        if batch_size is None:
            batch_size = Config.QUEUE_BATCH_SIZE

        logger.info(f"Starting process_all_pending with batch size {batch_size}")

        aggregate_stats = {
            "batches_processed": 0,
            "total_processed": 0,
            "total_completed": 0,
            "total_failed": 0,
            "total_rate_limited": 0,
            "total_errors": [],
            "start_time": datetime.now().isoformat(),
        }

        batch_num = 0
        while True:
            batch_num += 1
            logger.info(f"Processing batch {batch_num}...")

            # Get count of pending posts
            pending_posts = db.get_unprocessed_raw_posts(limit=1)
            if not pending_posts:
                logger.info("No more pending posts in queue")
                break

            # Process this batch
            batch_stats = self.process_queue(batch_size=batch_size)

            # Aggregate stats
            aggregate_stats["batches_processed"] += 1
            aggregate_stats["total_processed"] += batch_stats.get("processed", 0)
            aggregate_stats["total_completed"] += batch_stats.get("completed", 0)
            aggregate_stats["total_failed"] += batch_stats.get("failed", 0)
            aggregate_stats["total_rate_limited"] += batch_stats.get("rate_limited", 0)
            aggregate_stats["total_errors"].extend(batch_stats.get("errors", []))

            logger.info(
                f"Batch {batch_num} complete: "
                f"{batch_stats.get('completed', 0)} completed, "
                f"{batch_stats.get('failed', 0)} failed"
            )

            # If we processed fewer posts than batch size, we're done
            if batch_stats.get("processed", 0) < batch_size:
                logger.info("Processed fewer posts than batch size, queue is empty")
                break

        aggregate_stats["end_time"] = datetime.now().isoformat()

        logger.info(
            f"process_all_pending complete: {aggregate_stats['batches_processed']} batches, "
            f"{aggregate_stats['total_processed']} total processed, "
            f"{aggregate_stats['total_completed']} completed"
        )

        return aggregate_stats

    def _calculate_retry_delay(self, attempt_num: int) -> int:
        """
        Calculate retry delay with exponential backoff

        Args:
            attempt_num: Current attempt number (0-indexed)

        Returns:
            Delay in seconds
        """
        if attempt_num < len(self.retry_delays):
            return self.retry_delays[attempt_num]
        else:
            # For attempts beyond configured delays, use last delay
            return self.retry_delays[-1]
