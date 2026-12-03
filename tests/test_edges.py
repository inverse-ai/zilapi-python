from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from zilapi import APIConnectionError, AsyncZilAPI, File, Job, Model, UploadError, ZilAPI
from zilapi._base import CONTENT_TYPES, content_type_for, model_path, retry_after, retry_delay
from zilapi._uploads import Source

from .conftest import BASE, DATE, KEY, SIGNED, call, file_data, job_data, mock_job, model_data


def test_retry_policy() -> None:
    assert retry_after(httpx.Headers({"Retry-After": "invalid"})) is None
    assert retry_after(httpx.Headers({"Retry-After": "-10"})) == 0
    assert retry_after(httpx.Headers({"Retry-After": "nan"})) is None
    future = datetime.now(timezone.utc) + timedelta(seconds=30)
    delay = retry_after(httpx.Headers({"Retry-After": format_datetime(future)}))
    assert delay is not None and 28 <= delay <= 30
    assert retry_after(httpx.Headers({"Retry-After": "Sun, 06 Nov 1994 08:49:37 GMT"})) == 0
    for attempt, upper in enumerate((0.5, 1, 2, 4, 8, 8)):
        jitter = retry_delay(attempt)
        assert jitter is not None and upper / 2 <= jitter <= upper
    assert retry_delay(0, httpx.Response(429, headers={"Retry-After": "60"})) == 60
    assert retry_delay(0, httpx.Response(429, headers={"Retry-After": "60.1"})) is None
    assert retry_delay(0, httpx.Response(499)) is None
    assert model_path("pro vider/m?x#é") == "/v1/models/pro%20vider/m%3Fx%23%C3%A9"


@pytest.mark.parametrize(("extension", "content_type"), list(CONTENT_TYPES.items()))
def test_content_types(extension: str, content_type: str) -> None:
    assert content_type_for("audio" + extension.upper(), None) == content_type
    assert content_type_for("unknown", "audio/ogg") == "audio/ogg"


def test_types() -> None:
    data = file_data()
    data.pop("ready_at")
    data.pop("expires_at")
    data["created_at"] = "2026-01-01T00:00:00"
    file = File.from_dict(data)
    assert file.ready_at is None and file.expires_at is None
    assert file.created_at.tzinfo == timezone.utc
    mutable: Any = file
    with pytest.raises(FrozenInstanceError):
        mutable.id = "new"
    data = job_data()
    data["output"] = None
    data["error"] = {"code": "provider_error", "message": "failed", "future": True}
    data["cost"].pop("charged_micros")
    data["receipt"].pop("charged_micros")
    data["receipt"].pop("ledger_txn_id")
    data["input"].pop("duration_seconds")
    data.pop("started_at")
    data.pop("finished_at")
    job = Job.from_dict(data)
    assert job.error and job.error.code == "provider_error" and job.error.raw["future"]
    assert job.output is None and job.cost.charged_micros is None
    assert job.receipt.ledger_txn_id is None and job.input.duration_seconds is None
    model = model_data()
    model["pricing"]["future"] = 1
    model["limits"] = {}
    assert Model.from_dict(model).limits.max_seconds is None
    assert Model.from_dict(model).pricing.raw["future"] == 1


@respx.mock
async def test_options_and_transport(client: Any, me_data: dict[str, Any]) -> None:
    route = respx.get(BASE + "/v1/me").mock(
        side_effect=[httpx.ConnectError("connect"), httpx.Response(200, json=me_data)]
    )
    view = client.with_options(max_retries=1, timeout=2)
    assert (await call(view.me())).account_id == "a1"
    assert len(route.calls) == 2
    assert route.calls[-1].request.extensions["timeout"]["connect"] == 2
    assert route.calls[-1].request.headers["authorization"] == f"Bearer {KEY}"
    assert client.max_retries == 2 and client.timeout == httpx.Timeout(60, connect=10)
    route.mock(side_effect=[httpx.Response(501), httpx.Response(200, json=me_data)])
    await call(client.me())
    for retries in (-1,):
        with pytest.raises(ValueError):
            client.with_options(max_retries=retries)
    for key in ("", "x" * 256):
        with pytest.raises(ValueError):
            await call(client.audio.denoise(file="f1", idempotency_key=key))
    for limit in (0, 101):
        with pytest.raises(ValueError):
            await call(client.jobs.list_page(limit=limit))
    for timeout in (-1, float("nan")):
        with pytest.raises(ValueError):
            await call(client.jobs.wait("j1", timeout=timeout))


