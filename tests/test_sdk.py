from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import zilapi
from zilapi import AsyncZilAPI, File, Job, ZilAPI

from .conftest import BASE, DATE, KEY, SIGNED, call, file_data, job_data, mock_job, model_data


async def test_config(monkeypatch: pytest.MonkeyPatch, me_data: dict[str, Any]) -> None:
    monkeypatch.delenv("ZILAPI_KEY", raising=False)
    monkeypatch.delenv("ZILAPI_API_KEY", raising=False)
    for cls in (ZilAPI, AsyncZilAPI):
        with pytest.raises(zilapi.ZilAPIError, match="ZILAPI_KEY"):
            cls()
    monkeypatch.setenv("ZILAPI_KEY", KEY)
    monkeypatch.setenv("ZILAPI_BASE_URL", "https://zilapi.example///")
    with respx.mock, ZilAPI(default_headers={"X-Custom": "yes"}) as c:
        route = respx.get("https://zilapi.example/v1/me").respond(json=me_data)
        assert c.base_url == "https://zilapi.example"
        assert KEY not in repr(c) and "test" in repr(c)
        assert c.me().account_id == "a1"
        headers = route.calls[0].request.headers
        assert headers["authorization"] == f"Bearer {KEY}"
        assert headers["accept"] == "application/json"
        assert headers["x-custom"] == "yes"
        assert headers["user-agent"].startswith("zilapi-python/0.5.0 python/")
        assert "httpx/" in headers["user-agent"]
        other = c.with_options(max_retries=0, timeout=3.0)
        assert other._http_client is c._http_client
        assert other.max_retries == 0
        assert other.timeout == httpx.Timeout(3, connect=3)
        other.close()
        assert c.me().mode == "test"
    external = httpx.AsyncClient()
    async with AsyncZilAPI(KEY, http_client=external) as ac:
        copy = ac.with_options(timeout=httpx.Timeout(2), max_retries=0)
        assert copy._http_client is external
        await copy.aclose()
    assert not external.is_closed
    await external.aclose()
    with httpx.Client() as external_sync:
        with ZilAPI(KEY, http_client=external_sync):
            pass
        assert not external_sync.is_closed


@respx.mock
async def test_resources(client: Any, me_data: dict[str, Any]) -> None:
    respx.get(BASE + "/v1/me").respond(json=me_data)
    respx.get(BASE + "/v1/models").respond(json={"object": "list", "data": [model_data()]})
    respx.get(BASE + "/v1/models/zilapi/nr-4.1").respond(json=model_data())
    respx.get(BASE + "/v1/credits").respond(
        json=dict(balance_micros=10, reserved_micros=2, available_micros=8, currency="usd", display="$0.01")
    )
    respx.get(BASE + "/v1/files/f1").respond(json=file_data())
    respx.delete(BASE + "/v1/files/f1").respond(204)
    respx.get(BASE + "/v1/jobs/j1").respond(json=job_data())
    cancel = respx.post(BASE + "/v1/jobs/j1/cancel").respond(json=job_data("canceled"))
    mock_job()
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=dict(url=SIGNED, expires_at=DATE, filename="a.mp3"))
    assert (await call(client.me())).account_id == "a1"
    assert len(await call(client.models.list())) == 1
    model = await call(client.models.get("zilapi/nr-4.1"))
    assert model.pricing.unit_price_micros == 5 and model.output.bitrate_kbps is None
    for bad in ("bad", "a/b/c"):
        with pytest.raises(ValueError):
            await call(client.models.get(bad))
    assert (await call(client.credits.retrieve())).available_micros == 8
    f = await call(client.files.retrieve("f1"))
    assert f.is_ready and f.created_at.utcoffset() is not None
    assert f.raw["future_field"] and "future_field" not in repr(f)
    await call(client.files.delete("f1"))
    assert (await call(client.jobs.retrieve("j1"))).succeeded
    assert (await call(client.jobs.cancel("j1"))).is_terminal
    assert cancel.calls[0].request.headers["idempotency-key"]
    assert (await call(client.jobs.output("j1"))).url == SIGNED


