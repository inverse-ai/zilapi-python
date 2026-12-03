from __future__ import annotations

from typing import TYPE_CHECKING

from .._base import parse
from ..types import Credits

if TYPE_CHECKING:
    from .._client import AsyncZilAPI, ZilAPI


class CreditsResource:
    def __init__(self, client: ZilAPI) -> None:
        self._client = client

    def retrieve(self) -> Credits:
        """Retrieve available, reserved, and total account credit."""
        return parse(Credits.from_dict, self._client._request("GET", "/v1/credits"))


class AsyncCredits:
    def __init__(self, client: AsyncZilAPI) -> None:
        self._client = client

    async def retrieve(self) -> Credits:
        """Retrieve available, reserved, and total account credit."""
        return parse(Credits.from_dict, await self._client._request("GET", "/v1/credits"))
