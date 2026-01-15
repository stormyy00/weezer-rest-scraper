import google.generativeai as genai
from datetime import datetime
import logging
from typing import Optional, Dict
import json
import uuid

from app.config import Config
from app.memory import Event, get_organization_id_by_handle

logger = logging.getLogger(__name__)

genai.configure(api_key=Config.GEMINI_API_KEY)


class EventExtractor:
    """Extract structured event data using LLM"""

    def __init__(self):
        self.model = genai.GenerativeModel(Config.GEMINI_MODEL)

    def extract_event(
        self,
        post_id: str,
        organization_handle: str,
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
            organization_handle: Instagram handle of the organization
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
                organization_handle=organization_handle,
                caption=caption,
                ocr_texts=ocr_texts,
                vision_results=vision_results,
                posted_at=posted_at,
            )

            # Call Gemini
            response = self.model.generate_content(extraction_prompt)
            result_text = response.text.strip()

            # Clean markdown if present
            if result_text.startswith("```json"):
                result_text = result_text.split("```json")[1]
            if result_text.endswith("```"):
                result_text = result_text.rsplit("```", 1)[0]
            result_text = result_text.strip()

            # Parse JSON
            extracted = json.loads(result_text)

            # Validate and create Event
            event = self._create_event_from_extraction(
                post_id=post_id,
                organization_handle=organization_handle,
                extracted=extracted,
                post_url=post_url,
                image_urls=image_urls,
            )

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
        organization_handle: str,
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

        prompt = f"""
You are an event extraction specialist. Extract structured event information from the following Instagram post data.

**CRITICAL RULES:**
1. Only extract information you are HIGHLY CONFIDENT about
2. If unsure about ANY field, return null and low confidence (< 0.5)
3. Do NOT guess or infer - only extract explicitly stated information
4. For dates/times: preserve original format, include full datetime if possible
5. Confidence scores: 0.0-1.0 where 1.0 = absolutely certain

**Post Context:**
- Club/Venue: @{organization_handle}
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
  "title": "Event name/title (null if uncertain)",
  "start_at": "ISO 8601 datetime string (null if uncertain) - infer year from posted_at if not specified",
  "end_at": "ISO 8601 datetime string (null if uncertain)",
  "location": "Venue/location name (null if uncertain)",
  "description": "Brief event description (null if uncertain)",
  "confidence": {{
    "title": 0.0-1.0,
    "start_at": 0.0-1.0,
    "location": 0.0-1.0
  }},
  "evidence": {{
    "title_source": "Where you found the title (caption/ocr/vision)",
    "date_source": "Where you found the date",
    "location_source": "Where you found the location",
    "notes": "Any extraction notes or ambiguities"
  }}
}}

**Date Parsing Guidance:**
- If only day/month given, infer year from posted_at date
- If only time given, assume posted_at date
- If relative date like "This Friday", calculate from posted_at
- Format as ISO 8601: "2026-01-15T22:00:00"
- If timezone not specified, assume local time (don't include timezone)

Return ONLY valid JSON, no additional text.
"""
        return prompt

    def _create_event_from_extraction(
        self,
        post_id: str,
        organization_handle: str,
        extracted: Dict,
        post_url: str,
        image_urls: list[str],
    ) -> Event:
        """Create Event object from extracted data"""

        # Apply minimum confidence threshold
        confidence = extracted.get("confidence", {})

        # Filter out low-confidence fields
        title = extracted.get("title")
        if confidence.get("title", 0) < Config.MIN_CONFIDENCE_THRESHOLD:
            title = None

        start_at = extracted.get("start_at")
        if confidence.get("start_at", 0) < Config.MIN_CONFIDENCE_THRESHOLD:
            start_at = None

        location = extracted.get("location")
        if confidence.get("location", 0) < Config.MIN_CONFIDENCE_THRESHOLD:
            location = None

        # NEW: Look up organization UUID by handle
        organization_id = get_organization_id_by_handle(organization_handle)

        event = Event(
            id=str(uuid.uuid4()),
            title=title,
            start_at=start_at,
            end_at=extracted.get("end_at"),
            location=location,
            description=extracted.get("description"),
            organization=organization_handle,
            organization_id=organization_id,
            post_url=post_url,
            image_urls=image_urls,
            confidence=confidence,
            evidence=extracted.get("evidence", {}),
            sources=[post_id],
            created_at=datetime.now().isoformat(),
        )

        return event


def extract_event_from_post(
    post_data: Dict, ocr_texts: Dict[str, str], vision_results: list[Dict]
) -> Optional[Event]:
    """
    Main entry point for event extraction

    Args:
        post_data: Raw post data dict
        ocr_texts: OCR results
        vision_results: Vision API results

    Returns:
        Event object or None
    """
    extractor = EventExtractor()

    return extractor.extract_event(
        post_id=post_data["id"],
        organization_handle=post_data["handle"],
        caption=post_data["caption"],
        ocr_texts=ocr_texts,
        vision_results=vision_results,
        posted_at=datetime.fromisoformat(post_data["posted_at"]),
        post_url=post_data["raw"]["post_url"],
        image_urls=post_data["media_urls"],
    )
