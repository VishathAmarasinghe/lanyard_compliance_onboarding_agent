"""Agent budgets and limits (`AGENT_*`), tuned from evaluation runs (architecture section 9).

Every one is in `.env.example`. Reaching any budget ends the run in Needs review with reason
"budget" (section 13): the cap protects cost and latency, never correctness.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_prompts_dir() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "prompts" / "agent"
        if candidate.is_dir():
            return parent / "prompts"
    return Path("prompts")


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_", extra="ignore")

    max_model_calls: int = Field(default=40, ge=2, le=500)
    """Model calls per run (`ModelCallLimitMiddleware`, run limit, exit 'end')."""

    max_tool_calls: int = Field(default=80, ge=2, le=1000)
    """Tool calls per run, across every tool (`ToolCallLimitMiddleware`)."""

    max_read_document_calls: int = Field(default=25, ge=1, le=200)
    """A tighter limit on the reader, which is the costly tool."""

    max_seconds: float = Field(default=600.0, gt=0, le=7200)
    """Wall-clock time per run."""

    max_cost_usd: Decimal = Field(default=Decimal("3.00"), gt=0, le=Decimal("500"))
    """Model spend per run, from the model layer's ledger (SPEC-10)."""

    repair_attempts: int = Field(default=1, ge=0, le=3)
    """Times the harness asks again when a run ends without a valid proposal (R14-7)."""

    context_trigger_tokens: int = Field(default=80_000, ge=1000, le=1_000_000)
    """Older tool outputs are cleared once the conversation passes this size."""

    context_keep_tool_results: int = Field(default=8, ge=1, le=100)

    tool_retry_max: int = Field(default=2, ge=0, le=5)
    """Retries for read-only tools on transient failures (`ToolRetryMiddleware`)."""

    model_unavailable_alert_minutes: int = Field(default=30, ge=1, le=10_080)
    """A case parked as "model unavailable" for longer than this raises an alert (R14-6)."""

    show_thoughts: bool = True
    """AGENT_SHOW_THOUGHTS: whether staff see the trail's thoughts and notes (display only; the
    trail is always saved in full). The API checks it on the server (SPEC-33)."""

    trace_thoughts: bool = True
    """AGENT_TRACE_THOUGHTS: the masked thought as the output of the chat span in Langfuse."""

    thought_max_chars: int = Field(default=2000, ge=100, le=8000)
    """AGENT_THOUGHT_MAX_CHARS: a thought, note or plan is cut to this length."""

    run_events_max: int = Field(default=400, ge=20, le=5000)
    """AGENT_RUN_EVENTS_MAX: events per run; past it one truncation event is written."""

    prompts_dir: Path = Field(
        default_factory=default_prompts_dir,
        validation_alias=AliasChoices("PROMPTS_DIR", "AGENT_PROMPTS_DIR"),
    )
