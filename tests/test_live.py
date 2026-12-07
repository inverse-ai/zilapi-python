from __future__ import annotations

import math
import os
import struct
import wave
import zlib
from pathlib import Path

import pytest

from zilapi import AsyncZilAPI, ZilAPI

pytestmark = pytest.mark.live


@pytest.fixture
def live_config() -> tuple[str, str]:
    key = os.environ.get("ZILAPI_KEY") or os.environ.get("ZILAPI_API_KEY", "")
    if not key:
        pytest.skip("ZILAPI_KEY is required")
    if not key.startswith("zil_test_") and os.environ.get("ZILAPI_ALLOW_LIVE") != "1":
        pytest.skip("Use a test key or explicitly set ZILAPI_ALLOW_LIVE=1")
    return key, os.environ.get("ZILAPI_BASE_URL", "https://api.zilapi.com")


@pytest.fixture
def wav(tmp_path: Path) -> Path:
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 32000, "NONE", "not compressed"))
        out.writeframes(
            b"".join(
                struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(32000)
            )
        )
    return path


def check_mp3(path: Path) -> None:
    data = path.read_bytes()
    assert data and (data.startswith(b"ID3") or data[0] == 0xFF)


def test_live_sync(live_config: tuple[str, str], wav: Path, tmp_path: Path) -> None:
    key, url = live_config
    with ZilAPI(key, base_url=url) as client:
        assert client.me().account_id
        assert client.models.list()
        assert client.models.get("zilapi/nr-4.0").id == "zilapi/nr-4.0"
        assert client.credits.retrieve().currency == "usd"
        file = client.files.create(wav)
        job = client.jobs.wait(client.audio.denoise(file=file), timeout=300)
        assert job.succeeded
        check_mp3(client.jobs.download(job, tmp_path))
        found = False
        for index, item in enumerate(client.jobs.list(limit=100)):
            if item.id == job.id:
                found = True
                break
            if index >= 299:
                break
        assert found
        client.files.delete(file.id)


async def test_live_async(live_config: tuple[str, str], wav: Path, tmp_path: Path) -> None:
    key, url = live_config
    async with AsyncZilAPI(key, base_url=url) as client:
        assert (await client.me()).account_id
        assert await client.models.list()
        assert (await client.models.get("zilapi/nr-4.0")).id == "zilapi/nr-4.0"
        assert (await client.credits.retrieve()).currency == "usd"
        file = await client.files.create(wav)
        job = await client.jobs.wait(await client.audio.denoise(file=file), timeout=300)
        assert job.succeeded
        check_mp3(await client.jobs.download(job, tmp_path))
        found = False
        index = 0
        async for item in client.jobs.list(limit=100):
            if item.id == job.id:
                found = True
                break
            index += 1
            if index >= 300:
                break
        assert found
        await client.files.delete(file.id)


def tiny_png(path: Path) -> Path:
    """A 16x16 RGB PNG (a red square on white), written without an imaging library."""
    rows = b"".join(
        b"\x00"
        + b"".join(b"\xff\x00\x00" if 4 <= x < 12 and 4 <= y < 12 else b"\xff\xff\xff" for x in range(16))
        for y in range(16)
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )
    return path


def test_live_remove_background(live_config: tuple[str, str], tmp_path: Path) -> None:
    key, url = live_config
    with ZilAPI(key, base_url=url) as client:
        result = client.images.remove_background(tiny_png(tmp_path / "square.png"), timeout=300)
        assert result.succeeded, result.error
        assert result.image is not None and result.mask is not None
        assert result.save(tmp_path / "cutout.png").read_bytes().startswith(b"\x89PNG")
        assert result.read_mask().startswith(b"\x89PNG")
