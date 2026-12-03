"""Replays of deleted files, incomplete success bodies, empty 204s, and the storage client's proxy and netrc
handling."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import zilapi

from .conftest import BASE, KEY, SIGNED, call, file_data


@respx.mock
async def test_create_replay_of_deleted_file_raises_upload_error(client: Any) -> None:
    # A failed upload deletes the file; replaying its key returns status "deleted" with no upload.
    respx.post(BASE + "/v1/files").respond(200, json={"id": "f1", "status": "deleted", "upload": None})
    get = respx.get(BASE + "/v1/files/f1").respond(404, json={"code": "not_found", "status": 404})
    with pytest.raises(zilapi.UploadError, match="new idempotency key"):
        await call(client.files.create(b"123456789", filename="a.wav", idempotency_key="failed-before"))
    assert not get.called


@pytest.mark.parametrize(
    ("method", "path", "call_name", "response"),
    [
        ("GET", "/v1/files/f1", "files.retrieve", httpx.Response(200)),
        ("GET", "/v1/credits", "credits.retrieve", httpx.Response(200, json={"error": "x"})),
        ("GET", "/v1/me", "me", httpx.Response(200, json={})),
        ("GET", "/v1/models", "models.list", httpx.Response(200, json={"data": [{"id": "m"}]})),
        ("GET", "/v1/jobs", "jobs.list_page", httpx.Response(200, json={"data": "nope"})),
        ("GET", "/v1/jobs/j1", "jobs.retrieve", httpx.Response(200, json={"id": "j1"})),
        ("POST", "/v1/files", "files.create", httpx.Response(201, json={"status": "uploading"})),
        (
            "POST",
            "/v1/files",
            "files.create",
            httpx.Response(201, json={"id": "f1", "upload": {"method": "PUT"}}),
        ),
    ],
    ids=[
        "empty",
        "credits-missing",
        "me-empty",
        "model-missing",
        "page-wrong-type",
        "job",
        "create-no-id",
        "plan",
    ],
)
@respx.mock
async def test_incomplete_success_body_raises_sdk_error(
    client: Any, method: str, path: str, call_name: str, response: httpx.Response
) -> None:
    response.headers["X-Request-Id"] = "req_9"
    respx.route(method=method, url=BASE + path).mock(return_value=response)
    target: Any = client
    for name in call_name.split("."):
        target = getattr(target, name)
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = {}
    if call_name in ("files.retrieve", "jobs.retrieve"):
        args = (path.rsplit("/", 1)[1],)
    if call_name == "files.create":
        args, kwargs = (b"123456789",), {"filename": "a.wav"}
    with pytest.raises(zilapi.APIResponseValidationError) as caught:
        await call(target(*args, **kwargs))
    error = caught.value
    assert isinstance(error, zilapi.ZilAPIError)
    assert error.code == "invalid_response" and error.request_id == "req_9"


@respx.mock
async def test_delete_accepts_empty_204(client: Any) -> None:
    respx.delete(BASE + "/v1/files/f1").respond(204)
    assert await call(client.files.delete("f1")) is None


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
async def test_storage_client_honours_proxy_environment(
    monkeypatch: pytest.MonkeyPatch, is_async: bool
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    c: Any = zilapi.AsyncZilAPI(KEY) if is_async else zilapi.ZilAPI(KEY)
    try:
        storage = c._storage_client()
        assert storage.trust_env
        assert any("https" in str(pattern.pattern) for pattern in storage._mounts)
    finally:
        await call(c.aclose() if is_async else c.close())


@respx.mock
async def test_storage_requests_never_use_netrc(
    client: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    netrc = tmp_path / "netrc"
    netrc.write_text("machine storage.example login user password secret\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    respx.post(BASE + "/v1/files").respond(
        201,
        json={"id": "f1", "status": "uploading", "upload": {"method": "PUT", "url": SIGNED, "headers": {}}},
    )
    put = respx.put(SIGNED).respond(200)
    respx.post(BASE + "/v1/files/f1/complete").respond(202, json=file_data("validating"))
    await call(client.files.create(b"123456789", filename="a.wav", wait=False))
    assert put.called
    assert "Authorization" not in put.calls.last.request.headers
