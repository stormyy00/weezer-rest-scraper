"""
LLM client with automatic fallback support for OpenRouter and Gemini
"""
import logging
from typing import Optional, List, Dict, Any
import time
from google import genai
from openai import OpenAI
from app.config import Config
from app.exceptions import RateLimitError

logger = logging.getLogger(__name__)


class LLMClient:
    """Multi-provider LLM client with automatic fallback"""

    # Class variable for rate limiting
    last_request_time = None

    def __init__(self):
        self.current_model_index = 0
        self.models = Config.LLM_MODELS
        self._validate_models()

    def _validate_models(self):
        """Ensure at least one model has a valid API key"""
        for model_config in self.models:
            api_key_env = model_config["api_key_env"]
            if api_key_env == "OPENROUTER_API_KEY" and Config.OPENROUTER_API_KEY:
                return
            if api_key_env == "GEMINI_API_KEY" and Config.GEMINI_API_KEY:
                return
        raise ValueError("No valid API keys found for any configured LLM model")

    def _get_api_key(self, model_config: dict) -> Optional[str]:
        """Get API key for a model config"""
        if model_config["api_key_env"] == "OPENROUTER_API_KEY":
            return Config.OPENROUTER_API_KEY
        elif model_config["api_key_env"] == "GEMINI_API_KEY":
            return Config.GEMINI_API_KEY
        return None

    def _call_openrouter(
        self, model: str, api_key: str, prompt: str, **kwargs
    ) -> Optional[str]:
        """Call OpenRouter API with rate limiting"""
        # Rate limiting throttle - ensure minimum delay between API calls
        if LLMClient.last_request_time is not None:
            elapsed = time.time() - LLMClient.last_request_time
            if elapsed < Config.LLM_API_DELAY:
                sleep_time = Config.LLM_API_DELAY - elapsed
                logger.debug(f"Rate limiting: sleeping {sleep_time:.2f}s before LLM API call")
                time.sleep(sleep_time)

        try:
            client = OpenAI(
                base_url="https://openrouter.ai/api/v1", api_key=api_key
            )

            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                **kwargs
            )

            # Update last request time
            LLMClient.last_request_time = time.time()

            return response.choices[0].message.content

        except Exception as e:
            # Check for rate limit errors
            error_str = str(e).lower()
            if "429" in error_str or "rate limit" in error_str or "quota" in error_str:
                logger.error(f"OpenRouter rate limit exceeded for model {model}")
                raise RateLimitError(f"OpenRouter rate limit exceeded for {model}")

            logger.error(f"OpenRouter API error for model {model}: {e}")
            return None

    def _call_gemini(
        self, model: str, api_key: str, prompt: str, **kwargs
    ) -> Optional[str]:
        """Call Google Gemini API"""
        try:
            client = genai.Client(api_key=api_key)
            config = kwargs.pop("config", None)
            response = client.models.generate_content(model=model, contents=prompt, config=config)
            return response.text

        except Exception as e:
            logger.error(f"Gemini API error for model {model}: {e}")
            return None

    def generate(self, prompt: str, **kwargs) -> str:
        """
        Generate text with automatic fallback to next model on failure

        Args:
            prompt: Text prompt
            **kwargs: Additional provider-specific arguments

        Returns:
            Generated text

        Raises:
            RuntimeError: If all models fail
        """
        errors = []

        for i, model_config in enumerate(self.models):
            api_key = self._get_api_key(model_config)
            if not api_key:
                logger.debug(
                    f"Skipping model {model_config['model']} - no API key configured"
                )
                continue

            provider = model_config["provider"]
            model = model_config["model"]

            logger.info(
                f"Attempting LLM generation with {provider}/{model} (attempt {i + 1}/{len(self.models)})"
            )

            try:
                if provider == "openrouter":
                    result = self._call_openrouter(model, api_key, prompt, **kwargs)
                elif provider == "gemini":
                    result = self._call_gemini(model, api_key, prompt, **kwargs)
                else:
                    logger.warning(f"Unknown provider: {provider}")
                    continue

                if result:
                    if i > 0:
                        logger.info(
                            f"Successfully failed over to {provider}/{model} after {i} failed attempts"
                        )
                    return result
                else:
                    errors.append(f"{provider}/{model}: returned empty result")

            except Exception as e:
                error_msg = f"{provider}/{model}: {str(e)}"
                errors.append(error_msg)
                logger.warning(f"Model failed: {error_msg}")
                continue

        # All models failed
        error_summary = "\n".join(errors)
        raise RuntimeError(
            f"All LLM models failed. Errors:\n{error_summary}"
        )
