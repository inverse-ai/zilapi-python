"""Downloads must arrive whole: short bodies are retried and never left at the destination."""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import zilapi
from zilapi import IncompleteDownloadError, Job, JobOutput

from .conftest import BASE, DATE, SIGNED, call, job_data, mock_job

FUTURE = "2999-01-01T00:00:00Z"
FULL = b"ID3" + b"x" * 97  # 100 bytes


def link(expires_at: str = FUTURE, name: str = "audio", url: str = SIGNED) -> dict[str, Any]:
    return dict(url=url, filename="a.mp3", expires_at=expires_at, name=name)


class ShortStream(httpx.SyncByteStream, httpx.AsyncByteStream):
    """A body that ends early while the headers announce more (a truncated transfer)."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __iter__(self) -> Iterator[bytes]:
        yield self.body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.body


def short(body: bytes, announced: int) -> httpx.Response:
    return httpx.Response(200, headers={"Content-Length": str(announced)}, stream=ShortStream(body))


@respx.mock
async def test_body_short_of_stored_size_is_retried_once_with_a_fresh_link(
    client: Any, tmp_path: Path
) -> None:
    mock_job(size=len(FULL))
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    get = respx.get(SIGNED).mock(
        side_effect=[httpx.Response(200, content=FULL[:10]), httpx.Response(200, content=FULL)]
    )
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == FULL and list(tmp_path.iterdir()) == [result]
    assert get.call_count == 2 and output.call_count == 2
    assert len(client._test_clock.sleeps) == 1


@respx.mock
async def test_stored_size_mismatch_is_retried_only_once(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    get = respx.get(SIGNED).respond(200, content=FULL[:10])  # Content-Length agrees with the short body.
    with pytest.raises(IncompleteDownloadError) as caught:
        await call(client.jobs.download("j1", tmp_path))
    assert caught.value.received_bytes == 10 and caught.value.expected_bytes == len(FULL)
    assert get.call_count == 2 and output.call_count == 2 and client.max_retries == 2
    assert list(tmp_path.iterdir()) == []


@respx.mock
async def test_drop_after_bytes_on_last_attempt_is_incomplete(client: Any, tmp_path: Path) -> None:
    class Broken(httpx.SyncByteStream, httpx.AsyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield FULL[:30]
            raise httpx.RemoteProtocolError("peer closed connection")

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield FULL[:30]
            raise httpx.RemoteProtocolError("peer closed connection")

    mock_job(size=len(FULL))
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    respx.get(SIGNED).mock(side_effect=lambda request: httpx.Response(200, stream=Broken()))
    with pytest.raises(IncompleteDownloadError) as caught:
        await call(client.with_options(max_retries=1).jobs.download("j1", tmp_path))
    assert caught.value.received_bytes == 30 and caught.value.expected_bytes == len(FULL)
    assert caught.value.__cause__ is None and list(tmp_path.iterdir()) == []


@respx.mock
async def test_persistent_403_is_bounded(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    storage = respx.get(SIGNED).respond(403)
    with pytest.raises(zilapi.PermissionDeniedError):
        await call(client.with_options(max_retries=5).jobs.download("j1", tmp_path))
    assert storage.call_count == 2 and output.call_count == 2


@respx.mock
async def test_403_after_another_failure_on_a_fresh_link_is_not_retried(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    storage = respx.get(SIGNED).mock(side_effect=[httpx.Response(503), httpx.Response(403)])
    with pytest.raises(zilapi.PermissionDeniedError):
        await call(client.jobs.download("j1", tmp_path))
    assert storage.call_count == 2 and output.call_count == 1


@respx.mock
async def test_refresh_is_triggered_by_expiry_alone(client: Any, tmp_path: Path) -> None:
    soon = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    mock_job(size=len(FULL))
    output = respx.get(BASE + "/v1/jobs/j1/output").mock(
        side_effect=[httpx.Response(200, json=link(soon)), httpx.Response(200, json=link())]
    )
    storage = respx.get(SIGNED).mock(side_effect=[httpx.Response(503), httpx.Response(200, content=FULL)])
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == FULL
    assert storage.call_count == 2 and output.call_count == 2  # Refreshed only because it was expiring.


@respx.mock
async def test_fresh_link_is_kept_across_a_5xx_retry(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    respx.get(SIGNED).mock(side_effect=[httpx.Response(503), httpx.Response(200, content=FULL)])
    await call(client.jobs.download("j1", tmp_path))
    assert output.call_count == 1


@respx.mock
async def test_link_refresh_does_not_nest_retries(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    output = respx.get(BASE + "/v1/jobs/j1/output").mock(
        side_effect=[httpx.Response(200, json=link()), httpx.Response(503), httpx.Response(503)]
    )
    respx.get(SIGNED).respond(403)
    with pytest.raises(zilapi.InternalServerError):
        await call(client.jobs.download("j1", tmp_path))
    assert output.call_count == 2  # The refresh itself was not retried.


@respx.mock
async def test_gzip_body_is_measured_after_decoding(client: Any, tmp_path: Path) -> None:
    packed = gzip.compress(FULL)
    mock_job(size=len(FULL))
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    storage = respx.get(SIGNED).respond(
        200, content=packed, headers={"Content-Encoding": "gzip", "Content-Length": str(len(packed))}
    )
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == FULL and storage.call_count == 1


@respx.mock
async def test_interrupt_mid_download_removes_the_temp_file(client: Any, tmp_path: Path) -> None:
    is_async = isinstance(client, zilapi.AsyncZilAPI)
    stop: BaseException = asyncio.CancelledError() if is_async else KeyboardInterrupt()

    class Interrupted(httpx.SyncByteStream, httpx.AsyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield FULL[:30]
            raise stop

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield FULL[:30]
            raise stop

    mock_job(size=len(FULL))
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    storage = respx.get(SIGNED).mock(side_effect=lambda request: httpx.Response(200, stream=Interrupted()))
    with pytest.raises(type(stop)):
        await call(client.jobs.download("j1", tmp_path / "out.mp3"))
    assert list(tmp_path.iterdir()) == [] and storage.call_count == 1


@respx.mock
async def test_content_length_mismatch_without_known_size(client: Any, tmp_path: Path) -> None:
    mock_job(size=None)
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    get = respx.get(SIGNED).mock(side_effect=[short(FULL[:69], len(FULL)), httpx.Response(200, content=FULL)])
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == FULL and get.call_count == 2


@respx.mock
async def test_retries_exhausted_raise_and_leave_nothing(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    get = respx.get(SIGNED).mock(side_effect=lambda request: short(FULL[:69], len(FULL)))
    target = tmp_path / "out.mp3"
    with pytest.raises(IncompleteDownloadError) as caught:
        await call(client.jobs.download("j1", target))
    assert get.call_count == client.max_retries + 1 == 3
    assert caught.value.received_bytes == 69 and caught.value.expected_bytes == len(FULL)
    assert isinstance(caught.value, zilapi.APIConnectionError)
    assert "private_signature" not in str(caught.value) + caught.value.request
    assert list(tmp_path.iterdir()) == []  # No partial or temporary file.


@respx.mock
async def test_existing_file_survives_a_failed_overwrite(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    respx.get(SIGNED).respond(200, content=FULL[:50])
    target = tmp_path / "out.mp3"
    target.write_bytes(b"previous")
    with pytest.raises(IncompleteDownloadError):
        await call(client.with_options(max_retries=0).jobs.download("j1", target, overwrite=True))
    assert target.read_bytes() == b"previous" and list(tmp_path.iterdir()) == [target]


@respx.mock
async def test_job_size_is_checked_even_when_content_length_agrees(client: Any, tmp_path: Path) -> None:
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    respx.get(SIGNED).respond(200, content=FULL[:10])
    job = Job.from_dict(job_data(size=len(FULL)))
    with pytest.raises(IncompleteDownloadError):
        await call(client.with_options(max_retries=0).jobs.download(job, tmp_path))
    assert list(tmp_path.iterdir()) == []


@respx.mock
async def test_expired_link_is_refreshed_before_retry(client: Any, tmp_path: Path) -> None:
    mock_job(size=len(FULL))
    stale = "https://storage.example/audio?signature=old"
    output = respx.get(BASE + "/v1/jobs/j1/output").mock(
        side_effect=[httpx.Response(200, json=link(DATE, url=stale)), httpx.Response(200, json=link())]
    )
    old = respx.get(stale).respond(403, text="Request has expired")
    new = respx.get(SIGNED).respond(200, content=FULL)
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == FULL
    assert old.call_count == 1 and new.call_count == 1 and output.call_count == 2
    assert output.calls[1].request.url.params["name"] == "audio"


@respx.mock
async def test_connection_error_mid_body_then_success(client: Any, tmp_path: Path) -> None:
    class Broken(httpx.SyncByteStream, httpx.AsyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield FULL[:10]
            raise httpx.RemoteProtocolError("peer closed connection")

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield FULL[:10]
            raise httpx.RemoteProtocolError("peer closed connection")

    mock_job(size=len(FULL))
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    respx.get(SIGNED).mock(
        side_effect=[httpx.Response(200, stream=Broken()), httpx.Response(200, content=FULL)]
    )
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == FULL and list(tmp_path.iterdir()) == [result]


@respx.mock
async def test_named_output_uses_its_own_size(client: Any, tmp_path: Path) -> None:
    data = job_data(size=None)
    data["output"]["files"] = [{"name": "vocals", "size_bytes": 5}, {"name": "instrumental", "size_bytes": 7}]
    respx.get(BASE + "/v1/jobs/j1").respond(json=data)
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link(name="instrumental"))
    respx.get(SIGNED).respond(200, content=b"1234567")
    result = await call(client.jobs.download("j1", tmp_path, name="instrumental"))
    assert result.read_bytes() == b"1234567"
    assert output.calls[0].request.url.params["name"] == "instrumental"


def test_job_output_files_and_expected_size() -> None:
    single = JobOutput.from_dict(
        {"format": "mp3", "size_bytes": 42, "files": [{"name": "audio", "size_bytes": 42}]}
    )
    assert single.expected_size() == 42 and single.files[0].name == "audio"
    split = JobOutput.from_dict(
        {
            "format": "mp3",
            "size_bytes": None,
            "files": [{"name": "vocals", "size_bytes": 5}, {"name": "instrumental", "size_bytes": 7}],
        }
    )
    assert (
        split.size_bytes is None and split.expected_size() == 5 and split.expected_size("instrumental") == 7
    )
    assert split.expected_size("other") is None
    legacy = JobOutput.from_dict({"format": "mp3", "size_bytes": 9})
    assert legacy.files == [] and legacy.expected_size() == 9
    assert JobOutput.from_dict({"format": "mp3", "size_bytes": 0}).expected_size() is None


def test_empty_output_name_is_rejected() -> None:
    with zilapi.ZilAPI("zil_test_x") as c, pytest.raises(ValueError):
        c.jobs.output("j1", name="")


def paid_job() -> dict[str, Any]:
    """A payment_required job: no output until the output-link request settles the payment."""
    return {**job_data("payment_required"), "output": None}


@respx.mock
@pytest.mark.parametrize("by_object", [False, True], ids=["by-id", "by-job"])
async def test_paid_download_rereads_the_job_and_checks_the_stored_size(
    client: Any, tmp_path: Path, by_object: bool
) -> None:
    jobs = respx.get(BASE + "/v1/jobs/j1").mock(
        side_effect=[httpx.Response(200, json=paid_job()), httpx.Response(200, json=job_data(size=len(FULL)))]
    )
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    # A short body whose own Content-Length agrees: only the stored size can catch it.
    get = respx.get(SIGNED).respond(200, content=FULL[:10])
    target = Job.from_dict(paid_job()) if by_object else "j1"
    with pytest.raises(IncompleteDownloadError) as caught:
        await call(client.jobs.download(target, tmp_path))
    assert caught.value.received_bytes == 10 and caught.value.expected_bytes == len(FULL)
    assert jobs.call_count == 2 and output.call_count == 2 and get.call_count == 2
    assert list(tmp_path.iterdir()) == []


@respx.mock
async def test_job_that_finishes_before_the_link_is_reread_and_size_checked(
    client: Any, tmp_path: Path
) -> None:
    # First read: still processing (output null). The link request then succeeds because the job finished.
    processing = {**job_data("processing"), "output": None}
    jobs = respx.get(BASE + "/v1/jobs/j1").mock(
        side_effect=[httpx.Response(200, json=processing), httpx.Response(200, json=job_data(size=len(FULL)))]
    )
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    get = respx.get(SIGNED).respond(200, content=FULL[:10])  # Content-Length 10, stored size 100.
    with pytest.raises(IncompleteDownloadError) as caught:
        await call(client.jobs.download("j1", tmp_path))
    assert caught.value.received_bytes == 10 and caught.value.expected_bytes == len(FULL)
    assert jobs.call_count == 2 and output.call_count == 2 and get.call_count == 2
    assert list(tmp_path.iterdir()) == []


@respx.mock
async def test_paid_download_succeeds_with_the_full_stored_size(client: Any, tmp_path: Path) -> None:
    jobs = respx.get(BASE + "/v1/jobs/j1").mock(
        side_effect=[httpx.Response(200, json=paid_job()), httpx.Response(200, json=job_data(size=len(FULL)))]
    )
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=link())
    respx.get(SIGNED).respond(200, content=FULL)
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == FULL and jobs.call_count == 2
