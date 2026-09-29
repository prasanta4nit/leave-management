from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

POLICIES_DIR = Path(__file__).parent / "policies"


class AISettings(BaseSettings):
    """AI assistant settings. Environment variables use the AI_ prefix (e.g. AI_BRAIN=claude)."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="AI_", extra="ignore")

    enabled: bool = True
    # "claude" uses the Anthropic API; "rules" is the deterministic offline brain (used by the eval
    # suite and as a fallback when Claude is unreachable); "auto" picks claude when a key is configured.
    brain: Literal["auto", "claude", "rules"] = "auto"
    model: str = "claude-opus-5-5"
    effort_intent: str = "low"
    effort_tools: str = "medium"
    effort_response: str = "low"
    llm_timeout_seconds: float = 90
    # Server-side refusal fallbacks (beta server-side-fallback-2026-07-01, Claude API only).
    llm_fallbacks: bool = True
    anthropic_api_key: str = Field(default="", validation_alias=AliasChoices("AI_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"))

    # How the agent reaches LeaveDesk tools: through the LeaveDesk MCP server (falls back to direct
    # calls when MCP is unavailable) or directly.
    tool_transport: Literal["mcp", "direct"] = "mcp"
    # Empty = run the MCP server in-process (real MCP protocol over memory streams).
    mcp_url: str = ""
    # Empty = call this FastAPI app in-process; otherwise the base URL of a LeaveDesk API.
    leavedesk_api_url: str = ""

    # Conversation checkpoints, run log and the policy vector index. Kept apart from the LeaveDesk
    # database on purpose. sqlite:///path or postgresql://... (Postgres also enables pgvector).
    store_url: str = "sqlite:///./ai_store.db"
    embeddings: Literal["hashing", "fastembed"] = "hashing"
    policies_dir: str = str(POLICIES_DIR)

    max_tool_rounds: int = 4
    tool_retries: int = 2
    tool_timeout_seconds: float = 20
    history_turns: int = 6
    # Dev-only fault injection to demonstrate recovery, e.g. "get_leave_balance=error,mcp=down".
    # Values: error (always fails), flaky (fails once, then succeeds), down (transport unavailable).
    fault_injection: str = ""

    @property
    def sqlite_path(self) -> str | None:
        if self.store_url.startswith("sqlite:///"):
            return self.store_url.removeprefix("sqlite:///")
        return None


@lru_cache
def get_ai_settings() -> AISettings:
    return AISettings()
