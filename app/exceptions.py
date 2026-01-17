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
