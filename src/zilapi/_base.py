"""Shared policy and transformations, without transport or filesystem IO."""

from __future__ import annotations

import logging
import math
import platform
import random
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import PurePath
from typing import Any, TypeVar
from urllib.parse import quote
from uuid import uuid4

import httpx

from . import errors
from ._version import __version__

MAX_RETRY_AFTER = 60
T = TypeVar("T")
logger = logging.getLogger("zilapi")
_SIGNED_QUERY = re.compile(r"(?i)(signature|x-amz-credential|x-amz-security-token|token|sig)=")


class _RedactSignedURLs(logging.Filter):
    """Strip query strings that carry signatures from httpx's own request log lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(_redact(arg) for arg in record.args)
        return True


def _redact(value: Any) -> Any:
    if isinstance(value, (httpx.URL, str)):
        text = str(value)
        if "?" in text and _SIGNED_QUERY.search(text.split("?", 1)[1]):
            return text.split("?", 1)[0] + "?[redacted]"
    return value


def install_log_redaction() -> None:
    """Add the redaction filter to httpx's loggers once (idempotent)."""
    for name in ("httpx", "httpcore"):
        target = logging.getLogger(name)
        if not any(isinstance(f, _RedactSignedURLs) for f in target.filters):
            target.addFilter(_RedactSignedURLs())


USER_AGENT = f"zilapi-python/{__version__} python/{platform.python_version()} httpx/{httpx.__version__}"
STATUS_ERRORS: dict[int, type[errors.APIStatusError]] = {
    400: errors.BadRequestError,
    401: errors.AuthenticationError,
    402: errors.InsufficientCreditError,
    403: errors.PermissionDeniedError,
    404: errors.NotFoundError,
    409: errors.ConflictError,
    410: errors.GoneError,
    413: errors.FileTooLargeError,
    415: errors.UnsupportedMediaTypeError,
    422: errors.UnprocessableEntityError,
    429: errors.RateLimitError,
}
CONTENT_TYPES = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "video/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".webm": "audio/webm",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".caf": "audio/x-caf",
    ".amr": "audio/amr",
    ".mka": "audio/x-matroska",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".wv": "audio/wavpack",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


class Multipart:
    """A multipart/form-data body held in memory, so a retried request resends the same bytes."""

    def __init__(self, data: Mapping[str, str], files: Mapping[str, tuple[str, bytes, str]]) -> None:
        self.data = dict(data)
        self.files = dict(files)


MISSING_KEY = (
    "Missing API key: pass api_key or set the ZILAPI_KEY environment variable "
    "(ZILAPI_API_KEY, the older name, also works)"
)


def resolve_config(api_key: str | None, base_url: str | None, env: Mapping[str, str]) -> tuple[str, str]:
    # ZILAPI_KEY is the name the docs use; ZILAPI_API_KEY is the older name and still read when it is unset.
    key = (env.get("ZILAPI_KEY") or env.get("ZILAPI_API_KEY")) if api_key is None else api_key
    if not key:
        raise errors.ZilAPIError(MISSING_KEY)
    base = (base_url or env.get("ZILAPI_BASE_URL") or "https://api.zilapi.com").rstrip("/")
    # The host only: request paths already start with /v1, so a copied ".../v1" base is trimmed too.
    if base.lower().endswith("/v1"):
        base = base[:-3].rstrip("/")
    return key, base


def timeout_value(timeout: float | httpx.Timeout) -> httpx.Timeout:
    return timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(timeout, connect=min(10, timeout))


def api_headers(key: str, defaults: Mapping[str, str] | None) -> httpx.Headers:
    headers = httpx.Headers(defaults)
    headers.update({"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": USER_AGENT})
    return headers


def idempotency_key(value: str | None, *, max_length: int = 255) -> str:
    key = str(uuid4()) if value is None else value
    if not key or len(key) > max_length:
        raise ValueError(f"idempotency_key must contain 1 to {max_length} characters")
    return key


def segment(value: str) -> str:
    # Dot-only segments must not be normalized by the URL parser.
    return quote(value, safe="").replace(".", "%2E") if value in (".", "..") else quote(value, safe="")


def model_path(model_id: str) -> str:
    if model_id.count("/") != 1:
        raise ValueError("model_id must have exactly one '/' (provider/model)")
    provider, model = model_id.split("/")
    return f"/v1/models/{segment(provider)}/{segment(model)}"


