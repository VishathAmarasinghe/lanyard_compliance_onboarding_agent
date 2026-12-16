"""Fakes and fixtures for the agent tools and the harness (rule 5: the scripted fake model).

The extractions are the contract fixtures (`packages/contracts/tests/fixtures/Extraction`), so
the tools run on the same shapes the reader produces. Every fake is deterministic: chunk IDs,
check IDs and draft IDs are the same on every run, so scripts can name them in advance.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml
from lanyard_agent_tools import (
    CandidateFacts,
    CaseDocument,
    CaseFacts,
    EffectiveRequirement,
    EmailBodyFacts,
    EmailTemplate,
    PastPlacement,
    PlacementFacts,
    RefusedFile,
    TemplateDrafter,
    ToolServices,
)
from lanyard_contracts.api import RetrievedChunk
from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.documents import Extraction
from lanyard_contracts.events import FailureReason
from lanyard_contracts.knowledge import EntityKind
from lanyard_contracts.settings import ClientSettings, RuleSet
from lanyard_read_document import (
    DocumentReading,
    EmailBodySource,
    FileReading,
    FileSource,
    PageClass,
    ReadContext,
)
from lanyard_resolvers import Resolution, ResolutionStatus
from lanyard_search_policy import Layer, SearchHit, SearchResult, SearchScope

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "packages" / "contracts" / "tests" / "fixtures"
TENANT = "talentbridge"
TODAY = date(2026, 11, 27)
NOW = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


def extraction(name: str) -> Extraction:
    data = json.loads((FIXTURES / "Extraction" / f"{name}.json").read_text(encoding="utf-8"))
    return Extraction.model_validate(data)


def settings(client: str) -> ClientSettings:
    data = json.loads((FIXTURES / "ClientSettings" / f"{client}.json").read_text(encoding="utf-8"))
    return ClientSettings.model_validate(data)


def rule_set(name: str) -> RuleSet:
    data = json.loads((FIXTURES / "RuleSet" / f"{name}.json").read_text(encoding="utf-8"))
    return RuleSet.model_validate(data)


def requirements(*names: str) -> tuple[EffectiveRequirement, ...]:
    out = []
    for name in names:
        rules = rule_set(name)
        for requirement in rules.requirements:
            out.append(EffectiveRequirement(requirement, rules.layer, rules.scope, rules.version))
    return tuple(out)


def templates(client: str) -> dict[EmailPurpose, EmailTemplate]:
    folder = REPO / "config" / "clients" / client / "templates"
    found = {}
    for path in folder.glob("*.txt"):
        text = path.read_text(encoding="utf-8")
        first, _, body = text.partition("\n")
        found[EmailPurpose(path.stem)] = EmailTemplate(
            subject=first.removeprefix("Subject:").strip(), body=body.strip()
        )
    return found


KASUN_FILE = uuid.UUID("98d486fc-7d37-5f08-bf63-ac711dbc021e")
KASUN_FILE_DOC = uuid.uuid5(uuid.NAMESPACE_URL, f"document:{KASUN_FILE}")
KASUN_EMAIL = uuid.UUID("7529e998-1cc1-55ee-b0e0-b38af6855e74")
KASUN_NIC = uuid.UUID("6b287bbc-fc8a-5e32-a1fd-37f21d5ec0d2")
KASUN_CONTRACT = uuid.UUID("b82e5fde-e149-51aa-b496-9eaafb8b4d52")
KASUN_BANK = uuid.UUID("402b9107-16a2-5674-9a06-8baef50521a0")
KASUN_EMERGENCY = uuid.UUID("2d9633d5-970a-5b56-9e3c-e5fa9b57c1dd")


def kasun_facts(**overrides: Any) -> CaseFacts:
    """Act 1: Kasun Perera for Lumio, every document in one PDF, the emergency contact in the
    email body."""
    facts = CaseFacts(
        tenant_id=TENANT,
        case_id="TB-2026-0141",
        case_version=2,
        client_id="lumio",
        client_name="Lumio",
        settings=settings("lumio"),
        settings_version=1,
        requirements=requirements("country-lk", "agency-standard"),
        rule_set_versions={"country:LK": 1, "agency:shared": 1},
        placement=PlacementFacts(
            placement_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
            role="Associate Software Engineer",
            country="LK",
            contract_type="contractor",
            start_date=date(2026, 12, 11),
        ),
        candidate=CandidateFacts(
            candidate_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
            full_name="Kasun Perera",
            email="kasun.perera@example.test",
        ),
        documents=(
            CaseDocument(
                document_id=KASUN_FILE_DOC,
                file_id=KASUN_FILE,
                filename="kasun-perera-documents.pdf",
                true_type="application/pdf",
                pages=(1, 2, 3),
                clean_key="clean/talentbridge/kasun.pdf",
                sha256="a" * 64,
                source="attachment",
            ),
        ),
        email_body=EmailBodyFacts(
            email_id=KASUN_EMAIL,
            text="Hi, my documents are attached. Emergency contact: Sunethra Perera (mother)",
            subject="Documents for Lumio",
            received_at=NOW,
            message_id="<kasun-1@example.test>",
        ),
        templates=templates("lumio"),
        coordinator_name="Dilini Silva",
    )
    return replace(facts, **overrides)


PRIYA_FILE = uuid.UUID("c2e15b81-7684-5b90-b3a5-14fcd77786c9")


def northbank_facts(**overrides: Any) -> CaseFacts:
    facts = CaseFacts(
        tenant_id=TENANT,
        case_id="TB-2026-0142",
        case_version=3,
        client_id="northbank",
        client_name="Northbank Financial",
        settings=settings("northbank"),
        settings_version=1,
        requirements=requirements("country-gb", "agency-standard", "northbank"),
        rule_set_versions={"country:GB": 1, "agency:shared": 1, "client:northbank": 1},
        placement=PlacementFacts(
            placement_id=uuid.UUID("33333333-3333-4333-8333-333333333333"),
            role="Data Analyst",
            country="GB",
            contract_type="permanent",
            start_date=date(2026, 12, 2),
        ),
        candidate=CandidateFacts(
            candidate_id=uuid.UUID("44444444-4444-4444-8444-444444444444"),
            full_name="Priya Suresh Nair",
            email="priya.nair@example.test",
        ),
        documents=(
            CaseDocument(
                document_id=uuid.uuid5(uuid.NAMESPACE_URL, f"document:{PRIYA_FILE}"),
                file_id=PRIYA_FILE,
                filename="priya-brp.jpg",
                true_type="image/jpeg",
                pages=(1,),
                clean_key="clean/talentbridge/priya-brp.jpg",
                sha256="b" * 64,
                source="attachment",
            ),
        ),
        templates=templates("northbank"),
        hr_contact="hr@northbank.example.test",
    )
    return replace(facts, **overrides)


# ------------------------------------------------------------------------------ services


@dataclass
class FakeStore:
    fetched: list[str] = field(default_factory=list)

    async def get_clean(self, key: str) -> bytes:
        self.fetched.append(key)
        return b"%PDF-1.7 SPECIMEN"


@dataclass
class FakeReader:
    files: dict[uuid.UUID, list[Extraction]] = field(default_factory=dict)
    email: list[Extraction] = field(default_factory=list)
    reads: list[uuid.UUID] = field(default_factory=list)

    @staticmethod
    def reading(file_id: uuid.UUID, extractions: Sequence[Extraction]) -> FileReading:
        docs = tuple(
            DocumentReading(
                extraction=e,
                classification=PageClass(e.pages[0], e.data.document_type, 0.95, "rules"),
                prompts=(f"lanyard/read/{e.data.document_type.value}@0",),
            )
            for e in extractions
        )
        return FileReading(file_id=file_id, documents=docs)

    async def read_file(self, source: FileSource, context: ReadContext) -> FileReading:
        self.reads.append(source.file_id)
        return self.reading(source.file_id, self.files.get(source.file_id, []))

    sets: dict[tuple[uuid.UUID, ...], list[Extraction]] = field(default_factory=dict)
    """The documents a photo set reads to, by the set's file IDs in order (SPEC-37)."""
    set_reads: list[tuple[uuid.UUID, ...]] = field(default_factory=list)

    async def read_photo_set(
        self, sources: Sequence[FileSource], context: ReadContext
    ) -> FileReading:
        import asyncio

        key = tuple(s.file_id for s in sources)
        self.set_reads.append(key)
        await asyncio.sleep(0)  # a parallel call for another photo arrives while this reads
        reading = self.reading(key[0], self.sets.get(key, []))
        return replace(reading, files=key)

    async def read_email_body(self, source: EmailBodySource, context: ReadContext) -> FileReading:
        self.reads.append(source.email_id)
        return self.reading(source.email_id, self.email)


