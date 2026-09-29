"""MCP client used by the agent to call LeaveDesk tools.

With AI_MCP_URL empty the LeaveDesk MCP server runs in-process and the client talks to it over
in-memory streams - the full MCP protocol (initialize, tools/call) without a network hop. With
AI_MCP_URL set it connects over streamable HTTP, forwarding the user's credential headers.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from .config import get_ai_settings
from .tools import McpUnavailable, ToolFailure


def _decode(result) -> Any:
    text = "".join(c.text for c in result.content if getattr(c, "type", "") == "text")
    if result.isError:
        try:
            err = json.loads(text)["error"]
        except (ValueError, KeyError, TypeError):
            err = {"kind": "error", "message": text or "MCP tool error"}
        raise ToolFailure(err.get("message", "MCP tool error"), err.get("kind", "error"), err.get("status"), err.get("retryable", False), err.get("options"))
    return json.loads(text) if text else None


async def call_mcp_tool(name: str, arguments: dict, credential: dict[str, str]) -> Any:
    s = get_ai_settings()
    timeout = timedelta(seconds=s.tool_timeout_seconds)
    sent = False
    outcome: tuple[str, Any] | None = None
    try:
        if s.mcp_url:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client

            async with streamablehttp_client(s.mcp_url, headers=credential, timeout=s.tool_timeout_seconds) as (read, write, _):
                async with ClientSession(read, write, read_timeout_seconds=timeout) as session:
                    await session.initialize()
                    sent = True
                    outcome = ("ok", await session.call_tool(name, arguments, read_timeout_seconds=timeout))
        else:
            from mcp.shared.memory import create_connected_server_and_client_session

            from .mcp_server import build_server

            async with create_connected_server_and_client_session(build_server(credential), read_timeout_seconds=timeout) as session:
                sent = True
                outcome = ("ok", await session.call_tool(name, arguments, read_timeout_seconds=timeout))
    except Exception as exc:  # transport/protocol failures (often wrapped in exception groups by anyio)
        if outcome is None:
            raise McpUnavailable(f"{exc.__class__.__name__}: {exc}"[:200], sent=sent) from exc
    # Decode outside the session so tool errors are not wrapped by the transport's task groups.
    return _decode(outcome[1])
