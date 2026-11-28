"""`append_sheet_row` (R15-4, R15-5; ADR-0033): Google Sheets for the demo, XLSX for tests.

Both backends sit behind one interface and share the same safety:

- **No formulas.** Every cell is text. A value starting with `=`, `+`, `-`, `@`, a tab or a
  carriage return is prefixed with an apostrophe, so no spreadsheet runs it as a formula. Google
  Sheets is also written with `valueInputOption=RAW`, so it never parses a value at all.
- **Exactly once.** Appending is not idempotent, so every row carries the action's idempotency
  key in its last column. Before appending, the backend searches that column; a retry after a
  timeout finds the row and appends nothing. The written range is the action's external ID.
- **Columns.** Case ID, candidate name, role, start date, status, Ready time, idempotency key.
  No identity numbers, bank details or pay.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from lanyard_contracts.common import ActionType
from lanyard_contracts.events import AppendSheetRowAction
from lanyard_contracts.settings import SheetBackend, SheetSettings

from lanyard_workflow.actions.adapters.base import (
    ActionContext,
    AdapterConfigError,
    AdapterResult,
    CaseContext,
    NotPerformed,
)
from lanyard_workflow.actions.settings import ActionSettings, SecretNotFound, resolve_secret

log = logging.getLogger(__name__)

HEADER = ("Case ID", "Candidate", "Role", "Start date", "Status", "Ready at", "Idempotency key")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"


def inert(value: str) -> str:
    """A cell value no spreadsheet will run as a formula."""
    text = value.replace("\x00", "")
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def row_cells(action: AppendSheetRowAction, key: str) -> list[str]:
    """The cells to write: every value inert, the idempotency key last (exactly once)."""
    cells = [inert(str(c)) for c in action.cells]
    if not cells or cells[-1] != key:
        cells.append(key)
    return cells


class SheetStore(Protocol):
    async def find(self, key: str) -> str | None:
        """The range of the row whose last column is `key`, if there is one."""
        ...

    async def append(self, cells: Sequence[str]) -> str:
        """Append one row; return the range written."""
        ...


class XlsxSheet:
    """A local workbook for tests and CI: no network, same rules (R15-5)."""

    def __init__(self, path: Path, worksheet: str) -> None:
        self.path = path
        self.worksheet = worksheet

    def _load(self) -> Any:
        from openpyxl import Workbook, load_workbook

        if self.path.exists():
            book = load_workbook(self.path)
        else:
            book = Workbook()
            book.active.title = self.worksheet
        if self.worksheet not in book.sheetnames:
            book.create_sheet(self.worksheet)
        sheet = book[self.worksheet]
        if sheet.max_row == 1 and sheet.cell(1, 1).value is None:
            for column, title in enumerate(HEADER, start=1):
                sheet.cell(1, column, title)
        return book

    def _find(self, key: str) -> str | None:
        if not self.path.exists():
            return None
        sheet = self._load()[self.worksheet]
        for row in sheet.iter_rows(min_row=2):
            values = [c.value for c in row if c.value is not None]
            if values and str(values[-1]) == key:
                return f"{self.worksheet}!A{row[0].row}:G{row[0].row}"
        return None

    def _append(self, cells: Sequence[str]) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_suffix(self.path.suffix + ".lock")
        with lock.open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            found = self._find(cells[-1])
            if found is not None:
                return found
            book = self._load()
            sheet = book[self.worksheet]
            row = sheet.max_row + 1
            for column, value in enumerate(cells, start=1):
                cell = sheet.cell(row, column)
                cell.value = value
                cell.data_type = "s"  # text, never a formula
            fd, temp = tempfile.mkstemp(dir=self.path.parent, suffix=".xlsx")
            os.close(fd)
            book.save(temp)
            os.replace(temp, self.path)
            return f"{self.worksheet}!A{row}:G{row}"

    async def find(self, key: str) -> str | None:
        return await asyncio.to_thread(self._find, key)

    async def append(self, cells: Sequence[str]) -> str:
        return await asyncio.to_thread(self._append, cells)


class SheetsHttp(Protocol):
    """The two Sheets API calls the backend makes (a fake in tests)."""

    def get_values(self, spreadsheet: str, range_: str) -> dict[str, Any]: ...

    def append_values(
        self, spreadsheet: str, range_: str, values: list[list[str]]
    ) -> dict[str, Any]: ...


class GoogleSheetsHttp:
    """`values.get` and `values.append` with a service account (the `spreadsheets` scope only;
    the sheet is shared with that account's address only)."""

    def __init__(self, credentials_json: str, *, timeout_s: float = 20.0) -> None:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_info(
            json.loads(credentials_json), scopes=[SHEETS_SCOPE]
        )
        self._session = AuthorizedSession(creds)
        self._timeout = timeout_s

    def _call(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        import requests

        try:
            response = self._session.request(method, url, timeout=self._timeout, **kwargs)
        except requests.ConnectionError as error:
            raise NotPerformed(f"Sheets unreachable ({type(error).__name__})") from error
        if response.status_code in (400, 401, 403, 404):
            raise AdapterConfigError(f"Sheets refused the request ({response.status_code})")
        response.raise_for_status()
        return dict(response.json())

    def get_values(self, spreadsheet: str, range_: str) -> dict[str, Any]:
        return self._call("GET", f"{SHEETS_API}/{spreadsheet}/values/{range_}")

    def append_values(
        self, spreadsheet: str, range_: str, values: list[list[str]]
    ) -> dict[str, Any]:
        return self._call(
            "POST",
            f"{SHEETS_API}/{spreadsheet}/values/{range_}:append",
            params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
            json={"values": values},
        )


class GoogleSheet:
    def __init__(self, http: SheetsHttp, spreadsheet: str, worksheet: str) -> None:
        self.http = http
        self.spreadsheet = spreadsheet
        self.worksheet = worksheet

    def _quoted(self) -> str:
        return "'" + self.worksheet.replace("'", "''") + "'"

    def _find(self, key: str) -> str | None:
        data = self.http.get_values(self.spreadsheet, f"{self._quoted()}!G:G")
        for number, row in enumerate(data.get("values", []), start=1):
            if row and str(row[0]) == key:
                return f"{self.worksheet}!A{number}:G{number}"
        return None

    def _append(self, cells: Sequence[str]) -> str:
        data = self.http.append_values(self.spreadsheet, f"{self._quoted()}!A:G", [list(cells)])
        updated = (data.get("updates") or {}).get("updatedRange")
        if not isinstance(updated, str):
            raise RuntimeError("Sheets did not say which range it wrote")
        return updated

    async def find(self, key: str) -> str | None:
        return await asyncio.to_thread(self._find, key)

    async def append(self, cells: Sequence[str]) -> str:
        return await asyncio.to_thread(self._append, cells)


_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


class SheetAdapter:
    action_type = ActionType.APPEND_SHEET_ROW

    def __init__(self, settings: ActionSettings, *, http: SheetsHttp | None = None) -> None:
        self.settings = settings
        self._http = http

    def store_for(self, sheet: SheetSettings) -> SheetStore:
        backend = SheetBackend.XLSX if self.settings.sheet_backend == "xlsx" else sheet.backend
        if backend is SheetBackend.XLSX:
            name = _SAFE_NAME.sub("_", Path(sheet.spreadsheet).name) or "sheet"
            if not name.endswith(".xlsx"):
                name += ".xlsx"
            return XlsxSheet(self.settings.xlsx_dir / name, sheet.worksheet)
        http = self._http
        if http is None:
            try:
                credentials = resolve_secret(
                    self.settings.google_credentials, self.settings.secrets_dir
                )
            except SecretNotFound as error:
                raise AdapterConfigError(str(error)) from None
            http = GoogleSheetsHttp(credentials, timeout_s=self.settings.sheets_timeout_s)
        return GoogleSheet(http, sheet.spreadsheet, sheet.worksheet)

    def _sheet(self, case: CaseContext) -> SheetSettings:
        if case.settings is None or case.settings.sheet is None:
            raise AdapterConfigError("the client has no spreadsheet configured")
        return case.settings.sheet

    async def perform(
        self, ctx: ActionContext, action: AppendSheetRowAction, case: CaseContext
    ) -> AdapterResult:
        store = self.store_for(self._sheet(case))
        cells = row_cells(action, ctx.idempotency_key)
        existing = await store.find(ctx.idempotency_key)
        if existing is not None:
            return AdapterResult(external_id=existing, details={"note": "row already present"})
        written = await store.append(cells)
        return AdapterResult(external_id=written, details={"range": written})

    async def reconcile(
        self, ctx: ActionContext, action: AppendSheetRowAction, case: CaseContext
    ) -> AdapterResult | None:
        store = self.store_for(self._sheet(case))
        found = await store.find(ctx.idempotency_key)
        if found is not None:
            return AdapterResult(external_id=found, details={"note": "found after a retry"})
        # Not written: appending now is safe, because the key column proves it is not there.
        written = await store.append(row_cells(action, ctx.idempotency_key))
        return AdapterResult(external_id=written, details={"range": written})
