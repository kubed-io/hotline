"""A JSON-RPC call to an A2A endpoint, over an in-process httpx2 client."""

from __future__ import annotations

from typing import Any

import httpx2

VERSION = {"A2A-Version": "1.0"}


async def rpc(
    client: httpx2.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    path: str = "/agents/assistant/a2a",
    headers: dict[str, str | None] | None = None,
    id: int = 1,
) -> httpx2.Response:
    """POSTs one request to ``path`` with ``A2A-Version: 1.0``, unless ``headers``
    overrides it. A header given as None isn't sent."""
    sent = {**VERSION, **(headers or {})}
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        body["params"] = params
    return await client.post(
        path, json=body, headers={k: v for k, v in sent.items() if v is not None}
    )
