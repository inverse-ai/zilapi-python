from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .._base import idempotency_key as make_key
from .._base import parse
from ..types import File, Job

if TYPE_CHECKING:
    from .._client import AsyncZilAPI, ZilAPI

# The model used before 0.5.1 by default; requests now omit `model`, so the API picks the task default.
FILLER_MODEL = "zilapi/filler-1.0"

DENOISE_PATH = "/v1/audio/denoise"
ENHANCE_PATH = "/v1/audio/enhance"
SEPARATE_PATH = "/v1/audio/separate"
FILLERS_PATH = "/v1/audio/remove-fillers"


def _audio_body(
    file: str | File | None,
    input_url: str | None,
    model: str | None,
    webhook_url: str | None = None,
    end_user: str | None = None,
) -> dict[str, Any]:
    """The JSON body of every audio job: exactly one of ``file`` / ``input_url``, plus optional fields."""
    if (file is None) == (input_url is None):
        raise ValueError("pass exactly one of file or input_url")
    body: dict[str, Any] = (
        {"file": file.id if isinstance(file, File) else file}
        if file is not None
        else {"input_url": input_url}
    )
    for name, value in (("model", model), ("webhook_url", webhook_url), ("end_user", end_user)):
        if value is not None:
            body[name] = value
    return body


def _filler_body(
    file: str | File | None,
    input_url: str | None,
    model: str | None,
    timestamps_only: bool,
    webhook_url: str | None = None,
    end_user: str | None = None,
) -> dict[str, Any]:
    body = _audio_body(file, input_url, model, webhook_url, end_user)
    if timestamps_only:
        body["options"] = {"timestamps_only": True}
    return body


class Audio:
    def __init__(self, client: ZilAPI) -> None:
        self._client = client

    def _create(self, path: str, body: dict[str, Any], idempotency_key: str | None) -> Job:
        return parse(
            Job.from_dict,
            self._client._request(
                "POST", path, json=body, headers={"Idempotency-Key": make_key(idempotency_key)}
            ),
        )

    def denoise(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for Noise Removal: pass a ready ``file`` or an https ``input_url``.

        Removes background noise and keeps the voice and the room's natural sound. The output is ``audio``.
        ``model=None`` (the default) uses the API's default model.
        """
        return self._create(
            DENOISE_PATH, _audio_body(file, input_url, model, webhook_url, end_user), idempotency_key
        )

    def enhance(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit speech for Speech Enhancement: pass a ready ``file`` or an https ``input_url``.

        Turns noisy, echoey, muffled or phone-quality speech into clear speech. The output is ``audio``.
        ``model=None`` (the default) uses the API's default model.
        """
        return self._create(
            ENHANCE_PATH, _audio_body(file, input_url, model, webhook_url, end_user), idempotency_key
        )

    def separate(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for Vocal Separation: pass a ready ``file`` or an https ``input_url``.

        The job has two outputs: ``vocals`` (the voice) and ``instrumental`` (everything else).
        ``model=None`` (the default) uses the API's default model.
        """
        return self._create(
            SEPARATE_PATH, _audio_body(file, input_url, model, webhook_url, end_user), idempotency_key
        )

    def remove_fillers(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        timestamps_only: bool = False,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for filler removal (um, uh, er): pass a ready ``file`` or an https ``input_url``.

        The job's outputs are ``audio`` (the edited MP3) and ``fillers`` (a JSON report, also on
        ``job.result.fillers``). ``timestamps_only=True`` returns only the report. Works best on
        single-speaker speech; with overlapping speakers short words can occasionally be cut.
        """
        return self._create(
            FILLERS_PATH,
            _filler_body(file, input_url, model, timestamps_only, webhook_url, end_user),
            idempotency_key,
        )


class AsyncAudio:
    def __init__(self, client: AsyncZilAPI) -> None:
        self._client = client

    async def _create(self, path: str, body: dict[str, Any], idempotency_key: str | None) -> Job:
        return parse(
            Job.from_dict,
            await self._client._request(
                "POST", path, json=body, headers={"Idempotency-Key": make_key(idempotency_key)}
            ),
        )

    async def denoise(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for Noise Removal: pass a ready ``file`` or an https ``input_url``.

        Removes background noise and keeps the voice and the room's natural sound. The output is ``audio``.
        ``model=None`` (the default) uses the API's default model.
        """
        return await self._create(
            DENOISE_PATH, _audio_body(file, input_url, model, webhook_url, end_user), idempotency_key
        )

    async def enhance(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit speech for Speech Enhancement: pass a ready ``file`` or an https ``input_url``.

        Turns noisy, echoey, muffled or phone-quality speech into clear speech. The output is ``audio``.
        ``model=None`` (the default) uses the API's default model.
        """
        return await self._create(
            ENHANCE_PATH, _audio_body(file, input_url, model, webhook_url, end_user), idempotency_key
        )

    async def separate(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for Vocal Separation: pass a ready ``file`` or an https ``input_url``.

        The job has two outputs: ``vocals`` (the voice) and ``instrumental`` (everything else).
        ``model=None`` (the default) uses the API's default model.
        """
        return await self._create(
            SEPARATE_PATH, _audio_body(file, input_url, model, webhook_url, end_user), idempotency_key
        )

    async def remove_fillers(
        self,
        *,
        file: str | File | None = None,
        input_url: str | None = None,
        model: str | None = None,
        timestamps_only: bool = False,
        webhook_url: str | None = None,
        end_user: str | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        """Submit audio for filler removal (um, uh, er): pass a ready ``file`` or an https ``input_url``.

        The job's outputs are ``audio`` (the edited MP3) and ``fillers`` (a JSON report, also on
        ``job.result.fillers``). ``timestamps_only=True`` returns only the report. Works best on
        single-speaker speech; with overlapping speakers short words can occasionally be cut.
        """
        return await self._create(
            FILLERS_PATH,
            _filler_body(file, input_url, model, timestamps_only, webhook_url, end_user),
            idempotency_key,
        )
