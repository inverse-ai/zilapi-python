from __future__ import annotations

import inspect
from collections.abc import AsyncIterator
from typing import Any

import pytest
import respx

from zilapi import AsyncZilAPI, ZilAPI

BASE = "https://api.zilapi.com"
KEY = "zil_test_fakekey123"
SIGNED = "https://storage.example/audio?signature=private_signature"
DATE = "2026-01-01T00:00:00Z"


def file_data(status: str = "ready") -> dict[str, Any]:
    return dict(
        id="f1",
        object="file",
        filename="a.wav",
        content_type="audio/wav",
        size_bytes=9,
        status=status,
        duration_seconds=2.0,
        error=None,
        mode="test",
        created_at=DATE,
        ready_at=DATE,
        expires_at=None,
        future_field=True,
    )


def job_data(status: str = "succeeded", identifier: str = "j1", size: int | None = 20) -> dict[str, Any]:
    return dict(
        id=identifier,
        object="job",
        task="denoise",
        model="zilapi/nr-4.1",
        status=status,
        progress=1.0,
        input={"file": "f1", "duration_seconds": 2.0},
        output={"format": "mp3", "bitrate_kbps": 128, "size_bytes": size, "expires_at": DATE},
        cost={"estimated_micros": 10, "charged_micros": 10, "display": "$0.01"},
        receipt={
            "billable_seconds": 2,
            "minimum_applied": False,
            "unit_price_micros": 5,
            "pricing_version": 1,
            "charged_micros": 10,
            "ledger_txn_id": "tx1",
        },
        error=None,
        mode="test",
        created_at=DATE,
        started_at=None,
        finished_at=DATE,
    )


def mock_job(size: int | None = None) -> Any:
    """Mock GET /v1/jobs/j1 (downloads by id read the job for its expected output size)."""
    return respx.get(BASE + "/v1/jobs/j1").respond(json=job_data(size=size))


def model_data() -> dict[str, Any]:
    return dict(
        id="zilapi/nr-4.1",
        object="model",
        task="denoise",
        name="NR",
        description="Denoise",
        status="available",
        pricing={
            "unit": "second",
            "unit_price_micros": 5,
            "min_units": 1,
            "pricing_version": 1,
            "display": "$0.01",
            "currency": "usd",
        },
        limits={"max_bytes": None, "max_seconds": 3600},
        output={"format": "mp3"},
    )


@pytest.fixture
def me_data() -> dict[str, Any]:
    return dict(account_id="a1", key_id="k1", mode="test", scopes=["*"], balance=None)


async def call(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, delay: float) -> None:
        self.now += delay
        self.sleeps.append(delay)

    async def asleep(self, delay: float) -> None:
        self.sleep(delay)


@pytest.fixture(params=[False, True], ids=["sync", "async"])
async def client(request: pytest.FixtureRequest) -> AsyncIterator[Any]:
    c: Any = AsyncZilAPI(KEY) if request.param else ZilAPI(KEY)
    clock = Clock()
    c._monotonic = clock.monotonic
    c._sleep = clock.asleep if request.param else clock.sleep
    c._test_clock = clock
    yield c
    await call(c.aclose() if request.param else c.close())
