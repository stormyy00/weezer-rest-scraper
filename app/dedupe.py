from datetime import datetime, timedelta
from typing import Optional
import logging

from app.memory import Event, get_events_by_club

logger = logging.getLogger(__name__)

class Deduplicator:
    """Detect and prevent duplicate events"""

    def __init__(self, time_window_hours: int = 24):
        """
        Args:
            time_window_hours: Consider events within this time window as potential duplicates
        """
        self.time_window = timedelta(hours=time_window_hours)

    def is_duplicate(self, new_event: Event) -> tuple[bool, Optional[str]]:
        """
        Check if event is a duplicate of an existing event

        Args:
            new_event: Event to check

        Returns:
            Tuple of (is_duplicate, matching_event_id)
        """
        # Get existing events from same club
        existing_events = get_events_by_club(new_event.club)

        for existing in existing_events:
            if self._events_match(new_event, existing):
                logger.info(
                    f"Duplicate detected: {new_event.title} matches {existing['id']}"
                )
                return True, existing['id']

        return False, None

    def _events_match(self, event1: Event, event2_dict: dict) -> bool:
        """
        Determine if two events are duplicates

        Strategy:
        1. Must be from same club (already filtered)
        2. Dates must match within time window (if both have dates)
        3. Titles must be similar (if both have titles)
        4. Locations must match (if both have locations)
        """
        event1_dict = event1.to_dict()

        # Check dates
        date_match = self._dates_match(
            event1_dict.get("start_at"),
            event2_dict.get("start_at")
        )

        # Check titles
        title_match = self._titles_match(
            event1_dict.get("title"),
            event2_dict.get("title")
        )

        # Check locations
        location_match = self._locations_match(
            event1_dict.get("location"),
            event2_dict.get("location")
        )

        # Scoring logic: need at least 2 matches to consider duplicate
        matches = sum([date_match, title_match, location_match])

        # Special case: if only date is available, require date + location
        if event1_dict.get("title") is None and event2_dict.get("title") is None:
            return date_match and location_match

        return matches >= 2

    def _dates_match(self, date1: Optional[str], date2: Optional[str]) -> bool:
        """Check if dates are within time window"""
        if date1 is None or date2 is None:
            return False

        try:
            dt1 = datetime.fromisoformat(date1)
            dt2 = datetime.fromisoformat(date2)

            diff = abs(dt1 - dt2)
            return diff <= self.time_window
        except (ValueError, TypeError):
            return False

    def _titles_match(self, title1: Optional[str], title2: Optional[str]) -> bool:
        """Check if titles are similar"""
        if title1 is None or title2 is None:
            return False

        # Normalize for comparison
        t1 = title1.lower().strip()
        t2 = title2.lower().strip()

        # Exact match
        if t1 == t2:
            return True

        # One contains the other (handles variations like "EVENT" vs "EVENT 2026")
        if t1 in t2 or t2 in t1:
            return True

        # Calculate simple similarity (Jaccard similarity on words)
        words1 = set(t1.split())
        words2 = set(t2.split())

        if not words1 or not words2:
            return False

        intersection = len(words1 & words2)
        union = len(words1 | words2)
        similarity = intersection / union

        return similarity > 0.6  # 60% word overlap

    def _locations_match(
        self,
        location1: Optional[str],
        location2: Optional[str]
    ) -> bool:
        """Check if locations match"""
        if location1 is None or location2 is None:
            return False

        # Normalize
        loc1 = location1.lower().strip()
        loc2 = location2.lower().strip()

        # Exact match or one contains the other
        return loc1 == loc2 or loc1 in loc2 or loc2 in loc1

def check_duplicate(event: Event) -> tuple[bool, Optional[str]]:
    """
    Main entry point for deduplication check

    Args:
        event: Event to check

    Returns:
        Tuple of (is_duplicate, matching_event_id)
    """
    deduplicator = Deduplicator()
    return deduplicator.is_duplicate(event)
