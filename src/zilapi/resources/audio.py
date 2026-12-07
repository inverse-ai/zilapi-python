from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .._base import idempotency_key as make_key
from .._base import parse
from ..types import File, Job

if TYPE_CHECKING:
    from .._client import AsyncZilAPI, ZilAPI

# The model used before 0.5.1 by default; requests now omit `model`, so the API picks the task default.
FILLER_MODEL = "zilapi/filler-1.0"


def _filler_body(
    file: str | File | None, input_url: str | None, model: str | None, timestamps_only: bool
) -> dict[str, Any]:
    if (file is None) == (input_url is None):
        raise ValueError("pass exactly one of file or input_url")
    body: dict[str, Any] = (
        {"file": file.id if isinstance(file, File) else file}
        if file is not None
        else {"input_url": input_url}
    )
    if model is not None:
        body["model"] = model
    if timestamps_only:
        body["options"] = {"timestamps_only": True}
    return body


class Audio:
    def __init__(self, client: ZilAPI) -> None:
        self._client = client

    def denoise(
        self, *, file: str | File, model: str | None = None, idempotency_key: str | None = None
    ) -> Job:
        """Submit a ready file for denoising. ``model=None`` (the default) uses the API's default model."""
        body = {"file": file.id if isinstance(file, File) else file}
        if model is not None:
            body["model"] = model
        return parse(
            Job.from_dict,
            self._client._request(
                "POST", "/v1/audio/denoise", json=body, headers={"Idempotency-Key": make_key(idempotency_key)}
            ),
        )

    def remove_fillers(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        timestamps_only: bool = False,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for filler removal (um, uh, er): pass a ready ``file`` or an https ``input_url``.

        The job's outputs are ``audio`` (the edited MP3) and ``fillers`` (a JSON report, also on
        ``job.result.fillers``). ``timestamps_only=True`` returns only the report. Works best on
        single-speaker speech; with overlapping speakers short words can occasionally be cut.
        """
        return parse(
            Job.from_dict,
            self._client._request(
                "POST",
                "/v1/audio/remove-fillers",
                json=_filler_body(file, input_url, model, timestamps_only),
                headers={"Idempotency-Key": make_key(idempotency_key)},
            ),
        )


class AsyncAudio:
    def __init__(self, client: AsyncZilAPI) -> None:
        self._client = client

    async def denoise(
        self, *, file: str | File, model: str | None = None, idempotency_key: str | None = None
    ) -> Job:
        """Submit a ready file for denoising. ``model=None`` (the default) uses the API's default model."""
        body = {"file": file.id if isinstance(file, File) else file}
        if model is not None:
            body["model"] = model
        return parse(
            Job.from_dict,
            await self._client._request(
                "POST", "/v1/audio/denoise", json=body, headers={"Idempotency-Key": make_key(idempotency_key)}
            ),
        )

    async def remove_fillers(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        timestamps_only: bool = False,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for filler removal (um, uh, er): pass a ready ``file`` or an https ``input_url``.

        The job's outputs are ``audio`` (the edited MP3) and ``fillers`` (a JSON report, also on
        ``job.result.fillers``). ``timestamps_only=True`` returns only the report. Works best on
        single-speaker speech; with overlapping speakers short words can occasionally be cut.
        """
        return parse(
            Job.from_dict,
            await self._client._request(
                "POST",
                "/v1/audio/remove-fillers",
                json=_filler_body(file, input_url, model, timestamps_only),
                headers={"Idempotency-Key": make_key(idempotency_key)},
            ),
        )