def content_type_for(filename: str, content_type: str | None) -> str:
    result = content_type or CONTENT_TYPES.get(PurePath(filename).suffix.lower())
    if not result:
        raise ValueError("Unknown extension; provide content_type explicitly")
    return result


def retry_after(headers: Mapping[str, str]) -> float | None:
    value = headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            seconds = (date - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return max(0, seconds) if math.isfinite(seconds) else None


def retry_delay(attempt: int, response: httpx.Response | None = None) -> float | None:
    if response is not None:
        if response.status_code != 429 and not 500 <= response.status_code <= 599:
            return None
        after = retry_after(response.headers)
        if after is not None:
            return after if after <= MAX_RETRY_AFTER else None
    ceiling = min(8.0, 0.5 * 2 ** min(attempt, 5))
    return random.uniform(ceiling / 2, ceiling)  # noqa: S311 - jitter is not cryptographic


def is_safe(method: str, headers: httpx.Headers) -> bool:
    return method == "GET" or (method == "POST" and "Idempotency-Key" in headers)


def status_error(response: httpx.Response, *, storage: bool = False) -> errors.APIStatusError:
    body: Any
    if storage:
        # Storage error bodies can echo the signed request; never keep them.
        body = f"Storage request failed with HTTP {response.status_code}"
    else:
        try:
            body = response.json()
        except ValueError:
            body = response.text
    cls = STATUS_ERRORS.get(
        response.status_code,
        errors.InternalServerError if response.status_code >= 500 else errors.APIStatusError,
    )
    headers = httpx.Headers({"X-Request-Id": response.headers.get("X-Request-Id", "")}) if storage else None
    error = cls(status=response.status_code, body=body, headers=headers or response.headers)
    if isinstance(error, errors.RateLimitError):
        error.retry_after = retry_after(response.headers)
    return error


class ResponseBody(dict[str, Any]):
    """A decoded success body that remembers its status and headers for error reporting."""

    status: int = 200
    headers: httpx.Headers = httpx.Headers()


def success_body(response: httpx.Response) -> ResponseBody:
    """Decode a successful API response, turning non-JSON bodies into SDK errors."""
    if not response.content and response.status_code == 204:
        body: Any = {}
    else:
        try:
            body = response.json()
        except ValueError:
            body = None
    if not isinstance(body, dict):
        raise errors.APIResponseValidationError(
            status=response.status_code, body=response.text[:500], headers=response.headers
        )
    result = ResponseBody(body)
    result.status = response.status_code
    result.headers = response.headers
    return result


def parse(parser: Callable[[Mapping[str, Any]], T], data: Mapping[str, Any]) -> T:
    """Build a typed object, reporting missing or malformed fields as an SDK error."""
    try:
        return parser(data)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise errors.APIResponseValidationError(
            status=getattr(data, "status", 200),
            body=dict(data),
            headers=getattr(data, "headers", httpx.Headers()),
            detail=f"The API response is missing or has an invalid field ({type(exc).__name__}: {exc})",
        ) from exc


def connection_error(exc: httpx.TransportError, url: str) -> errors.APIConnectionError:
    cls = errors.APITimeoutError if isinstance(exc, httpx.TimeoutException) else errors.APIConnectionError
    return cls("Request timed out" if cls is errors.APITimeoutError else "Connection failed", request=url)


def log_request(
    method: str,
    url: str,
    attempt: int,
    response: httpx.Response | None = None,
    delay: float | None = None,
    *,
    storage: bool = False,
) -> None:
    parsed = httpx.URL(url)
    location = f"{parsed.scheme}://{parsed.host}" if storage else parsed.raw_path.decode("ascii")
    logger.debug(
        "%s %s status=%s request_id=%s attempt=%s retry_delay=%s",
        method,
        location,
        response.status_code if response is not None else None,
        response.headers.get("X-Request-Id") if response is not None else None,
        attempt + 1,
        delay,
    )


def poll_delay(elapsed: float, timeout: float | None, interval: float) -> float:
    return interval if timeout is None else min(interval, max(0, timeout - elapsed))


def validate_poll(timeout: float | None, *intervals: float) -> None:
    if timeout is not None and (timeout < 0 or not math.isfinite(timeout)):
        raise ValueError("timeout must be finite and nonnegative, or None")
    if any(value <= 0 or not math.isfinite(value) for value in intervals):
        raise ValueError("poll intervals must be finite and positive")
