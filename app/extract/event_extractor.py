from datetime import datetime
import logging
from typing import Optional, Dict
import json
import uuid

from app.config import Config
from app.memory import Event, get_organization_id_by_handle
from app.llm_client import LLMClient

logger = logging.getLogger(__name__)


class EventExtractor:
    """Extract structured event data using LLM"""

    def __init__(self):
        self.llm = LLMClient()
        self.last_evidence = None  # Store evidence from last extraction

    def extract_event(
        self,
        post_id: str,
        organization_handles: list[str],  # Support multiple handles for collaborations
        caption: str,
        ocr_texts: Dict[str, str],  # URL -> text
        vision_results: list[Dict],
        posted_at: datetime,
        post_url: str,
        image_urls: list[str],
    ) -> Optional[Event]:
        """
        Extract structured event from post data

        Args:
            post_id: Unique post identifier
            organization_handles: List of Instagram handles (primary + coauthors for collaborations)
            caption: Instagram caption text
            ocr_texts: OCR extracted text from images
            vision_results: Vision API interpretations
            posted_at: When post was published
            post_url: Instagram post URL
            image_urls: Flyer image URLs

        Returns:
            Event object or None if extraction failed
        """
        try:
            # Build comprehensive prompt
            extraction_prompt = self._build_extraction_prompt(
                organization_handles=organization_handles,
                caption=caption,
                ocr_texts=ocr_texts,
                vision_results=vision_results,
                posted_at=posted_at,
            )

            # Call LLM with fallback support
            result_text = self.llm.generate(extraction_prompt).strip()

            # Clean markdown if present
            if result_text.startswith("```json"):
                result_text = result_text.split("```json")[1]
            if result_text.endswith("```"):
                result_text = result_text.rsplit("```", 1)[0]
            result_text = result_text.strip()

            # Parse JSON
            extracted = json.loads(result_text)

            # Store evidence for use by caller
            evidence_data = extracted.get('evidence', {})
            is_event_reasoning = evidence_data.get('is_event_reasoning', 'No reason provided')
            self.last_evidence = is_event_reasoning

            # Check if post is actually an event
            if not extracted.get("is_event", True):  # Default to True for backward compatibility
                logger.info(f"Post {post_id} is not an event announcement: {is_event_reasoning}")
                return None

            # PRE-VALIDATION: Check minimum requirements BEFORE creating event
            # This catches missing data before fallback title generation
            has_date = extracted.get("start_at") is not None
            has_title = extracted.get("title") is not None
            has_location = extracted.get("location") is not None

            # Relaxed validation: event needs EITHER (date + title) OR (date + location)
            # Date is almost always required except for very vague announcements
            if not has_date and not (has_title and has_location):
                logger.info(f"Post {post_id} lacks minimum event info (date or title+location), skipping")
                return None

            # Validate and create Event
            event = self._create_event_from_extraction(
                post_id=post_id,
                organization_handles=organization_handles,
                extracted=extracted,
                post_url=post_url,
                image_urls=image_urls,
                caption=caption,
            )

            # POST-VALIDATION: After fallback title generation, verify event still meets requirements
            # Require: title + (date OR location)
            # This ensures user-facing events always have a title for display
            if not event.title:
                logger.info(f"Post {post_id} has no title even after fallback generation, skipping")
                return None

            if not event.start_at and not event.location:
                logger.info(f"Post {post_id} has title but no date or location, skipping")
                return None

            logger.info(
                f"Extracted event: {event.title} (confidence: {event.confidence})"
            )
            return event

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse extraction JSON: {e}")
            return None
        except Exception as e:
            logger.error(f"Event extraction failed for {post_id}: {e}")
            return None

    def _build_extraction_prompt(
        self,
        organization_handles: list[str],
        caption: str,
        ocr_texts: Dict[str, str],
        vision_results: list[Dict],
        posted_at: datetime,
    ) -> str:
        """Build comprehensive extraction prompt"""

        # Combine OCR texts
        combined_ocr = "\n\n".join(
            [
                f"Image {idx + 1} OCR:\n{text}"
                for idx, text in enumerate(ocr_texts.values())
            ]
        )

        # Format vision results
        vision_summary = json.dumps(vision_results, indent=2)

        # Format organization handles
        if len(organization_handles) > 1:
            org_context = f"Primary: @{organization_handles[0]}, Collaborators: {', '.join('@' + h for h in organization_handles[1:])}"
        else:
            org_context = f"@{organization_handles[0]}"

        prompt = f"""
You are an event extraction specialist. Extract structured event information from the following Instagram post data.

**CRITICAL RULES:**
1. ONE Instagram post = ONE event ONLY (unless the post explicitly announces multiple separate events)
2. Multiple images in a post show different views/details of the SAME event, not different events
3. FIRST determine if this post is announcing an EVENT or just general information
4. An EVENT must have at least a DATE/TIME and either a TITLE or LOCATION
5. General announcements, memes, shoutouts, thank-you posts, recaps are NOT events
6. If NOT an event, return: {{"is_event": false, "confidence": {{}}, "evidence": {{"is_event_reasoning": "explanation"}}}}
7. Only extract information you are HIGHLY CONFIDENT about
8. If unsure about ANY field EXCEPT TITLE, return null and low confidence (< 0.5)
9. For dates/times: preserve original format, include full datetime if possible
10. Confidence scores: 0.0-1.0 where 1.0 = absolutely certain

**COLLABORATION POSTS:**
- This post may be a collaboration between multiple organizations
- If the caption or OCR mentions other clubs/orgs, include them in the "organizations" array
- Look for phrases like "with @handle", "hosted by @handle1 and @handle2", "collab with @handle"
- Extract all mentioned organization handles into the organizations array
- IMPORTANT: Extract handles WITHOUT the @ symbol (e.g., "ucr_gamedev" not "@ucr_gamedev")

**TITLE EXTRACTION (CRITICAL):**
- You MUST attempt to extract or infer a title for every event
- Look for title in: Instagram caption first, then OCR text, then vision analysis
- If no explicit title exists, infer one from the event description or type
- Examples of title inference:
  * Caption: "Join us for a workshop on 3D modeling" → Title: "3D Modeling Workshop"
  * Caption: "Hacknights every Wednesday 5-8pm" → Title: "Hacknights"
  * Caption: "Come to our meeting this Friday" → Title: "Project Meeting" or "Club Meeting"
  * OCR: "GAME DEV SOCIAL" → Title: "Game Dev Social"
- ONLY return null for title if the post provides NO context about what the event is
- If you extract a title, set confidence to at least 0.7

**Post Context:**
- Posted By: {org_context}
- Posted At: {posted_at.isoformat()}
- Current Date (for reference): {datetime.now().isoformat()}

**Instagram Caption:**
{caption or "(empty)"}

**OCR Extracted Text:**
{combined_ocr or "(no text extracted)"}

**Vision Analysis:**
{vision_summary if vision_results else "(no vision data)"}

**Extract the following as JSON:**
{{
  "is_event": true/false,
  "title": "Event name/title (null if uncertain)",
  "start_at": "ISO 8601 datetime string - MUST include date even if time unknown (use T00:00:00 for midnight), null ONLY if date cannot be determined",
  "end_at": "ISO 8601 datetime string (null if uncertain)",
  "location": "Venue/location name (null if uncertain)",
  "description": "Brief event description (null if uncertain)",
  "organizations": ["array", "of", "instagram", "handles"],  // Include all organizations mentioned (from post metadata + caption/OCR mentions)
  "confidence": {{
    "title": 0.0-1.0,
    "start_at": 0.0-1.0 (confidence is for DATE accuracy, not time precision - use 0.7+ if date is known even without exact time),
    "location": 0.0-1.0
  }},
  "evidence": {{
    "is_event_reasoning": "Why this is/isn't an event announcement",
    "title_source": "Where you found the title (caption/ocr/vision)",
    "date_source": "Where you found the date (include calculation if relative date)",
    "location_source": "Where you found the location",
    "organizations_source": "Where additional organizations were found (e.g., 'caption mentioned @otherclub')",
    "notes": "Any extraction notes or ambiguities (mention if time is unknown and set to midnight)"
  }}
}}

**Date Parsing Guidance (CRITICAL):**
- If only day/month given, infer year from posted_at date
- If relative date like "This Friday" or "next Tuesday", calculate from posted_at
- **IMPORTANT: If you can infer a DATE but not a TIME, set time to 00:00:00 (midnight)**
  * Example: "This Friday" → "2026-01-17T00:00:00" (NOT null)
  * Example: "January 15th" → "2026-01-15T00:00:00" (NOT null)
  * Example: "Tuesday" → "2026-01-13T00:00:00" (NOT null)
- Only set start_at to null if you CANNOT determine the date at all
- Format as ISO 8601: "2026-01-15T22:00:00" or "2026-01-15T00:00:00"
- If timezone not specified, assume local time (don't include timezone)
- Set confidence based on date certainty, not time precision:
  * Date + Time known: confidence 0.9+
  * Date known, time unknown (set to midnight): confidence 0.7-0.8
  * Date uncertain: confidence < 0.5 or null

Return ONLY valid JSON, no additional text.
"""
        return prompt

    def _generate_fallback_title(
        self, caption: str, description: Optional[str], location: Optional[str]
    ) -> Optional[str]:
        """
        Generate a fallback title from caption or description

        Strategy:
        1. Look for common event keywords in caption (workshop, meeting, social, night, etc.)
        2. Extract first sentence from description
        3. Use location as last resort

        Returns:
            Generated title (max 60 chars) or None
        """
        import re

        # Try caption first
        if caption:
            caption_lower = caption.lower()

            # Common event type patterns
            event_patterns = [
                (r'\b(workshop|workshops)\b', 'Workshop'),
                (r'\b(meeting|meetings)\b', 'Meeting'),
                (r'\b(social|socials)\b', 'Social'),
                (r'\b(hacknight|hacknights)\b', 'Hacknight'),
                (r'\b(night|nights)\b', 'Night'),
                (r'\b(session|sessions)\b', 'Session'),
                (r'\b(event|events)\b', 'Event'),
                (r'\b(gathering|gatherings)\b', 'Gathering'),
                (r'\b(meetup|meetups)\b', 'Meetup'),
                (r'\b(game jam|gamejam)\b', 'Game Jam'),
                (r'\b(competition|contest)\b', 'Competition'),
                (r'\b(tournament)\b', 'Tournament'),
                (r'\b(showcase)\b', 'Showcase'),
                (r'\b(expo|exhibition)\b', 'Expo'),
                (r'\b(talk|presentation)\b', 'Talk'),
                (r'\b(seminar)\b', 'Seminar'),
                (r'\b(panel)\b', 'Panel'),
                (r'\b(demo day)\b', 'Demo Day'),
            ]

            # Check for event type keywords
            for pattern, event_type in event_patterns:
                if re.search(pattern, caption_lower):
                    # Try to extract topic/subject before the keyword
                    # e.g., "3D modeling workshop" -> "3D Modeling Workshop"
                    match = re.search(rf'(\w[\w\s]{{0,30}}?)\s*{pattern}', caption_lower, re.IGNORECASE)
                    if match:
                        topic = match.group(1).strip().title()
                        if len(topic) > 3:  # Ensure meaningful topic
                            title = f"{topic} {event_type}"
                            return title[:60]  # Max 60 chars
                    # Fallback to just the event type
                    return event_type

            # If no pattern match, try first sentence (up to first period or newline)
            first_sentence = re.split(r'[.\n!]', caption)[0].strip()
            if first_sentence and len(first_sentence) >= 10 and len(first_sentence) <= 60:
                # Capitalize properly
                return first_sentence[:60]

        # Try description second
        if description:
            first_sentence = re.split(r'[.\n!]', description)[0].strip()
            if first_sentence and len(first_sentence) >= 10 and len(first_sentence) <= 60:
                return first_sentence[:60]

        # Last resort: use location + "Event"
        if location:
            return f"Event at {location}"[:60]

        return None

    def _create_event_from_extraction(
        self,
        post_id: str,
        organization_handles: list[str],
        extracted: Dict,
        post_url: str,
        image_urls: list[str],
        caption: str = "",
    ) -> Event:
        """Create Event object from extracted data"""

        # Apply minimum confidence threshold
        confidence = extracted.get("confidence", {})

        # Filter out low-confidence fields
        title = extracted.get("title")
        if confidence.get("title", 0) < Config.MIN_CONFIDENCE_THRESHOLD:
            title = None

        # SMART FALLBACK: Generate title from caption/description if null
        if not title:
            title = self._generate_fallback_title(
                caption=caption,
                description=extracted.get("description"),
                location=extracted.get("location"),
            )
            if title:
                logger.info(f"Generated fallback title: {title}")
                confidence["title"] = 0.65  # Medium confidence for generated titles

        start_at = extracted.get("start_at")
        # Be more lenient with date confidence - dates without times are still valuable
        # Lower threshold to 0.5 instead of default MIN_CONFIDENCE_THRESHOLD (0.6)
        if confidence.get("start_at", 0) < 0.5:
            start_at = None
        elif start_at:
            # Ensure start_at has time component (default to midnight if missing)
            if "T" not in start_at:
                start_at = f"{start_at}T00:00:00"
                logger.info(f"Added midnight time to date: {start_at}")

        location = extracted.get("location")
        if confidence.get("location", 0) < Config.MIN_CONFIDENCE_THRESHOLD:
            location = None

        # Get organizations from LLM extraction, fallback to post metadata
        organizations = extracted.get("organizations", organization_handles)
        if not organizations or not isinstance(organizations, list):
            organizations = organization_handles

        # Strip @ symbols from handles (frontend adds them)
        organizations = [h.lstrip('@') for h in organizations]

        # Look up organization UUIDs for all handles
        organization_ids = []
        for handle in organizations:
            org_id = get_organization_id_by_handle(handle)
            if org_id:
                organization_ids.append(org_id)
                # logger.debug(f"Found org_id for handle '{handle}': {org_id}")
            else:
                logger.warning(f"No organization found in database for handle: '{handle}'")

        event = Event(
            id=str(uuid.uuid4()),
            title=title,
            start_at=start_at,
            end_at=extracted.get("end_at"),
            location=location,
            description=extracted.get("description"),
            organization=organizations,  # Array of handles
            organization_id=organization_ids if organization_ids else None,  # Array of UUIDs
            post_url=post_url,
            image_urls=image_urls,
            confidence=confidence,
            evidence=extracted.get("evidence", {}),
            sources=[post_id],
            created_at=datetime.now().isoformat(),
        )

        return event


