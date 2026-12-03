"""The API key comes from ZILAPI_KEY first, then ZILAPI_API_KEY (the older name)."""

from __future__ import annotations

import pytest
import respx

import zilapi
from zilapi import AsyncZilAPI, ZilAPI

from .conftest import BASE

NEW = "zil_test_KEYENVNEWNAME"
OLD = "zil_test_KEYENVOLDNAME"
CREDITS = {
    "object": "credits",
    "balance_micros": 0,
    "reserved_micros": 0,
    "available_micros": 0,
    "currency": "usd",
    "display": "$0.00",
}
CASES = [
    ({"ZILAPI_KEY": NEW}, NEW),
    ({"ZILAPI_API_KEY": OLD}, OLD),
    ({"ZILAPI_KEY": NEW, "ZILAPI_API_KEY": OLD}, NEW),
    ({"ZILAPI_KEY": NEW, "ZILAPI_API_KEY": NEW}, NEW),
    ({"ZILAPI_KEY": "", "ZILAPI_API_KEY": OLD}, OLD),
]
IDS = ["new-name-only", "old-name-only", "both-new-wins", "both-same", "empty-new-name-falls-back"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ZILAPI_KEY", "ZILAPI_API_KEY", "ZILAPI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


def set_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(("env", "expected"), CASES, ids=IDS)
def test_sync_key_from_environment(
    env: dict[str, str], expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_env(monkeypatch, env)
    with respx.mock, ZilAPI() as client:
        route = respx.get(BASE + "/v1/credits").respond(json=CREDITS)
        client.credits.retrieve()
        assert route.calls[0].request.headers["authorization"] == f"Bearer {expected}"


@pytest.mark.parametrize(("env", "expected"), CASES, ids=IDS)
async def test_async_key_from_environment(
    env: dict[str, str], expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_env(monkeypatch, env)
    with respx.mock:
        route = respx.get(BASE + "/v1/credits").respond(json=CREDITS)
        async with AsyncZilAPI() as client:
            await client.credits.retrieve()
        assert route.calls[0].request.headers["authorization"] == f"Bearer {expected}"


@pytest.mark.parametrize("cls", [ZilAPI, AsyncZilAPI])
@pytest.mark.parametrize("env", [{}, {"ZILAPI_KEY": "", "ZILAPI_API_KEY": ""}], ids=["neither", "both-empty"])
def test_missing_key_names_zilapi_key(
    cls: type[ZilAPI] | type[AsyncZilAPI], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_env(monkeypatch, env)
    with pytest.raises(zilapi.ZilAPIError) as info:
        cls()
    message = str(info.value)
    assert "ZILAPI_KEY" in message
    assert "ZILAPI_API_KEY" in message  # the older name is named as an alternative


@pytest.mark.parametrize(
    "base_url", ["https://api.zilapi.com/v1", "https://api.zilapi.com/v1/", "https://api.zilapi.com///"]
)
def test_base_url_trailing_v1_and_slashes_are_trimmed(base_url: str) -> None:
    with respx.mock, ZilAPI(api_key=NEW, base_url=base_url) as client:
        route = respx.get(BASE + "/v1/credits").respond(json=CREDITS)
        assert client.base_url == "https://api.zilapi.com"
        client.credits.retrieve()
        assert route.call_count == 1


def test_explicit_key_beats_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, {"ZILAPI_KEY": NEW, "ZILAPI_API_KEY": OLD})
    with respx.mock, ZilAPI(api_key="zil_test_EXPLICIT") as client:
        route = respx.get(BASE + "/v1/credits").respond(json=CREDITS)
        client.credits.retrieve()
        assert route.calls[0].request.headers["authorization"] == "Bearer zil_test_EXPLICIT"
