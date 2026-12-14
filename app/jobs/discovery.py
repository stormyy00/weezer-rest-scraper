"""
HighlanderLink organization discovery, as a plain function the job runner can
call from its thread (moved out of the /discover-orgs route so scheduled and
manual runs share one code path).
"""

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, Iterable, Optional

from app.jobs.context import record_item

logger = logging.getLogger(__name__)

ALLOWED_RESCRAPE = {"instagram", "profile_url"}


def _normalize_org_name(name: str) -> str:
    normalized = re.sub(r"[^\w\s]", "", name.lower())
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def validate_rescrape(rescrape_missing: Any) -> list:
    rescrape_missing = rescrape_missing or []
    if not isinstance(rescrape_missing, list):
        raise ValueError("rescrape_missing must be a list")
    invalid = [item for item in rescrape_missing if item not in ALLOWED_RESCRAPE]
    if invalid:
        raise ValueError(f"Invalid rescrape_missing values: {invalid}")
    return rescrape_missing


def run_discovery(
    rescrape_missing: Optional[Iterable[str]] = None,
    discover_new: bool = True,
) -> Dict[str, Any]:
    """
    Scrape HighlanderLink, save new orgs, and optionally backfill missing
    Instagram handles / profile URLs on existing orgs.

    Args:
        rescrape_missing: any of "instagram", "profile_url"
        discover_new: save orgs that are not in the database yet
    """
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

    rescrape_missing_set = set(validate_rescrape(list(rescrape_missing or [])))

    existing_profile_urls = set(get_existing_profile_urls())
    missing_instagram_orgs = []
    missing_profile_url_orgs = []
    rescrape_profile_urls = set()

    if "instagram" in rescrape_missing_set:
        missing_instagram_orgs = get_organizations_missing_instagram()
        rescrape_profile_urls = {
            org["profile_url"] for org in missing_instagram_orgs if org.get("profile_url")
        }

    if "profile_url" in rescrape_missing_set:
        missing_profile_url_orgs = get_organizations_missing_profile_url()

    skip_profile_urls = existing_profile_urls - rescrape_profile_urls

    # The scraper is async (Playwright); we are in the job thread, so give it its own loop.
    discovered = asyncio.run(discover_instagram_handles(skip_profile_urls=skip_profile_urls))

    missing_instagram_by_url = {
        org["profile_url"]: org for org in missing_instagram_orgs if org.get("profile_url")
    }
    missing_profile_url_by_name = {}
    for org in missing_profile_url_orgs:
        normalized_name = _normalize_org_name(org.get("name", ""))
        if normalized_name and normalized_name not in missing_profile_url_by_name:
            missing_profile_url_by_name[normalized_name] = org

    saved_count = 0
    saved_with_instagram = 0
    updated_count = 0

    for org_data in discovered:
        org_profile_url = org_data.profile_url

        if org_profile_url in existing_profile_urls:
            if org_profile_url in rescrape_profile_urls:
                existing_org = missing_instagram_by_url.get(org_profile_url)
                if existing_org and org_data.instagram_handle:
                    if update_organization_instagram_details(
                        existing_org["id"],
                        org_data.instagram_handle,
                        json.dumps(org_data.socials),
                        org_data.confidence,
                        1,
                    ):
                        updated_count += 1
                        logger.info("Updated Instagram handle for %s", existing_org["name"])
                        record_item(
                            "organization", "updated", existing_org["id"], existing_org["name"],
                            f"Instagram handle set to @{org_data.instagram_handle}",
                        )
            continue

        if missing_profile_url_by_name and org_profile_url:
            match = missing_profile_url_by_name.get(_normalize_org_name(org_data.name))
            if match:
                if update_organization_profile_url(match["id"], org_profile_url):
                    updated_count += 1
                    logger.info("Backfilled profile_url for %s", match["name"])
                    record_item("organization", "updated", match["id"], match["name"], "Profile URL backfilled")
                missing_profile_url_by_name.pop(_normalize_org_name(org_data.name), None)
                continue

        if not discover_new:
            continue

        if org_data.instagram_handle and get_organization_by_handle(org_data.instagram_handle):
            logger.info(f"Org {org_data.instagram_handle} already exists, skipping")
            continue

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
        new_id = insert_organization(db_org)
        saved_count += 1
        if org_data.instagram_handle:
            saved_with_instagram += 1
        logger.info(f"Saved {org_data.name} to database with status={db_org['status']}")
        record_item("organization", "created", new_id, org_data.name)

    with_instagram = [o for o in discovered if o.instagram_handle]
    logger.info(
        f"Discovery complete: {len(discovered)} orgs scraped, {saved_count} saved, {updated_count} updated"
    )
    return {
        "total_orgs_scraped": len(discovered),
        "saved_to_database": saved_count,
        "updated": updated_count,
        "with_instagram": len(with_instagram),
        "without_instagram": len(discovered) - len(with_instagram),
        "new_handles": saved_with_instagram,
        "discovered_at": datetime.now().isoformat(),
    }
