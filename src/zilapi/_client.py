"""HTTP clients and retry orchestration."""

from __future__ import annotations

import asyncio
import copy
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from ._base import (
    USER_AGENT,
    Multipart,
    api_headers,
    connection_error,
    install_log_redaction,
    is_safe,
    log_request,
    parse,
    resolve_config,
    retry_delay,
    status_error,
    success_body,
    timeout_value,
)
from .resources.audio import AsyncAudio, Audio
from .resources.credits import AsyncCredits, CreditsResource
from .resources.files import AsyncFiles, Files
from .resources.images import AsyncImages, Images
from .resources.jobs import AsyncJobs, Jobs
from .resources.models import AsyncModels, Models
from .types import Me

# Storage clients honour HTTP(S)_PROXY, NO_PROXY, SSL_CERT_FILE and SSL_CERT_DIR like the API
# client does. httpx (>=0.25) never reads .netrc implicitly, and these clients carry no API key.
STORAGE_TIMEOUT = httpx.Timeout(300, connect=10)


class _Storage:
    def __init__(self) -> None:
        self.sync: httpx.Client | None = None
        self.async_: httpx.AsyncClient | None = None


class _Config:
    def _configure(
        self,
        api_key: str | None,
        base_url: str | None,
        timeout: float | httpx.Timeout,
        max_retries: int,
        default_headers: Mapping[str, str] | None,
    ) -> None:
        self._api_key, self.base_url = resolve_config(api_key, base_url, os.environ)
        self.timeout = timeout_value(timeout)
        self.max_retries = max_retries
        self._validate_retries()
        self._headers = api_headers(self._api_key, default_headers)
        self._storage = _Storage()
        self._owns_storage = True
        self._monotonic: Callable[[], float] = time.monotonic
        install_log_redaction()

    def _validate_retries(self) -> None:
        if self.max_retries < 0:
            raise ValueError("max_retries must be nonnegative")

    def __repr__(self) -> str:
        mode = (
            "live"
            if self._api_key.startswith("zil_live_")
            else ("test" if self._api_key.startswith("zil_test_") else "unknown")
        )
        return f"{type(self).__name__}(base_url={self.base_url!r}, mode={mode!r})"


