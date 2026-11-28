"""Adapters on fakes: outbound safety (R15-4), the spreadsheet (R15-5) and Gmail (R15-8)."""

from __future__ import annotations

import base64
import email
import uuid
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from agent_harness_kit import kit
from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.events import (
    AppendSheetRowAction,
    NotifySlackAction,
    Recipient,
    SendEmailAction,
)
from lanyard_contracts.settings import SheetBackend, SheetSettings
from lanyard_workflow.actions.adapters.base import (
    ActionContext,
    AdapterConfigError,
    CaseContext,
    NotPerformed,
    RecipientNotAllowed,
)
from lanyard_workflow.actions.adapters.email import (
    GmailTransport,
    SendEmailAdapter,
    SmtpTransport,
    message_id_for,
)
from lanyard_workflow.actions.adapters.sheet import (
    GoogleSheet,
    SheetAdapter,
    XlsxSheet,
    inert,
    row_cells,
)
from lanyard_workflow.actions.adapters.slack import SlackAdapter, safe_text
from lanyard_workflow.actions.settings import ActionSettings, SecretNotFound, resolve_secret

CTX = ActionContext(
    "talentbridge", "TB-2026-0141", uuid.uuid4(), "TB-2026-0141:send_email:welcome:v4"
)


def case(**kw: Any) -> CaseContext:
    return CaseContext(
        case_id="TB-2026-0141",
        client_id="lumio",
        client_name="Lumio",
        settings=kit.settings("lumio"),
        placement_id=uuid.uuid4(),
        candidate_name="Kasun Perera",
        candidate_email="kasun.perera@example.test",
        hr_contacts=frozenset({"hr@lumio.example.test"}),
        role="Associate Software Engineer",
        start_date=date(2026, 12, 11),
        last_message_id="<kasun-1@example.test>",
        references=("<kasun-0@example.test>", "<kasun-1@example.test>"),
        provider_thread_id="thread-123",
        **kw,
    )


def email_action(
    to: str = "kasun.perera@example.test", recipient: Recipient = Recipient.CANDIDATE
) -> SendEmailAction:
    return SendEmailAction(
        purpose=EmailPurpose.WELCOME,
        recipient=recipient,
        to=[to],
        subject="Welcome",
        body_text="Hello",
    )


class RecordingTransport:
    def __init__(self) -> None:
        self.sent: list[tuple[EmailMessage, str | None]] = []

    async def send(self, message: EmailMessage, thread_id: str | None) -> str:
        self.sent.append((message, thread_id))
        return f"provider-{len(self.sent)}"


# ------------------------------------------------------------------------------ Slack


def test_a_slack_payload_from_a_case_with_pay_and_nic_contains_neither() -> None:
    text = (
        "Ready: TB-2026-0141 Kasun Perera, NIC 199701234567, salary LKR 450,000 per month, "
        "pay: 200000, account number 1234567890, starting 11 Dec."
    )
    safe = safe_text(text)
    assert "199701234567" not in safe and "450,000" not in safe and "200000" not in safe
    assert "1234567890" not in safe and "Kasun Perera" in safe and "11 Dec" in safe


async def test_slack_is_faked_locally_and_masked() -> None:
    slack = SlackAdapter(webhook_url=None)
    result = await slack.perform(
        CTX, NotifySlackAction(channel="#lumio", text="Ready: NIC 199701234567"), case()
    )
    assert result.external_id and "199701234567" not in slack.sent[0]["text"]
    assert await slack.reconcile(CTX, NotifySlackAction(channel="#x", text="y"), case()) is None
    await slack.aclose()


async def test_slack_webhook_outcomes() -> None:
    import httpx

    seen: list[dict[str, Any]] = []

    def ok(request: httpx.Request) -> httpx.Response:
        import json

        seen.append(json.loads(request.content))
        return httpx.Response(200)

    slack = SlackAdapter(
        webhook_url="https://hooks.example.test/x",
        client=httpx.AsyncClient(transport=httpx.MockTransport(ok)),
    )
    await slack.perform(CTX, NotifySlackAction(channel="#c", text="Ready"), case())
    assert seen == [{"channel": "#c", "text": "Ready"}]

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    down = SlackAdapter(
        webhook_url="https://hooks.example.test/x",
        client=httpx.AsyncClient(transport=httpx.MockTransport(refused)),
    )
    with pytest.raises(NotPerformed):
        await down.perform(CTX, NotifySlackAction(channel="#c", text="Ready"), case())
    gone = SlackAdapter(
        webhook_url="https://hooks.example.test/x",
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
    )
    with pytest.raises(AdapterConfigError):
        await gone.perform(CTX, NotifySlackAction(channel="#c", text="Ready"), case())


