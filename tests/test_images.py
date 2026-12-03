"""Background removal: images.remove_background() (multipart, file, input_url), waiting, outputs."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from zilapi import (
    APIStatusError,
    AsyncBackgroundRemoval,
    BackgroundRemoval,
    File,
    IncompleteDownloadError,
    Job,
    JobFailedError,
    OutputLink,
    WaitTimeoutError,
)
from zilapi.resources import images

from .conftest import BASE, call, file_data, job_data

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24  # The SDK does not inspect the image; the server does.
CUTOUT = b"cutout-png-bytes"
MASK = b"mask-png"
SIGNED_IMAGE = "https://storage.example/cutout?signature=private_signature"
SIGNED_MASK = "https://storage.example/mask?signature=private_signature"
FUTURE = "2099-01-01T00:00:00Z"


def bgr_job(status: str = "succeeded", **extra: Any) -> dict[str, Any]:
    data = job_data(status=status, size=None)
    data.update(task="image.remove_background", model="zilapi/bgr-1.0", options={})
    data["input"] = {"file": "f1", "duration_seconds": None}
    data["receipt"] = {
        "billable_seconds": 0,
        "billable_units": 1,
        "unit": "image",
        "minimum_applied": False,
        "unit_price_micros": 10000,
        "unit_price_micros_per_minute": 600000,
        "unit_price_display": "$0.01 / image",
        "pricing_version": 1,
        "charged_micros": 10000 if status == "succeeded" else None,
        "ledger_txn_id": None,
    }
    data["output"] = (
        {
            "format": "png",
            "bitrate_kbps": None,
            "size_bytes": None,
            "expires_at": FUTURE,
            "deleted": False,
            "files": [
                {"name": "image", "size_bytes": len(CUTOUT), "format": "png"},
                {"name": "mask", "size_bytes": len(MASK), "format": "png"},
            ],
        }
        if status == "succeeded"
        else None
    )
    data.update(extra)
    return data


def multipart_parts(request: httpx.Request) -> dict[str, tuple[str | None, str | None, bytes]]:
    """Split a multipart body into {field: (filename, content type, value)}."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    parts: dict[str, tuple[str | None, str | None, bytes]] = {}
    for chunk in request.content.split(b"--" + boundary)[1:-1]:
        head, _, value = chunk.strip(b"\r\n").partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n") if ": " in line)
        disposition = headers["Content-Disposition"]
        name = disposition.split('name="')[1].split('"')[0]
        filename = disposition.split('filename="')[1].split('"')[0] if "filename=" in disposition else None
        parts[name] = (filename, headers.get("Content-Type"), value)
    return parts


def is_async(client: Any) -> bool:
    return hasattr(client, "aclose")


@respx.mock
async def test_local_image_is_one_multipart_request_then_waits(client: Any, tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(PNG)
    create = respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("queued"))
    poll = respx.get(BASE + "/v1/jobs/j1").mock(
        side_effect=[
            httpx.Response(200, json=bgr_job("processing")),
            httpx.Response(200, json=bgr_job("succeeded")),
        ]
    )
    result = await call(client.images.remove_background(photo, end_user="user-42"))
    assert isinstance(result, AsyncBackgroundRemoval if is_async(client) else BackgroundRemoval)
    request = create.calls[0].request
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert request.headers["idempotency-key"]
    assert "authorization" in request.headers
    parts = multipart_parts(request)
    assert parts["file"] == ("photo.jpg", "image/jpeg", PNG)
    assert parts["model"][2] == b"zilapi/bgr-1.0" and parts["end_user"][2] == b"user-42"
    assert set(parts) == {"file", "model", "end_user"}
    assert poll.call_count == 2
    assert client._test_clock.sleeps == [1.0]  # Image cadence: one second, not the audio 15 s.
    assert result.succeeded and result.status == "succeeded" and result.error is None
    assert result.id == "j1" and result.job.task == "image.remove_background"
    assert result.image is not None and result.image.size_bytes == len(CUTOUT)
    assert result.mask is not None and result.mask.name == "mask" and result.mask.format == "png"
    assert result.expires_at is not None
    receipt = result.job.receipt
    assert (receipt.unit, receipt.billable_units, receipt.billable_seconds) == ("image", 1, 0)
    assert receipt.unit_price_micros == 10000 and receipt.unit_price_display == "$0.01 / image"
    assert result.job.output is not None and result.job.output.bitrate_kbps is None
    assert result.job.input.duration_seconds is None