@pytest.mark.parametrize(
    ("status", "cls"),
    [
        (400, "BadRequestError"),
        (401, "AuthenticationError"),
        (402, "InsufficientCreditError"),
        (403, "PermissionDeniedError"),
        (404, "NotFoundError"),
        (409, "ConflictError"),
        (410, "GoneError"),
        (413, "FileTooLargeError"),
        (415, "UnsupportedMediaTypeError"),
        (422, "UnprocessableEntityError"),
        (429, "RateLimitError"),
        (500, "InternalServerError"),
        (502, "InternalServerError"),
        (418, "APIStatusError"),
    ],
)
@respx.mock
async def test_errors(client: Any, status: int, cls: str) -> None:
    body = dict(
        type="https://zilapi.com/errors/example",
        code="example",
        title="Oops",
        detail="Detail",
        status=status,
        request_id="body-id",
    )
    respx.get(BASE + "/v1/me").respond(
        status, json=body, headers={"X-Request-Id": "header-id", "Retry-After": "2"}
    )
    with pytest.raises(getattr(zilapi, cls)) as caught:
        await call(client.with_options(max_retries=0).me())
    e = caught.value
    assert e.status == status and e.body == body and e.code == "example"
    assert e.request_id == "body-id" and e.title == "Oops" and e.detail == "Detail"
    assert e.type == body["type"] and e.headers["x-request-id"] == "header-id"
    assert str(e) == f"{status} example: Detail (request_id=body-id)"
    if status == 429:
        assert e.retry_after == 2.0


@respx.mock
async def test_retries(client: Any, me_data: dict[str, Any]) -> None:
    route = respx.get(BASE + "/v1/me").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=me_data)]
    )
    await call(client.me())
    assert route.call_count == 2 and len(client._test_clock.sleeps) == 1
    post = respx.post(BASE + "/v1/audio/denoise").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "3"}), httpx.Response(202, json=job_data())]
    )
    await call(client.audio.denoise(file="f1"))
    assert client._test_clock.sleeps[-1] == 3
    assert (
        post.calls[0].request.headers["idempotency-key"] == post.calls[1].request.headers["idempotency-key"]
    )
    for status in (400, 429):
        route.mock(return_value=httpx.Response(status, headers={"Retry-After": "3600"}))
        count = route.call_count
        with pytest.raises(zilapi.APIStatusError):
            await call(client.me())
        assert route.call_count == count + 1
    delete = respx.delete(BASE + "/v1/files/f1").respond(503)
    with pytest.raises(zilapi.InternalServerError):
        await call(client.files.delete("f1"))
    assert delete.call_count == 1
    post.mock(return_value=httpx.Response(503))
    count = post.call_count
    with pytest.raises(zilapi.InternalServerError):
        await call(client._request("POST", "/v1/audio/denoise", json={}))
    assert post.call_count == count + 1
    for transport, expected in [
        (httpx.ConnectError, zilapi.APIConnectionError),
        (httpx.ReadTimeout, zilapi.APITimeoutError),
    ]:
        route.mock(side_effect=transport("network"))
        count = route.call_count
        with pytest.raises(expected) as caught:
            await call(client.me())
        assert route.call_count == count + 3
        assert "?" not in caught.value.request
        assert isinstance(caught.value.__cause__, transport)
    route.respond(502, text="<html>" + "x" * 250, headers={"X-Request-Id": "r1"})
    count = route.call_count
    with pytest.raises(zilapi.InternalServerError) as error:
        await call(client.with_options(max_retries=0).me())
    assert route.call_count == count + 1
    assert error.value.code is None and len(error.value.detail) == 200 and error.value.request_id == "r1"


@respx.mock
async def test_denoise(client: Any) -> None:
    route = respx.post(BASE + "/v1/audio/denoise").respond(202, json=job_data())
    await call(client.audio.denoise(file=File.from_dict(file_data()), idempotency_key="fixed"))
    assert json.loads(route.calls[-1].request.content) == {"file": "f1", "model": "zilapi/nr-4.1"}
    assert route.calls[-1].request.headers["idempotency-key"] == "fixed"
    await call(client.audio.denoise(file="f1", model=None))
    assert json.loads(route.calls[-1].request.content) == {"file": "f1"}


