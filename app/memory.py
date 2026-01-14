from datetime import datetime
from typing import Dict, List, Optional
from dataclasses import dataclass, asdict
import uuid

# Global in-memory stores
RAW_POSTS: List[Dict] = []
EVENTS: List[Dict] = []
DISCOVERED_ORGS: List[Dict] = []  # Queue of scraped orgs awaiting approval
ORGANIZATIONS: List[Dict] = []     # Track org metadata and stats

@dataclass
class RawPost:
    """Raw Instagram post data structure"""
    id: str
    platform: str  # Always "instagram" for now
    handle: str
    caption: str
    media_urls: List[str]
    posted_at: datetime
    raw: Dict  # Store full instaloader post data

    def to_dict(self) -> Dict:
        result = asdict(self)
        result['posted_at'] = self.posted_at.isoformat()
        return result

@dataclass
class Event:
    """Extracted event data structure - Events are standalone, org_id is just for linking"""
    id: str
    title: Optional[str]
    start_at: Optional[str]  # ISO format datetime string
    end_at: Optional[str]
    location: Optional[str]
    description: Optional[str]
    organization: str  # Instagram handle (REQUIRED, primary identifier)
    organization_id: Optional[str]  # NEW: OPTIONAL UUID reference to ORGANIZATIONS.id for stats/directory
    post_url: str  # Instagram post URL for frontend
    image_urls: List[str]  # Flyer images from post
    confidence: Dict[str, float]  # {"title": 0.9, "start_at": 0.85, "location": 0.7}
    evidence: Dict  # Store raw extraction data for debugging
    sources: List[str]  # Source post IDs
    created_at: str  # When we extracted this

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class Organization:
    """Organization metadata and tracking"""
    id: str                          # UUID - PRIMARY KEY
    name: str                        # Display name
    instagram_handle: str            # @handle (without @) - REQUIRED for pipeline, UNIQUE
    socials: Dict[str, str]          # All social links: {"twitter": "url", "facebook": "url", "website": "url", etc}
    category: Optional[str]          # Org category
    profile_url: Optional[str]       # HighlanderLink URL
    logo_url: Optional[str]          # Organization logo/profile image URL
    total_posts: int                 # Count of RAW_POSTS from this org
    total_events: int                # Count of EVENTS from this org
    last_post_at: Optional[str]      # ISO timestamp of most recent post
    last_scraped_at: Optional[str]   # When we last fetched from Instagram
    created_at: str                  # When org was added to system
    source: str                      # "discovered" or "manual"

    def to_dict(self) -> Dict:
        return asdict(self)

# Helper functions
def add_raw_post(post: RawPost) -> None:
    """Add a raw post to memory"""
    RAW_POSTS.append(post.to_dict())

def add_event(event: Event) -> None:
    """Add an event to memory"""
    EVENTS.append(event.to_dict())

def get_all_raw_posts() -> List[Dict]:
    """Get all raw posts"""
    return RAW_POSTS.copy()

def get_all_events() -> List[Dict]:
    """Get all events"""
    return EVENTS.copy()

def get_events_by_club(club: str) -> List[Dict]:
    """Get events filtered by club"""
    return [e for e in EVENTS if e['club'] == club]

def clear_all_data() -> None:
    """Clear all data (useful for testing)"""
    global RAW_POSTS, EVENTS, DISCOVERED_ORGS, ORGANIZATIONS
    RAW_POSTS.clear()
    EVENTS.clear()
    DISCOVERED_ORGS.clear()
    ORGANIZATIONS.clear()

