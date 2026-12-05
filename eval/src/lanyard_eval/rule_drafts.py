"""The rule drafting evaluation (SPEC-36, ADR-0055): `make eval-rule-drafts`.

Each item drafts one client's rules from its active policies through the real API, with the
real model, and compares the drafted requirements with the expected ones (`datasets/
rule_drafts.yaml`). The demo clients are a regression set: their policies were generated from
the rule sets they are scored against. Accuracy is measured on the held-out policy only: the
evaluation adds its client and uploads its policy through the normal path (scan, ingestion)
when they are not there yet.

Scores, per role (`regression`, `accuracy`), summed over the role's items:
- recall: expected requirements the draft has (same document type, and same ID when given);
- precision: drafted requirements that were expected;
- field accuracy: matched requirements whose stated fields (age limit, pending day, contract
  types, accepted types) are also right.
The gate: on the accuracy items, recall ≥ 0.9 and precision ≥ 0.8. The report lists every miss,
extra and wrong field.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from lanyard_eval.settings import DATASETS, REPORTS, ROOT, EvalSettings
from lanyard_eval.stack import ApiSession, Stack, StackError

DATASET = DATASETS / "rule_drafts.yaml"
DRAFT_TIMEOUT_S = 420.0
INGEST_TIMEOUT_S = 900.0


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_type: str
    requirement_id: str | None = None
    max_age_days: int | None = None
    pending_allowed_until_day: int | None = None
    contract_types: list[str] | None = None
    accepted_types: list[str] | None = None


class NewClient(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    country: Literal["LK", "GB"]
    hr_contact: str


class DraftItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    client: str
    role: Literal["regression", "accuracy"]
    expected_from: str | None = Field(default=None, description="A client rules.yaml path.")
    expected: list[Expected] | None = None
    create_client: NewClient | None = None
    policy: str | None = Field(default=None, description="A policy file under datasets/.")
    expected_conflicts: int | None = Field(default=None, ge=0)

    def expectations(self) -> list[Expected]:
        if self.expected is not None:
            return list(self.expected)
        if self.expected_from is None:
            return []
        sets = yaml.safe_load((ROOT / self.expected_from).read_text(encoding="utf-8")) or []
        out: list[Expected] = []
        for rule_set in sets:
            for req in rule_set.get("requirements", []):
                conditions = req.get("conditions") or {}
                out.append(
                    Expected(
                        document_type=req["document_type"],
                        max_age_days=conditions.get("max_age_days"),
                        pending_allowed_until_day=conditions.get("pending_allowed_until_day"),
                        contract_types=req.get("contract_types") or None,
                    )
                )
        return out


class DraftDataset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    targets: dict[str, float]
    items: list[DraftItem] = Field(min_length=1)


def load_items(path: Path = DATASET) -> DraftDataset:
    return DraftDataset.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


# ------------------------------------------------------------------------------- scoring


@dataclass
class DraftOutcome:
    item: str
    client: str
    role: str
    draft_id: str | None = None
    status: str | None = None
    drafted: list[dict[str, Any]] = field(default_factory=list)
    conflicts: int = 0
    policy_points: int = 0
    boundary_passed: bool | None = None
    model_calls: int = 0
    cost_usd: float | None = None
    seconds: float = 0.0
    error: str | None = None


@dataclass
class RoleScore:
    expected: int = 0
    drafted: int = 0
    matched: int = 0
    fields_right: int = 0

    @property
    def recall(self) -> float:
        return self.matched / self.expected if self.expected else 1.0

    @property
    def precision(self) -> float:
        return self.matched / self.drafted if self.drafted else 1.0

    @property
    def field_accuracy(self) -> float:
        return self.fields_right / self.matched if self.matched else 1.0


@dataclass
class DraftScores:
    roles: dict[str, RoleScore]
    targets: dict[str, float]
    misses: list[str]

    @property
    def passed(self) -> bool:
        accuracy = self.roles.get("accuracy")
        if accuracy is None:
            return True
        return accuracy.recall >= self.targets.get(
            "recall", 0.9
        ) and accuracy.precision >= self.targets.get("precision", 0.8)


def _kinds(req: dict[str, Any]) -> set[str]:
    conditions = req.get("conditions") or {}
    return {req["document_type"], *(conditions.get("accepted_types") or [])}


def _matches(expected: Expected, req: dict[str, Any]) -> bool:
    if expected.requirement_id is not None and req["requirement_id"] != expected.requirement_id:
        return False
    return bool(req["document_type"] == expected.document_type)


def _wrong_fields(expected: Expected, req: dict[str, Any]) -> list[str]:
    conditions = req.get("conditions") or {}
    wrong = []
    if expected.max_age_days != conditions.get("max_age_days"):
        wrong.append(f"max_age_days {conditions.get('max_age_days')} ≠ {expected.max_age_days}")
    if expected.pending_allowed_until_day != conditions.get("pending_allowed_until_day"):
        wrong.append(
            f"pending_allowed_until_day {conditions.get('pending_allowed_until_day')} ≠ "
            f"{expected.pending_allowed_until_day}"
        )
    if expected.contract_types is not None and sorted(expected.contract_types) != sorted(
        req.get("contract_types") or []
    ):
        wrong.append(
            f"contract_types {req.get('contract_types') or 'all'} ≠ {expected.contract_types}"
        )
    if expected.accepted_types is not None and set(expected.accepted_types) != _kinds(req):
        wrong.append(f"accepted {sorted(_kinds(req))} ≠ {sorted(expected.accepted_types)}")
    return wrong


def score(
    items: list[DraftItem], outcomes: list[DraftOutcome], targets: dict[str, float]
) -> DraftScores:
    by_id = {o.item: o for o in outcomes}
    roles: dict[str, RoleScore] = {}
    misses: list[str] = []
    for item in items:
        role = roles.setdefault(item.role, RoleScore())
        expected = item.expectations()
        outcome = by_id.get(item.id)
        drafted = list(outcome.drafted) if outcome else []
        role.expected += len(expected)
        role.drafted += len(drafted)
        if outcome is None or outcome.error or outcome.status != "ready":
            reason = outcome.error if outcome else "not run"
            misses.append(f"{item.id}: no draft ({reason or outcome.status if outcome else ''})")
            continue
        left = list(drafted)
        for want in expected:
            found = next((r for r in left if _matches(want, r)), None)
            if found is None:
                misses.append(f"{item.id}: missed {want.requirement_id or want.document_type}")
                continue
            left.remove(found)
            role.matched += 1
            wrong = _wrong_fields(want, found)
            if wrong:
                misses.append(f"{item.id}: {found['requirement_id']} has {'; '.join(wrong)}")
            else:
                role.fields_right += 1
        for extra in left:
            misses.append(f"{item.id}: extra {extra['requirement_id']} ({extra['document_type']})")
        if item.expected_conflicts is not None and outcome.conflicts < item.expected_conflicts:
            misses.append(
                f"{item.id}: {outcome.conflicts} conflict(s), expected at least "
                f"{item.expected_conflicts}"
            )
    return DraftScores(roles=roles, targets=targets, misses=misses)


# ------------------------------------------------------------------------------ running


async def _client_ready(session: ApiSession, item: DraftItem) -> None:
    listed = await session.get("/v1/admin/clients")
    if listed.status_code != 200:
        raise StackError(f"listing clients answered {listed.status_code}")
    if any(c["client_id"] == item.client for c in listed.json().get("items", [])):
        return
    if item.create_client is None:
        raise StackError(f"client {item.client} does not exist; run make seed")
    created = await session.post(
        "/v1/admin/clients",
        {
            "client_id": item.client,
            "name": item.create_client.name,
            "country": item.create_client.country,
            "hr_contact": item.create_client.hr_contact,
        },
    )
    if created.status_code not in (200, 201):
        raise StackError(
            f"adding {item.client} answered {created.status_code}: {created.text[:200]}"
        )


def _title_of(path: Path) -> str:
    first = path.read_text(encoding="utf-8").splitlines()[0]
    return first.lstrip("# ").strip()


async def _policy_ready(session: ApiSession, item: DraftItem) -> None:
    if item.policy is None:
        return
    path = DATASETS / item.policy
    title = _title_of(path)

    async def find() -> dict[str, Any] | None:
        listed = await session.get("/v1/admin/knowledge")
        docs = listed.json().get("items", []) if listed.status_code == 200 else []
        return next((d for d in docs if d["scope"] == item.client and d["title"] == title), None)

    found = await find()
    if found is None:
        response = await session.client.post(
            "/v1/intake/upload",
            data={"purpose": "policy", "scope": item.client},
            files={"files": (path.name, path.read_bytes(), "text/markdown")},
            headers={"x-csrf-token": session.csrf, "idempotency-key": str(uuid.uuid4())},
        )
        if response.status_code != 202:
            raise StackError(
                f"policy upload answered {response.status_code}: {response.text[:200]}"
            )
    deadline = time.monotonic() + INGEST_TIMEOUT_S
    while time.monotonic() < deadline:
        found = await find()
        if found and found["status"] == "ready" and found["active"]:
            return
        if found and found["status"] == "failed":
            raise StackError(f"the {title} policy failed ingestion")
        await asyncio.sleep(5.0)
    raise StackError(f"the {title} policy was not indexed within {int(INGEST_TIMEOUT_S)} s")


async def _draft(session: ApiSession, client: str) -> dict[str, Any]:
    started = await session.post(f"/v1/admin/clients/{client}/rule-drafts", {})
    if started.status_code == 409:
        listed = (await session.get(f"/v1/admin/clients/{client}/rule-drafts")).json()["items"]
        draft_id = next(d["draft_id"] for d in listed if d["status"] == "drafting")
    elif started.status_code == 202:
        draft_id = started.json()["draft_id"]
    else:
        raise RuntimeError(
            f"starting the draft answered {started.status_code}: {started.text[:200]}"
        )
    deadline = time.monotonic() + DRAFT_TIMEOUT_S
    while time.monotonic() < deadline:
        view = await session.get(f"/v1/admin/rule-drafts/{draft_id}")
        if view.status_code == 200 and view.json()["summary"]["status"] != "drafting":
            return dict(view.json())
        await asyncio.sleep(3.0)
    raise TimeoutError(f"no draft within {int(DRAFT_TIMEOUT_S)} s")


async def run_rule_drafts(settings: EvalSettings, items: list[DraftItem]) -> list[DraftOutcome]:
    outcomes: list[DraftOutcome] = []
    async with (
        Stack.open(settings) as stack,
        stack.session(settings.admin_email, settings.admin_password) as session,
    ):
        for item in items:
            outcome = DraftOutcome(item=item.id, client=item.client, role=item.role)
            started = time.monotonic()
            try:
                await _client_ready(session, item)
                await _policy_ready(session, item)
                view = await _draft(session, item.client)
                summary, draft = view["summary"], view.get("draft") or {}
                outcome.draft_id = summary["draft_id"]
                outcome.status = summary["status"]
                outcome.error = summary.get("error")
                outcome.drafted = [d["requirement"] for d in draft.get("requirements", [])]
                outcome.conflicts = len(draft.get("conflicts", []))
                outcome.policy_points = len(draft.get("policy_points", []))
                outcome.boundary_passed = (view.get("backtest") or {}).get("boundary_passed")
                outcome.model_calls = int(view.get("model_calls") or 0)
                outcome.cost_usd = view.get("cost_usd")
            except (RuntimeError, TimeoutError, KeyError, StopIteration) as error:
                outcome.error = str(error)[:300] or type(error).__name__
            outcome.seconds = round(time.monotonic() - started, 1)
            outcomes.append(outcome)
    return outcomes


def write_report(run_id: str, scores: DraftScores, outcomes: list[DraftOutcome]) -> Path:
    folder = REPORTS / "runs" / run_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rule_drafts.json").write_text(
        json.dumps(
            {
                "scores": {
                    role: {**asdict(s), "recall": s.recall, "precision": s.precision}
                    for role, s in scores.roles.items()
                },
                "misses": scores.misses,
                "outcomes": [asdict(o) for o in outcomes],
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    target_recall = scores.targets.get("recall", 0.9)
    target_precision = scores.targets.get("precision", 0.8)
    lines = [
        "# Rule drafting evaluation",
        "",
        f"Run `{run_id}`. Gate (held-out policy only): recall ≥ {target_recall}, precision ≥ "
        f"{target_precision}. The demo clients are a regression set: their policies were "
        "generated from the rule sets they are scored against.",
        "",
        "| Role | Expected | Drafted | Matched | Recall | Precision | Fields right |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for role, s in sorted(scores.roles.items()):
        lines.append(
            f"| {role} | {s.expected} | {s.drafted} | {s.matched} | {s.recall:.2f} | "
            f"{s.precision:.2f} | {s.field_accuracy:.2f} |"
        )
    lines += [
        "",
        f"Gate: **{'PASS' if scores.passed else 'FAIL'}**",
        "",
        "| Item | Client | Status | Drafted | Conflicts | Points | Boundary | Calls | Cost | "
        "Seconds |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for o in outcomes:
        drafted = ", ".join(r["requirement_id"] for r in o.drafted) or "—"
        cost = f"${o.cost_usd:.4f}" if o.cost_usd is not None else "—"
        lines.append(
            f"| {o.item} | {o.client} | {o.error or o.status} | {drafted} | {o.conflicts} | "
            f"{o.policy_points} | {o.boundary_passed} | {o.model_calls} | {cost} | {o.seconds} |"
        )
    if scores.misses:
        lines += ["", "## Misses, extras and wrong fields", "", *[f"- {m}" for m in scores.misses]]
    report = REPORTS / "rule_drafts.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


__all__ = [
    "DraftDataset",
    "DraftItem",
    "DraftOutcome",
    "DraftScores",
    "load_items",
    "run_rule_drafts",
    "score",
    "write_report",
]
