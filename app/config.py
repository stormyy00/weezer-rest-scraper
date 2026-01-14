import json
import os
from typing import List
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

class Config:
    """Application configuration"""

    # DATABASE settings
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")

    # Gemini API
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = "gemini-2.5-flash-lite"

    # Paths
    PROJECT_ROOT: Path = Path(__file__).parent.parent
    CLUBS_CONFIG_PATH: Path = PROJECT_ROOT / "clubs.json"
    TEMP_IMAGE_DIR: Path = PROJECT_ROOT / "temp_images"

    # Instagram settings
    INSTAGRAM_HANDLES: List[str] = []
    MAX_POSTS_PER_HANDLE: int = 10
    DAYS_BACK: int = 7

    # r2 Storage settings
    R2_BUCKET_NAME: str = os.getenv("R2_BUCKET_NAME", "")
    R2_ACCESS_KEY: str = os.getenv("R2_ACCESS_KEY", "")
    R2_SECRET_KEY: str = os.getenv("R2_SECRET_KEY", "")
    R2_ENDPOINT_URL: str = os.getenv("R2_ENDPOINT_URL", "")
    R2_ACCOUNT_ID: str = os.getenv("R2_ACCOUNT_ID", "")

    # Scheduler settings
    SCHEDULER_INTERVAL_HOURS: int = 24

    # Processing settings
    MIN_CONFIDENCE_THRESHOLD: float = 0.3  # Below this, discard field

    @classmethod
    def load_clubs_config(cls) -> None:
        """Load Instagram handles from clubs.json"""
        if not cls.CLUBS_CONFIG_PATH.exists():
            raise FileNotFoundError(
                f"clubs.json not found at {cls.CLUBS_CONFIG_PATH}"
            )

        with open(cls.CLUBS_CONFIG_PATH, 'r') as f:
            config = json.load(f)

        cls.INSTAGRAM_HANDLES = config.get("instagram_handles", [])
        fetch_settings = config.get("fetch_settings", {})
        cls.MAX_POSTS_PER_HANDLE = fetch_settings.get(
            "max_posts_per_handle", 10
        )
        cls.DAYS_BACK = fetch_settings.get("days_back", 7)

    @classmethod
    def validate(cls) -> None:
        """Validate configuration"""
        errors = []

        if not cls.GEMINI_API_KEY:
            errors.append("GEMINI_API_KEY not set in .env")

        if not cls.INSTAGRAM_HANDLES:
            errors.append("No Instagram handles configured in clubs.json")

        if errors:
            raise ValueError("Configuration errors:\n" + "\n".join(errors))

    @classmethod
    def ensure_temp_dir(cls) -> None:
        """Create temp image directory if it doesn't exist"""
        cls.TEMP_IMAGE_DIR.mkdir(exist_ok=True)

# Initialize configuration on import
try:
    Config.load_clubs_config()
    Config.validate()
    Config.ensure_temp_dir()
except Exception as e:
    print(f"Warning: Configuration error: {e}")
    print("Some features may not work correctly.")
