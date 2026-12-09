"""Error taxonomy.

Every failure inside a generation is mapped to one of these types. The split
between *transient* and *permanent* drives the retry policy:

- TransientError  -> retried with bounded exponential backoff (status `retrying`)
- PermanentError  -> fails immediately, never retried (bad input, auth, policy)

`user_message` is the only text that may reach API clients. Internal details
(provider payloads, stack traces, hostnames) stay in server logs.
"""

from __future__ import annotations


class GenerationError(Exception):
    """Base class. `code` is a stable machine-readable identifier."""

    code: str = "generation_error"
    retryable: bool = False

    def __init__(self, user_message: str, *, code: str | None = None, detail: str | None = None):
        super().__init__(user_message)
        self.user_message = user_message
        if code:
            self.code = code
        # `detail` is for logs only - never serialised into API responses.
        self.detail = detail


class TransientError(GenerationError):
    retryable = True
    code = "temporary_failure"


class PermanentError(GenerationError):
    retryable = False
    code = "permanent_failure"


# --- Provider ---------------------------------------------------------------
class ProviderTransientError(TransientError):
    code = "provider_unavailable"


class ProviderTimeoutError(TransientError):
    code = "provider_timeout"


class ProviderPermanentError(PermanentError):
    code = "provider_rejected"


# --- Source image -----------------------------------------------------------
class ImageFetchTransientError(TransientError):
    code = "image_unreachable"


class ImageValidationError(PermanentError):
    """The URL is unsafe, not an image, too large, or otherwise unusable."""

    code = "invalid_image"


# --- Creative ---------------------------------------------------------------
class GroundingError(PermanentError):
    code = "ungrounded_copy"


# --- Admission --------------------------------------------------------------
class CapacityExceededError(Exception):
    def __init__(self, retry_after_s: int):
        super().__init__("capacity exceeded")
        self.retry_after_s = retry_after_s


class IdempotencyConflictError(Exception):
    """Same Idempotency-Key re-used with a different request body."""


class InvalidStateError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message
