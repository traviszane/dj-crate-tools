class RateLimitError(Exception):
    """Raised by adapters for retryable errors (HTTP 429, 503, quota exhausted)."""