@pytest.mark.parametrize("kind", ["path", "bytes", "stream"])
@respx.mock
async def test_file_put(client: Any, tmp_path: Path, kind: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="zilapi")
    path = tmp_path / "a.wav"
    path.write_bytes(b"123456789")
    source: Any = path if kind == "path" else b"123456789" if kind == "bytes" else io.BytesIO(b"123456789")
    create = respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "status": "uploading",
            "upload": {
                "method": "PUT",
                "url": SIGNED,
                "headers": {"Content-Type": "audio/wav", "X-Upload": "yes"},
                "expires_at": DATE,
            },
        },
    )
    put = respx.put(SIGNED).respond(200)
    complete = respx.post(BASE + "/v1/files/f1/complete").respond(202, json=file_data("validating"))
    respx.get(BASE + "/v1/files/f1").mock(
        side_effect=[httpx.Response(200, json=file_data("validating")), httpx.Response(200, json=file_data())]
    )
    result = await call(client.files.create(source, filename="a.wav", idempotency_key="upload"))
    assert result.is_ready
    assert json.loads(create.calls[0].request.content) == dict(
        filename="a.wav", size_bytes=9, content_type="audio/wav"
    )
    request = put.calls[0].request
    assert request.content == b"123456789" and "authorization" not in request.headers
    assert request.headers["x-upload"] == "yes" and request.headers["content-length"] == "9"
    assert complete.calls[0].request.headers["idempotency-key"] == "upload:complete"
    assert json.loads(complete.calls[0].request.content) == {}
    assert KEY not in caplog.text and "private_signature" not in caplog.text
    assert "storage.example" in caplog.text


@pytest.mark.parametrize("failure", [False, True, "etag"])
@respx.mock
async def test_multipart(client: Any, failure: bool | str) -> None:
    respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "upload": {
                "method": "multipart",
                "part_size": 3,
                "parts": [{"part_number": i, "url": f"https://storage.example/{i}"} for i in (3, 1, 2)],
                "expires_at": DATE,
            },
        },
    )
    parts = [
        respx.put(f"https://storage.example/{i}").respond(200, headers={"ETag": f'"e{i}"'}) for i in (1, 2, 3)
    ]
    if failure is True:
        parts[0].respond(500)
    elif failure == "etag":
        parts[0].respond(200)
    else:
        parts[0].mock(side_effect=[httpx.Response(500), httpx.Response(200, headers={"ETag": '"e1"'})])
    cleanup = respx.delete(BASE + "/v1/files/f1").respond(204)
    complete = respx.post(BASE + "/v1/files/f1/complete").respond(202, json=file_data("validating"))
    if failure:
        with pytest.raises(zilapi.UploadError) as caught:
            await call(client.files.create(b"123456789", filename="a.wav", upload_concurrency=2))
        assert caught.value.part_number == 1 and cleanup.called
        assert "storage.example" not in str(caught.value)
        assert not complete.called
    else:
        result = await call(
            client.files.create(b"123456789", filename="a.wav", wait=False, upload_concurrency=2)
        )
        assert result.status == "validating" and parts[0].call_count == 2
        assert json.loads(complete.calls[0].request.content) == {
            "parts": [{"part_number": i, "etag": f'"e{i}"'} for i in (1, 2, 3)]
        }
        for i, route in enumerate(parts):
            assert route.calls[-1].request.content == b"123456789"[i * 3 : (i + 1) * 3]
            assert "authorization" not in route.calls[-1].request.headers


@respx.mock
async def test_file_validation(client: Any) -> None:
    for source, name, message in [
        (b"", "a.wav", "empty|size"),
        (b"x", None, "filename is required"),
        (b"x", "a.unknown", "content_type"),
    ]:
        with pytest.raises(ValueError, match=message):
            await call(client.files.create(source, filename=name))

    class Unseekable(io.BytesIO):
        def seekable(self) -> bool:
            return False

    with pytest.raises(ValueError, match="seekable"):
        await call(client.files.create(Unseekable(b"x"), filename="a.wav"))
    for status in ("rejected", "deleted"):
        data = file_data(status)
        data["error"] = {"code": "invalid_audio", "message": "bad"} if status == "rejected" else None
        respx.get(BASE + "/v1/files/f1").respond(json=data)
        with pytest.raises(zilapi.FileRejectedError) as caught:
            await call(client.files.wait_until_ready("f1"))
        assert caught.value.file.status == status
        assert caught.value.code == ("deleted" if status == "deleted" else "invalid_audio")
    respx.get(BASE + "/v1/files/f1").respond(json=file_data("validating"))
    with pytest.raises(zilapi.WaitTimeoutError) as timeout:
        await call(client.files.wait_until_ready("f1", timeout=1))
    assert timeout.value.last.status == "validating" and isinstance(timeout.value, TimeoutError)


