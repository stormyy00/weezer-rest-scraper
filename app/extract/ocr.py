import pytesseract
from PIL import Image, ImageEnhance, ImageFilter
import requests
from pathlib import Path
import logging
from typing import Optional
import hashlib

from app.config import Config

logger = logging.getLogger(__name__)


class OCRExtractor:
    """Extract text from images using Tesseract OCR with enhanced preprocessing"""

    def __init__(self, use_preprocessing: bool = True):
        """
        Initialize OCR Extractor

        Args:
            use_preprocessing: Apply image preprocessing to improve OCR quality
        """
        # Configure Tesseract path if needed (macOS Homebrew default)
        # pytesseract.pytesseract.tesseract_cmd = '/usr/local/bin/tesseract'
        self.use_preprocessing = use_preprocessing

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

    def preprocess_image(self, image: Image.Image) -> Image.Image:
        """
        Preprocess image to improve Tesseract OCR accuracy

        Techniques applied:
        - Convert to grayscale for better contrast detection
        - Enhance contrast to make text stand out
        - Sharpen edges for clearer character boundaries
        - Upscale small images (OCR works better on larger images)

        Args:
            image: PIL Image object

        Returns:
            Preprocessed PIL Image
        """
        try:
            # Convert to grayscale (removes color noise)
            if image.mode != 'L':
                image = image.convert('L')

            # Increase contrast for better text detection
            enhancer = ImageEnhance.Contrast(image)
            image = enhancer.enhance(2.0)

            # Sharpen image to make edges clearer
            image = image.filter(ImageFilter.SHARPEN)

            # Resize if image is too small (OCR works better on larger images)
            if image.width < 1000:
                scale_factor = 1000 / image.width
                new_size = (int(image.width * scale_factor), int(image.height * scale_factor))
                image = image.resize(new_size, Image.Resampling.LANCZOS)
                logger.debug(f"Upscaled image to {new_size}")

            return image
        except Exception as e:
            logger.error(f"Image preprocessing failed: {e}")
            return image  # Return original if preprocessing fails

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

            # Apply preprocessing if enabled
            if self.use_preprocessing:
                image = self.preprocess_image(image)

            # Perform OCR with custom config for better accuracy
            # --oem 3: Use default OCR Engine Mode (LSTM neural net)
            # --psm 6: Assume uniform block of text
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


def extract_ocr_text(image_urls: list[str], use_preprocessing: bool = True) -> dict[str, str]:
    """
    Main entry point for OCR extraction

    Args:
        image_urls: List of image URLs
        use_preprocessing: Apply image preprocessing to improve quality (default: True)

    Returns:
        Dict mapping URL to extracted text
    """
    extractor = OCRExtractor(use_preprocessing=use_preprocessing)
    return extractor.extract_text_from_urls(image_urls)