def extract_event_from_post(
    post_data: Dict, ocr_texts: Dict[str, str], vision_results: list[Dict], upload_to_r2: bool = True
) -> tuple[Optional[Event], Optional[str]]:
    """
    Main entry point for event extraction

    Args:
        post_data: Raw post data dict
        ocr_texts: OCR results
        vision_results: Vision API results
        upload_to_r2: Whether to upload flyer images to R2 (default: True)

    Returns:
        Tuple of (Event object or None, evidence string or None)
    """
    extractor = EventExtractor()

    posted_at_raw = post_data.get("posted_at")
    if isinstance(posted_at_raw, datetime):
        posted_at = posted_at_raw
    elif isinstance(posted_at_raw, str):
        posted_at = datetime.fromisoformat(posted_at_raw)
    else:
        posted_at = datetime.fromisoformat(str(posted_at_raw))

    # Handle can be either a string (legacy) or array (new)
    handles = post_data.get("handle")
    if isinstance(handles, str):
        handles = [handles]  # Convert to array for backward compatibility
    elif not isinstance(handles, list):
        handles = []

    event = extractor.extract_event(
        post_id=post_data["id"],
        organization_handles=handles,
        caption=post_data["caption"],
        ocr_texts=ocr_texts,
        vision_results=vision_results,
        posted_at=posted_at,
        post_url=post_data["raw"]["post_url"],
        image_urls=post_data["media_urls"],
    )

    # Upload flyer images to R2 if event was successfully extracted
    if event and upload_to_r2:
        from app.storage import upload_flyer_to_r2
        r2_image_urls = []

        for img_url in post_data.get("media_urls", []):
            try:
                r2_url = upload_flyer_to_r2(img_url, event.id)
                r2_image_urls.append(r2_url)
                logger.info(f"Uploaded flyer image to R2 for event {event.id}")
            except Exception as e:
                logger.warning(f"Failed to upload {img_url} to R2: {e}")
                r2_image_urls.append(img_url)  # Fallback to original URL

        # Replace Instagram URLs with R2 URLs
        if r2_image_urls:
            event.image_urls = r2_image_urls

    # Return event and evidence
    return event, extractor.last_evidence
