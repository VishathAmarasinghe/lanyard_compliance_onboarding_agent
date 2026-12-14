"""The services tools use, behind small protocols so tests run them on fakes (rule 5).

The workflow builds a `ToolServices` per run: the case facts it loaded, the clean-bucket store,
the document reader (SPEC-11), policy search (SPEC-13), the entity resolver, the past-placement
lookup (exact keys in Postgres) and the drafter for candidate emails.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import UUID

from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.knowledge import EntityKind
from lanyard_read_document import EmailBodySource, FileReading, FileSource, ReadContext
from lanyard_resolvers import Resolution
from lanyard_search_policy import SearchResult, SearchScope
from lanyard_tool_registry import ToolContext, ToolError

from lanyard_agent_tools.facts import CaseFacts
from lanyard_agent_tools.recorder import DraftItem, RunRecorder


class CleanStore(Protocol):
    async def get_clean(self, key: str) -> bytes: ...


class Reader(Protocol):
    async def read_file(self, source: FileSource, context: ReadContext) -> FileReading: ...

    async def read_photo_set(
        self, sources: Sequence[FileSource], context: ReadContext
    ) -> FileReading: ...

    async def read_email_body(
        self, source: EmailBodySource, context: ReadContext
    ) -> FileReading: ...


class Search(Protocol):
    async def search(self, scope: SearchScope, query: str) -> SearchResult: ...


class Resolver(Protocol):
    async def resolve(self, tenant_id: str, kind: EntityKind, name: str) -> Resolution: ...


@dataclass(frozen=True)
class PastPlacement:
    placement_ref: str
    role: str
    start_date: date
    status: str
    last_route: str | None
    same_candidate_record: bool
    """True when found by the candidate record; False when found by a matching identity number
    (keyed hash) on another candidate record of the same client."""


class PastPlacements(Protocol):
    async def lookup(self, facts: CaseFacts) -> list[PastPlacement]: ...


class Drafter(Protocol):
    async def missing_items(
        self, facts: CaseFacts, purpose: EmailPurpose, items: Sequence[DraftItem]
    ) -> tuple[str, bool]:
        """The "what we still need" paragraph; True when a fallback model or text was used."""
        ...


@dataclass(frozen=True)
class ToolServices:
    facts: CaseFacts
    store: CleanStore
    reader: Reader
    search: Search
    resolver: Resolver
    past_placements: PastPlacements
    drafter: Drafter


def services_of(ctx: ToolContext) -> ToolServices:
    if not isinstance(ctx.services, ToolServices):
        raise ToolError("the harness did not attach the tool services")
    return ctx.services


def recorder_of(ctx: ToolContext) -> RunRecorder:
    if not isinstance(ctx.run, RunRecorder):
        raise ToolError("the harness did not attach the run recorder")
    return ctx.run


def parse_uuid(value: str, what: str = "document_id") -> UUID:
    try:
        return UUID(value.strip())
    except (ValueError, AttributeError):
        raise ToolError(f"{what} must be one of the IDs list_attachments returned") from None
