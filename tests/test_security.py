"""Signed storage URLs must not leak through logs, exceptions or races."""

from __future__ import annotations

import logging
import os
import traceback
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import zilapi
from zilapi import APIConnectionError
from zilapi._downloads import _place

from .conftest import BASE, DATE, SIGNED, call, mock_job


@respx.mock
async def test_httpx_logs_are_redacted(client: Any, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    mock_job()
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=dict(url=SIGNED, filename="a.mp3", expires_at=DATE))
    respx.get(SIGNED).respond(content=b"ID3")
    with caplog.at_level(logging.DEBUG):
        await call(client.jobs.download("j1", tmp_path))
    assert "private_signature" not in caplog.text
    assert any(r.name == "httpx" for r in caplog.records)  # httpx did log, but redacted


@respx.mock
async def test_storage_error_body_is_dropped(client: Any, tmp_path: Path) -> None:
    mock_job()
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(
        json=dict(url=SIGNED, filename="a.mp3", expires_at=DATE)
    )
    storage = respx.get(SIGNED).respond(
        403, text=f"<Error>denied {SIGNED}</Error>", headers={"X-Amz-Echo": SIGNED}
    )
    with pytest.raises(zilapi.PermissionDeniedError) as caught:
        await call(client.jobs.download("j1", tmp_path))
    assert storage.call_count == 2 and output.call_count == 2  # One retry with a fresh link, then raise.
    rendered = "".join(traceback.format_exception(caught.type, caught.value, caught.tb))
    assert "private_signature" not in rendered + repr(caught.value.body) + str(caught.value.headers)


@respx.mock
async def test_connection_error_cause_is_dropped(client: Any, tmp_path: Path) -> None:
    mock_job()
    respx.get(BASE + "/v1/jobs/j1/output").respond(json=dict(url=SIGNED, filename="a.mp3", expires_at=DATE))
    respx.get(SIGNED).mock(side_effect=httpx.ConnectError(f"cannot reach {SIGNED}"))
    with pytest.raises(APIConnectionError) as caught:
        await call(client.with_options(max_retries=0).jobs.download("j1", tmp_path))
    assert caught.value.__cause__ is None
    rendered = "".join(traceback.format_exception(caught.type, caught.value, caught.tb))
    assert "private_signature" not in rendered


def test_place_without_overwrite_never_clobbers(tmp_path: Path) -> None:
    target = tmp_path / "out.mp3"
    first = tmp_path / ".t1"
    first.write_bytes(b"first")
    _place(first, target, overwrite=False)
    second = tmp_path / ".t2"
    second.write_bytes(b"second")
    with pytest.raises(FileExistsError):
        _place(second, target, overwrite=False)
    assert target.read_bytes() == b"first"
    _place(second, target, overwrite=True)
    assert target.read_bytes() == b"second" and not os.path.exists(second)