@respx.mock
@pytest.mark.parametrize(
    ("source", "kwargs", "filename", "content_type"),
    [
        (PNG, {"filename": "a.png"}, "a.png", "image/png"),
        (io.BytesIO(PNG), {"filename": "b.webp"}, "b.webp", "image/webp"),
        (PNG, {"filename": "blob", "content_type": "image/png"}, "blob", "image/png"),
    ],
)
async def test_bytes_and_streams(
    client: Any, source: Any, kwargs: dict[str, Any], filename: str, content_type: str
) -> None:
    create = respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("queued"))
    result = await call(client.images.remove_background(source, wait=False, model=None, **kwargs))
    assert result.status == "queued" and result.image is None
    parts = multipart_parts(create.calls[0].request)
    assert parts == {"file": (filename, content_type, PNG)}  # model=None: the server default.


async def test_local_image_needs_a_name_and_known_type(client: Any) -> None:
    with pytest.raises(ValueError, match="filename"):
        await call(client.images.remove_background(PNG))
    with pytest.raises(ValueError, match="content_type"):
        await call(client.images.remove_background(PNG, filename="a.heic"))


@respx.mock
async def test_file_and_input_url_send_json(client: Any) -> None:
    route = respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("queued"))
    await call(
        client.images.remove_background(
            file=File.from_dict(file_data()),
            webhook_url="https://example.com/hooks/zilapi",
            wait=False,
            idempotency_key="fixed",
        )
    )
    request = route.calls[-1].request
    assert request.headers["content-type"] == "application/json"
    assert request.headers["idempotency-key"] == "fixed"
    assert json.loads(request.content) == {
        "file": "f1",
        "model": "zilapi/bgr-1.0",
        "webhook_url": "https://example.com/hooks/zilapi",
    }
    await call(client.images.remove_background(input_url="https://example.com/p.jpg", model=None, wait=False))
    assert json.loads(route.calls[-1].request.content) == {"input_url": "https://example.com/p.jpg"}


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"file": "f1", "input_url": "https://example.com/a.png"}, {"image": PNG, "file": "f1"}],
)
async def test_exactly_one_input(client: Any, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        await call(client.images.remove_background(**kwargs))


@respx.mock
async def test_multipart_retry_resends_identical_body_and_key(client: Any) -> None:
    route = respx.post(BASE + "/v1/image/remove-background").mock(
        side_effect=[httpx.Response(503), httpx.Response(202, json=bgr_job("queued"))]
    )
    await call(client.images.remove_background(PNG, filename="a.png", wait=False))
    first, second = (c.request for c in route.calls)
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]
    assert multipart_parts(first) == multipart_parts(second)


@respx.mock
async def test_save_read_and_mask(client: Any, tmp_path: Path) -> None:
    respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("succeeded"))

    def link(request: httpx.Request) -> httpx.Response:
        name = request.url.params.get("name")
        url, filename = (
            (SIGNED_MASK, "photo-mask.png") if name == "mask" else (SIGNED_IMAGE, "photo-cutout.png")
        )
        return httpx.Response(
            200, json={"url": url, "filename": filename, "expires_at": FUTURE, "name": name or "image"}
        )

    output = respx.get(BASE + "/v1/jobs/j1/output").mock(side_effect=link)
    respx.get(SIGNED_IMAGE).respond(200, content=CUTOUT, headers={"Content-Type": "image/png"})
    respx.get(SIGNED_MASK).respond(200, content=MASK, headers={"Content-Type": "image/png"})
    respx.get(BASE + "/v1/jobs/j1").respond(json=bgr_job("succeeded"))
    result = await call(client.images.remove_background(PNG, filename="photo.png"))
    saved = await call(result.save(tmp_path))
    assert saved.name == "photo-cutout.png" and saved.read_bytes() == CUTOUT
    mask = await call(result.save_mask(tmp_path / "m.png"))
    assert mask.read_bytes() == MASK
    assert await call(result.read()) == CUTOUT
    assert await call(result.read_mask()) == MASK
    assert [c.request.url.params["name"] for c in output.calls] == ["image", "mask", "image", "mask"]
    with pytest.raises(FileExistsError):
        await call(result.save(tmp_path))
    assert (await call(result.save(tmp_path, overwrite=True))).read_bytes() == CUTOUT


