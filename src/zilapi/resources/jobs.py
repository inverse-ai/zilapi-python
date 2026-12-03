from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .._base import idempotency_key, parse, poll_delay, segment, validate_poll
from .._downloads import adownload, download
from ..errors import WaitTimeoutError
from ..types import CursorPage, Job, OutputLink

if TYPE_CHECKING:
    from .._client import AsyncZilAPI, ZilAPI


def _path(job_id: str) -> str:
    return f"/v1/jobs/{segment(job_id)}"


def _page(data: Mapping[str, Any]) -> CursorPage[Job]:
    return CursorPage.from_dict(data, Job.from_dict)


def _params(
    limit: int | None, cursor: str | None, status: str | None, model: str | None
) -> dict[str, str | int]:
    params: dict[str, str | int] = {}
    if limit is not None:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        params["limit"] = limit
    for name, value in (("cursor", cursor), ("status", status), ("model", model)):
        if value is not None:
            params[name] = value
    return params


def _output_params(name: str | None) -> dict[str, str] | None:
    if name is None:
        return None
    if not name:
        raise ValueError("name must be a non-empty output name")
    return {"name": name}


def _link_name(link: OutputLink, name: str | None) -> str | None:
    chosen = link.raw.get("name")
    return chosen if isinstance(chosen, str) and chosen else name


def _expected(job: Job, link: OutputLink, name: str | None) -> int | None:
    return job.output.expected_size(_link_name(link, name)) if job.output is not None else None


class Jobs:
    def __init__(self, client: ZilAPI) -> None:
        self._client = client

    def retrieve(self, job_id: str) -> Job:
        """Retrieve a job by ID."""
        return parse(Job.from_dict, self._client._request("GET", _path(job_id)))

    def list_page(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        status: str | None = None,
        model: str | None = None,
    ) -> CursorPage[Job]:
        """Retrieve one page of jobs, newest first."""
        return parse(
            _page,
            self._client._request("GET", "/v1/jobs", params=_params(limit, cursor, status, model)),
        )

    def list(
        self, *, limit: int | None = None, status: str | None = None, model: str | None = None
    ) -> Iterator[Job]:
        """Iterate lazily through all matching jobs; limit is the page size."""
        _params(limit, None, status, model)  # Validate at the call, not on first iteration.
        return self._iterate(limit, status, model)

    def _iterate(self, limit: int | None, status: str | None, model: str | None) -> Iterator[Job]:
        cursor = None
        while True:
            page = self.list_page(limit=limit, cursor=cursor, status=status, model=model)
            yield from page.data
            cursor = page.next_cursor
            if cursor is None:
                break

    def cancel(self, job_id: str) -> Job:
        """Cancel a queued job; already canceled jobs remain canceled."""
        return parse(
            Job.from_dict,
            self._client._request(
                "POST", _path(job_id) + "/cancel", headers={"Idempotency-Key": idempotency_key(None)}
            ),
        )

    def output(self, job_id: str, *, name: str | None = None) -> OutputLink:
        """Get a signed download URL for one output of a successful job (default: the first)."""
        return parse(
            OutputLink.from_dict,
            self._client._request("GET", _path(job_id) + "/output", params=_output_params(name)),
        )

    def wait(
        self,
        job_id: str | Job,
        *,
        timeout: float | None = 86400.0,
        initial_interval: float = 15.0,
        initial_period: float = 300.0,
        interval: float = 60.0,
    ) -> Job:
        """Poll immediately, then every 15 seconds for five minutes and every minute thereafter."""
        validate_poll(timeout, initial_interval, interval)
        validate_poll(initial_period)
        identifier = job_id.id if isinstance(job_id, Job) else job_id
        start = self._client._monotonic()
        last = self.retrieve(identifier)
        while not last.is_terminal:
            elapsed = self._client._monotonic() - start
            if timeout is not None and elapsed >= timeout:
                raise WaitTimeoutError(last)
            delay = initial_interval if elapsed < initial_period else interval
            self._client._sleep(poll_delay(elapsed, timeout, delay))
            if timeout is not None and self._client._monotonic() - start >= timeout:
                raise WaitTimeoutError(last)
            last = self.retrieve(identifier)
        return last

    def download(
        self,
        job_id: str | Job,
        path: str | os.PathLike[str],
        *,
        overwrite: bool = False,
        name: str | None = None,
    ) -> Path:
        """Stream output to an atomic local file, optionally replacing an existing file.

        The byte count is checked against the job's stored output size (and Content-Length); a short
        or failed body is retried with a fresh signed link when needed, and never left at ``path``.
        """
        job = job_id if isinstance(job_id, Job) and job_id.output is not None else None
        if job is None:
            job = self.retrieve(job_id.id if isinstance(job_id, Job) else job_id)
        link = self.output(job.id, name=name)
        if job.output is None:
            # No output in the first snapshot (payment_required, or the job finished after that read): the
            # link exists now, so read the job again for the stored size of the output the link names.
            job = self.retrieve(job.id)
        return download(
            self._client,
            link,
            path,
            overwrite,
            expected_size=_expected(job, link, name),
            # A refresh runs inside the download's retry loop, so it must not retry on its own.
            refresh=lambda: self._client.with_options(max_retries=0).jobs.output(
                job.id, name=_link_name(link, name)
            ),
        )


