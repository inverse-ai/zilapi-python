from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .._base import model_path, parse
from ..types import Model

if TYPE_CHECKING:
    from .._client import AsyncZilAPI, ZilAPI


def _models(data: Mapping[str, Any]) -> list[Model]:
    return [Model.from_dict(item) for item in data["data"]]


class Models:
    def __init__(self, client: ZilAPI) -> None:
        self._client = client

    def list(self) -> list[Model]:
        """List available models."""
        return parse(_models, self._client._request("GET", "/v1/models"))

    def get(self, model_id: str) -> Model:
        """Retrieve a provider/model identifier."""
        return parse(Model.from_dict, self._client._request("GET", model_path(model_id)))


class AsyncModels:
    def __init__(self, client: AsyncZilAPI) -> None:
        self._client = client

    async def list(self) -> list[Model]:
        """List available models."""
        return parse(_models, await self._client._request("GET", "/v1/models"))

    async def get(self, model_id: str) -> Model:
        """Retrieve a provider/model identifier."""
        return parse(Model.from_dict, await self._client._request("GET", model_path(model_id)))