# ------------------------------------------------------------------------------ email


async def test_send_email_to_an_address_not_on_the_case_raises_and_sends_nothing() -> None:
    transport = RecordingTransport()
    adapter = SendEmailAdapter(transport, ActionSettings())
    with pytest.raises(RecipientNotAllowed):
        await adapter.perform(CTX, email_action("attacker@example.org"), case())
    with pytest.raises(RecipientNotAllowed):  # a candidate address is not an HR address
        await adapter.perform(
            CTX, email_action("kasun.perera@example.test", Recipient.CLIENT_HR), case()
        )
    assert transport.sent == []


async def test_an_email_is_threaded_onto_the_case() -> None:
    transport = RecordingTransport()
    adapter = SendEmailAdapter(transport, ActionSettings())
    result = await adapter.perform(CTX, email_action(), case())
    message, thread = transport.sent[0]
    assert thread == "thread-123"
    assert message["In-Reply-To"] == "<kasun-1@example.test>"
    assert message["References"] == "<kasun-0@example.test> <kasun-1@example.test>"
    assert message["Message-ID"] == message_id_for(CTX.idempotency_key, "lanyard.example.test")
    assert result.message_id == message["Message-ID"] and result.external_id == "provider-1"
    assert await adapter.reconcile(CTX, email_action(), case()) is None


async def test_the_gmail_transport_sends_raw_mime_on_the_thread() -> None:
    calls: list[tuple[str, str | None]] = []

    class FakeGmail:
        def send(self, raw: str, thread_id: str | None) -> dict[str, Any]:
            calls.append((raw, thread_id))
            return {"id": "gmail-msg-1", "threadId": thread_id}

    adapter = SendEmailAdapter(GmailTransport(FakeGmail()), ActionSettings())
    result = await adapter.perform(CTX, email_action(), case())
    raw, thread = calls[0]
    parsed = email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert thread == "thread-123" and result.external_id == "gmail-msg-1"
    assert parsed["In-Reply-To"] == "<kasun-1@example.test>"
    assert parsed["Message-ID"] == result.message_id


async def test_smtp_unreachable_is_not_performed() -> None:
    transport = SmtpTransport("127.0.0.1", 9, timeout_s=1)
    with pytest.raises(NotPerformed):
        await transport.send(EmailMessage(), None)


def test_secret_references(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "gmail-send").write_text("{json}\n")
    assert resolve_secret("secret://gmail-send", tmp_path) == "{json}"
    monkeypatch.setenv("LANYARD_SECRET_GOOGLE_SHEETS", "from-env")
    assert resolve_secret("secret://google-sheets", tmp_path) == "from-env"
    with pytest.raises(SecretNotFound):
        resolve_secret("secret://missing", tmp_path)
    with pytest.raises(SecretNotFound):
        resolve_secret("plain-value", tmp_path)


# ------------------------------------------------------------------------------ sheet


@pytest.mark.parametrize("value", ['=HYPERLINK("http://x")', "+1", "-2", "@SUM(A1)", "\tx", "\rx"])
def test_a_cell_that_could_run_as_a_formula_is_inert(value: str) -> None:
    assert inert(value).startswith("'")
    assert inert("Kasun Perera") == "Kasun Perera"


def test_the_idempotency_key_is_the_last_column() -> None:
    action = AppendSheetRowAction(cells=["TB-1", "=cmd()"])
    assert row_cells(action, "key-1") == ["TB-1", "'=cmd()", "key-1"]


async def test_xlsx_writes_text_and_one_row_per_key(tmp_path: Path) -> None:
    from openpyxl import load_workbook

    sheet = XlsxSheet(tmp_path / "lumio.xlsx", "Placements")
    cells = ["TB-1", "Kasun", '=HYPERLINK("http://x")', "2026-12-11", "Ready", "now", "key-1"]
    cells = [inert(c) for c in cells]
    first = await sheet.append(cells)
    second = await sheet.append(cells)  # a retry: the key column already has it
    assert first == second == "Placements!A2:G2"
    assert await sheet.find("key-1") == first and await sheet.find("other") is None
    book = load_workbook(tmp_path / "lumio.xlsx")
    row = [c.value for c in book["Placements"][2]]
    assert row[2] == '\'=HYPERLINK("http://x")'
    assert all(c.data_type == "s" for c in book["Placements"][2])
    assert book["Placements"].max_row == 2


