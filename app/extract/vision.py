import google.generativeai as genai
from PIL import Image
from pathlib import Path
import logging
from typing import Optional, Dict
import json

from app.config import Config
from app.extract.ocr import OCRExtractor

logger = logging.getLogger(__name__)

# Configure Gemini
genai.configure(api_key=Config.GEMINI_API_KEY)

class VisionInterpreter:
    """Use Gemini Vision to understand flyer images"""

    def __init__(self):
        self.model = genai.GenerativeModel(Config.GEMINI_MODEL)
        self.ocr_extractor = OCRExtractor()

    def interpret_flyer_image(self, image_url: str) -> Optional[Dict]:
        """
        Analyze flyer image with Gemini Vision

        Args:
            image_url: URL to flyer image

        Returns:
            Dict with interpretation or None if failed
        """
        try:
            # Download image
            image_path = self.ocr_extractor.download_image(image_url)
            if image_path is None:
                return None

            # Load image
            image = Image.open(image_path)

            # Craft vision prompt
            vision_prompt = """
            Analyze this event flyer image and extract the following information:

            1. Event Title/Name (the main headline or name of the event)
            2. Date and Time (when the event happens)
            3. Location/Venue (where the event takes place)
            4. Artists/DJs/Performers (who is performing)
            5. Visual Style (describe the design style - minimal, colorful, dark, vibrant, etc.)
            6. Text Prominence (which text elements are most prominent/important)

            Return your analysis as a JSON object with these keys:
            - title: string or null
            - date_time_raw: string or null (exactly as shown on flyer)
            - location: string or null
            - performers: list of strings
            - visual_style: string describing the design
            - prominent_text: list of text elements in order of visual prominence

            If you cannot confidently determine any field, return null.
            Be conservative - only extract information you are certain about.

            Return ONLY valid JSON, no additional text.
            """

            # Call Gemini Vision
            response = self.model.generate_content([vision_prompt, image])

            # Parse JSON response
            result_text = response.text.strip()

            # Clean markdown code blocks if present
            if result_text.startswith("```json"):
                result_text = result_text.split("```json")[1]
            if result_text.endswith("```"):
                result_text = result_text.rsplit("```", 1)[0]
            result_text = result_text.strip()

            result = json.loads(result_text)

            logger.info(f"Vision interpretation complete for {image_url}")
            return result

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Vision API JSON response: {e}")
            logger.debug(f"Raw response: {response.text if 'response' in locals() else 'N/A'}")
            return None
        except Exception as e:
            logger.error(f"Vision interpretation failed for {image_url}: {e}")
            return None

    def interpret_multiple_images(self, image_urls: list[str]) -> list[Dict]:
        """
        Interpret multiple flyer images

        Args:
            image_urls: List of image URLs

        Returns:
            List of interpretation results (None entries for failures)
        """
        results = []
        for url in image_urls:
            result = self.interpret_flyer_image(url)
            results.append(result)

        return results

def interpret_flyer_images(image_urls: list[str]) -> list[Dict]:
    """
    Main entry point for vision interpretation

    Args:
        image_urls: List of image URLs

    Returns:
        List of interpretation results
    """
    interpreter = VisionInterpreter()
    return interpreter.interpret_multiple_images(image_urls)