class ZilAPI(_Config):
    """Synchronous ZilAPI client; use as a context manager to release connections."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | httpx.Timeout = 60.0,
        max_retries: int = 2,
        http_client: httpx.Client | None = None,
        default_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._configure(api_key, base_url, timeout, max_retries, default_headers)
        self._owns_http_client = http_client is None
        self._http_client = http_client if http_client is not None else httpx.Client()
        self._sleep: Callable[[float], None] = time.sleep
        self._wire()

    def _wire(self) -> None:
        self.models = Models(self)
        self.files = Files(self)
        self.audio = Audio(self)
        self.images = Images(self)
        self.jobs = Jobs(self)
        self.credits = CreditsResource(self)

    def with_options(
        self, *, max_retries: int | None = None, timeout: float | httpx.Timeout | None = None
    ) -> ZilAPI:
        """Return a configured view sharing connections; the original client owns them."""
        other = copy.copy(self)
        if max_retries is not None:
            other.max_retries = max_retries
        if timeout is not None:
            other.timeout = timeout_value(timeout)
        other._validate_retries()
        other._owns_http_client = other._owns_storage = False
        other._wire()
        return other

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str | int] | None = None,
        multipart: Multipart | None = None,
    ) -> dict[str, Any]:
        merged = httpx.Headers(self._headers)
        merged.update(headers or {})
        url = self.base_url + path
        safe = is_safe(method, merged)
        for attempt in range(self.max_retries + 1):
            response = None
            try:
                response = self._http_client.request(
                    method,
                    url,
                    json=json,
                    data=multipart.data if multipart is not None else None,
                    files=multipart.files if multipart is not None else None,
                    params=params,
                    headers=merged,
                    timeout=self.timeout,
                    follow_redirects=False,
                    auth=None,
                )
            except httpx.TransportError as exc:
                delay = retry_delay(attempt) if safe and attempt < self.max_retries else None
                log_request(method, url, attempt, delay=delay)
                if delay is None:
                    raise connection_error(exc, url) from exc
            else:
                delay = retry_delay(attempt, response) if safe and attempt < self.max_retries else None
                log_request(method, str(response.request.url), attempt, response, delay)
                if response.is_success:
                    return success_body(response)
                if delay is None:
                    raise status_error(response)
            if response is not None:
                response.close()
            self._sleep(delay)
        raise RuntimeError("Unreachable retry state")

    def _storage_client(self) -> httpx.Client:
        if self._storage.sync is None:
            self._storage.sync = httpx.Client(timeout=STORAGE_TIMEOUT)
            self._storage.sync.headers.clear()
            self._storage.sync.headers["User-Agent"] = USER_AGENT
        return self._storage.sync

    def me(self) -> Me:
        """Retrieve the authenticated account and key details."""
        return parse(Me.from_dict, self._request("GET", "/v1/me"))

    def close(self) -> None:
        """Close connections owned by this client."""
        if self._owns_http_client:
            self._http_client.close()
        if self._owns_storage and self._storage.sync is not None:
            self._storage.sync.close()

    def __enter__(self) -> ZilAPI:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


class AsyncZilAPI(_Config):
    """Asynchronous ZilAPI client; use with ``async with`` to release connections."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | httpx.Timeout = 60.0,
        max_retries: int = 2,
        http_client: httpx.AsyncClient | None = None,
        default_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._configure(api_key, base_url, timeout, max_retries, default_headers)
        self._owns_http_client = http_client is None
        self._http_client = http_client if http_client is not None else httpx.AsyncClient()
        self._sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
        self._wire()

    def _wire(self) -> None:
        self.models = AsyncModels(self)
        self.files = AsyncFiles(self)
        self.audio = AsyncAudio(self)
        self.images = AsyncImages(self)
        self.jobs = AsyncJobs(self)
        self.credits = AsyncCredits(self)

    def with_options(
        self, *, max_retries: int | None = None, timeout: float | httpx.Timeout | None = None
    ) -> AsyncZilAPI:
        """Return a configured view sharing connections; the original client owns them."""
        other = copy.copy(self)
        if max_retries is not None:
            other.max_retries = max_retries
        if timeout is not None:
            other.timeout = timeout_value(timeout)
        other._validate_retries()
        other._owns_http_client = other._owns_storage = False
        other._wire()
        return other

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str | int] | None = None,
        multipart: Multipart | None = None,
    ) -> dict[str, Any]:
        merged = httpx.Headers(self._headers)
        merged.update(headers or {})
        url = self.base_url + path
        safe = is_safe(method, merged)
        for attempt in range(self.max_retries + 1):
            response = None
            try:
                response = await self._http_client.request(
                    method,
                    url,
                    json=json,
                    data=multipart.data if multipart is not None else None,
                    files=multipart.files if multipart is not None else None,
                    params=params,
                    headers=merged,
                    timeout=self.timeout,
                    follow_redirects=False,
                    auth=None,
                )
            except httpx.TransportError as exc:
                delay = retry_delay(attempt) if safe and attempt < self.max_retries else None
                log_request(method, url, attempt, delay=delay)
                if delay is None:
                    raise connection_error(exc, url) from exc
            else:
                delay = retry_delay(attempt, response) if safe and attempt < self.max_retries else None
                log_request(method, str(response.request.url), attempt, response, delay)
                if response.is_success:
                    return success_body(response)
                if delay is None:
                    raise status_error(response)
            if response is not None:
                await response.aclose()
            await self._sleep(delay)
        raise RuntimeError("Unreachable retry state")

    def _storage_client(self) -> httpx.AsyncClient:
        if self._storage.async_ is None:
            self._storage.async_ = httpx.AsyncClient(timeout=STORAGE_TIMEOUT)
            self._storage.async_.headers.clear()
            self._storage.async_.headers["User-Agent"] = USER_AGENT
        return self._storage.async_

    async def me(self) -> Me:
        """Retrieve the authenticated account and key details."""
        return parse(Me.from_dict, await self._request("GET", "/v1/me"))

    async def aclose(self) -> None:
        """Close connections owned by this client."""
        if self._owns_http_client:
            await self._http_client.aclose()
        if self._owns_storage and self._storage.async_ is not None:
            await self._storage.async_.aclose()

    async def __aenter__(self) -> AsyncZilAPI:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