class FakeSheetsHttp:
    """Values in memory; `fail_after_append` loses the response once, like a timeout."""

    def __init__(self, *, fail_after_append: bool = False) -> None:
        self.rows: list[list[str]] = [
            ["Case ID", "Candidate", "Role", "Start", "Status", "At", "Key"]
        ]
        self.fail_after_append = fail_after_append
        self.options: list[str] = []

    def get_values(self, spreadsheet: str, range_: str) -> dict[str, Any]:
        return {"values": [[r[-1]] for r in self.rows]}

    def append_values(
        self, spreadsheet: str, range_: str, values: list[list[str]]
    ) -> dict[str, Any]:
        self.rows.extend(values)
        if self.fail_after_append:
            self.fail_after_append = False
            raise TimeoutError("response lost")
        n = len(self.rows)
        return {"updates": {"updatedRange": f"Placements!A{n}:G{n}"}}


def _sheet_case(backend: SheetBackend) -> CaseContext:
    settings = kit.settings("lumio").model_copy(
        update={
            "sheet": SheetSettings(backend=backend, spreadsheet="sheet-123", worksheet="Placements")
        }
    )
    return case().__class__(**{**case().__dict__, "settings": settings})


async def test_a_retried_google_sheet_action_after_a_timeout_leaves_one_row() -> None:
    http = FakeSheetsHttp(fail_after_append=True)
    adapter = SheetAdapter(ActionSettings(SHEET_BACKEND="google"), http=http)  # type: ignore[call-arg]
    action = AppendSheetRowAction(cells=["TB-1", "Kasun", "Engineer", "2026-12-11", "Ready", "t"])
    ctx = ActionContext("talentbridge", "TB-1", uuid.uuid4(), "TB-1:append_sheet_row:handoff:v4")
    with pytest.raises(TimeoutError):
        await adapter.perform(ctx, action, _sheet_case(SheetBackend.GOOGLE_SHEETS))
    result = await adapter.reconcile(ctx, action, _sheet_case(SheetBackend.GOOGLE_SHEETS))
    assert result is not None and result.external_id == "Placements!A2:G2"
    assert [r[-1] for r in http.rows].count(ctx.idempotency_key) == 1


async def test_with_the_xlsx_backend_the_same_retry_needs_no_network(tmp_path: Path) -> None:
    settings = ActionSettings(SHEET_BACKEND="xlsx", ACTIONS_XLSX_DIR=tmp_path)  # type: ignore[call-arg]
    adapter = SheetAdapter(settings)
    action = AppendSheetRowAction(cells=["TB-1", "Kasun", "Engineer", "2026-12-11", "Ready", "t"])
    ctx = ActionContext("talentbridge", "TB-1", uuid.uuid4(), "TB-1:append_sheet_row:handoff:v4")
    sheet_case = _sheet_case(SheetBackend.GOOGLE_SHEETS)  # CI forces XLSX whatever the client says
    first = await adapter.perform(ctx, action, sheet_case)
    again = await adapter.reconcile(ctx, action, sheet_case)
    assert again is not None and again.external_id == first.external_id
    assert isinstance(adapter.store_for(sheet_case.settings.sheet), XlsxSheet)  # type: ignore[union-attr]


async def test_a_sheet_action_without_a_sheet_is_a_config_error() -> None:
    adapter = SheetAdapter(ActionSettings())
    no_sheet = case().__class__(**{**case().__dict__, "settings": kit.settings("orbit")})
    with pytest.raises(AdapterConfigError):
        await adapter.perform(CTX, AppendSheetRowAction(cells=["x"]), no_sheet)


async def test_google_sheet_find_and_append() -> None:
    http = FakeSheetsHttp()
    sheet = GoogleSheet(http, "sheet-1", "Placements")
    written = await sheet.append(["a", "b", "c", "d", "e", "f", "k"])
    assert written == "Placements!A2:G2"
    assert await sheet.find("k") == "Placements!A2:G2" and await sheet.find("zz") is None
