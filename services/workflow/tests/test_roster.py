"""SPEC-19 commit 1: the roster import, row by row (R19-1, R19-2), and the Act 3 roster end to end
against a real Postgres (REVIEW C16: 27 rows for 25 contractors)."""

from __future__ import annotations

import io
import uuid
from collections import Counter
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest
from lanyard_contracts.events import PassedVerdict
from lanyard_db.identity import IdentityCipher
from lanyard_workflow.intake import set_clean_reader
from lanyard_workflow.roster.parse import read_roster, roster_kind
from lanyard_workflow.roster.rows import (
    AMBIGUOUS_DATE,
    FORMULA_IN_CELL,
    INVALID_NIC,
    MISSING_EMAIL,
    is_formula,
    map_header,
    parse_date,
    read_row,
)
from pipeline_kit import configure_clients
from review_kit import make_runner, packet, settle, state_of
from workflow_testkit import REPO_ROOT, TENANT, TestFile, Upload, add_upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env

ROSTER = REPO_ROOT / "data" / "samples" / "act3" / "orbit-roster.csv"
DELIVERY = "delivery@orbit.example.test"
ENCRYPTION_KEY = "test-identity-encryption-key"
HASH_KEY = "test-identity-hash-key-0000"
NIMAL_NIC = "199234501234"


# ------------------------------------------------------------------------------- the rows


def test_formula_cells_are_flagged_but_phone_numbers_are_not() -> None:
    assert is_formula('=HYPERLINK("https://example.test","x")')
    assert is_formula("@SUM(A1)")
    assert is_formula("+cmd|' /C calc'!A0")
    assert is_formula("-2+3")
    assert not is_formula("+94 72 419 1024")
    assert not is_formula("-12")
    assert not is_formula("Network Engineer")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("01/12/2026", date(2026, 12, 1)),
        ("2026-12-01", date(2026, 12, 1)),
        ("1 Dec 2026", date(2026, 12, 1)),
        ("Dec 1, 2026", date(2026, 12, 1)),
        ("01.12.2026", date(2026, 12, 1)),
        ("1-Dec-26", date(2026, 12, 1)),
    ],
)
def test_every_act3_date_format_reads_as_the_first_of_december(text: str, expected: date) -> None:
    assert parse_date(text, day_first=True) == (expected, False)


def test_a_date_that_could_be_read_two_ways_is_ambiguous() -> None:
    assert parse_date("01/02/03")[1] is True
    assert parse_date("2026/01/02")[1] is True
    assert parse_date("31/31/2026") == (None, True)
    assert parse_date("next Monday") == (None, True)


def test_rows_flag_missing_email_invalid_nic_formula_and_ambiguous_dates() -> None:
    columns = map_header(["Name", "Email", "Phone", "Role", "Start Date", "NIC / Passport"])
    ok = read_row(1, ["A B", "a@example.test", "+94 1", "RF", "01/12/2026", NIC_OK], columns)
    assert ok.flags == [] and ok.identity_kind == "nic"
    no_email = read_row(2, ["A B", "", "", "RF", "01/12/2026", NIC_OK], columns)
    assert no_email.flags == [MISSING_EMAIL]
    bad_nic = read_row(
        3, ["A B", "a@example.test", "", "RF", "01/12/2026", "199837037403"], columns
    )
    assert bad_nic.flags == [INVALID_NIC]
    formula = read_row(4, ["A B", "a@example.test", "", "=1+1", "01/12/2026", NIC_OK], columns)
    assert formula.flags == [FORMULA_IN_CELL] and formula.role == "=1+1"  # kept as text
    ambiguous = read_row(5, ["A B", "a@example.test", "", "RF", "01/02/03", NIC_OK], columns)
    assert ambiguous.flags == [AMBIGUOUS_DATE]
    nameless = read_row(6, ["", "a@example.test", "", "RF", "01/12/2026", NIC_OK], columns)
    assert nameless.invalid


NIC_OK = "198666459061"


