import instaloader
from datetime import datetime, timedelta
from typing import List
import logging
import time

from app.memory import RawPost, add_raw_post
from app.config import Config
from app import db

logger = logging.getLogger(__name__)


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
        except instaloader.exceptions.ConnectionException as e:
            error_msg = str(e)
            # Check if this is an Instagram rate limit (401 with "wait a few minutes")
            if "401" in error_msg and ("wait a few minutes" in error_msg.lower() or "unauthorized" in error_msg.lower()):
                logger.warning(f"Instagram rate limit detected for @{handle}")
                # Re-raise so the caller can detect and stop processing
                raise
            else:
                logger.error(f"Connection error fetching @{handle}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error fetching @{handle}: {e}")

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

            # Add delay between handles to avoid rate limiting (skip delay for first in batch)
            if idx > start_idx:
                delay = Config.INSTAGRAM_HANDLE_DELAY
                logger.debug(f"Waiting {delay}s before fetching next handle...")
                time.sleep(delay)

            try:
                posts = self.fetch_posts_from_handle(
                    handle,
                    max_posts=Config.MAX_POSTS_PER_HANDLE,
                    days_back=Config.DAYS_BACK,
                )

                # Check if we got an empty result (might be rate limited)
                if not posts:
                    # Check if this handle should have posts
                    logger.debug(f"No posts fetched for @{handle} (could be rate limited or no recent posts)")

                for post in posts:
                    add_raw_post(post)
                    total_fetched += 1

            except instaloader.exceptions.ConnectionException as e:
                error_msg = str(e)
                # Detect Instagram rate limiting
                if "401" in error_msg and "wait a few minutes" in error_msg.lower():
                    rate_limited_count += 1
                    next_org = all_orgs[idx + 1] if idx + 1 < len(all_orgs) else None
                    next_org_name = next_org["name"] if next_org else "end of list"

                    logger.warning(
                        f"Instagram rate limit hit at organization '{org_name}'. "
                        f"Successfully fetched {total_fetched} posts from {idx - start_idx + 1} handles. "
                        f"Skipping remaining {len(all_orgs) - idx - 1} organizations."
                    )
                    logger.warning(
                        f"To resume from where you left off, use: start_from_org='{next_org_name}'"
                    )
                    # Stop processing remaining handles to avoid further rate limiting
                    break
                else:
                    logger.error(f"Connection error for @{handle}: {e}")
                    continue
            except Exception as e:
                logger.error(f"Error fetching @{handle}: {e}")
                continue

        if rate_limited_count > 0:
            logger.warning(
                f"Instagram ingestion stopped early due to rate limiting. "
                f"Fetched {total_fetched} posts from {idx - start_idx + 1}/{len(all_orgs) - start_idx} handles. "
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
