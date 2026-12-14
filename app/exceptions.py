"""Custom exceptions for queue processing and API error handling"""


class RateLimitError(Exception):
    """Raised when API rate limit is hit (HTTP 429 or quota exceeded)"""
    pass


class TransientError(Exception):
    """Raised for temporary errors that should be retried (timeouts, connection errors)"""
    pass


class PermanentError(Exception):
    """Raised for errors that won't succeed on retry (invalid data, 400 Bad Request)"""
    pass


class InstagramRateLimitError(Exception):
    """Instagram refused requests (HTTP 429, or 401 "Please wait a few minutes").

    Raised instead of sleeping so a job can pause and resume later from the
    same handle.
    """

    def __init__(self, handle: str, message: str):
        super().__init__(f"Instagram rate limit at @{handle}: {message}")
        self.handle = handle
