"""LeaveDesk MCP server: the agent's tools, exposed over the Model Context Protocol.

Each MCP tool runs the same tool spec as the in-app agent, which calls the existing LeaveDesk REST
routes with the caller's credentials - so no business rule or permission check is duplicated here.

Who the caller is:
- in-process (the AI assistant): the credential bound when the server object is built;
- streamable HTTP: the request's Authorization or X-Dev-User header;
- stdio (e.g. a desktop MCP host): LEAVEDESK_TOKEN or LEAVEDESK_DEV_USER environment variables.

Run standalone:
    python -m app.ai.mcp_server                      # stdio
    python -m app.ai.mcp_server --transport http     # http://127.0.0.1:8765/mcp
Write tools are marked non-read-only so MCP hosts ask the user before calling them.
"""

from __future__ import annotations

import argparse
import json
import os

import mcp.types as types
from mcp.server.lowlevel import Server

from .context import CREDENTIAL_HEADERS
from .tools import BY_MCP_NAME, SPECS, ToolFailure, run_tool

INSTRUCTIONS = (
    "LeaveDesk HR and leave management. Tools act as the authenticated employee; LeaveDesk enforces who may see or change what. "
    "Use leave.calculate_days before leave.create_request, and confirm write actions with the user."
)


def _env_credential() -> dict[str, str]:
    if os.environ.get("LEAVEDESK_TOKEN"):
        return {"authorization": f"Bearer {os.environ['LEAVEDESK_TOKEN']}"}
    if os.environ.get("LEAVEDESK_DEV_USER"):
        return {"x-dev-user": os.environ["LEAVEDESK_DEV_USER"]}
    return {}


def build_server(credential: dict[str, str] | None = None) -> Server:
    server: Server = Server("leavedesk", version="1.0.0", instructions=INSTRUCTIONS)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=s.mcp_name,
                title=s.title,
                description=s.description,
                inputSchema=s.mcp_schema,
                annotations=types.ToolAnnotations(title=s.title, readOnlyHint=not s.write, destructiveHint=s.write and s.name != "create_leave_request",
                                                  idempotentHint=not s.write, openWorldHint=False),
            )
            for s in SPECS
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
        spec = BY_MCP_NAME.get(name)
        if spec is None:
            raise ValueError(json.dumps({"error": {"kind": "invalid", "message": f"Unknown tool {name}"}}))
        cred = credential
        if cred is None:
            request = getattr(server.request_context, "request", None)
            headers = getattr(request, "headers", None)
            cred = {h: headers[h] for h in CREDENTIAL_HEADERS if headers and h in headers} if headers else _env_credential()
        if not cred:
            raise ValueError(json.dumps({"error": {"kind": "forbidden", "message": "Not authenticated", "status": 401}}))
        try:
            data = await run_tool(spec, cred, arguments or {})
        except ToolFailure as exc:
            raise ValueError(json.dumps({"error": exc.to_dict()})) from exc
        return [types.TextContent(type="text", text=json.dumps(data, default=str))]

    return server


def _http_app(server: Server):
    import contextlib

    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from starlette.applications import Starlette
    from starlette.routing import Mount

    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with manager.run():
            yield

    return Starlette(routes=[Mount("/mcp", app=manager.handle_request)], lifespan=lifespan)


def main() -> None:
    p = argparse.ArgumentParser(description="LeaveDesk MCP server")
    p.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args()
    server = build_server()
    if args.transport == "http":
        import uvicorn

        uvicorn.run(_http_app(server), host=args.host, port=args.port)
    else:
        import anyio
        from mcp.server.stdio import stdio_server

        async def run() -> None:
            async with stdio_server() as (read, write):
                await server.run(read, write, server.create_initialization_options())

        anyio.run(run)


if __name__ == "__main__":
    main()