@respx.mock
async def test_failed_job_is_returned_and_saving_raises(client: Any, tmp_path: Path) -> None:
    failed = bgr_job("failed", error={"code": "invalid_image", "message": "Not a PNG, JPEG or WebP image"})
    respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("queued"))
    respx.get(BASE + "/v1/jobs/j1").respond(json=failed)
    result = await call(client.images.remove_background(input_url="https://example.com/x.png"))
    assert not result.succeeded and result.error is not None and result.error.code == "invalid_image"
    with pytest.raises(JobFailedError) as caught:
        await call(result.save(tmp_path))
    assert caught.value.code == "invalid_image" and caught.value.job.id == "j1"
    with pytest.raises(JobFailedError, match="queued"):
        await call(type(result)(Job.from_dict(bgr_job("queued")), client).read_mask())


@respx.mock
async def test_wait_false_then_wait_and_refresh(client: Any) -> None:
    respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("queued"))
    poll = respx.get(BASE + "/v1/jobs/j1").mock(
        side_effect=[
            httpx.Response(200, json=bgr_job("processing")),
            httpx.Response(200, json=bgr_job("succeeded")),
        ]
    )
    result = await call(client.images.remove_background(file="f1", wait=False))
    assert poll.call_count == 0 and result.status == "queued"
    refreshed = await call(result.refresh())
    assert refreshed.status == "processing"
    done = await call(refreshed.wait())
    assert done.succeeded and poll.call_count == 2


@respx.mock
async def test_wait_timeout_carries_the_job(client: Any) -> None:
    respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("queued"))
    respx.get(BASE + "/v1/jobs/j1").respond(json=bgr_job("processing"))
    with pytest.raises(WaitTimeoutError) as caught:
        await call(client.images.remove_background(file="f1", timeout=3))
    assert caught.value.last.status == "processing"


def test_audio_receipts_still_parse() -> None:
    data = job_data()
    data["receipt"]["unit_price_micros"] = None  # $0.043/min is not a whole number of micros per second.
    receipt = Job.from_dict(data).receipt
    assert receipt.unit_price_micros is None and receipt.unit == "audio_second"
    assert receipt.billable_units is None and receipt.unit_price_display is None
    assert receipt.billable_ms is None and receipt.unit_price_micros_per_minute is None


