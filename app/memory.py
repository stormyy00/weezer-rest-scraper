from datetime import datetime
from typing import Dict, List, Optional
from dataclasses import dataclass, asdict
import uuid
import json

from app import db
from app.geo import classify_and_geocode


def json_serial(obj):
    """JSON serializer for objects not serializable by default json code"""
    if isinstance(obj, uuid.UUID):
        return str(obj)
    raise TypeError(f"Type {type(obj)} not serializable")


@dataclass
class RawPost:
    """Raw Instagram post data structure"""

    id: str
    platform: str  # Always "instagram" for now
    handle: List[str]  # Array of Instagram handles (primary + coauthors for collaborations)
    caption: str
    media_urls: List[str]
    posted_at: datetime
    raw: Dict  # Store full instaloader post data

    def to_dict(self) -> Dict:
        result = asdict(self)
        result["posted_at"] = self.posted_at.isoformat()
        return result

    @property
    def primary_handle(self) -> str:
        """Return primary handle (first in list) for backward compatibility"""
        return self.handle[0] if self.handle else ""


@dataclass
class Event:
    """Extracted event data structure - Events are standalone, org_id is just for linking"""

    id: str
    title: Optional[str]
    start_at: Optional[str]  # ISO format datetime string
    end_at: Optional[str]
    location: Optional[str]
    description: Optional[str]
    organization: List[str]  # Array of Instagram handles (supports collaborations)
    organization_id: Optional[
        List[str]
    ]  # Array of UUID references to ORGANIZATIONS.id for stats/directory
    post_url: str  # Instagram post URL for frontend
    image_urls: List[str]  # Flyer images from post
    confidence: Dict[str, float]  # {"title": 0.9, "start_at": 0.85, "location": 0.7}
    evidence: Dict  # Store raw extraction data for debugging
    sources: List[str]  # Source post IDs
    created_at: str  # When we extracted this
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location_type: Optional[str] = None  # "on_campus" | "off_campus" | "virtual"

    def to_dict(self) -> Dict:
        return asdict(self)

    @property
    def primary_organization(self) -> str:
        """Return primary organization handle (first in list) for backward compatibility"""
        return self.organization[0] if self.organization else ""

    @property
    def primary_organization_id(self) -> Optional[str]:
        """Return primary organization ID (first in list) for backward compatibility"""
        return self.organization_id[0] if self.organization_id else None


@dataclass
class Organization:
    """Organization metadata and tracking"""

    id: str  # UUID - PRIMARY KEY
    name: str  # Display name
    instagram_handle: str  # @handle (without @) - REQUIRED for pipeline, UNIQUE
    socials: Dict[
        str, str
    ]  # All social links: {"twitter": "url", "facebook": "url", "website": "url", etc}
    category: Optional[str]  # Org category
    profile_url: Optional[str]  # HighlanderLink URL
    logo_url: Optional[str]  # Organization logo/profile image URL
    bio: Optional[str]  # Organization bio/description
    total_posts: int  # Count of RAW_POSTS from this org
    total_events: int  # Count of EVENTS from this org
    last_post_at: Optional[str]  # ISO timestamp of most recent post
    last_scraped_at: Optional[str]  # When we last fetched from Instagram
    created_at: str  # When org was added to system
    source: str  # "discovered" or "manual"

    def to_dict(self) -> Dict:
        return asdict(self)


# Helper functions
def add_raw_post(post: RawPost) -> None:
    """Add a raw post to the database"""
    post_dict = post.to_dict()

    # Get organization IDs for all handles (supports collaborations)
    handles = post_dict["handle"]
    organization_ids = []
    for handle in handles:
        org_id = get_organization_id_by_handle(handle)
        if org_id:
            organization_ids.append(org_id)

    external_id = post_dict["id"]
    try:
        parsed_id = str(uuid.UUID(external_id))
    except (ValueError, TypeError):
        parsed_id = str(uuid.uuid4())

    raw_payload = {**post_dict.get("raw", {})}
    raw_payload["external_id"] = external_id

    db.insert_raw_post(
        {
            "id": parsed_id,
            "platform": post_dict["platform"],
            "handle": json.dumps(handles),  # Array of handles
            "caption": post_dict["caption"],
            "media_urls": json.dumps(post_dict["media_urls"]),
            "post_url": raw_payload.get("post_url"),
            "posted_at": post_dict["posted_at"],
            "raw": json.dumps(raw_payload),
            "organization_id": json.dumps(organization_ids) if organization_ids else json.dumps([]),
            "created_at": datetime.now().isoformat(),
        }
    )