def test_xlsx_formulas_are_read_as_text_never_evaluated() -> None:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Name", "Email", "Role", "Start Date"])
    sheet.append(["Erandi K", "erandi@example.test", "=1+1", date(2026, 12, 1)])
    buffer = io.BytesIO()
    book.save(buffer)
    table = read_roster(buffer.getvalue(), "xlsx")
    assert table[1] == ["Erandi K", "erandi@example.test", "=1+1", "2026-12-01"]


def test_only_csv_and_xlsx_are_rosters() -> None:
    assert roster_kind("text/csv", "orbit.csv") == "csv"
    xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert roster_kind(xlsx, "orbit.xlsx") == "xlsx"
    assert roster_kind("application/pdf", "orbit.csv") is None


# -------------------------------------------------------------------- the Act 3 roster


@pytest.fixture
def identity_keys(monkeypatch: pytest.MonkeyPatch) -> IdentityCipher:
    monkeypatch.setenv("IDENTITY_ENCRYPTION_KEY", ENCRYPTION_KEY)
    monkeypatch.setenv("IDENTITY_HASH_KEY", HASH_KEY)
    return IdentityCipher.from_secrets(ENCRYPTION_KEY, HASH_KEY)


def _execute(env: Env, sql: str, **params: object) -> None:
    from sqlalchemy import text

    with env.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(text(sql), params)


def seed_orbit(env: Env, cipher: IdentityCipher) -> uuid.UUID:
    """Orbit's delivery manager, and Nimal Silva placed at Lumio last year (returning)."""
    configure_clients(env.admin)
    _execute(
        env,
        "INSERT INTO client_contacts (tenant_id, client_id, email, name, kind) "
        "VALUES (:t, 'orbit', :e, 'Orbit delivery', 'delivery_manager')",
        t=TENANT,
        e=DELIVERY,
    )
    nimal = uuid.uuid4()
    _execute(
        env,
        "INSERT INTO candidates (id, tenant_id, external_ref, full_name, email, nic_ciphertext, "
        "nic_hmac) VALUES (:id, :t, 'CA-9', 'Nimal Silva', 'nimal.silva@example.test', :c, :h)",
        id=nimal,
        t=TENANT,
        c=cipher.encrypt(NIMAL_NIC),
        h=cipher.keyed_hash(NIMAL_NIC),
    )
    previous = uuid.uuid4()
    _execute(
        env,
        "INSERT INTO placements (id, tenant_id, external_ref, candidate_id, client_id, role, "
        "contract_type, country, start_date, status) VALUES (:id, :t, 'PL-9', :c, 'lumio', "
        "'DevOps Engineer', 'contractor', 'LK', :start, 'completed')",
        id=previous,
        t=TENANT,
        c=nimal,
        start=date.today() - timedelta(days=400),
    )
    return previous


def roster_upload(env: Env, sender: str) -> Upload:
    upload = add_upload(env.admin, [TestFile("orbit-roster.csv")], sender=sender, subject="Roster")
    verdicts: list[PassedVerdict] = []
    for verdict in upload.verdicts:
        assert isinstance(verdict, PassedVerdict)
        verdicts.append(verdict.model_copy(update={"true_type": "text/csv"}))
    return Upload(upload.upload_id, upload.email_id, upload.message_id, list(verdicts))


@pytest.fixture
def roster_file() -> object:
    data = ROSTER.read_bytes()

    async def read(_key: str) -> bytes:
        return data

    set_clean_reader(read)
    yield data
    set_clean_reader(None)


