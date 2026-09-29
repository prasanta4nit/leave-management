"""LeaveDesk AI Assistant: a LangGraph agent layered on top of the existing LeaveDesk API.

The agent never touches the database. Every fact it uses comes from the existing REST routes
(called in-process with the signed-in user's own credentials, so the backend enforces
authorization) or from the HR policy retriever (`rag`). See README "AI Assistant".
"""

import logging

# In-process API calls and MCP messages are per-tool detail; the agent logs one line per tool call.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("mcp").setLevel(logging.WARNING)