def add_event(event: Event) -> None:
    """Add an event to the database"""
    event_dict = event.to_dict()
    external_id = event_dict.get("id")

    try:
        parsed_id = str(uuid.UUID(external_id))
    except (ValueError, TypeError):
        parsed_id = str(uuid.uuid4())

    evidence = {**event_dict.get("evidence", {})}
    if external_id and external_id != parsed_id:
        evidence["external_id"] = external_id

    # Ensure organization_id is an array of strings
    org_ids = event_dict.get("organization_id")
    if org_ids is not None:
        org_ids = [str(org_id) for org_id in org_ids]
    else:
        org_ids = []

    # Debug logging
    # import logging
    # logger = logging.getLogger(__name__)
    # logger.info(f"Inserting event with organizations: {event_dict.get('organization', [])} -> org_ids: {org_ids}")

    location_type, latitude, longitude = classify_and_geocode(event_dict.get("location"))

    db.insert_event(
        {
            "id": parsed_id,
            "title": event_dict.get("title"),
            "start_at": event_dict.get("start_at"),
            "end_at": event_dict.get("end_at"),
            "location": event_dict.get("location"),
            "description": event_dict.get("description"),
            "organization": json.dumps(event_dict.get("organization", []), default=json_serial),
            "organization_id": json.dumps(org_ids, default=json_serial),
            "post_url": event_dict.get("post_url"),
            "image_urls": json.dumps(event_dict.get("image_urls", []), default=json_serial),
            "sources": json.dumps(event_dict.get("sources", []), default=json_serial),
            "confidence": json.dumps(event_dict.get("confidence", {}), default=json_serial),
            "evidence": json.dumps(evidence, default=json_serial),
            "latitude": latitude,
            "longitude": longitude,
            "location_type": location_type,
            "created_at": event_dict.get("created_at"),
            "updated_at": event_dict.get("created_at"),
        }
    )


def get_all_raw_posts(limit: int = 50) -> List[Dict]:
    """Get all raw posts"""
    return db.get_all_raw_posts(limit=limit)


def get_all_events(limit: int = 50) -> List[Dict]:
    """Get all events"""
    return db.get_all_events(limit=limit)


def get_events_by_organization(organization: str, limit: int = 50) -> List[Dict]:
    """Get events filtered by organization"""
    return db.get_events_by_organization(organization, limit=limit)


def clear_all_data() -> None:
    """Clear all data (useful for testing)"""
    db.execute_update(
        "TRUNCATE raw_posts, events, organizations RESTART IDENTITY CASCADE"
    )


def get_stats() -> Dict:
    """Get system statistics"""
    raw_post_stats = db.get_raw_post_stats()
    event_stats = db.get_event_stats()
    organizations = db.get_all_organizations()

    events_by_organization = {
        stat["organization"]: stat["total_events"] for stat in event_stats
    }

    return {
        "total_raw_posts": sum(stat["total_posts"] for stat in raw_post_stats),
        "total_events": sum(stat["total_events"] for stat in event_stats),
        "events_by_organization": events_by_organization,
        "organizations": {
            "total": len(organizations),
            "with_posts": len([o for o in organizations if o["total_posts"] > 0]),
            "with_events": len([o for o in organizations if o["total_events"] > 0]),
            "by_source": {
                "discovered": len(
                    [o for o in organizations if o["source"] == "discovered"]
                ),
                "manual": len([o for o in organizations if o["source"] == "manual"]),
            },
        },
    }


# Helper functions for DISCOVERED_ORGS


def add_discovered_org(org: Dict) -> None:
    """Insert discovered org into the database"""
    org_payload = {**org}
    org_payload["socials"] = json.dumps(org_payload.get("socials", {}))
    db.insert_organization(org_payload)


def get_all_discovered_orgs(status_filter: Optional[str] = None) -> List[Dict]:
    """Get discovered orgs, optionally filtered by status"""
    status_map = {"pending": 0, "approved": 1, "rejected": -1}
    status = status_map.get(status_filter) if status_filter else None
    return db.get_all_organizations(status=status)


def update_org_status(org_id: str, new_status: int) -> bool:
    """Update status of discovered org"""
    return db.update_organization_status(org_id, new_status)


# Helper functions for ORGANIZATIONS table


def add_organization(org: Organization) -> None:
    """Add organization to tracking table"""
    org_dict = org.to_dict()
    org_dict["socials"] = json.dumps(org_dict.get("socials", {}))
    db.insert_organization(org_dict)


def get_organization_by_handle(handle: str) -> Optional[Dict]:
    """Get organization by Instagram handle"""
    return db.get_organization_by_handle(handle)


def get_all_organizations(status: Optional[int] = None) -> List[Dict]:
    """Get all organizations"""
    return db.get_all_organizations(status=status)


def get_organization_id_by_handle(handle: str) -> Optional[str]:
    """Get organization UUID by Instagram handle"""
    org = get_organization_by_handle(handle)
    return str(org["id"]) if org else None


def update_organization_stats(
    handle: str, total_posts: int, total_events: int, last_post_at: Optional[str] = None
) -> bool:
    """Update organization statistics after scraping"""
    return db.update_organization_stats(handle, total_posts, total_events, last_post_at)


def create_organization_from_handle(
    handle: str, source: str = "manual"
) -> Organization:
    """Create organization entry from Instagram handle (for manual additions)"""
    org = Organization(
        id=str(uuid.uuid4()),
        name=handle.replace("_", " ").title(),
        instagram_handle=handle,
        socials={"instagram": handle},
        category=None,
        profile_url=None,
        logo_url=None,
        bio=None,
        total_posts=0,
        total_events=0,
        last_post_at=None,
        last_scraped_at=None,
        created_at=datetime.now().isoformat(),
        source=source,
    )
    add_organization(org)
    return org


def sync_organizations_from_config() -> None:
    """No-op: configuration handles are ignored"""
    return None