def test_millisecond_receipts_parse() -> None:
    data = job_data()
    data["receipt"].update(
        unit="video_second",
        billable_units=11,
        billable_seconds=11,
        billable_ms=10_010,
        unit_price_micros=None,
        unit_price_micros_per_minute=100_000,
        charged_micros=16_684,
    )
    receipt = Job.from_dict(data).receipt
    assert (receipt.unit, receipt.billable_seconds, receipt.billable_ms) == ("video_second", 11, 10_010)
    assert receipt.unit_price_micros_per_minute == 100_000
    assert receipt.charged_micros == -(-10_010 * 100_000 // 60_000)  # ceil(16,683.33) = 16,684


@respx.mock
async def test_large_local_image_streams_through_files_create(
    client: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(images, "INLINE_MAX_BYTES", 16)
    photo = tmp_path / "big.png"
    photo.write_bytes(PNG)  # 32 bytes: above the patched inline limit
    create = respx.post(BASE + "/v1/files").respond(
        201,
        json={
            "id": "f1",
            "status": "uploading",
            "upload": {"method": "PUT", "url": SIGNED_IMAGE, "headers": {}, "expires_at": FUTURE},
        },
    )
    put = respx.put(SIGNED_IMAGE).respond(200)
    complete = respx.post(BASE + "/v1/files/f1/complete").respond(202, json=file_data("validating"))
    job = respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("queued"))
    result = await call(
        client.images.remove_background(photo, wait=False, end_user="u1", idempotency_key="op-1")
    )
    assert result.status == "queued"
    assert json.loads(create.calls[0].request.content) == {
        "filename": "big.png",
        "size_bytes": len(PNG),
        "content_type": "image/png",
    }
    assert create.calls[0].request.headers["idempotency-key"] == "op-1:file"
    assert put.calls[0].request.content == PNG
    assert complete.calls[0].request.headers["idempotency-key"] == "op-1:file:complete"
    request = job.calls[0].request
    assert request.headers["content-type"] == "application/json"
    assert request.headers["idempotency-key"] == "op-1"
    assert json.loads(request.content) == {"file": "f1", "model": "zilapi/bgr-1.0", "end_user": "u1"}


def test_file_key_fits_the_upload_limit() -> None:
    assert images._file_key("k") == "k:file"
    long = images._file_key("x" * 255)
    assert len(long) <= 246 and long.endswith(":file") and long == images._file_key("x" * 255)


def test_payment_required_and_new_fields_parse() -> None:
    job = Job.from_dict(
        bgr_job(
            "payment_required",
            payment={"amount_due_micros": 10000, "display": "$0.01", "expires_at": FUTURE},
            end_user="u1",
            served_by="ml_server",
        )
    )
    assert not job.is_terminal  # Keeps waiting until paid or expired.
    assert job.payment is not None and job.payment.amount_due_micros == 10000
    assert job.payment.expires_at is not None and job.payment.display == "$0.01"
    assert (job.end_user, job.served_by) == ("u1", "ml_server")
    done = Job.from_dict(bgr_job("succeeded"))
    assert done.payment is None and done.output is not None and done.output.deleted is False
    link = OutputLink.from_dict(
        {"url": SIGNED_MASK, "filename": "a-mask.png", "expires_at": FUTURE, "name": "mask"}
    )
    assert link.name == "mask"


@respx.mock
async def test_finished_job_skips_polling(client: Any) -> None:
    respx.post(BASE + "/v1/image/remove-background").respond(202, json=bgr_job("succeeded"))
    poll = respx.get(BASE + "/v1/jobs/j1").respond(json=bgr_job("succeeded"))
    result = await call(client.images.remove_background(file="f1"))
    assert result.succeeded and poll.call_count == 0


@respx.mock
async def test_payment_required_outputs_go_to_the_output_endpoint(client: Any, tmp_path: Path) -> None:
    locked = bgr_job(
        "payment_required", payment={"amount_due_micros": 10000, "display": "$0.01", "expires_at": FUTURE}
    )
    respx.post(BASE + "/v1/image/remove-background").respond(202, json=locked)
    respx.get(BASE + "/v1/jobs/j1").respond(json=locked)
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(
        402, json={"title": "Payment required", "code": "payment_required", "status": 402}
    )
    result = await call(client.images.remove_background(file="f1", wait=False))
    with pytest.raises(APIStatusError) as caught:
        await call(result.save(tmp_path))
    assert not isinstance(caught.value, JobFailedError)
    assert caught.value.status == 402 and output.call_count == 1


@respx.mock
async def test_payment_required_paid_then_size_checked(client: Any, tmp_path: Path) -> None:
    locked = bgr_job(
        "payment_required", payment={"amount_due_micros": 10000, "display": "$0.01", "expires_at": FUTURE}
    )
    respx.post(BASE + "/v1/image/remove-background").respond(202, json=locked)
    respx.get(BASE + "/v1/jobs/j1").respond(json=bgr_job("succeeded"))  # Paid by the output call.
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(
        json={"url": SIGNED_IMAGE, "filename": "p-cutout.png", "expires_at": FUTURE, "name": "image"}
    )
    # A body shorter than the stored size (but matching its own Content-Length) must be refused.
    respx.get(SIGNED_IMAGE).respond(200, content=CUTOUT[:5])
    result = await call(client.images.remove_background(file="f1", wait=False))
    with pytest.raises(IncompleteDownloadError):
        await call(result.save(tmp_path / "x.png"))
    assert output.call_count >= 2  # The paying call, then the download's own link.
