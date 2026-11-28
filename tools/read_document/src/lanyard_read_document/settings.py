"""Reader settings, from the environment (every one is in `.env.example`)."""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_prompts_dir() -> Path:
    """`prompts/` at the repository root, found by walking up from this file."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "prompts" / "read"
        if candidate.is_dir():
            return parent / "prompts"
    return Path("prompts")


class ReaderSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    prompts_dir: Path = Field(
        default_factory=default_prompts_dir,
        validation_alias=AliasChoices("PROMPTS_DIR"),
        description="The prompt sources and the bundled copy (PROMPTS_SOURCE picks the source).",
    )
    concurrency: int = Field(
        default=4,
        ge=1,
        le=32,
        validation_alias=AliasChoices("READER_CONCURRENCY"),
        description="Documents of one file read at the same time.",
    )
    render_dpi: int = Field(
        default=150,
        ge=72,
        le=300,
        validation_alias=AliasChoices("READER_RENDER_DPI"),
        description="Resolution scanned PDF pages are rendered at for the vision model.",
    )
    max_image_side: int = Field(
        default=2000,
        ge=512,
        le=4096,
        validation_alias=AliasChoices("READER_MAX_IMAGE_SIDE"),
        description="Images are shrunk to this many pixels on the long side before reading.",
    )
