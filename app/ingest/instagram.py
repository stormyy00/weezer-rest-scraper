import instaloader
from datetime import datetime, timedelta
from typing import List, Optional
import logging
import random
import time

from app.memory import RawPost, add_raw_post
from app.config import Config
from app.exceptions import InstagramRateLimitError
from app.jobs.context import record_item, bump
from app import db

logger = logging.getLogger(__name__)

_RATE_LIMIT_HINTS = ("wait a few minutes", "please wait", "too many requests", "429")


class FailFastRateController(instaloader.RateController):
    """
    Instaloader's default 429 handling sleeps inside the request (often for many
    minutes), which freezes the run and can't be cancelled. Raise instead so the
    caller can pause the job and resume from the same handle later.
    """

    def handle_429(self, query_type: str) -> None:
        raise instaloader.exceptions.TooManyRequestsException(
            f"429 Too Many Requests ({query_type})"
        )


def is_rate_limit_error(err: Exception) -> bool:
    """True for Instagram throttling: 429, or the 401 'Please wait a few minutes' response."""
    if isinstance(err, instaloader.exceptions.TooManyRequestsException):
        return True
    if isinstance(err, instaloader.exceptions.ConnectionException):
        msg = str(err).lower()
        return any(hint in msg for hint in _RATE_LIMIT_HINTS) or (
            "401" in msg and "unauthorized" in msg
        )
    return False


def handle_delay() -> float:
    """Randomized pause between handles (base to 2x base) so requests don't look scripted."""
    base = Config.INSTAGRAM_HANDLE_DELAY
    return random.uniform(base, base * 2)