@pytest.mark.integration
async def test_the_act3_roster_gives_25_cases_with_flags_merges_and_a_returning_contractor(
    env: Env, identity_keys: IdentityCipher, roster_file: object
) -> None:
    previous = seed_orbit(env, identity_keys)
    upload = roster_upload(env, DELIVERY)
    await settle(env, upload)

    batch = rows(env.admin, "SELECT id, client_id, status, row_count, sender FROM batches")
    assert len(batch) == 1
    assert (batch[0].client_id, batch[0].status, batch[0].row_count) == ("orbit", "completed", 27)
    assert batch[0].sender == DELIVERY
    found = rows(
        env.admin,
        "SELECT row_number, status, flags, case_id, merged_into_row, linked_placement_id, "
        "display_name FROM batch_rows ORDER BY row_number",
    )
    statuses = Counter(r.status for r in found)
    assert statuses == {"case_created": 22, "flagged": 3, "merged_duplicate": 2}
    merged = {r.row_number: r.merged_into_row for r in found if r.status == "merged_duplicate"}
    assert merged == {5: 4, 23: 17}  # the exact copy, and the capitals-email near duplicate
    flags = {r.display_name: r.flags for r in found if r.status == "flagged"}
    assert flags == {
        "Sachith Jayawardena": [MISSING_EMAIL],
        "Buddhika Bandara": [INVALID_NIC],
        "Erandi Karunaratne": [FORMULA_IN_CELL],
    }
    nimal = next(r for r in found if r.display_name == "Nimal Silva")
    assert nimal.linked_placement_id == previous

    cases = rows(env.admin, "SELECT id, lane, client_id FROM cases WHERE client_id = 'orbit'")
    assert len(cases) == 25
    assert {c.lane for c in cases} == {"bulk"}
    runs = scalar(env.admin, "SELECT count(*) FROM outbox WHERE routing_key = 'case.bulk'")
    assert runs == 25
    nimal_case = str(nimal.case_id)
    history = [
        r.type
        for r in rows(env.admin, "SELECT type FROM case_events WHERE case_id = :c", c=nimal_case)
    ]
    assert "returning_contractor" in history
    placement = scalar(
        env.admin,
        "SELECT previous_placement_id FROM placements p JOIN cases c ON c.placement_id = p.id "
        "WHERE c.id = :c",
        c=nimal_case,
    )
    assert placement == previous

    # The roster is redelivered: nothing is created twice.
    await settle(env, upload)
    assert scalar(env.admin, "SELECT count(*) FROM cases WHERE client_id = 'orbit'") == 25

    # Each row's first pass: flagged rows go to review with their reason, the others wait on the
    # candidate with a drafted, templated request ready for batch approval.
    runner = make_runner(env)
    erandi = str(next(r.case_id for r in found if r.display_name == "Erandi Karunaratne"))
    await runner.run(TENANT, erandi)
    assert state_of(env, erandi) == "needs_review"
    assert FORMULA_IN_CELL in {r["code"] for r in packet(env, erandi)}
    amaya = str(next(r.case_id for r in found if r.display_name == "Amaya Fernando"))
    await runner.run(TENANT, amaya)
    assert state_of(env, amaya) == "waiting_on_candidate"
    drafted = rows(
        env.admin,
        "SELECT email_purpose, status, payload FROM approvals WHERE case_id = :c",
        c=amaya,
    )
    assert [(d.email_purpose, d.status) for d in drafted] == [("candidate_request", "pending")]


@pytest.mark.integration
async def test_a_roster_from_an_unknown_sender_goes_to_triage(
    env: Env, identity_keys: IdentityCipher, roster_file: object
) -> None:
    seed_orbit(env, identity_keys)
    case_id = await settle(env, roster_upload(env, "someone@elsewhere.example.test"))
    assert scalar(env.admin, "SELECT count(*) FROM batches") == 0
    assert scalar(env.admin, "SELECT triage FROM cases WHERE id = :c", c=case_id) is True


@pytest.mark.integration
async def test_a_roster_does_not_delay_an_urgent_case_sent_at_the_same_time(
    env: Env, identity_keys: IdentityCipher, roster_file: object
) -> None:
    seed_orbit(env, identity_keys)
    _execute(
        env,
        "UPDATE placements SET start_date = current_date + 1 WHERE id = :p",
        p=env.seed.kasun_lumio,
    )
    await settle(env, roster_upload(env, DELIVERY))
    urgent = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    assert scalar(env.admin, "SELECT lane FROM cases WHERE id = :c", c=urgent) == "urgent"
    lanes = Counter(
        r.routing_key
        for r in rows(env.admin, "SELECT routing_key FROM outbox")
        if str(r.routing_key).startswith("case.")
    )
    assert lanes["case.urgent"] == 1 and lanes["case.bulk"] == 25
