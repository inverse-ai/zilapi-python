"""Image jobs: background removal (``POST /v1/image/remove-background``, model ``zilapi/bgr-1.0``).

The API is asynchronous (create a job, then poll or take a webhook, then download). ``remove_background``
waits for the job by default with a short poll cadence suited to images (they finish in seconds), and
returns a :class:`BackgroundRemoval` that knows how to save or read its two outputs: ``image``, the cut-out
(PNG, RGBA, straight alpha, the input's upright size) and ``mask``, the alpha matte (8-bit greyscale PNG).
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from .._base import Multipart, parse, validate_poll
from .._base import idempotency_key as make_key
from .._uploads import Source
from ..errors import JobFailedError
from ..types import File, Job, JobError, JobOutputFile

if TYPE_CHECKING:
    from .._client import AsyncZilAPI, ZilAPI

# The model used before 0.5.1 by default; requests now omit `model`, so the API picks the task default.
BGR_MODEL = "zilapi/bgr-1.0"
PATH = "/v1/image/remove-background"
# Images take seconds, so poll every second for the first minute, then every five seconds. The
# default deadline leaves room for a queue; WaitTimeoutError carries the last job to resume from.
WAIT_TIMEOUT = 600.0
POLL_INITIAL = 1.0
POLL_INITIAL_PERIOD = 60.0
POLL_INTERVAL = 5.0
# Local images up to this size go in one multipart request, held in memory so a retry resends the
# same bytes. Larger ones use the streamed presigned upload (files.create) and are passed by file ID,
# so memory stays bounded and the multipart body cap (25 MB with a test key) never applies. This
# picks a transport only: the server still enforces the image limits either way.
INLINE_MAX_BYTES = 20 * 1024 * 1024
FILE_KEY_MAX = 246  # files.create reserves nine characters for its ":complete" key.


def _request(
    image: str | os.PathLike[str] | bytes | BinaryIO | None,
    file: str | File | None,
    input_url: str | None,
    filename: str | None,
    content_type: str | None,
    model: str | None,
    webhook_url: str | None,
    end_user: str | None,
) -> tuple[dict[str, Any], Multipart | None, bool]:
    """Build the JSON body (``file`` / ``input_url``) or the multipart body (a small local ``image``).

    Returns ``(json, multipart, upload)``: ``upload`` is True for a large local image, which the caller
    uploads with ``files.create`` and then adds as ``file`` to the JSON fields. The server validates the
    image (type, size, pixels); the SDK only infers the content type from the filename.
    """
    if sum(value is not None for value in (image, file, input_url)) != 1:
        raise ValueError("pass exactly one of image, file or input_url")
    fields: dict[str, str] = {}
    for name, value in (("model", model), ("webhook_url", webhook_url), ("end_user", end_user)):
        if value is not None:
            fields[name] = value
    if image is None:
        body: dict[str, Any] = (
            {"file": file.id if isinstance(file, File) else file}
            if file is not None
            else {"input_url": input_url}
        )
        return {**body, **fields}, None, False
    source = Source(image, filename, content_type)
    if source.size > INLINE_MAX_BYTES:
        return fields, None, True
    # Images are small (tens of MB at most), so the part is read into memory once: a retried request
    # resends identical bytes, which the server's idempotency check (name, size, type, SHA-256) requires.
    data = b"".join(source.chunks())
    return {}, Multipart(fields, {"file": (source.filename, data, source.content_type)}), False


def _file_key(key: str) -> str:
    """The upload's idempotency key, derived from the job's so a retried call reuses the same file."""
    suffix = ":file"
    if len(key) + len(suffix) <= FILE_KEY_MAX:
        return key + suffix
    return hashlib.sha256(key.encode()).hexdigest() + suffix


def _require(job: Job, name: str) -> None:
    # A payment_required job (bill after) goes to the output endpoint, which pays it first or answers 402.
    if job.status not in ("succeeded", "payment_required"):
        raise JobFailedError(job)
    if job.output is not None and job.output.files and job.output.file(name) is None:
        raise ValueError(f"job {job.id} has no {name!r} output")


@dataclass(frozen=True)
class _Result:
    job: Job

    @property
    def id(self) -> str:
        """The job ID (``job_…``)."""
        return self.job.id

    @property
    def status(self) -> str:
        """The job status; ``succeeded`` once both outputs are stored."""
        return self.job.status

    @property
    def succeeded(self) -> bool:
        """Whether the cut-out and mask are ready to download."""
        return self.job.succeeded

    @property
    def error(self) -> JobError | None:
        """Why the job failed (for example ``invalid_image`` or ``image_too_large``), else None."""
        return self.job.error

    @property
    def image(self) -> JobOutputFile | None:
        """The ``image`` output (the cut-out PNG), once the job succeeded."""
        return self.job.output.file("image") if self.job.output is not None else None

    @property
    def mask(self) -> JobOutputFile | None:
        """The ``mask`` output (the greyscale alpha matte PNG), once the job succeeded."""
        return self.job.output.file("mask") if self.job.output is not None else None

    @property
    def expires_at(self) -> datetime | None:
        """When the outputs are deleted (24 hours after success)."""
        return self.job.output.expires_at if self.job.output is not None else None


@dataclass(frozen=True)
class BackgroundRemoval(_Result):
    """A background removal job with helpers to wait for it and save or read its outputs."""

    _client: ZilAPI = field(repr=False, compare=False)

    def wait(self, *, timeout: float | None = WAIT_TIMEOUT) -> BackgroundRemoval:
        """Poll until the job finishes (every second for a minute, then every five seconds)."""
        if self.job.is_terminal:
            return self
        job = self._client.jobs.wait(
            self.job,
            timeout=timeout,
            initial_interval=POLL_INITIAL,
            initial_period=POLL_INITIAL_PERIOD,
            interval=POLL_INTERVAL,
        )
        return BackgroundRemoval(job, self._client)

    def refresh(self) -> BackgroundRemoval:
        """Fetch the job's current state once."""
        return BackgroundRemoval(self._client.jobs.retrieve(self.job.id), self._client)

    def save(self, path: str | os.PathLike[str], *, overwrite: bool = False) -> Path:
        """Save the cut-out PNG (RGBA) to ``path``; a directory uses the server's ``<stem>-cutout.png``."""
        return self._save("image", path, overwrite)

    def save_mask(self, path: str | os.PathLike[str], *, overwrite: bool = False) -> Path:
        """Save the mask PNG (8-bit greyscale) to ``path``; a directory uses ``<stem>-mask.png``."""
        return self._save("mask", path, overwrite)

    def read(self) -> bytes:
        """Download the cut-out PNG into memory."""
        return self._read("image")

    def read_mask(self) -> bytes:
        """Download the mask PNG into memory."""
        return self._read("mask")

    def _ready(self, name: str) -> Job:
        """The job to download from; a payment_required job is paid first, then re-read for its sizes."""
        _require(self.job, name)
        if self.job.status != "payment_required":
            return self.job
        self._client.jobs.output(self.job.id, name=name)  # Pays from credit, or raises 402.
        job = self._client.jobs.retrieve(self.job.id)
        if job.output is None:
            raise JobFailedError(job)
        return job

    def _save(self, name: str, path: str | os.PathLike[str], overwrite: bool) -> Path:
        return self._client.jobs.download(self._ready(name), path, overwrite=overwrite, name=name)

    def _read(self, name: str) -> bytes:
        job = self._ready(name)
        # Reuse the size-checked, retried download; the temporary directory is private to this call.
        with tempfile.TemporaryDirectory(prefix="zilapi-") as directory:
            target = Path(directory) / "output.png"
            self._client.jobs.download(job, target, name=name)
            return target.read_bytes()


