from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from typing import TYPE_CHECKING, Any, BinaryIO

from .._base import idempotency_key as make_key
from .._base import parse, poll_delay, segment, validate_poll
from .._uploads import Source, aput, put
from ..errors import FileRejectedError, UploadError, WaitTimeoutError
from ..types import File

if TYPE_CHECKING:
    from .._client import AsyncZilAPI, ZilAPI


def _path(file_id: str) -> str:
    return f"/v1/files/{segment(file_id)}"


def _ready(file: File) -> bool:
    if file.status in ("rejected", "deleted"):
        raise FileRejectedError(file)
    return file.is_ready


def _upload_plan(created: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
    file_id = created["id"]
    upload = created.get("upload")
    if not isinstance(file_id, str):
        raise TypeError("file id must be a string")
    if upload is not None:
        required = ("url", "headers") if upload["method"] == "PUT" else ("part_size", "parts")
        missing = [name for name in required if name not in upload]
        if missing:
            raise KeyError(missing[0])
    return file_id, upload


def _check_resumable(file_id: str, created: Mapping[str, Any]) -> None:
    status = created.get("status")
    if status == "uploading":
        raise UploadError(
            f"The upload window for file {file_id} has expired; "
            "create the file again with a new idempotency key"
        )
    if status == "deleted":
        raise UploadError(
            f"File {file_id} was deleted (for example after a failed upload) and cannot be resumed; "
            "create the file again with a new idempotency key"
        )


class Files:
    def __init__(self, client: ZilAPI) -> None:
        self._client = client

    def create(
        self,
        file: str | os.PathLike[str] | bytes | BinaryIO,
        *,
        filename: str | None = None,
        content_type: str | None = None,
        wait: bool = True,
        timeout: float = 600.0,
        upload_concurrency: int = 4,
        idempotency_key: str | None = None,
    ) -> File:
        """Upload audio, video or an image and optionally wait for validation."""
        if upload_concurrency < 1:
            raise ValueError("upload_concurrency must be positive")
        validate_poll(timeout)
        source = Source(file, filename, content_type)
        key = make_key(idempotency_key, max_length=246)  # Reserve nine characters for :complete.
        created = self._client._request(
            "POST",
            "/v1/files",
            json={
                "filename": source.filename,
                "size_bytes": source.size,
                "content_type": source.content_type,
            },
            headers={"Idempotency-Key": key},
        )
        file_id, upload = parse(_upload_plan, created)
        if upload is None:  # Replayed key: the upload already reached the server, or its window expired.
            _check_resumable(file_id, created)
            current = self.retrieve(file_id)
            return self._wait(file_id, timeout, current) if wait else current
        body: dict[str, Any] = {}
        self._client._storage_client()  # Initialize before any worker threads.
        try:
            if upload["method"] == "PUT":
                put(self._client, source, upload["url"], upload["headers"])
            else:
                part_size: int = upload["part_size"]
                failed = threading.Event()

                def send(part: dict[str, Any]) -> dict[str, Any] | None:
                    if failed.is_set():  # Another part failed for good; skip queued parts.
                        return None
                    number: int = part["part_number"]
                    offset = (number - 1) * part_size
                    try:
                        etag = put(
                            self._client,
                            source,
                            part["url"],
                            {},
                            offset=offset,
                            length=min(part_size, source.size - offset),
                            part_number=number,
                        )
                    except BaseException:
                        failed.set()
                        raise
                    return {"part_number": number, "etag": etag}

                with ThreadPoolExecutor(max_workers=upload_concurrency) as pool:
                    parts = [part for part in pool.map(send, upload["parts"]) if part is not None]
                body["parts"] = sorted(parts, key=lambda part: part["part_number"])
        except UploadError:
            with suppress(Exception):
                self.delete(file_id)
            raise
        completed = parse(
            File.from_dict,
            self._client._request(
                "POST",
                _path(file_id) + "/complete",
                json=body,
                headers={"Idempotency-Key": f"{key}:complete"},
            ),
        )
        return self._wait(file_id, timeout, completed) if wait else completed

    def retrieve(self, file_id: str) -> File:
        """Retrieve a file's metadata and validation status."""
        return parse(File.from_dict, self._client._request("GET", _path(file_id)))

    def delete(self, file_id: str) -> None:
        """Delete a file that is not in use."""
        self._client._request("DELETE", _path(file_id))

    def wait_until_ready(self, file_id: str, *, timeout: float = 600.0) -> File:
        """Poll until the file is ready, rejected, deleted, or the deadline passes."""
        validate_poll(timeout)
        return self._wait(file_id, timeout)

    def _wait(self, file_id: str, timeout: float, last: File | None = None) -> File:
        start = self._client._monotonic()
        delay = 0.5
        while True:
            if last is not None:
                if _ready(last):
                    return last
                elapsed = self._client._monotonic() - start
                if elapsed >= timeout:
                    raise WaitTimeoutError(last)
                self._client._sleep(poll_delay(elapsed, timeout, delay))
                delay = min(5, delay * 1.5)
                if self._client._monotonic() - start >= timeout:
                    raise WaitTimeoutError(last)
            last = self.retrieve(file_id)


class AsyncFiles:
    def __init__(self, client: AsyncZilAPI) -> None:
        self._client = client

    async def create(
        self,
        file: str | os.PathLike[str] | bytes | BinaryIO,
        *,
        filename: str | None = None,
        content_type: str | None = None,
        wait: bool = True,
        timeout: float = 600.0,
        upload_concurrency: int = 4,
        idempotency_key: str | None = None,
    ) -> File:
        """Upload audio, video or an image and optionally wait for validation."""
        if upload_concurrency < 1:
            raise ValueError("upload_concurrency must be positive")
        validate_poll(timeout)
        source = Source(file, filename, content_type)
        key = make_key(idempotency_key, max_length=246)  # Reserve nine characters for :complete.
        created = await self._client._request(
            "POST",
            "/v1/files",
            json={
                "filename": source.filename,
                "size_bytes": source.size,
                "content_type": source.content_type,
            },
            headers={"Idempotency-Key": key},
        )
        file_id, upload = parse(_upload_plan, created)
        if upload is None:  # Replayed key: the upload already reached the server, or its window expired.
            _check_resumable(file_id, created)
            current = await self.retrieve(file_id)
            return await self._wait(file_id, timeout, current) if wait else current
        body: dict[str, Any] = {}
        try:
            if upload["method"] == "PUT":
                await aput(self._client, source, upload["url"], upload["headers"])
            else:
                part_size: int = upload["part_size"]
                semaphore = asyncio.Semaphore(upload_concurrency)
                failed = False

                async def send(part: dict[str, Any]) -> dict[str, Any] | None:
                    nonlocal failed
                    async with semaphore:
                        if failed:  # Another part failed for good; skip queued parts.
                            return None
                        number: int = part["part_number"]
                        offset = (number - 1) * part_size
                        try:
                            etag = await aput(
                                self._client,
                                source,
                                part["url"],
                                {},
                                offset=offset,
                                length=min(part_size, source.size - offset),
                                part_number=number,
                            )
                        except BaseException:
                            failed = True
                            raise
                        return {"part_number": number, "etag": etag}

                # Settle every in-flight PUT before deleting a failed upload.
                results = await asyncio.gather(
                    *(send(part) for part in upload["parts"]), return_exceptions=True
                )
                parts = []
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
                    if result is not None:
                        parts.append(result)
                body["parts"] = sorted(parts, key=lambda part: part["part_number"])
        except UploadError:
            with suppress(Exception):
                await self.delete(file_id)
            raise
        completed = parse(
            File.from_dict,
            await self._client._request(
                "POST",
                _path(file_id) + "/complete",
                json=body,
                headers={"Idempotency-Key": f"{key}:complete"},
            ),
        )
        return await self._wait(file_id, timeout, completed) if wait else completed

    async def retrieve(self, file_id: str) -> File:
        """Retrieve a file's metadata and validation status."""
        return parse(File.from_dict, await self._client._request("GET", _path(file_id)))

    async def delete(self, file_id: str) -> None:
        """Delete a file that is not in use."""
        await self._client._request("DELETE", _path(file_id))

    async def wait_until_ready(self, file_id: str, *, timeout: float = 600.0) -> File:
        """Poll until the file is ready, rejected, deleted, or the deadline passes."""
        validate_poll(timeout)
        return await self._wait(file_id, timeout)

    async def _wait(self, file_id: str, timeout: float, last: File | None = None) -> File:
        start = self._client._monotonic()
        delay = 0.5
        while True:
            if last is not None:
                if _ready(last):
                    return last
                elapsed = self._client._monotonic() - start
                if elapsed >= timeout:
                    raise WaitTimeoutError(last)
                await self._client._sleep(poll_delay(elapsed, timeout, delay))
                delay = min(5, delay * 1.5)
                if self._client._monotonic() - start >= timeout:
                    raise WaitTimeoutError(last)
            last = await self.retrieve(file_id)
