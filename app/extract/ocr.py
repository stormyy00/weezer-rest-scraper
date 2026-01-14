import pytesseract
from PIL import Image
import requests
from pathlib import Path
import logging
from typing import Optional
import hashlib

from app.config import Config

logger = logging.getLogger(__name__)

class OCRExtractor:
    """Extract text from images using Tesseract OCR"""

    def __init__(self):
        # Configure Tesseract path if needed (macOS Homebrew default)
        # pytesseract.pytesseract.tesseract_cmd = '/usr/local/bin/tesseract'
        pass

    def download_image(self, url: str) -> Optional[Path]:
        """
        Download image from URL to temporary directory

        Args:
            url: Image URL

        Returns:
            Path to downloaded image or None if failed
        """
        try:
            # Generate filename from URL hash
            url_hash = hashlib.md5(url.encode()).hexdigest()
            extension = url.split('.')[-1].split('?')[0]  # Handle query params
            if extension not in ['jpg', 'jpeg', 'png', 'webp']:
                extension = 'jpg'

            filepath = Config.TEMP_IMAGE_DIR / f"{url_hash}.{extension}"

            # Skip if already downloaded
            if filepath.exists():
                return filepath

            # Download
            response = requests.get(url, timeout=10)
            response.raise_for_status()

            with open(filepath, 'wb') as f:
                f.write(response.content)

            logger.debug(f"Downloaded image: {filepath}")
            return filepath

        except Exception as e:
            logger.error(f"Failed to download image {url}: {e}")
            return None

    def extract_text_from_image(self, image_path: Path) -> str:
        """
        Extract text from image using Tesseract OCR

        Args:
            image_path: Path to image file

        Returns:
            Extracted text (empty string if failed)
        """
        try:
            # Open image
            image = Image.open(image_path)

            # Perform OCR with custom config for better accuracy
            custom_config = r'--oem 3 --psm 6'
            text = pytesseract.image_to_string(image, config=custom_config)

            # Clean up text
            text = text.strip()

            logger.debug(f"Extracted {len(text)} characters from {image_path}")
            return text

        except Exception as e:
            logger.error(f"OCR failed for {image_path}: {e}")
            return ""

    def extract_text_from_url(self, url: str) -> str:
        """
        Download image and extract text in one call

        Args:
            url: Image URL

        Returns:
            Extracted text (empty string if failed)
        """
        image_path = self.download_image(url)
        if image_path is None:
            return ""

        return self.extract_text_from_image(image_path)

    def extract_text_from_urls(self, urls: list[str]) -> dict[str, str]:
        """
        Extract text from multiple image URLs

        Args:
            urls: List of image URLs

        Returns:
            Dict mapping URL to extracted text
        """
        results = {}
        for url in urls:
            text = self.extract_text_from_url(url)
            results[url] = text

        return results

    def cleanup_temp_images(self) -> None:
        """Remove all temporary downloaded images"""
        try:
            for file in Config.TEMP_IMAGE_DIR.glob("*"):
                if file.is_file():
                    file.unlink()
            logger.info("Cleaned up temporary images")
        except Exception as e:
            logger.error(f"Failed to cleanup temp images: {e}")

def extract_ocr_text(image_urls: list[str]) -> dict[str, str]:
    """
    Main entry point for OCR extraction

    Args:
        image_urls: List of image URLs

    Returns:
        Dict mapping URL to extracted text
    """
    extractor = OCRExtractor()
    return extractor.extract_text_from_urls(image_urls)