@dataclass(frozen=True)
class AsyncBackgroundRemoval(_Result):
    """A background removal job with async helpers to wait for it and save or read its outputs."""

    _client: AsyncZilAPI = field(repr=False, compare=False)

    async def wait(self, *, timeout: float | None = WAIT_TIMEOUT) -> AsyncBackgroundRemoval:
        """Poll until the job finishes (every second for a minute, then every five seconds)."""
        if self.job.is_terminal:
            return self
        job = await self._client.jobs.wait(
            self.job,
            timeout=timeout,
            initial_interval=POLL_INITIAL,
            initial_period=POLL_INITIAL_PERIOD,
            interval=POLL_INTERVAL,
        )
        return AsyncBackgroundRemoval(job, self._client)

    async def refresh(self) -> AsyncBackgroundRemoval:
        """Fetch the job's current state once."""
        return AsyncBackgroundRemoval(await self._client.jobs.retrieve(self.job.id), self._client)

    async def save(self, path: str | os.PathLike[str], *, overwrite: bool = False) -> Path:
        """Save the cut-out PNG (RGBA) to ``path``; a directory uses the server's ``<stem>-cutout.png``."""
        return await self._save("image", path, overwrite)

    async def save_mask(self, path: str | os.PathLike[str], *, overwrite: bool = False) -> Path:
        """Save the mask PNG (8-bit greyscale) to ``path``; a directory uses ``<stem>-mask.png``."""
        return await self._save("mask", path, overwrite)

    async def read(self) -> bytes:
        """Download the cut-out PNG into memory."""
        return await self._read("image")

    async def read_mask(self) -> bytes:
        """Download the mask PNG into memory."""
        return await self._read("mask")

    async def _ready(self, name: str) -> Job:
        """The job to download from; a payment_required job is paid first, then re-read for its sizes."""
        _require(self.job, name)
        if self.job.status != "payment_required":
            return self.job
        await self._client.jobs.output(self.job.id, name=name)  # Pays from credit, or raises 402.
        job = await self._client.jobs.retrieve(self.job.id)
        if job.output is None:
            raise JobFailedError(job)
        return job

    async def _save(self, name: str, path: str | os.PathLike[str], overwrite: bool) -> Path:
        return await self._client.jobs.download(await self._ready(name), path, overwrite=overwrite, name=name)

    async def _read(self, name: str) -> bytes:
        job = await self._ready(name)
        with tempfile.TemporaryDirectory(prefix="zilapi-") as directory:
            target = Path(directory) / "output.png"
            await self._client.jobs.download(job, target, name=name)
            return target.read_bytes()


