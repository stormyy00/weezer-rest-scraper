from datetime import datetime
from typing import Dict, List, Optional
from dataclasses import dataclass, asdict
import uuid

# Global in-memory stores
RAW_POSTS: List[Dict] = []
EVENTS: List[Dict] = []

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
    """Extracted event data structure"""
    id: str
    title: Optional[str]
    start_at: Optional[str]  # ISO format datetime string
    end_at: Optional[str]
    location: Optional[str]
    description: Optional[str]
    club: str
    post_url: str  # Instagram post URL for frontend
    image_urls: List[str]  # Flyer images from post
    confidence: Dict[str, float]  # {"title": 0.9, "start_at": 0.85, "location": 0.7}
    evidence: Dict  # Store raw extraction data for debugging
    sources: List[str]  # Source post IDs
    created_at: str  # When we extracted this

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
    global RAW_POSTS, EVENTS
    RAW_POSTS.clear()
    EVENTS.clear()

def get_stats() -> Dict:
    """Get system statistics"""
    return {
        "total_raw_posts": len(RAW_POSTS),
        "total_events": len(EVENTS),
        "events_by_club": {
            club: len(get_events_by_club(club))
            for club in set(e['club'] for e in EVENTS)
        } if EVENTS else {}
    }
