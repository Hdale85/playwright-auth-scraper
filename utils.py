"""
Shared utilities: user agent rotation, exponential backoff, helpers.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from functools import wraps
from typing import Any, Callable, Optional, TypeVar

logger = logging.getLogger(__name__)

# ── User-agent pool ────────────────────────────────────────────────────────────

USER_AGENTS: list[str] = [
    # Chrome 120 / Windows
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    # Chrome 119 / macOS
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    # Firefox 121 / Windows
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) "
    "Gecko/20100101 Firefox/121.0",
    # Firefox 120 / macOS
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.1; rv:120.0) "
    "Gecko/20100101 Firefox/120.0",
    # Safari 17 / macOS
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_1) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.1 Safari/605.1.15",
    # Edge 120 / Windows
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0",
    # Chrome 118 / Linux
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36",
]

# ── Viewport pool ──────────────────────────────────────────────────────────────

VIEWPORTS: list[dict[str, int]] = [
    {"width": 1920, "height": 1080},
    {"width": 1440, "height": 900},
    {"width": 1366, "height": 768},
    {"width": 1280, "height": 800},
    {"width": 1536, "height": 864},
    {"width": 2560, "height": 1440},
]


def random_user_agent() -> str:
    """Return a random user agent string."""
    return random.choice(USER_AGENTS)


def random_viewport() -> dict[str, int]:
    """Return a random viewport dimensions dict."""
    return random.choice(VIEWPORTS)


# ── Delay helpers ──────────────────────────────────────────────────────────────

async def human_delay(min_s: float = 1.0, max_s: float = 3.0) -> None:
    """Async sleep for a random human-like duration."""
    delay = random.uniform(min_s, max_s)
    logger.debug("Sleeping %.2fs", delay)
    await asyncio.sleep(delay)


# ── Exponential backoff ────────────────────────────────────────────────────────

F = TypeVar("F", bound=Callable[..., Any])


def async_retry(
    max_attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    exceptions: tuple[type[Exception], ...] = (Exception,),
) -> Callable[[F], F]:
    """
    Decorator that retries an async function with exponential back-off + jitter.

    Args:
        max_attempts: Maximum number of total attempts (including the first).
        base_delay:   Initial delay in seconds before the first retry.
        max_delay:    Cap on back-off delay.
        exceptions:   Exception types that trigger a retry.
    """

    def decorator(func: F) -> F:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            last_exc: Exception | None = None
            for attempt in range(1, max_attempts + 1):
                try:
                    return await func(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    if attempt == max_attempts:
                        logger.error(
                            "%s failed after %d attempts: %s",
                            func.__name__,
                            max_attempts,
                            exc,
                        )
                        raise
                    delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
                    jitter = random.uniform(0, delay * 0.25)
                    wait = delay + jitter
                    logger.warning(
                        "%s attempt %d/%d failed (%s). Retrying in %.2fs …",
                        func.__name__,
                        attempt,
                        max_attempts,
                        exc,
                        wait,
                    )
                    await asyncio.sleep(wait)
            raise RuntimeError("Unreachable") from last_exc  # pragma: no cover

        return wrapper  # type: ignore[return-value]

    return decorator


# ── Misc helpers ───────────────────────────────────────────────────────────────

def safe_int(value: Optional[str], default: int = 0) -> int:
    """Parse an integer from a string, returning *default* on failure."""
    if value is None:
        return default
    try:
        return int(value.replace(",", "").strip())
    except (ValueError, AttributeError):
        return default


def timestamp_slug() -> str:
    """Return a filesystem-safe UTC timestamp string like '20240115_153042'."""
    return time.strftime("%Y%m%d_%H%M%S", time.gmtime())
