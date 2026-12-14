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

    # LLM API Configuration
    OPENROUTER_API_KEY: str = "OPENROUTER_API_KEY"  
    OPENROUTER_API_KEY_ALT: str = os.getenv("OPENROUTER_API_KEY_ALT", "")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")

    # Model fallback configuration (in priority order)
    LLM_MODELS: List[dict] = [
        {
            "provider": "openrouter",
            "model": "openai/gpt-oss-120b:free",
            "api_key_env": "OPENROUTER_API_KEY"
        },
        {
            "provider": "openrouter",
            "model": "meta-llama/llama-3.1-405b-instruct:free",
            "api_key_env": "OPENROUTER_API_KEY"
        },
        {
            "provider": "openrouter",
            "model": "openai/gpt-oss-20b:free",
            "api_key_env": "OPENROUTER_API_KEY"
        },
        {
            "provider": "openrouter",
            "model": "moonshotai/kimi-k2:free",
            "api_key_env": "OPENROUTER_API_KEY"
        },
        {
            "provider": "gemini",
            "model": "gemini-2.5-flash",
            "api_key_env": "GEMINI_API_KEY"
        },
        {
            "provider": "gemini",
            "model": "gemini-2.5-flash-lite",
            "api_key_env": "GEMINI_API_KEY"
        }
    ]

    # Paths
    PROJECT_ROOT: Path = Path(__file__).parent.parent
    CLUBS_CONFIG_PATH: Path = PROJECT_ROOT / "clubs.json"
    TEMP_IMAGE_DIR: Path = PROJECT_ROOT / "temp_images"

    # Instagram settings
    INSTAGRAM_HANDLES: List[str] = []
    MAX_POSTS_PER_HANDLE: int = 3
    DAYS_BACK: int = 3
    INSTAGRAM_HANDLE_DELAY: float = float(os.getenv("INSTAGRAM_HANDLE_DELAY", "2.5"))  # Base seconds between handles; actual wait is random between 1x and 2x
    INSTAGRAM_MAX_CONNECTION_ATTEMPTS: int = int(os.getenv("INSTAGRAM_MAX_CONNECTION_ATTEMPTS", "2"))
    # Cooldowns (seconds) before an Instagram job resumes after a rate limit; after the last one the job fails
    INSTAGRAM_COOLDOWNS: List[int] = [
        int(x) for x in os.getenv("INSTAGRAM_COOLDOWNS", "900,1800,3600").split(",") if x.strip()
    ]

    # Test console at /console (static page; API calls still use /api auth)
    ENABLE_CONSOLE: bool = os.getenv("ENABLE_CONSOLE", "true").lower() == "true"

    # Job runner
    JOB_POLL_SECONDS: float = float(os.getenv("JOB_POLL_SECONDS", "5"))
    # POST /api/clear wipes every table; off unless explicitly enabled (local testing only)
    ALLOW_CLEAR_ENDPOINT: bool = os.getenv("ALLOW_CLEAR_ENDPOINT", "false").lower() == "true"

    # r2 Storage settings
    R2_BUCKET_NAME: str = os.getenv("R2_BUCKET_NAME", "")
    R2_ACCESS_KEY_ID: str = os.getenv("R2_ACCESS_KEY_ID", "")
    R2_SECRET_ACCESS_KEY: str = os.getenv("R2_SECRET_ACCESS_KEY", "")
    R2_PUBLIC_URL: str = os.getenv("R2_PUBLIC_URL", "")
    R2_ACCOUNT_ID: str = os.getenv("R2_ACCOUNT_ID", "")

    # Auth settings
    AUTH_ENABLED: bool = os.getenv("AUTH_ENABLED", "false").lower() == "true"
    JWKS_URL: str = os.getenv("JWKS_URL", "http://localhost:3000/api/auth/jwks")
    FRONTEND_URL: str = os.getenv("FRONTEND_URL", "http://localhost:3000")

    # Scheduler settings
    SCHEDULER_INTERVAL_HOURS: int = 24

    # Processing settings
    MIN_CONFIDENCE_THRESHOLD: float = 0.3  # Below this, discard field

    # Queue processing settings
    QUEUE_BATCH_SIZE: int = int(os.getenv("QUEUE_BATCH_SIZE", "5"))
    QUEUE_MAX_ATTEMPTS: int = int(os.getenv("QUEUE_MAX_ATTEMPTS", "3"))

    # Batch extraction settings
    ENABLE_BATCH_EXTRACTION: bool = os.getenv("ENABLE_BATCH_EXTRACTION", "false").lower() == "true"
    BATCH_EXTRACTION_SIZE: int = int(os.getenv("BATCH_EXTRACTION_SIZE", "5"))

    # Rate limiting settings (seconds between API calls)
    # OpenRouter free tier: ~50 requests, so be conservative
    # Each post uses 2-3 API calls (vision + LLM, sometimes fallback models)
    # Safe processing: ~15-20 posts per hour with free tier
    VISION_API_DELAY: float = float(os.getenv("VISION_API_DELAY", "3.0"))  # 3 seconds between vision calls
    LLM_API_DELAY: float = float(os.getenv("LLM_API_DELAY", "2.0"))  # 2 seconds between LLM calls

    # Retry delays (seconds) - exponential backoff
    RETRY_DELAYS: List[int] = [300, 1800, 3600]  # 5min, 30min, 1hour

    @classmethod
    def load_clubs_config(cls) -> None:
        """Load Instagram handles from clubs.json"""
        if not cls.CLUBS_CONFIG_PATH.exists():
            raise FileNotFoundError(f"clubs.json not found at {cls.CLUBS_CONFIG_PATH}")

        with open(cls.CLUBS_CONFIG_PATH, "r") as f:
            config = json.load(f)

        cls.INSTAGRAM_HANDLES = config.get("instagram_handles", [])
        fetch_settings = config.get("fetch_settings", {})
        cls.MAX_POSTS_PER_HANDLE = fetch_settings.get("max_posts_per_handle", 10)
        cls.DAYS_BACK = fetch_settings.get("days_back", 7)

    @classmethod
    def validate(cls) -> None:
        """Validate configuration"""
        errors = []

        # Check if at least one LLM API key is configured
        has_llm_key = cls.OPENROUTER_API_KEY or cls.GEMINI_API_KEY
        if not has_llm_key:
            errors.append("Neither OPENROUTER_API_KEY nor GEMINI_API_KEY set in .env")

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
