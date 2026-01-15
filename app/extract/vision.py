from PIL import Image
from pathlib import Path
import logging
from typing import Optional, Dict
import json
import base64
import requests

from app.config import Config
from app.extract.ocr import OCRExtractor

logger = logging.getLogger(__name__)


class VisionInterpreter:
    """Use OpenRouter Vision (Qwen VL) to understand flyer images"""

    def __init__(self):
        self.ocr_extractor = OCRExtractor()
        self.api_key = Config.OPENROUTER_API_KEY
        self.model = "qwen/qwen-2.5-vl-7b-instruct:free"

        if not self.api_key:
            logger.warning("No OpenRouter API key - vision interpretation will be disabled")

    def interpret_flyer_image(self, image_url: str) -> Optional[Dict]:
        """
        Analyze flyer image with OpenRouter Vision (Qwen VL)

        Args:
            image_url: URL to flyer image

        Returns:
            Dict with interpretation or None if failed
        """
        try:
            if not self.api_key:
                logger.warning("No API key available, returning empty result")
                return None

            # Download image
            image_path = self.ocr_extractor.download_image(image_url)
            if image_path is None:
                return None

            # Convert image to base64
            with open(image_path, "rb") as img_file:
                image_data = base64.b64encode(img_file.read()).decode("utf-8")

            # Determine image format from file extension
            image_format = Path(image_path).suffix.lstrip(".").lower()
            if image_format == "jpg":
                image_format = "jpeg"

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

            # Call OpenRouter Vision API
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            }

            payload = {
                "model": self.model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": vision_prompt
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/{image_format};base64,{image_data}"
                                }
                            }
                        ]
                    }
                ]
            }

            response = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=60
            )
            response.raise_for_status()

            # Parse response
            response_data = response.json()
            result_text = response_data["choices"][0]["message"]["content"].strip()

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
            logger.debug(f"Raw response: {result_text if 'result_text' in locals() else 'N/A'}")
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