def chunk(
    key: str, title: str, clause: str, text: str, scope: str = "shared", score: float = 0.9
) -> SearchHit:
    retrieved = RetrievedChunk(
        chunk_id=f"chunk:{key}",
        scope=scope,
        document_title=title,
        document_version="1.0",
        section_path=[clause],
        clause=clause,
        page=1,
        effective_date=date(2026, 1, 1),
        text=text,
        score=score,
    )
    return SearchHit(
        chunk=retrieved,
        layer=Layer.CLIENT if scope != "shared" else Layer.SHARED,
        fused_score=0.03,
        rerank_score=score,
        document_key=f"{scope}/{title.lower().replace(' ', '-')}",
    )


AGENCY = "TalentBridge agency onboarding standard"
CHUNKS: dict[str, SearchHit] = {
    "photo": chunk(
        "agency-2-1",
        AGENCY,
        "2.1",
        "A valid photo identity document: a passport, or a national identity card where the "
        "country rules accept one. The name must match the placement record.",
    ),
    "contract": chunk(
        "agency-2-2", AGENCY, "2.2", "A contract or offer letter signed by the candidate."
    ),
    "bank": chunk("agency-2-3", AGENCY, "2.3", "Bank details for payment: account holder, bank."),
    "emergency": chunk(
        "agency-2-4",
        AGENCY,
        "2.4",
        "The name, relationship and telephone number of one emergency contact.",
    ),
    "nic": chunk(
        "lk-1-1",
        "Sri Lanka onboarding requirements summary",
        "1.1",
        "Two NIC formats are in use and both are accepted.",
    ),
    "brp": chunk(
        "uk-2-2",
        "UK right-to-work guidance summary",
        "2.2",
        "Biometric residence permits (BRPs) are no longer accepted as proof of the right to "
        "work. A candidate who sends a BRP must be asked for a share code instead.",
    ),
    "lumio": chunk(
        "lumio-1",
        "Lumio onboarding policy",
        "1",
        "Lumio requires the TalentBridge agency standard only.",
        scope="lumio",
    ),
}
KEYWORDS = {
    "photo": "photo",
    "contract": "contract",
    "bank": "bank",
    "emergency": "emergency",
    "nic": "nic",
    "brp": "brp",
    "lumio": "lumio",
}


