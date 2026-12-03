"""Atomic, streamed downloads from signed storage links."""

from __future__ import annotations

import io
import os
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from ._base import connection_error, log_request, retry_delay, status_error
from .errors import IncompleteDownloadError
from .types import OutputLink

# Refresh a signed link this close to its expiry before retrying with it.
REFRESH_MARGIN = timedelta(seconds=60)

if TYPE_CHECKING:
    from ._client import AsyncZilAPI, ZilAPI


def _target(path: str | os.PathLike[str], link: OutputLink, overwrite: bool) -> Path:
    target = Path(path)
    if target.is_dir():
        name = link.filename.replace("\\", "/").rsplit("/", 1)[-1]
        if name in ("", ".", ".."):
            raise ValueError("Output filename must have a valid basename")
        target = target / name
    if target.exists() and not overwrite:
        raise FileExistsError(target)
    return target


def _temporary(directory: Path) -> tuple[Path, io.BufferedWriter]:
    """Create a private-named temp file with normal umask-based permissions (not mkstemp's 0600)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for _ in range(100):
        path = directory / f".zilapi-{secrets.token_hex(8)}"
        try:
            descriptor = os.open(path, flags, 0o666)
        except FileExistsError:
            continue
        return path, os.fdopen(descriptor, "wb")
    raise FileExistsError(directory / ".zilapi-*")


def _place(temporary: Path, target: Path, overwrite: bool) -> None:
    if overwrite:
        os.replace(temporary, target)
        return
    try:
        os.link(temporary, target)  # Atomic and fails if another writer created the target meanwhile.
    except FileExistsError:
        raise FileExistsError(target) from None
    except OSError:  # Filesystems without hard links.
        if target.exists():
            raise FileExistsError(target) from None
        os.replace(temporary, target)


SIGNATURE_STATUSES = (400, 401, 403)


class _Short(Exception):
    """Internal: the body was incomplete. ``wire`` is True when it disagreed with its own Content-Length."""

    def __init__(self, received: int, expected: int, *, wire: bool) -> None:
        super().__init__(received, expected)
        self.received = received
        self.expected = expected
        self.wire = wire


def _verify(response: httpx.Response, written: int, expected: int | None) -> None:
    """Raise _Short when the body is shorter or longer than announced or than the stored output."""
    length = response.headers.get("Content-Length", "")
    received = response.num_bytes_downloaded  # Raw bytes on the wire, as Content-Length counts them.
    if length.isdigit() and int(length) != received:
        raise _Short(received, int(length), wire=True)
    if expected is not None and written != expected:
        raise _Short(written, expected, wire=False)


def _partial(response: httpx.Response | None, written: int, expected: int | None) -> _Short | None:
    """For a connection drop after some bytes arrived: what was received against what was expected."""
    if response is None or response.num_bytes_downloaded == 0:
        return None
    if expected is not None:
        return _Short(written, expected, wire=False)
    length = response.headers.get("Content-Length", "")
    return _Short(response.num_bytes_downloaded, int(length), wire=True) if length.isdigit() else None


def _expiring(link: OutputLink) -> bool:
    return link.expires_at - datetime.now(timezone.utc) <= REFRESH_MARGIN


class _Policy:
    """Retry decisions for one download. Each returns (delay, refresh_link) or (None, False) to give up.

    - Transport drops and bodies that disagree with their Content-Length: the client's retry limit; the
      link is refreshed only when it is about to expire.
    - A storage 400/401/403 (usually an expired signature): one retry with a fresh link, and only when
      the link is near expiry or this is the first failure.
    - A body that matches its Content-Length but not the stored size: one retry with a fresh link.
    - 429/5xx: the client's retry limit and Retry-After, as before.
    """

    def __init__(self, retries: int, can_refresh: bool) -> None:
        self.retries = retries
        self.can_refresh = can_refresh
        self.signature_retried = False
        self.size_retried = False

    def status(self, attempt: int, link: OutputLink, response: httpx.Response) -> tuple[float | None, bool]:
        if attempt >= self.retries:
            return None, False
        if response.status_code in SIGNATURE_STATUSES:
            if not self.can_refresh or self.signature_retried or not (attempt == 0 or _expiring(link)):
                return None, False
            self.signature_retried = True
            return retry_delay(attempt), True
        return retry_delay(attempt, response), self.can_refresh and _expiring(link)

    def short(self, attempt: int, link: OutputLink, short: _Short) -> tuple[float | None, bool]:
        if attempt >= self.retries:
            return None, False
        if not short.wire:
            if self.size_retried:
                return None, False
            self.size_retried = True
            return retry_delay(attempt), self.can_refresh
        return retry_delay(attempt), self.can_refresh and _expiring(link)

    def transport(self, attempt: int, link: OutputLink) -> tuple[float | None, bool]:
        if attempt >= self.retries:
            return None, False
        return retry_delay(attempt), self.can_refresh and _expiring(link)


def _incomplete(link: OutputLink, short: _Short) -> IncompleteDownloadError:
    return IncompleteDownloadError(
        request=link.url, received_bytes=short.received, expected_bytes=short.expected
    )


def download(
    client: ZilAPI,
    link: OutputLink,
    path: str | os.PathLike[str],
    overwrite: bool,
    *,
    expected_size: int | None = None,
    refresh: Callable[[], OutputLink] | None = None,
) -> Path:
    """Stream to a temp file, verify its size, and rename it into place; retry short or failed bodies."""
    target = _target(path, link, overwrite)
    policy = _Policy(client.max_retries, refresh is not None)
    for attempt in range(client.max_retries + 1):
        temporary: Path | None = None
        response: httpx.Response | None = None
        written = 0
        try:
            with client._storage_client().stream("GET", link.url) as response:
                if response.is_success:
                    temporary, out = _temporary(target.parent)
                    with out:
                        for chunk in response.iter_bytes():
                            out.write(chunk)
                            written += len(chunk)
                    _verify(response, written, expected_size)
                    _place(temporary, target, overwrite)
                    log_request("GET", link.url, attempt, response, storage=True)
                    return target
                response.read()
                delay, renew = policy.status(attempt, link, response)
                if delay is None:
                    log_request("GET", link.url, attempt, response, storage=True)
                    raise status_error(response, storage=True)
        except _Short as short:
            delay, renew = policy.short(attempt, link, short)
            if delay is None:
                log_request("GET", link.url, attempt, response, storage=True)
                raise _incomplete(link, short) from None
        except httpx.TransportError as exc:
            delay, renew = policy.transport(attempt, link)
            if delay is None:
                log_request("GET", link.url, attempt, storage=True)
                partial = _partial(response, written, expected_size)
                if partial is not None:
                    raise _incomplete(link, partial) from None
                raise connection_error(exc, link.url) from None  # the cause holds the signed URL
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        log_request("GET", link.url, attempt, response, delay, storage=True)
        client._sleep(delay)
        if renew and refresh is not None:
            link = refresh()
    raise RuntimeError("Unreachable retry state")


async def adownload(
    client: AsyncZilAPI,
    link: OutputLink,
    path: str | os.PathLike[str],
    overwrite: bool,
    *,
    expected_size: int | None = None,
    refresh: Callable[[], Awaitable[OutputLink]] | None = None,
) -> Path:
    """Async twin of ``download``."""
    target = _target(path, link, overwrite)
    policy = _Policy(client.max_retries, refresh is not None)
    for attempt in range(client.max_retries + 1):
        temporary: Path | None = None
        response: httpx.Response | None = None
        written = 0
        try:
            async with client._storage_client().stream("GET", link.url) as response:
                if response.is_success:
                    temporary, out = _temporary(target.parent)
                    with out:
                        async for chunk in response.aiter_bytes():
                            out.write(chunk)
                            written += len(chunk)
                    _verify(response, written, expected_size)
                    _place(temporary, target, overwrite)
                    log_request("GET", link.url, attempt, response, storage=True)
                    return target
                await response.aread()
                delay, renew = policy.status(attempt, link, response)
                if delay is None:
                    log_request("GET", link.url, attempt, response, storage=True)
                    raise status_error(response, storage=True)
        except _Short as short:
            delay, renew = policy.short(attempt, link, short)
            if delay is None:
                log_request("GET", link.url, attempt, response, storage=True)
                raise _incomplete(link, short) from None
        except httpx.TransportError as exc:
            delay, renew = policy.transport(attempt, link)
            if delay is None:
                log_request("GET", link.url, attempt, storage=True)
                partial = _partial(response, written, expected_size)
                if partial is not None:
                    raise _incomplete(link, partial) from None
                raise connection_error(exc, link.url) from None  # the cause holds the signed URL
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        log_request("GET", link.url, attempt, response, delay, storage=True)
        await client._sleep(delay)
        if renew and refresh is not None:
            link = await refresh()
    raise RuntimeError("Unreachable retry state")
