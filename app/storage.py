"""
Cloudflare R2 Storage operations
"""
import os
import boto3
from botocore.client import Config as BotoConfig
import httpx
import logging
from typing import Optional
from pathlib import Path
from app.config import Config

logger = logging.getLogger(__name__)

class R2Storage:
    """Cloudflare R2 Storage client (S3-compatible)"""

    def __init__(self, bucket_name: Optional[str] = None):
        self.bucket_name = bucket_name or Config.R2_BUCKET_NAME 
        self.account_id = Config.R2_ACCOUNT_ID
        self.access_key_id = Config.R2_ACCESS_KEY_ID
        self.secret_access_key = Config.R2_SECRET_ACCESS_KEY
        self.public_url = Config.R2_PUBLIC_URL

        # Validate credentials
        if not all([self.account_id, self.access_key_id, self.secret_access_key]):
            raise ValueError(
                "R2 credentials not configured. Set R2_ACCOUNT_ID, "
                "R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY in environment"
            )

        # Initialize S3 client
        endpoint_url = f"https://{self.account_id}.r2.cloudflarestorage.com"
        self.client = boto3.client(
            's3',
            endpoint_url=endpoint_url,
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            config=BotoConfig(signature_version='s3v4'),
            region_name='auto'
        )
        logger.info(f"R2 Storage initialized for bucket: {self.bucket_name}")

    def upload_file(self, file_path: str, destination_path: str, content_type: Optional[str] = None) -> str:
        """
        Upload a local file to R2

        Args:
            file_path: Path to local file
            destination_path: Destination key in R2 bucket
            content_type: Optional content type (auto-detected if not provided)

        Returns:
            Public URL of uploaded file
        """
        try:
            # Detect content type from file extension if not provided
            if not content_type:
                ext = Path(file_path).suffix.lower()
                content_type_map = {
                    '.jpg': 'image/jpeg',
                    '.jpeg': 'image/jpeg',
                    '.png': 'image/png',
                    '.gif': 'image/gif',
                    '.webp': 'image/webp',
                    '.svg': 'image/svg+xml',
                }
                content_type = content_type_map.get(ext, 'application/octet-stream')

            # Upload file
            with open(file_path, 'rb') as f:
                self.client.put_object(
                    Bucket=self.bucket_name,
                    Key=destination_path,
                    Body=f,
                    ContentType=content_type
                )

            logger.info(f"Uploaded {file_path} to R2: {destination_path}")
            return self._get_public_url(destination_path)

        except Exception as e:
            logger.error(f"Failed to upload file to R2: {e}")
            raise

    def upload_bytes(self, data: bytes, destination_path: str, content_type: str = 'application/octet-stream') -> str:
        """
        Upload bytes directly to R2

        Args:
            data: Bytes to upload
            destination_path: Destination key in R2 bucket
            content_type: Content type

        Returns:
            Public URL of uploaded file
        """
        try:
            self.client.put_object(
                Bucket=self.bucket_name,
                Key=destination_path,
                Body=data,
                ContentType=content_type
            )

            logger.info(f"Uploaded {len(data)} bytes to R2: {destination_path}")
            return self._get_public_url(destination_path)

        except Exception as e:
            logger.error(f"Failed to upload bytes to R2: {e}")
            raise

    def upload_from_url(self, image_url: str, destination_path: str) -> str:
        """
        Download image from URL and upload to R2

        Args:
            image_url: Source image URL
            destination_path: Destination key in R2 bucket

        Returns:
            Public URL of uploaded image
        """
        try:
            # Download image
            response = httpx.get(image_url, follow_redirects=True, timeout=30.0)
            response.raise_for_status()
            image_data = response.content
            content_type = response.headers.get('content-type', 'image/jpeg')

            # Upload to R2
            return self.upload_bytes(image_data, destination_path, content_type)

        except Exception as e:
            logger.error(f"Failed to upload image from URL to R2: {e}")
            raise

    def delete_file(self, key: str) -> bool:
        """
        Delete file from R2

        Args:
            key: Object key in R2 bucket

        Returns:
            True if successful
        """
        try:
            self.client.delete_object(Bucket=self.bucket_name, Key=key)
            logger.info(f"Deleted from R2: {key}")
            return True
        except Exception as e:
            logger.error(f"Failed to delete from R2: {e}")
            return False

    def file_exists(self, key: str) -> bool:
        """
        Check if file exists in R2

        Args:
            key: Object key in R2 bucket

        Returns:
            True if file exists
        """
        try:
            self.client.head_object(Bucket=self.bucket_name, Key=key)
            return True
        except:
            return False

    def _get_public_url(self, key: str) -> str:
        """
        Get public URL for an R2 object

        Args:
            key: Object key in R2 bucket

        Returns:
            Public URL
        """
        if self.public_url:
            return f"{self.public_url}/{key}"
        else:
            # Fallback to R2 URL (may not be public)
            return f"https://{self.bucket_name}.{self.account_id}.r2.cloudflarestorage.com/{key}"


# ============================================================================
# CONVENIENCE FUNCTIONS
# ============================================================================

def upload_logo_to_r2(image_url: str, org_id: str, filename: str = "logo.jpg") -> str:
    """
    Upload organization logo to R2 from URL

    Args:
        image_url: Source logo URL
        org_id: Organization ID (for folder structure)
        filename: Filename in R2

    Returns:
        Public URL of uploaded logo, or original URL on error
    """
    try:
        storage = R2Storage()
        key = f"logos/{org_id}/{filename}"
        return storage.upload_from_url(image_url, key)
    except Exception as e:
        logger.error(f"Failed to upload logo to R2: {e}")
        # Return original URL as fallback
        return image_url


def upload_flyer_to_r2(image_url: str, event_id: str, filename: str = None) -> str:
    """
    Upload event flyer to R2 from URL

    Args:
        image_url: Source flyer URL
        event_id: Event ID (for folder structure)
        filename: Optional filename (auto-generated from URL if not provided)

    Returns:
        Public URL of uploaded flyer, or original URL on error
    """
    try:
        from urllib.parse import urlparse
        from pathlib import Path

        storage = R2Storage()

        # Generate filename from URL if not provided
        if not filename:
            parsed = urlparse(image_url)
            filename = Path(parsed.path).name or "flyer.jpg"

        key = f"flyers/{event_id}/{filename}"
        return storage.upload_from_url(image_url, key)
    except Exception as e:
        logger.error(f"Failed to upload flyer to R2: {e}")
        # Return original URL as fallback
        return image_url


# Initialize default storage instance
try:
    default_storage = R2Storage()
except ValueError as e:
    logger.warning(f"R2 Storage not initialized: {e}")
    default_storage = None
