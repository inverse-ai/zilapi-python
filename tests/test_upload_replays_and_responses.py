"""Idempotent upload replays, multipart failure handling, download permissions, malformed success bodies,
stream positions and eager list validation."""

from __future__ import annotations

import io
import json
import os
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import zilapi

from .conftest import BASE, DATE, SIGNED, call, file_data, mock_job


def _replay(status: str) -> dict[str, Any]:
    return {"id": "f1", "status": status, "upload": None}


@pytest.mark.parametrize("status", ["ready", "validating"])
@respx.mock
async def test_create_replay_without_upload_resumes_wait(client: Any, status: str) -> None:
    respx.post(BASE + "/v1/files").respond(200, json=_replay(status))
    put = respx.put(url__regex=r"https://storage\.example/.*").respond(200)
    complete = respx.post(BASE + "/v1/files/f1/complete").respond(202, json=file_data("validating"))
    responses = [file_data("ready")] if status == "ready" else [file_data("validating"), file_data("ready")]
    get = respx.get(BASE + "/v1/files/f1").mock(side_effect=[httpx.Response(200, json=r) for r in responses])
    result = await call(client.files.create(b"123456789", filename="a.wav", idempotency_key="same"))
    assert result.is_ready and result.id == "f1"
    assert not put.called and not complete.called
    assert get.call_count == len(responses)


@respx.mock
async def test_create_replay_without_upload_no_wait(client: Any) -> None:
    respx.post(BASE + "/v1/files").respond(200, json=_replay("validating"))
    respx.get(BASE + "/v1/files/f1").respond(json=file_data("validating"))
    result = await call(client.files.create(b"123456789", filename="a.wav", wait=False))
    assert result.status == "validating"


@respx.mock
async def test_create_replay_rejected(client: Any) -> None:
    data = file_data("rejected")
    data["error"] = {"code": "invalid_audio", "message": "bad"}
    respx.post(BASE + "/v1/files").respond(200, json=_replay("rejected"))
    respx.get(BASE + "/v1/files/f1").respond(json=data)
    with pytest.raises(zilapi.FileRejectedError):
        await call(client.files.create(b"123456789", filename="a.wav"))


@respx.mock
async def test_create_replay_expired_window(client: Any) -> None:
    respx.post(BASE + "/v1/files").respond(200, json=_replay("uploading"))
    complete = respx.post(BASE + "/v1/files/f1/complete").respond(202, json=file_data("validating"))
    with pytest.raises(zilapi.UploadError, match="expired"):
        await call(client.files.create(b"123456789", filename="a.wav", idempotency_key="old"))
    assert not complete.called


@respx.mock
async def test_multipart_stops_after_permanent_failure(client: Any) -> None:
    respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "status": "uploading",
            "upload": {
                "method": "multipart",
                "part_size": 1,
                "parts": [{"part_number": i, "url": f"https://storage.example/{i}"} for i in range(1, 21)],
                "expires_at": DATE,
            },
        },
    )
    first = respx.put("https://storage.example/1").respond(403)
    rest = respx.put(url__regex=r"https://storage\.example/\d+").respond(200, headers={"ETag": '"e"'})
    cleanup = respx.delete(BASE + "/v1/files/f1").respond(204)
    with pytest.raises(zilapi.UploadError) as caught:
        await call(client.files.create(b"x" * 20, filename="a.wav", upload_concurrency=1))
    assert caught.value.part_number == 1 and caught.value.status_code == 403
    assert first.call_count == 1 and not rest.called and cleanup.called


@respx.mock
async def test_download_respects_umask(client: Any, tmp_path: Path) -> None:
    mock_job()
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=dict(url=SIGNED, filename="a.mp3", expires_at=DATE))
    respx.get(SIGNED).respond(200, content=b"ID3")
    previous = os.umask(0o022)
    try:
        result = await call(client.jobs.download("j1", tmp_path))
    finally:
        os.umask(previous)
    assert stat.S_IMODE(result.stat().st_mode) == 0o644
    assert list(tmp_path.iterdir()) == [result]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>captive portal</html>", headers={"X-Request-Id": "req_1"}),
        httpx.Response(200, json=[1, 2]),
    ],
    ids=["html", "array"],
)
@respx.mock
async def test_non_json_success_raises_sdk_error(client: Any, response: httpx.Response) -> None:
    respx.get(BASE + "/v1/credits").mock(return_value=response)
    with pytest.raises(zilapi.ZilAPIError) as caught:
        await call(client.credits.retrieve())
    error = caught.value
    assert isinstance(error, zilapi.APIResponseValidationError)
    assert isinstance(error, zilapi.APIStatusError)
    assert error.status == 200 and error.code == "invalid_response"
    if "X-Request-Id" in response.headers:
        assert error.request_id == "req_1" and "req_1" in str(error)


@respx.mock
async def test_stream_uploads_from_current_position(client: Any) -> None:
    create = respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "status": "uploading",
            "upload": {"method": "PUT", "url": SIGNED, "headers": {}, "expires_at": DATE},
        },
    )
    put = respx.put(SIGNED).respond(200)
    respx.post(BASE + "/v1/files/f1/complete").respond(202, json=file_data("validating"))
    stream = io.BytesIO(b"HEADER123456789")
    stream.seek(6)
    await call(client.files.create(stream, filename="a.wav", wait=False))
    assert json.loads(create.calls[0].request.content)["size_bytes"] == 9
    assert put.calls[0].request.content == b"123456789"
    assert stream.tell() == 6


async def test_jobs_list_validates_eagerly(client: Any) -> None:
    with pytest.raises(ValueError, match="limit"):
        client.jobs.list(limit=500)
