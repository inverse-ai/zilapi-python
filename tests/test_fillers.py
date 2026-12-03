"""Filler removal: audio.remove_fillers(), typed result.fillers and the fillers JSON output."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import respx

from zilapi import File, FillerReport, Job, JobResult

from .conftest import BASE, SIGNED, call, file_data, job_data

REPORT: dict[str, Any] = {
    "object": "filler_removal",
    "count": 2,
    "removed_seconds": 0.7,
    "input_duration_seconds": 61.0,
    "output_duration_seconds": 60.3,
    "segments": [
        {"start_s": 1.0, "end_s": 1.4, "duration_s": 0.4, "label": "filled_pause", "confidence": 0.9},
        {"start_s": 2.0, "end_s": 2.3, "duration_s": 0.3, "label": "filled_pause", "confidence": 0.7},
    ],
}


def filler_job(status: str = "succeeded", report: dict[str, Any] | None = REPORT) -> dict[str, Any]:
    data = job_data(status=status, size=None)
    data.update(task="audio.remove_fillers", model="zilapi/filler-1.0", options={})
    data["output"]["files"] = [
        {"name": "audio", "size_bytes": 20, "format": "mp3"},
        {"name": "fillers", "size_bytes": len(json.dumps(REPORT)), "format": "json"},
    ]
    data["result"] = {"fillers": report} if report is not None else None
    return data


@respx.mock
async def test_remove_fillers_request_bodies(client: Any) -> None:
    route = respx.post(BASE + "/v1/audio/remove-fillers").respond(202, json=filler_job("queued", None))
    job = await call(client.audio.remove_fillers(file=File.from_dict(file_data()), idempotency_key="fixed"))
    assert json.loads(route.calls[-1].request.content) == {"file": "f1", "model": "zilapi/filler-1.0"}
    assert route.calls[-1].request.headers["idempotency-key"] == "fixed"
    assert job.result is None and job.fillers is None
    await call(client.audio.remove_fillers(input_url="https://example.com/a.wav", timestamps_only=True))
    assert json.loads(route.calls[-1].request.content) == {
        "input_url": "https://example.com/a.wav",
        "model": "zilapi/filler-1.0",
        "options": {"timestamps_only": True},
    }
    await call(client.audio.remove_fillers(file="f1", model=None))
    assert json.loads(route.calls[-1].request.content) == {"file": "f1"}
    assert route.calls[-1].request.headers["idempotency-key"]  # generated when not supplied


@pytest.mark.parametrize("kwargs", [{}, {"file": "f1", "input_url": "https://example.com/a.wav"}])
async def test_remove_fillers_needs_exactly_one_input(client: Any, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        await call(client.audio.remove_fillers(**kwargs))


@respx.mock
async def test_typed_fillers_on_retrieve(client: Any) -> None:
    respx.get(BASE + "/v1/jobs/j1").respond(json=filler_job())
    job = await call(client.jobs.retrieve("j1"))
    assert isinstance(job.result, JobResult) and isinstance(job.fillers, FillerReport)
    report = job.fillers
    assert report.count == 2 and report.removed_seconds == 0.7
    assert report.input_duration_seconds == 61.0 and report.output_duration_seconds == 60.3
    assert report.segments is not None and len(report.segments) == 2
    first = report.segments[0]
    assert (first.start_s, first.end_s, first.duration_s, first.label, first.confidence) == (
        1.0,
        1.4,
        0.4,
        "filled_pause",
        0.9,
    )
    assert report.raw["object"] == "filler_removal"
    assert [f.name for f in job.output.files] == ["audio", "fillers"]
    assert job.output.files[1].format == "json"


def test_list_summary_and_timestamps_only() -> None:
    summary = {**REPORT, "segments": None, "output_duration_seconds": None}
    job = Job.from_dict(filler_job(report=summary) | {"options": {"timestamps_only": True}})
    assert job.fillers is not None and job.fillers.segments is None
    assert job.fillers.output_duration_seconds is None
    assert job.options == {"timestamps_only": True}
    # Other tasks: no result.
    other = Job.from_dict(job_data())
    assert other.result is None and other.fillers is None and other.options == {}


@respx.mock
async def test_download_fillers_json(client: Any, tmp_path: Path) -> None:
    body = json.dumps(REPORT).encode()
    respx.get(BASE + "/v1/jobs/j1").respond(json=filler_job())
    output = respx.get(BASE + "/v1/jobs/j1/output").respond(
        json=dict(url=SIGNED, filename="talk-fillers.json", expires_at="2099-01-01T00:00:00Z", name="fillers")
    )
    respx.get(SIGNED).respond(200, content=body, headers={"Content-Type": "application/json"})
    path = await call(client.jobs.download("j1", tmp_path, name="fillers"))
    assert path.name == "talk-fillers.json"
    assert FillerReport.from_dict(json.loads(path.read_bytes())).count == 2
    assert output.calls[0].request.url.params["name"] == "fillers"