class AsyncJobs:
    def __init__(self, client: AsyncZilAPI) -> None:
        self._client = client

    async def retrieve(self, job_id: str) -> Job:
        """Retrieve a job by ID."""
        return parse(Job.from_dict, await self._client._request("GET", _path(job_id)))

    async def list_page(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        status: str | None = None,
        model: str | None = None,
    ) -> CursorPage[Job]:
        """Retrieve one page of jobs, newest first."""
        return parse(
            _page,
            await self._client._request("GET", "/v1/jobs", params=_params(limit, cursor, status, model)),
        )

    def list(
        self, *, limit: int | None = None, status: str | None = None, model: str | None = None
    ) -> AsyncIterator[Job]:
        """Iterate lazily through all matching jobs; limit is the page size."""
        _params(limit, None, status, model)  # Validate at the call, not on first iteration.
        return self._iterate(limit, status, model)

    async def _iterate(self, limit: int | None, status: str | None, model: str | None) -> AsyncIterator[Job]:
        cursor = None
        while True:
            page = await self.list_page(limit=limit, cursor=cursor, status=status, model=model)
            for job in page.data:
                yield job
            cursor = page.next_cursor
            if cursor is None:
                break

    async def cancel(self, job_id: str) -> Job:
        """Cancel a queued job; already canceled jobs remain canceled."""
        return parse(
            Job.from_dict,
            await self._client._request(
                "POST", _path(job_id) + "/cancel", headers={"Idempotency-Key": idempotency_key(None)}
            ),
        )

    async def output(self, job_id: str, *, name: str | None = None) -> OutputLink:
        """Get a signed download URL for one output of a successful job (default: the first)."""
        return parse(
            OutputLink.from_dict,
            await self._client._request("GET", _path(job_id) + "/output", params=_output_params(name)),
        )

    async def wait(
        self,
        job_id: str | Job,
        *,
        timeout: float | None = 86400.0,
        initial_interval: float = 15.0,
        initial_period: float = 300.0,
        interval: float = 60.0,
    ) -> Job:
        """Poll immediately, then every 15 seconds for five minutes and every minute thereafter."""
        validate_poll(timeout, initial_interval, interval)
        validate_poll(initial_period)
        identifier = job_id.id if isinstance(job_id, Job) else job_id
        start = self._client._monotonic()
        last = await self.retrieve(identifier)
        while not last.is_terminal:
            elapsed = self._client._monotonic() - start
            if timeout is not None and elapsed >= timeout:
                raise WaitTimeoutError(last)
            delay = initial_interval if elapsed < initial_period else interval
            await self._client._sleep(poll_delay(elapsed, timeout, delay))
            if timeout is not None and self._client._monotonic() - start >= timeout:
                raise WaitTimeoutError(last)
            last = await self.retrieve(identifier)
        return last

    async def download(
        self,
        job_id: str | Job,
        path: str | os.PathLike[str],
        *,
        overwrite: bool = False,
        name: str | None = None,
    ) -> Path:
        """Stream output to an atomic local file, optionally replacing an existing file.

        The byte count is checked against the job's stored output size (and Content-Length); a short
        or failed body is retried with a fresh signed link when needed, and never left at ``path``.
        """
        job = job_id if isinstance(job_id, Job) and job_id.output is not None else None
        if job is None:
            job = await self.retrieve(job_id.id if isinstance(job_id, Job) else job_id)
        link = await self.output(job.id, name=name)
        if job.output is None:
            # No output in the first snapshot (payment_required, or the job finished after that read): the
            # link exists now, so read the job again for the stored size of the output the link names.
            job = await self.retrieve(job.id)

        async def refresh() -> OutputLink:
            # A refresh runs inside the download's retry loop, so it must not retry on its own.
            return await self._client.with_options(max_retries=0).jobs.output(
                job.id, name=_link_name(link, name)
            )

        return await adownload(
            self._client,
            link,
            path,
            overwrite,
            expected_size=_expected(job, link, name),
            refresh=refresh,
        )
