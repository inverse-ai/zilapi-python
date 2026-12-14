"""Audio jobs: denoise() from a URL, enhance(), separate(), and the shared exactly-one-input rule."""

from __future__ import annotations

import json
from typing import Any

import pytest
import respx

from zilapi import File

from .conftest import BASE, call, file_data, job_data

URL_IN = "https://example.com/talk.wav"


@respx.mock
async def test_denoise_from_input_url(client: Any) -> None:
    route = respx.post(BASE + "/v1/audio/denoise").respond(202, json=job_data())
    await call(client.audio.denoise(input_url=URL_IN, model="zilapi/nr-4.0"))
    assert json.loads(route.calls[-1].request.content) == {"input_url": URL_IN, "model": "zilapi/nr-4.0"}
    assert route.calls[-1].request.headers["idempotency-key"]  # generated when not supplied


@pytest.mark.parametrize(
    ("method", "path"), [("enhance", "/v1/audio/enhance"), ("separate", "/v1/audio/separate")]
)
@respx.mock
async def test_enhance_and_separate_bodies(client: Any, method: str, path: str) -> None:
    route = respx.post(BASE + path).respond(202, json=job_data())
    create = getattr(client.audio, method)
    job = await call(create(file=File.from_dict(file_data()), idempotency_key="fixed"))
    assert job.id
    assert json.loads(route.calls[-1].request.content) == {"file": "f1"}
    assert route.calls[-1].request.headers["idempotency-key"] == "fixed"
    await call(create(file="f1", model="zilapi/model-x"))
    assert json.loads(route.calls[-1].request.content) == {"file": "f1", "model": "zilapi/model-x"}
    await call(create(input_url=URL_IN))
    assert json.loads(route.calls[-1].request.content) == {"input_url": URL_IN}
    assert route.call_count == 3


@pytest.mark.parametrize("method", ["denoise", "enhance", "separate", "remove_fillers"])
@pytest.mark.parametrize("kwargs", [{}, {"file": "f1", "input_url": URL_IN}])
@respx.mock
async def test_audio_methods_need_exactly_one_input(client: Any, method: str, kwargs: dict[str, Any]) -> None:
    route = respx.post(url__startswith=BASE + "/v1/audio/").respond(202, json=job_data())
    with pytest.raises(ValueError, match="exactly one"):
        await call(getattr(client.audio, method)(**kwargs))
    assert route.call_count == 0


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("denoise", "/v1/audio/denoise"),
        ("enhance", "/v1/audio/enhance"),
        ("separate", "/v1/audio/separate"),
        ("remove_fillers", "/v1/audio/remove-fillers"),
    ],
)
@respx.mock
async def test_audio_methods_forward_webhook_and_end_user(client: Any, method: str, path: str) -> None:
    route = respx.post(BASE + path).respond(202, json=job_data())
    create = getattr(client.audio, method)
    extra = {"webhook_url": "https://app.example.com/hooks/zilapi", "end_user": "user-42"}
    await call(create(input_url=URL_IN, **extra))
    assert json.loads(route.calls[-1].request.content) == {"input_url": URL_IN, **extra}
    await call(create(file="f1", webhook_url=None, end_user=None))
    assert json.loads(route.calls[-1].request.content) == {"file": "f1"}