@pytest.mark.parametrize("kind", ["path", "stream"])
@respx.mock
async def test_multipart_readers(client: Any, tmp_path: Path, kind: str) -> None:
    data = b"abcdefgh"
    path = tmp_path / "audio.wav"
    path.write_bytes(data)
    stream = io.BytesIO(b"XX" + data)
    stream.seek(2)  # Streams upload from their current position.
    respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "upload": {
                "method": "multipart",
                "part_size": 3,
                "parts": [{"part_number": i, "url": f"https://storage.example/{i}"} for i in (3, 1, 2)],
            },
        },
    )
    routes = [
        respx.put(f"https://storage.example/{i}").respond(headers={"ETag": f'"{i}"'}) for i in (1, 2, 3)
    ]
    routes[1].mock(side_effect=[httpx.Response(500), httpx.Response(200, headers={"ETag": '"2"'})])
    respx.post(BASE + "/v1/files/f1/complete").respond(json=file_data("validating"))
    await call(client.files.create(path if kind == "path" else stream, filename="audio.wav", wait=False))
    assert [r.calls[-1].request.content for r in routes] == [b"abc", b"def", b"gh"]
    assert routes[1].calls[0].request.content == routes[1].calls[1].request.content
    assert stream.tell() == 2 and not stream.closed


@respx.mock
async def test_put_retry_and_cleanup(client: Any, tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    path.write_bytes(b"x" * 150000)
    create = respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "upload": {"method": "PUT", "url": SIGNED, "headers": {"Content-Type": "audio/wav"}},
        },
    )
    put = respx.put(SIGNED).mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200)]
    )
    respx.post(BASE + "/v1/files/f1/complete").respond(json=file_data("validating"))
    with path.open("rb") as stream:
        await call(client.files.create(stream, wait=False))
    assert json.loads(create.calls[-1].request.content)["filename"] == "audio.wav"
    assert put.calls[0].request.content == put.calls[1].request.content == path.read_bytes()
    assert client._test_clock.sleeps == [2]
    cleanup = respx.delete(BASE + "/v1/files/f1").respond(500)
    for status in (403, 429, 500):
        put.respond(status, headers={"Retry-After": "3600"} if status == 429 else {})
        count = put.call_count
        with pytest.raises(UploadError) as caught:
            await call(client.files.create(path))
        assert put.call_count == count + (4 if status == 500 else 1)
        assert caught.value.status_code == status and caught.value.part_number is None
        assert cleanup.called
    put.mock(side_effect=httpx.ConnectError("a signed URL might appear in the transport error"))
    with pytest.raises(UploadError) as caught:
        await call(client.files.create(path))
    assert caught.value.status_code is None
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert cleanup.call_count == 4


def test_path_reader_is_bounded(tmp_path: Path) -> None:
    path = tmp_path / "a.wav"
    path.write_bytes(b"x" * 150000)
    source = Source(path, None, None)
    chunks = list(source.chunks())
    assert all(len(chunk) <= 65536 for chunk in chunks)
    assert b"".join(chunks) == path.read_bytes()
    assert b"".join(source.chunks(65000, 9000)) == b"x" * 9000


@respx.mock
async def test_custom_headers_stay_on_api(client: Any, tmp_path: Path) -> None:
    client._headers["X-Private"] = "api-only"
    client._headers["Idempotency-Key"] = "default-key"
    create = respx.post(BASE + "/v1/files").respond(
        201, json={"id": "f1", "upload": {"method": "PUT", "url": SIGNED, "headers": {"X-Storage": "yes"}}}
    )
    put = respx.put(SIGNED).respond(200)
    respx.post(BASE + "/v1/files/f1/complete").respond(json=file_data("validating"))
    await call(client.files.create(b"x", filename="data.unknown", content_type="audio/wav", wait=False))
    assert create.calls[0].request.headers["x-private"] == "api-only"
    assert create.calls[0].request.headers["content-type"] == "application/json"
    assert set(put.calls[0].request.headers) == {"host", "user-agent", "content-length", "x-storage"}
    mock_job()
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=dict(url=SIGNED, filename="a.mp3", expires_at=DATE))
    get = respx.get(SIGNED).respond(content=b"ID3")
    await call(client.jobs.download("j1", tmp_path))
    assert set(get.calls[0].request.headers) == {"host", "user-agent"}
    storage = client._storage_client()
    await call(client.aclose() if isinstance(client, AsyncZilAPI) else client.close())
    assert storage.is_closed


