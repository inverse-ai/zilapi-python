"""Exceptions raised by the SDK."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from .types import File, Job


class ZilAPIError(Exception):
    """Base exception for SDK failures."""


class APIConnectionError(ZilAPIError):
    """An API connection failed; request contains a URL without query parameters."""

    def __init__(self, message: str, *, request: str) -> None:
        self.request = str(httpx.URL(request).copy_with(query=None, fragment=None))
        super().__init__(message)


class APITimeoutError(APIConnectionError):
    """An API request timed out."""


class IncompleteDownloadError(APIConnectionError):
    """A download kept ending short of the expected size; nothing was written at the destination."""

    def __init__(self, *, request: str, received_bytes: int, expected_bytes: int) -> None:
        self.received_bytes = received_bytes
        self.expected_bytes = expected_bytes
        super().__init__(
            f"Download incomplete: received {received_bytes} of {expected_bytes} bytes", request=request
        )


class APIStatusError(ZilAPIError):
    """A non-success HTTP response, with problem details when available."""

    def __init__(self, *, status: int, body: Any, headers: httpx.Headers) -> None:
        self.status = status
        self.body = body
        self.headers = headers
        problem = body if isinstance(body, dict) else {}
        self.code: str | None = problem.get("code")
        self.title: str | None = problem.get("title")
        self.detail: str = problem.get("detail") or (str(body)[:200] if not problem else "")
        self.type: str | None = problem.get("type")
        self.request_id: str | None = problem.get("request_id") or headers.get("X-Request-Id")
        super().__init__(f"{status} {self.code}: {self.detail} (request_id={self.request_id})")


class APIResponseValidationError(APIStatusError):
    """A success status whose body is not the expected JSON object (for example a proxy HTML page
    or an empty or incomplete body)."""

    def __init__(self, *, status: int, body: Any, headers: httpx.Headers, detail: str | None = None) -> None:
        super().__init__(status=status, body=body, headers=headers)
        self.code = "invalid_response"
        self.detail = detail or "The API response was not a JSON object"
        self.args = (f"{status} {self.code}: {self.detail} (request_id={self.request_id})",)


class BadRequestError(APIStatusError):
    """The request is invalid (400)."""


class AuthenticationError(APIStatusError):
    """The API key is missing or invalid (401)."""


class PermissionDeniedError(APIStatusError):
    """The key cannot perform this operation (403)."""


class NotFoundError(APIStatusError):
    """The resource does not exist (404)."""


class ConflictError(APIStatusError):
    """The resource state conflicts with this request (409)."""


class GoneError(APIStatusError):
    """The resource has expired (410)."""


class InsufficientCreditError(APIStatusError):
    """The account needs more credit (402)."""


class FileTooLargeError(APIStatusError):
    """The upload exceeds a size limit (413)."""


class UnsupportedMediaTypeError(APIStatusError):
    """The media type is unsupported (415)."""


class UnprocessableEntityError(APIStatusError):
    """The request cannot be processed (422)."""


class RateLimitError(APIStatusError):
    """A rate or quota limit was reached (429)."""

    retry_after: float | None = None


class InternalServerError(APIStatusError):
    """The API or storage server failed (5xx)."""


class UploadError(ZilAPIError):
    """A storage PUT failed; signed URLs are never included."""

    def __init__(
        self, message: str, *, part_number: int | None = None, status_code: int | None = None
    ) -> None:
        self.part_number = part_number
        self.status_code = status_code
        super().__init__(message)


class FileRejectedError(ZilAPIError):
    """File validation failed or the file was deleted."""

    def __init__(self, file: File) -> None:
        self.file = file
        self.code = "deleted" if file.status == "deleted" else file.error.code if file.error else "rejected"
        self.message = file.error.message if file.error else f"File {file.status}"
        super().__init__(f"{self.code}: {self.message}")


class WaitTimeoutError(ZilAPIError, TimeoutError):
    """Polling timed out; last is the last observed resource."""

    def __init__(self, last: File | Job) -> None:
        self.last = last
        super().__init__(f"Timed out waiting for {last.id} (status={last.status})")


class JobFailedError(ZilAPIError):
    """A job's output was requested, but the job did not succeed (failed, canceled, or still running)."""

    def __init__(self, job: Job) -> None:
        self.job = job
        self.code = job.error.code if job.error else job.status
        self.message = job.error.message if job.error else f"Job {job.id} is {job.status}"
        super().__init__(f"{self.code}: {self.message}")
