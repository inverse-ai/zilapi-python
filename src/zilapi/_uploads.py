"""Bounded upload readers and retryable storage PUTs."""

from __future__ import annotations

import os
import threading
from collections.abc import AsyncGenerator, Generator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import httpx

from ._base import content_type_for, log_request, retry_delay
from .errors import UploadError

if TYPE_CHECKING:
    from ._client import AsyncZilAPI, ZilAPI


class Source:
    def __init__(
        self, file: str | os.PathLike[str] | bytes | BinaryIO, filename: str | None, content_type: str | None
    ) -> None:
        self.path: Path | None = None
        self.data: bytes | None = None
        self.stream: BinaryIO | None = None
        self.start = 0
        self.lock = threading.Lock()
        if isinstance(file, (str, os.PathLike)):
            self.path = Path(file)
            filename = filename or self.path.name
            self.size = self.path.stat().st_size
        elif isinstance(file, bytes):
            self.data = file
            self.size = len(file)
        else:
            self.stream = file
            if not file.seekable():
                raise ValueError("Binary streams must be seekable")
            # Like httpx and requests, upload from the stream's current position to its end.
            self.start = file.tell()
            try:
                self.size = file.seek(0, os.SEEK_END) - self.start
            finally:
                file.seek(self.start)
            name = getattr(file, "name", None)
            if filename is None and isinstance(name, (str, os.PathLike)):
                filename = Path(name).name
        if not filename:
            raise ValueError("filename is required")
        if self.size <= 0:
            raise ValueError("File size must be greater than zero (empty file)")
        self.filename = filename
        self.content_type = content_type_for(filename, content_type)

    def chunks(self, offset: int = 0, length: int | None = None) -> Generator[bytes, None, None]:
        remaining = self.size - offset if length is None else length
        if self.data is not None:
            yield memoryview(self.data)[offset : offset + remaining].tobytes()
        elif self.path is not None:
            with self.path.open("rb") as stream:
                stream.seek(offset)
                while remaining:
                    chunk = stream.read(min(65536, remaining))
                    if not chunk:
                        raise UploadError("Upload source ended before its declared size")
                    remaining -= len(chunk)
                    yield chunk
        elif self.stream is not None:
            while remaining:
                with self.lock:
                    position = self.stream.tell()
                    try:
                        self.stream.seek(self.start + offset)
                        chunk = self.stream.read(min(65536, remaining))
                    finally:
                        self.stream.seek(position)
                if not chunk:
                    raise UploadError("Upload source ended before its declared size")
                remaining -= len(chunk)
                offset += len(chunk)
                yield chunk

    async def achunks(self, offset: int, length: int) -> AsyncGenerator[bytes, None]:
        chunks = self.chunks(offset, length)
        try:
            while True:
                chunk = next(chunks, b"")
                if not chunk:
                    break
                yield chunk
        finally:
            chunks.close()


def put(
    client: ZilAPI,
    source: Source,
    url: str,
    headers: Mapping[str, str],
    *,
    offset: int = 0,
    length: int | None = None,
    part_number: int | None = None,
) -> str:
    size = source.size if length is None else length
    merged = httpx.Headers(headers)
    merged["Content-Length"] = str(size)
    for attempt in range(4):
        response = None
        chunks = source.chunks(offset, size)
        try:
            content = (
                source.data if source.data is not None and offset == 0 and size == source.size else chunks
            )
            response = client._storage_client().put(url, headers=merged, content=content)
        except httpx.TransportError:
            delay = retry_delay(attempt) if attempt < 3 else None
        except OSError:
            raise UploadError("Could not read upload source", part_number=part_number) from None
        else:
            if response.is_success:
                log_request("PUT", url, attempt, response, storage=True)
                etag = response.headers.get("ETag")
                if part_number is not None and etag is None:
                    raise UploadError(
                        "Storage response is missing ETag",
                        part_number=part_number,
                        status_code=response.status_code,
                    )
                return etag or ""
            delay = retry_delay(attempt, response) if attempt < 3 else None
        finally:
            chunks.close()
        log_request("PUT", url, attempt, response, delay, storage=True)
        if delay is None:
            raise UploadError(
                "Storage upload failed",
                part_number=part_number,
                status_code=response.status_code if response is not None else None,
            ) from None
        client._sleep(delay)
    raise RuntimeError("Unreachable retry state")


async def aput(
    client: AsyncZilAPI,
    source: Source,
    url: str,
    headers: Mapping[str, str],
    *,
    offset: int = 0,
    length: int | None = None,
    part_number: int | None = None,
) -> str:
    size = source.size if length is None else length
    merged = httpx.Headers(headers)
    merged["Content-Length"] = str(size)
    for attempt in range(4):
        response = None
        chunks = source.achunks(offset, size)
        try:
            content = (
                source.data if source.data is not None and offset == 0 and size == source.size else chunks
            )
            response = await client._storage_client().put(url, headers=merged, content=content)
        except httpx.TransportError:
            delay = retry_delay(attempt) if attempt < 3 else None
        except OSError:
            raise UploadError("Could not read upload source", part_number=part_number) from None
        else:
            if response.is_success:
                log_request("PUT", url, attempt, response, storage=True)
                etag = response.headers.get("ETag")
                if part_number is not None and etag is None:
                    raise UploadError(
                        "Storage response is missing ETag",
                        part_number=part_number,
                        status_code=response.status_code,
                    )
                return etag or ""
            delay = retry_delay(attempt, response) if attempt < 3 else None
        finally:
            await chunks.aclose()
        log_request("PUT", url, attempt, response, delay, storage=True)
        if delay is None:
            raise UploadError(
                "Storage upload failed",
                part_number=part_number,
                status_code=response.status_code if response is not None else None,
            ) from None
        await client._sleep(delay)
    raise RuntimeError("Unreachable retry state")
