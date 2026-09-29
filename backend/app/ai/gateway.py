"""Calls the existing LeaveDesk REST API on behalf of the signed-in user.

By default requests go to this FastAPI app in-process (ASGI transport): no network hop, and the
request runs through exactly the same routes, validation and authorization as the UI's requests.
Set AI_LEAVEDESK_API_URL to call a LeaveDesk API over HTTP instead.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from .config import get_ai_settings


class GatewayError(Exception):
    """A LeaveDesk API call failed. `status` is None for transport failures (never reached the API)."""

    def __init__(self, message: str, status: int | None = None, retryable: bool = False, connect: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.connect = connect  # the request was never sent (safe to retry even for writes)


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300] or f"HTTP {resp.status_code}"
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return "; ".join(str(d.get("msg", "")).removeprefix("Value error, ") for d in detail if isinstance(d, dict))
    return f"HTTP {resp.status_code}"


class LeaveDeskGateway:
    def __init__(self, credential: dict[str, str]):
        self._credential = dict(credential)
        self._cache: dict[str, asyncio.Future] = {}

    def _client(self) -> httpx.AsyncClient:
        s = get_ai_settings()
        timeout = httpx.Timeout(s.tool_timeout_seconds)
        if s.leavedesk_api_url:
            return httpx.AsyncClient(base_url=s.leavedesk_api_url.rstrip("/"), headers=self._credential, timeout=timeout)
        from ..main import app  # imported lazily: main imports the AI router

        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://leavedesk.internal", headers=self._credential, timeout=timeout
        )

    async def request(self, method: str, path: str, params: dict | None = None, json: Any = None) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        try:
            async with self._client() as client:
                resp = await client.request(method, f"/api{path}", params=params, json=json)
        except httpx.ConnectError as exc:
            raise GatewayError(f"LeaveDesk API unreachable: {exc}", retryable=True, connect=True) from exc
        except httpx.TimeoutException as exc:
            raise GatewayError("LeaveDesk API timed out", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise GatewayError(f"LeaveDesk API call failed: {exc}", retryable=True) from exc
        if resp.status_code >= 400:
            raise GatewayError(_detail(resp), status=resp.status_code, retryable=resp.status_code >= 500 or resp.status_code == 429)
        return resp.json() if resp.content else None

    async def get(self, path: str, **params) -> Any:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, body: Any = None, **params) -> Any:
        return await self.request("POST", path, params=params, json=body if body is not None else {})

    async def cached_get(self, path: str, **params) -> Any:
        """GET with a per-gateway (per agent turn) cache, for lookups several tools share.

        Concurrent callers share one in-flight request; failures are not cached.
        """
        key = path + repr(sorted(params.items()))
        task = self._cache.get(key)
        if task is None:
            task = self._cache[key] = asyncio.ensure_future(self.get(path, **params))
        try:
            return await asyncio.shield(task)
        except Exception:
            self._cache.pop(key, None)
            raise

    async def me(self) -> dict:
        return await self.cached_get("/auth/me")