@respx.mock
async def test_fetching_file_is_pending_until_ready(client: Any) -> None:
    fetching = {**file_data("fetching"), "size_bytes": None, "duration_seconds": None, "ready_at": None}
    route = respx.get(BASE + "/v1/files/f1").mock(
        side_effect=[
            httpx.Response(200, json=fetching),
            httpx.Response(200, json=file_data("validating")),
            httpx.Response(200, json=file_data("ready")),
        ]
    )
    ready = await call(client.files.wait_until_ready("f1"))
    assert ready.status == "ready" and ready.size_bytes == 9 and route.call_count == 3
    parsed = File.from_dict(fetching)
    assert parsed.status == "fetching" and parsed.size_bytes is None


@respx.mock
async def test_pages(client: Any) -> None:
    route = respx.get(BASE + "/v1/jobs").mock(
        side_effect=[
            httpx.Response(
                200,
                json={"data": [job_data(identifier=f"j{i}")], "next_cursor": str(i + 1) if i < 3 else None},
            )
            for i in (1, 2, 3)
        ]
    )
    iterator = client.jobs.list(limit=1, status="succeeded", model="zilapi/nr-4.1")
    assert not route.called
    if isinstance(client, AsyncZilAPI):
        found = [job.id async for job in iterator]
    else:
        found = [job.id for job in iterator]
    assert found == ["j1", "j2", "j3"]
    assert route.calls[-1].request.url.params == httpx.QueryParams(
        dict(limit=1, status="succeeded", model="zilapi/nr-4.1", cursor="3")
    )
    route.respond(json={"data": [], "next_cursor": None})
    page = await call(client.jobs.list_page(cursor="c"))
    assert page.data == [] and page.next_cursor is None
    assert dict(route.calls[-1].request.url.params) == {"cursor": "c"}


@respx.mock
async def test_wait(client: Any) -> None:
    route = respx.get(BASE + "/v1/jobs/j1").mock(
        side_effect=[
            *[httpx.Response(200, json=job_data("processing")) for _ in range(21)],
            httpx.Response(200, json=job_data("failed")),
        ]
    )
    job = await call(client.jobs.wait(Job.from_dict(job_data("queued"))))
    assert job.status == "failed" and route.call_count == 22
    assert client._test_clock.sleeps == [15] * 20 + [60]
    route.respond(json=job_data("processing"))
    client._test_clock.sleeps.clear()
    with pytest.raises(zilapi.WaitTimeoutError) as caught:
        await call(client.jobs.wait("j1", timeout=16))
    assert caught.value.last.status == "processing" and client._test_clock.sleeps == [15, 1]
    route.respond(json=job_data())
    assert (await call(client.jobs.wait("j1", timeout=None))).succeeded


@respx.mock
async def test_download(client: Any, tmp_path: Path) -> None:
    mock_job()
    respx.get(BASE + "/v1/jobs/j1/output").respond(
        json=dict(url=SIGNED, filename="../../audio.mp3", expires_at=DATE)
    )
    get = respx.get(SIGNED).mock(side_effect=[httpx.Response(503), httpx.Response(200, content=b"ID3music")])
    result = await call(client.jobs.download(Job.from_dict(job_data(size=8)), tmp_path))
    assert result == tmp_path / "audio.mp3" and result.read_bytes() == b"ID3music"
    assert "authorization" not in get.calls[-1].request.headers
    with pytest.raises(FileExistsError):
        await call(client.jobs.download("j1", tmp_path))
    get.respond(content=b"new")
    await call(client.jobs.download("j1", result, overwrite=True))
    assert result.read_bytes() == b"new"
    get.respond(502, text="storage unavailable")
    with pytest.raises(zilapi.InternalServerError):
        await call(client.jobs.download("j1", result, overwrite=True))
    assert result.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [result]
