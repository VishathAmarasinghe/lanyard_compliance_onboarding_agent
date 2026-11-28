"""Evaluation settings, from the environment (`make eval` loads .env.example, then .env).

Every value has a safe local default and is listed in `.env.example` (rule 7).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]
"""The repository root."""
EVAL_DIR = ROOT / "eval"
DATASETS = EVAL_DIR / "datasets"
SAMPLES = DATASETS / "samples"
REPORTS = EVAL_DIR / "reports"
RUNS = REPORTS / "runs"
BASELINES = EVAL_DIR / "baselines"

Provider = Literal["openai", "anthropic"]


class EvalSettings(BaseSettings):
    """Where the stack is and how a run behaves."""

    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    tenant_id: str = Field(default="talentbridge", alias="EVAL_TENANT")
    api_url: str = Field(default="http://localhost:4000", alias="API_PUBLIC_URL")
    webhook_secret: str = Field(default="", alias="WEBHOOK_HMAC_SECRET")
    mailbox: str = Field(default="compliance@example.test", alias="GMAIL_MAILBOX")
    email_mode: str = Field(default="test", alias="EMAIL_MODE")

    runs_per_case: int = Field(default=3, ge=1, le=10, alias="EVAL_RUNS_PER_CASE")
    concurrency: int = Field(default=4, ge=1, le=32, alias="EVAL_CONCURRENCY")
    case_timeout_s: float = Field(default=900.0, gt=0, alias="EVAL_CASE_TIMEOUT_S")
    settle_s: float = Field(default=4.0, ge=0, alias="EVAL_SETTLE_S")
    poll_s: float = Field(default=2.0, gt=0, alias="EVAL_POLL_S")
    baseline_tolerance: float = Field(default=0.02, ge=0, le=0.5, alias="EVAL_BASELINE_TOLERANCE")
    provider_under_test: Provider = Field(default="openai", alias="EVAL_PROVIDER_UNDER_TEST")
    judge: bool = Field(default=True, alias="EVAL_JUDGE")
    experiment_name: str = Field(default="lanyard-dataset", alias="EVAL_EXPERIMENT_NAME")
    sender_domain: str = Field(default="eval.example.test", alias="EVAL_SENDER_DOMAIN")
    local_reranker: bool = Field(default=True, alias="EVAL_LOCAL_RERANKER")
    """The retrieval benchmark loads the reranker in-process: the model server has no host
    port, and the evaluation runs on the host. False uses MODEL_SERVER_URL instead."""
    scan_stall_s: float = Field(default=300.0, gt=0, alias="EVAL_SCAN_STALL_S")
    """Files unscanned this long stop the whole run: the scanner is not scanning (ADR-0044)."""

    # RabbitMQ's management API, for the pre-flight check that every queue has a consumer.
    rabbitmq_ui_port: int = Field(default=15672, alias="RABBITMQ_UI_HOST_PORT")
    rabbitmq_vhost: str = Field(default="lanyard", alias="RABBITMQ_VHOST")
    rabbitmq_admin_user: str = Field(default="lanyard_admin", alias="RABBITMQ_ADMIN_USER")
    rabbitmq_admin_password: str = Field(default="", alias="RABBITMQ_ADMIN_PASSWORD")

    # People who log in to the API: the admin switches retrieval off for the comparison run; the
    # two coordinators prove one client's coordinator cannot read another client's case (R23-3).
    admin_email: str = Field(default="admin@talentbridge.example.test", alias="EVAL_ADMIN_EMAIL")
    admin_password: str = Field(default="", alias="DEMO_ADMIN_PASSWORD")
    colombo_coordinator: str = Field(
        default="dilini@talentbridge.example.test", alias="EVAL_COLOMBO_COORDINATOR"
    )
    colombo_password: str = Field(default="", alias="DEMO_DILINI_PASSWORD")
    london_coordinator: str = Field(
        default="tom@talentbridge.example.test", alias="EVAL_LONDON_COORDINATOR"
    )
    london_password: str = Field(default="", alias="DEMO_LONDON_COORDINATOR_PASSWORD")
    orbit_contact: str = Field(
        default="delivery@orbit.example.test", alias="DEMO_ORBIT_CONTACT_EMAIL"
    )

    langfuse_base_url: str = Field(default="http://localhost:3300", alias="LANGFUSE_BASE_URL")
    langfuse_public_key: str = Field(default="", alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: str = Field(default="", alias="LANGFUSE_SECRET_KEY")
    langfuse_timeout_s: int = Field(default=30, ge=1, le=300, alias="EVAL_LANGFUSE_TIMEOUT_S")
    """Per request: the SDK's 5 s default drops score batches on a busy laptop."""

    @property
    def rabbitmq_ui_url(self) -> str:
        return f"http://127.0.0.1:{self.rabbitmq_ui_port}"

    @property
    def langfuse_configured(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    def judge_provider(self) -> Provider:
        """The judge always comes from the provider not under test (R23-5, ADR-0042)."""
        return "anthropic" if self.provider_under_test == "openai" else "openai"