class InstagramIngester:
    """Fetch posts from Instagram using Instaloader"""

    def __init__(self):
        self.loader = instaloader.Instaloader(
            download_pictures=False,  # We'll handle images separately
            download_videos=False,
            download_video_thumbnails=False,
            download_geotags=False,
            download_comments=False,
            save_metadata=False,
            compress_json=False,
            max_connection_attempts=Config.INSTAGRAM_MAX_CONNECTION_ATTEMPTS,
            rate_controller=lambda ctx: FailFastRateController(ctx),
        )
        # Note: Instaloader works without login but is rate-limited
        # For production, consider adding login capability

    def fetch_posts_from_handle(
        self, handle: str, max_posts: int = 3, days_back: int = 7
    ) -> List[RawPost]:
        """
        Fetch recent posts from a single Instagram handle

        Args:
            handle: Instagram username (without @)
            max_posts: Maximum number of posts to fetch
            days_back: Only fetch posts from last N days

        Returns:
            List of RawPost objects
        """
        posts = []
        cutoff_date = datetime.now() - timedelta(days=days_back)

        try:
            profile = instaloader.Profile.from_username(self.loader.context, handle)

            posts_collected = 0
            for post in profile.get_posts():
                # Skip pinned posts ONLY if they're older than the cutoff date
                # This ensures we don't skip recent pinned posts, but also don't
                # let old pinned posts take up slots
                if hasattr(post, 'is_pinned') and post.is_pinned:
                    if post.date < cutoff_date:
                        logger.debug(f"Skipping old pinned post {post.shortcode} from @{handle} (posted {post.date.date()})")
                        continue
                    else:
                        logger.debug(f"Including recent pinned post {post.shortcode} from @{handle} (posted {post.date.date()})")

                # Check if we've collected enough posts
                if posts_collected >= max_posts:
                    break

                # Skip posts older than cutoff
                if post.date < cutoff_date:
                    break

                # Extract media URLs
                media_urls = []
                if post.typename == "GraphImage":
                    media_urls = [post.url]
                elif post.typename == "GraphSidecar":
                    # Multiple images
                    media_urls = [node.display_url for node in post.get_sidecar_nodes()]
                elif post.typename == "GraphVideo":
                    # For videos, use thumbnail
                    media_urls = [post.url]

                # Extract coauthors (for collaboration posts)
                handles = [handle]  # Primary handle first
                coauthors = []
                if hasattr(post, 'coauthors') and post.coauthors:
                    coauthors = [coauthor.username for coauthor in post.coauthors]
                    handles.extend(coauthors)
                    logger.info(f"Collaboration post detected: {handle} + {', '.join(coauthors)}")

                # Construct post URL
                post_url = f"https://instagram.com/p/{post.shortcode}"

                # Create RawPost
                raw_post = RawPost(
                    id=f"ig_{handle}_{post.shortcode}",
                    platform="instagram",
                    handle=handles,  # Array of handles (primary + coauthors)
                    caption=post.caption or "",
                    media_urls=media_urls,
                    posted_at=post.date,
                    raw={
                        "shortcode": post.shortcode,
                        "likes": post.likes,
                        "typename": post.typename,
                        "is_video": post.is_video,
                        "url": post.url,
                        "post_url": post_url,
                        "coauthors": coauthors,  # Store coauthor handles
                    },
                )

                posts.append(raw_post)
                posts_collected += 1
                logger.info(f"Fetched post {post.shortcode} from @{handle}")

            logger.info(f"Fetched {len(posts)} posts from @{handle}")

        except instaloader.exceptions.ProfileNotExistsException:
            logger.error(f"Instagram profile @{handle} does not exist")
            record_item("organization", "failed", label=f"@{handle}", detail="Instagram profile does not exist")
            bump("handles_failed")
        except instaloader.exceptions.ConnectionException as e:
            if is_rate_limit_error(e):
                logger.warning(f"Instagram rate limit detected for @{handle}: {e}")
                raise InstagramRateLimitError(handle, str(e)) from e
            logger.error(f"Connection error fetching @{handle}: {e}")
            record_item("organization", "failed", label=f"@{handle}", detail=f"Connection error: {e}")
            bump("handles_failed")
        except Exception as e:
            logger.error(f"Unexpected error fetching @{handle}: {e}")
            record_item("organization", "failed", label=f"@{handle}", detail=str(e))
            bump("handles_failed")

        return posts

    def fetch_all_configured_handles(self, start_from_org: str = None) -> int:
        """
        Fetch posts from all approved organization handles and store in database

        Includes rate limit detection and backoff to avoid Instagram blocking

        Args:
            start_from_org: Organization name to resume from (skips orgs alphabetically before this)

        Returns:
            Number of posts fetched
        """
        total_fetched = 0
        rate_limited_count = 0
        skipped_count = 0

        # Get all approved organizations (ordered by name)
        all_orgs = db.get_all_organizations(status=1)

        if not all_orgs:
            logger.warning("No approved organizations found")
            return total_fetched

        # If start_from_org specified, find the starting index
        start_idx = 0
        if start_from_org:
            for idx, org in enumerate(all_orgs):
                if org["name"].lower() == start_from_org.lower():
                    start_idx = idx
                    logger.info(f"Resuming from organization: {org['name']} (position {start_idx + 1}/{len(all_orgs)})")
                    break
            else:
                logger.warning(f"Organization '{start_from_org}' not found, starting from beginning")
                start_idx = 0

            if start_idx > 0:
                skipped_count = start_idx
                logger.info(f"Skipping first {skipped_count} organizations")

        for idx in range(start_idx, len(all_orgs)):
            org = all_orgs[idx]
            handle = org["instagram_handle"]
            org_name = org["name"]

            if not handle:
                logger.warning(f"Organization '{org_name}' has no Instagram handle, skipping")
                continue

            logger.info(f"Fetching posts from @{handle} [{org_name}] ({idx + 1}/{len(all_orgs)})...")

            # Randomized delay between handles to avoid rate limiting (skip for first in batch)
            if idx > start_idx:
                time.sleep(handle_delay())

            try:
                posts = self.fetch_posts_from_handle(
                    handle,
                    max_posts=Config.MAX_POSTS_PER_HANDLE,
                    days_back=Config.DAYS_BACK,
                )
                for post in posts:
                    add_raw_post(post)
                    total_fetched += 1

            except InstagramRateLimitError:
                rate_limited_count += 1
                logger.warning(
                    f"Instagram rate limit hit at organization '{org_name}'. "
                    f"Fetched {total_fetched} posts before stopping. "
                    f"To resume, use start_from_org='{org_name}' (this org was not fetched), "
                    f"or start an Instagram job from the admin panel, which resumes on its own."
                )
                break
            except Exception as e:
                logger.error(f"Error fetching @{handle}: {e}")
                continue

        if rate_limited_count > 0:
            logger.warning(
                f"Instagram ingestion stopped early due to rate limiting. "
                f"Fetched {total_fetched} posts from {idx - start_idx}/{len(all_orgs) - start_idx} handles. "
                f"Run again in 15-30 minutes with the start_from_org parameter shown above."
            )
        else:
            logger.info(f"Total posts fetched: {total_fetched} from {len(all_orgs) - start_idx} handles (skipped {skipped_count})")

        return total_fetched


def ingest_instagram_posts(start_from_org: str = None) -> int:
    """
    Main entry point for Instagram ingestion

    Args:
        start_from_org: Organization name to resume from (optional)

    Returns:
        Number of posts fetched
    """
    ingester = InstagramIngester()
    return ingester.fetch_all_configured_handles(start_from_org=start_from_org)
