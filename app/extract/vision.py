from PIL import Image
from pathlib import Path
import logging
from typing import Optional, Dict
import json
import base64
import requests
import numpy as np
import time

from app.config import Config
from app.extract.ocr import OCRExtractor
from app.exceptions import RateLimitError

logger = logging.getLogger(__name__)


class VisionInterpreter:
    """Use OpenRouter Vision (Qwen VL with Llama/Qwen fallbacks) to understand flyer images"""

    # Class variable for rate limiting
    last_request_time = None

    def __init__(self):
        self.ocr_extractor = OCRExtractor()
        self.api_key = Config.OPENROUTER_API_KEY

        # Free vision models on OpenRouter (in order of preference)
        self.primary_model = "qwen/qwen-2.5-vl-7b-instruct:free"
        # Fallback options (larger models, better quality but may be slower)
        self.fallback_models = [
            "meta-llama/llama-3.2-11b-vision-instruct:free",  # Llama 3.2 Vision 11B
            "qwen/qwen-2.5-vl-32b-instruct:free",  # Qwen 2.5 VL 32B (larger, more capable)
        ]

        if not self.api_key:
            logger.warning("No OpenRouter API key - vision interpretation will be disabled")

    def _call_vision_api(self, image_data: str, image_format: str, model: str) -> Optional[Dict]:
        """
        Internal method to call vision API with a specific model

        Args:
            image_data: Base64 encoded image data
            image_format: Image format (jpeg, png, etc.)
            model: Model identifier to use

        Returns:
            Dict with interpretation or None if failed
        """
        vision_prompt = """
        You are analyzing an event flyer image. Your task is to extract structured event information by understanding BOTH the visual layout and text content.

        CRITICAL INSTRUCTIONS:
        1. Look at the VISUAL HIERARCHY - the largest/most prominent text is usually the event title
        2. Identify DATE/TIME information (look for day of week, month, date, time formats like "10PM" or "9:00 PM")
        3. Find LOCATION/VENUE information (venue names, addresses, "at", "@" symbols)
        4. Identify PERFORMERS/ARTISTS/DJs (names, lineup information)
        5. Use visual cues: titles are typically largest, dates often have calendar icons, venues have location markers

        INFERENCE RULES:
        - If you see large prominent text without other context, it's likely the EVENT TITLE
        - Text near calendar icons or formatted as dates (MM/DD, "Friday", "Jan 15") is the DATE
        - Text with "@" or "at" prefix, or venue-style names (ends in "Club", "Hall", "Center") is the LOCATION
        - Multiple names listed together are likely PERFORMERS
        - Always infer the title from the most visually prominent text, even if it's not explicitly labeled

        Return your analysis as a JSON object:
        {
            "title": "The most prominent/largest text on the flyer (REQUIRED - always infer this)",
            "date_time_raw": "Date and time exactly as shown (e.g., 'Friday, Jan 15, 2026, 10PM')",
            "location": "Venue name or location",
            "performers": ["List", "of", "performers"],
            "visual_style": "Brief description of design style",
            "prominent_text": ["Text", "elements", "in", "order", "of", "visual", "prominence"]
        }

        IMPORTANT: You MUST attempt to extract a title by identifying the most prominent text. Do not return null for title unless the image is completely unreadable.

        Return ONLY valid JSON, no additional text.
        """

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        payload = {
            "model": model,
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

        # Rate limiting throttle - ensure minimum delay between API calls
        if VisionInterpreter.last_request_time is not None:
            elapsed = time.time() - VisionInterpreter.last_request_time
            if elapsed < Config.VISION_API_DELAY:
                sleep_time = Config.VISION_API_DELAY - elapsed
                logger.debug(f"Rate limiting: sleeping {sleep_time:.2f}s before API call")
                time.sleep(sleep_time)

        try:
            response = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=60
            )

            # Update last request time
            VisionInterpreter.last_request_time = time.time()

            # Check for rate limit error
            if response.status_code == 429:
                logger.error(f"OpenRouter rate limit exceeded for {model}")
                raise RateLimitError(f"OpenRouter rate limit exceeded for {model}")

            response.raise_for_status()

            # Parse response
            response_data = response.json()

            # Check if response has expected structure
            if "choices" not in response_data or not response_data["choices"]:
                logger.error(f"Unexpected API response format from {model}: {response_data}")
                if "error" in response_data:
                    logger.error(f"API error from {model}: {response_data['error']}")
                return None

            result_text = response_data["choices"][0]["message"]["content"].strip()

            # Clean markdown code blocks if present
            if result_text.startswith("```json"):
                result_text = result_text.split("```json")[1]
            if result_text.endswith("```"):
                result_text = result_text.rsplit("```", 1)[0]
            result_text = result_text.strip()

            result = json.loads(result_text)
            logger.info(f"Vision interpretation successful with {model}")
            logger.debug(f"Vision result from {model}: {result}")
            return result

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Vision API JSON response from {model}: {e}")
            logger.debug(f"Raw response: {result_text if 'result_text' in locals() else 'N/A'}")
            return None
        except requests.exceptions.RequestException as e:
            logger.error(f"API request failed for {model}: {e}")
            return None
        except Exception as e:
            logger.error(f"Vision API call failed for {model}: {e}")
            return None

    def interpret_flyer_image(self, image_url: str) -> Optional[Dict]:
        """
        Analyze flyer image with OpenRouter Vision (Qwen VL with Gemma 3 fallback)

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

            # Resize image for vision API to reduce payload size
            # This helps avoid timeout errors while maintaining readability for the model
            MAX_VISION_SIZE = 768  # Max dimension in pixels

            # Open and resize image using numpy for better performance
            with Image.open(image_path) as img:
                # Convert to RGB if necessary (handle RGBA, palette, etc.)
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")

                # Get original dimensions
                width, height = img.size

                # Calculate new dimensions (maintain aspect ratio)
                if width > MAX_VISION_SIZE or height > MAX_VISION_SIZE:
                    if width > height:
                        new_width = MAX_VISION_SIZE
                        new_height = int(height * (MAX_VISION_SIZE / width))
                    else:
                        new_height = MAX_VISION_SIZE
                        new_width = int(width * (MAX_VISION_SIZE / height))

                    # Resize using PIL with high-quality LANCZOS resampling
                    resized_img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
                    logger.debug(f"Resized image from {width}x{height} to {new_width}x{new_height}")
                else:
                    # Image is already small enough
                    resized_img = img
                    logger.debug(f"Image already within size limits: {width}x{height}")

                # Save resized image to temporary file for encoding
                resized_path = Path(image_path).parent / f"resized_{Path(image_path).name}"
                resized_img.save(resized_path, format="JPEG", quality=85, optimize=True)

            # Convert resized image to base64
            with open(resized_path, "rb") as img_file:
                image_data = base64.b64encode(img_file.read()).decode("utf-8")

            # Clean up resized temporary file
            try:
                resized_path.unlink()
            except Exception as e:
                logger.warning(f"Failed to delete resized temp file {resized_path}: {e}")

            # Use JPEG format for vision API (resized images are always saved as JPEG)
            image_format = "jpeg"

            # Try primary model (Qwen 7B) first
            logger.info(f"Attempting vision interpretation with primary model: {self.primary_model}")
            result = self._call_vision_api(image_data, image_format, self.primary_model)

            # If primary model fails, try fallback models
            if result is None and self.fallback_models:
                for fallback_model in self.fallback_models:
                    logger.warning(f"Primary model {self.primary_model} failed, trying fallback: {fallback_model}")
                    result = self._call_vision_api(image_data, image_format, fallback_model)

                    if result is not None:
                        logger.info(f"Fallback model {fallback_model} succeeded for {image_url}")
                        break
                    else:
                        logger.warning(f"Fallback model {fallback_model} also failed")

                if result is None:
                    logger.error(f"All vision models failed for {image_url}")
                    return None
            elif result is None:
                logger.error(f"Vision model {self.primary_model} failed and no fallbacks configured")
                return None

            return result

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