class BrokenStream(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        yield b"partial"
        raise httpx.ReadError("interrupted")


class AsyncBrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"partial"
        raise httpx.ReadError("interrupted")


@respx.mock
async def test_interrupted_download(client: Any, tmp_path: Path) -> None:
    mock_job()
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=dict(url=SIGNED, filename="a.mp3", expires_at=DATE))
    stream = AsyncBrokenStream() if isinstance(client, AsyncZilAPI) else BrokenStream()
    get = respx.get(SIGNED).mock(
        side_effect=[httpx.Response(200, stream=stream), httpx.Response(200, content=b"complete")]
    )
    result = await call(client.jobs.download("j1", tmp_path))
    assert result.read_bytes() == b"complete" and list(tmp_path.iterdir()) == [result]
    get.mock(side_effect=httpx.ConnectError("failure"))
    with pytest.raises(APIConnectionError) as caught:
        await call(client.jobs.download("j1", result, overwrite=True))
    assert caught.value.request == "https://storage.example/audio"
    assert result.read_bytes() == b"complete" and list(tmp_path.iterdir()) == [result]


@respx.mock
async def test_async_concurrency() -> None:
    active = 0
    peak = 0

    async def receive(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return httpx.Response(200, headers={"ETag": '"part"'})

    respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "upload": {
                "method": "multipart",
                "part_size": 1,
                "parts": [{"part_number": i, "url": f"https://storage.example/{i}"} for i in range(1, 10)],
            },
        },
    )
    respx.put(url__regex=r"https://storage\.example/\d+").mock(side_effect=receive)
    respx.post(BASE + "/v1/files/f1/complete").respond(json=file_data("validating"))
    async with AsyncZilAPI(KEY) as c:
        await c.files.create(b"123456789", filename="a.wav", wait=False, upload_concurrency=2)
    assert peak == 2 and active == 0


@pytest.mark.parametrize("cls", [ZilAPI, AsyncZilAPI])
async def test_explicit_empty_key(
    cls: type[ZilAPI] | type[AsyncZilAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    from zilapi import ZilAPIError

    monkeypatch.setenv("ZILAPI_KEY", KEY)
    monkeypatch.setenv("ZILAPI_API_KEY", KEY)
    with pytest.raises(ZilAPIError):
        cls("")


@respx.mock
async def test_error_body_is_preserved(client: Any) -> None:
    from zilapi import InternalServerError

    text = "<html>" + "failure " * 100
    respx.get(BASE + "/v1/me").respond(502, text=text)
    with pytest.raises(InternalServerError) as caught:
        await call(client.with_options(max_retries=0).me())
    assert caught.value.body == text
    assert caught.value.detail == text[:200]


@pytest.mark.parametrize("async_", [False, True])
@respx.mock
async def test_external_auth_does_not_override_sdk(async_: bool, me_data: dict[str, Any]) -> None:
    route = respx.get(BASE + "/v1/me").respond(json=me_data)
    if async_:
        transport = httpx.AsyncClient(auth=("unused", "unused"))
        async with transport, AsyncZilAPI(KEY, http_client=transport) as client:
            await client.me()
    else:
        sync_transport = httpx.Client(auth=("unused", "unused"))
        with sync_transport, ZilAPI(KEY, http_client=sync_transport) as sync_client:
            sync_client.me()
    assert route.calls[0].request.headers["authorization"] == f"Bearer {KEY}"


@respx.mock
async def test_file_key_reserves_completion_suffix(client: Any) -> None:
    with pytest.raises(ValueError, match="246"):
        await call(client.files.create(b"x", filename="a.wav", idempotency_key="x" * 247))
    respx.post(BASE + "/v1/files").respond(
        201, json={"id": "f1", "upload": {"method": "PUT", "url": SIGNED, "headers": {}}}
    )
    respx.put(SIGNED).respond(200)
    complete = respx.post(BASE + "/v1/files/f1/complete").respond(json=file_data("validating"))
    await call(client.files.create(b"x", filename="a.wav", idempotency_key="x" * 246, wait=False))
    assert complete.calls[0].request.headers["idempotency-key"] == "x" * 246 + ":complete"