class Images:
    def __init__(self, client: ZilAPI) -> None:
        self._client = client

    def remove_background(
        self,
        image: str | os.PathLike[str] | bytes | BinaryIO | None = None,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        filename: str | None = None,
        content_type: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        wait: bool = True,
        timeout: float | None = WAIT_TIMEOUT,
        idempotency_key: str | None = None,
    ) -> BackgroundRemoval:
        """Remove an image's background (the API's default model unless ``model`` is given; $0.01 per image).

        Pass exactly one input: ``image`` (a local path, bytes or a seekable binary stream, sent in one
        multipart request; above 20 MiB it is streamed with ``files.create`` instead), ``file`` (an
        uploaded file's ID) or ``input_url`` (an https URL the API
        fetches). The server checks the image (PNG, JPEG or WebP, its size and pixel limits). With
        ``wait=True`` (the default) the job is polled until it finishes; failed jobs are returned, not
        raised (see ``.succeeded`` and ``.error``), and saving their outputs raises ``JobFailedError``.
        """
        if wait:
            validate_poll(timeout)
        body, multipart, upload = _request(
            image, file, input_url, filename, content_type, model, webhook_url, end_user
        )
        key = make_key(idempotency_key)
        if upload:
            assert image is not None  # noqa: S101 - _request returns upload only for a local image.
            uploaded = self._client.files.create(
                image,
                filename=filename,
                content_type=content_type,
                wait=False,
                idempotency_key=_file_key(key),
            )
            body = {"file": uploaded.id, **body}
        job = parse(
            Job.from_dict,
            self._client._request(
                "POST",
                PATH,
                json=body if multipart is None else None,
                multipart=multipart,
                headers={"Idempotency-Key": key},
            ),
        )
        result = BackgroundRemoval(job, self._client)
        return result.wait(timeout=timeout) if wait else result


class AsyncImages:
    def __init__(self, client: AsyncZilAPI) -> None:
        self._client = client

    async def remove_background(
        self,
        image: str | os.PathLike[str] | bytes | BinaryIO | None = None,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        filename: str | None = None,
        content_type: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        wait: bool = True,
        timeout: float | None = WAIT_TIMEOUT,
        idempotency_key: str | None = None,
    ) -> AsyncBackgroundRemoval:
        """Remove an image's background (the API's default model unless ``model`` is given; $0.01 per image).

        Pass exactly one input: ``image`` (a local path, bytes or a seekable binary stream, sent in one
        multipart request; above 20 MiB it is streamed with ``files.create`` instead), ``file`` (an
        uploaded file's ID) or ``input_url`` (an https URL the API
        fetches). The server checks the image (PNG, JPEG or WebP, its size and pixel limits). With
        ``wait=True`` (the default) the job is polled until it finishes; failed jobs are returned, not
        raised (see ``.succeeded`` and ``.error``), and saving their outputs raises ``JobFailedError``.
        The local file is read synchronously, like other async uploads in this SDK.
        """
        if wait:
            validate_poll(timeout)
        body, multipart, upload = _request(
            image, file, input_url, filename, content_type, model, webhook_url, end_user
        )
        key = make_key(idempotency_key)
        if upload:
            assert image is not None  # noqa: S101 - _request returns upload only for a local image.
            uploaded = await self._client.files.create(
                image,
                filename=filename,
                content_type=content_type,
                wait=False,
                idempotency_key=_file_key(key),
            )
            body = {"file": uploaded.id, **body}
        job = parse(
            Job.from_dict,
            await self._client._request(
                "POST",
                PATH,
                json=body if multipart is None else None,
                multipart=multipart,
                headers={"Idempotency-Key": key},
            ),
        )
        result = AsyncBackgroundRemoval(job, self._client)
        return await result.wait(timeout=timeout) if wait else result