@dataclass
class FakeSearch:
    scopes: list[SearchScope] = field(default_factory=list)
    degraded: bool = False
    fail: bool = False

    async def search(self, scope: SearchScope, query: str) -> SearchResult:
        from lanyard_search_policy import SearchUnavailable

        self.scopes.append(scope)
        if self.fail:
            raise SearchUnavailable("simulated Qdrant outage")
        hits = tuple(hit for key, hit in CHUNKS.items() if KEYWORDS[key] in query.lower())
        return SearchResult(
            query=query,
            hits=hits,
            degraded=self.degraded,
            degraded_reasons=("embeddings unavailable: BM25-only retrieval",)
            if self.degraded
            else (),
            collections={
                f"policies__{scope.client_id}": f"policies__{scope.client_id}__v2",
                "policies__shared": "policies__shared__v2",
            },
        )


@dataclass
class FakeResolver:
    async def resolve(self, tenant_id: str, kind: EntityKind, name: str) -> Resolution:
        return Resolution(kind, name, ResolutionStatus.NOT_FOUND)


@dataclass
class FakePast:
    found: list[PastPlacement] = field(default_factory=list)

    async def lookup(self, facts: CaseFacts) -> list[PastPlacement]:
        return self.found


def services(facts: CaseFacts, reader: FakeReader | None = None, **kw: Any) -> ToolServices:
    if reader is None:
        reader = FakeReader(
            files={
                KASUN_FILE: [
                    extraction("kasun-nic"),
                    extraction("kasun-contract"),
                    extraction("kasun-bank-letter"),
                ]
            },
            email=[extraction("emergency-contact-from-email")],
        )
    return ToolServices(
        facts=facts,
        store=kw.get("store", FakeStore()),
        reader=reader,
        search=kw.get("search", FakeSearch()),
        resolver=kw.get("resolver", FakeResolver()),
        past_placements=kw.get("past", FakePast()),
        drafter=kw.get("drafter", TemplateDrafter()),
    )


def encrypted_facts() -> CaseFacts:
    """R14-2: one upload, one encrypted PDF, nothing else."""
    return kasun_facts(
        documents=(),
        email_body=None,
        refused_files=(
            RefusedFile(
                file_id=uuid.UUID("55555555-5555-4555-8555-555555555555"),
                filename="nic-scan.pdf",
                reason=FailureReason.ENCRYPTED,
                source="attachment",
            ),
        ),
    )


def load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------- the scripted Kasun run

NIC_CHECK = f"check:nic_birth_date:{KASUN_NIC}/nic_number"
NAMES_CHECK = "check:names_consistent:TB-2026-0141/names"


def kasun_ready_items() -> list[dict[str, Any]]:
    return [
        {"requirement_id": "lk.identity", "status": "satisfied", "document_ids": [str(KASUN_NIC)]},
        {
            "requirement_id": "agency.photo_id",
            "status": "satisfied",
            "document_ids": [str(KASUN_NIC)],
        },
        {
            "requirement_id": "agency.contract",
            "status": "satisfied",
            "document_ids": [str(KASUN_CONTRACT)],
        },
        {
            "requirement_id": "agency.bank_details",
            "status": "satisfied",
            "document_ids": [str(KASUN_BANK)],
        },
        {
            "requirement_id": "agency.emergency_contact",
            "status": "satisfied",
            "document_ids": [str(KASUN_EMERGENCY)],
        },
    ]


def kasun_ready_reasons() -> list[dict[str, Any]]:
    return [
        {
            "code": "ALL_ITEMS_SATISFIED",
            "text": 'The NIC is accepted ("both are accepted") and its number matches the '
            "birth date.",
            "citations": ["chunk:lk-1-1", NIC_CHECK],
        },
        {
            "code": "NAMES_MATCH",
            "text": "The name matches across the documents and the placement record.",
            "citations": [NAMES_CHECK, "chunk:agency-2-1"],
        },
    ]