def get_stats() -> Dict:
    """Get system statistics"""
    return {
        "total_raw_posts": len(RAW_POSTS),
        "total_events": len(EVENTS),
        "events_by_club": {
            club: len(get_events_by_club(club))
            for club in set(e['club'] for e in EVENTS)
        } if EVENTS else {},
        "discovered_orgs": {
            "total": len(DISCOVERED_ORGS),
            "pending": len([o for o in DISCOVERED_ORGS if o['status'] == 'pending']),
            "approved": len([o for o in DISCOVERED_ORGS if o['status'] == 'approved']),
            "rejected": len([o for o in DISCOVERED_ORGS if o['status'] == 'rejected']),
            "with_instagram": len([o for o in DISCOVERED_ORGS if o.get('instagram_handle')])
        },
        "organizations": {
            "total": len(ORGANIZATIONS),
            "with_posts": len([o for o in ORGANIZATIONS if o['total_posts'] > 0]),
            "with_events": len([o for o in ORGANIZATIONS if o['total_events'] > 0]),
            "by_source": {
                "discovered": len([o for o in ORGANIZATIONS if o['source'] == 'discovered']),
                "manual": len([o for o in ORGANIZATIONS if o['source'] == 'manual'])
            }
        }
    }


# Helper functions for DISCOVERED_ORGS
def add_discovered_org(org: Dict) -> None:
    """Add discovered org to memory"""
    DISCOVERED_ORGS.append(org)


def get_all_discovered_orgs(status_filter: Optional[str] = None) -> List[Dict]:
    """Get discovered orgs, optionally filtered by status"""
    if status_filter:
        return [o for o in DISCOVERED_ORGS if o['status'] == status_filter]
    return DISCOVERED_ORGS.copy()


def update_org_status(org_id: str, new_status: str) -> bool:
    """Update status of discovered org"""
    for org in DISCOVERED_ORGS:
        if org['id'] == org_id:
            org['status'] = new_status
            return True
    return False


# Helper functions for ORGANIZATIONS table
def add_organization(org: Organization) -> None:
    """Add organization to tracking table"""
    ORGANIZATIONS.append(org.to_dict())


def get_organization_by_handle(handle: str) -> Optional[Dict]:
    """Get organization by Instagram handle"""
    for org in ORGANIZATIONS:
        if org['instagram_handle'] == handle:
            return org
    return None


def get_all_organizations() -> List[Dict]:
    """Get all organizations"""
    return ORGANIZATIONS.copy()


def get_organization_id_by_handle(handle: str) -> Optional[str]:
    """Get organization UUID by Instagram handle"""
    org = get_organization_by_handle(handle)
    return org['id'] if org else None


def update_organization_stats(handle: str, total_posts: int, total_events: int,
                               last_post_at: Optional[str] = None) -> bool:
    """Update organization statistics after scraping"""
    for org in ORGANIZATIONS:
        if org['instagram_handle'] == handle:
            org['total_posts'] = total_posts
            org['total_events'] = total_events
            if last_post_at:
                org['last_post_at'] = last_post_at
            org['last_scraped_at'] = datetime.now().isoformat()
            return True
    return False


def create_organization_from_handle(handle: str, source: str = "manual") -> Organization:
    """Create organization entry from Instagram handle (for manual additions)"""
    org = Organization(
        id=str(uuid.uuid4()),
        name=handle.replace('_', ' ').title(),  # Simple name from handle
        instagram_handle=handle,
        socials={"instagram": handle},  # Minimal socials for manual entries
        category=None,
        profile_url=None,
        logo_url=None,  # No logo for manual entries initially
        total_posts=0,
        total_events=0,
        last_post_at=None,
        last_scraped_at=None,
        created_at=datetime.now().isoformat(),
        source=source
    )
    add_organization(org)
    return org


def sync_organizations_from_config() -> None:
    """Create organization entries for all handles in clubs.json if not exists"""
    from app.config import Config
    import logging

    logger = logging.getLogger(__name__)

    for handle in Config.INSTAGRAM_HANDLES:
        if not get_organization_by_handle(handle):
            create_organization_from_handle(handle, source="manual")
    logger.info(f"Synced {len(Config.INSTAGRAM_HANDLES)} organizations from config")
