"""Workflow worker settings (`WORKFLOW_*`, `VALKEY_*`)."""

from __future__ import annotations

from typing import Literal

from lanyard_contracts.case import Lane
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkflowSettings(BaseSettings):
    """One process is either the intake consumer or the worker pool of one lane (R09-4)."""

    model_config = SettingsConfigDict(env_prefix="WORKFLOW_", extra="ignore")

    role: Literal["intake", "lane", "decisions", "knowledge"] = "intake"
    """`decisions` consumes `case.review_decided`, `case.signoff_decided` and `case.timer_fired`
    and resumes paused cases (SPEC-16, SPEC-18)."""
    lane: Lane = Lane.NORMAL
    prefetch: int = Field(default=4, ge=1, le=100)
    """Messages in flight per process; each is one case run."""

    client_cap_urgent: int = Field(default=4, ge=1, le=1000)
    client_cap_normal: int = Field(default=2, ge=1, le=1000)
    client_cap_bulk: int = Field(default=2, ge=1, le=1000)
    """Cases of one client running at once in a lane, across every worker (fairness)."""

    lease_seconds: int = Field(default=900, ge=10, le=86_400)
    """A held concurrency slot expires after this, so a crashed worker cannot keep it."""

    db_pool_size: int = Field(default=10, ge=2, le=100)

    agent: bool = True
    """Run the agent in the Checking step (SPEC-14). False runs the SPEC-09 stub, which sends
    every case with documents to a person; only for a stack without model keys."""

    coordinator_channel: str = Field(
        default="#lanyard-coordinators",
        validation_alias=AliasChoices(
            "WORKFLOW_COORDINATOR_CHANNEL", "ACTIONS_COORDINATOR_CHANNEL"
        ),
    )
    """The coordinators' Slack channel, for security alerts (R15-1)."""

    def client_cap(self, lane: Lane) -> int:
        return {
            Lane.URGENT: self.client_cap_urgent,
            Lane.NORMAL: self.client_cap_normal,
            Lane.BULK: self.client_cap_bulk,
        }[lane]


class ValkeySettings(BaseSettings):
    """Where Valkey is, with the workflow's own ACL user."""

    model_config = SettingsConfigDict(env_prefix="VALKEY_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(
        default=6379, validation_alias=AliasChoices("VALKEY_PORT", "VALKEY_HOST_PORT")
    )
    workflow_password: SecretStr = SecretStr("")
    username: str = "lanyard_workflow"
