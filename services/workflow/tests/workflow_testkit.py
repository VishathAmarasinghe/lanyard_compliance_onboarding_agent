"""Builders for the workflow tests: a seeded tenant, uploads with verdicts, and envelopes.

All people and addresses are fictional (RULES rule 13).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from lanyard_contracts.events import (
    FailedVerdict,
    FailureReason,
    FilesReady,
    FilesReadyEnvelope,
    PassedVerdict,
    build_envelope,
)
from lanyard_contracts.intake import FileSource
from sqlalchemy import Engine, text

REPO_ROOT = Path(__file__).resolve().parents[3]
TENANT = "talentbridge"
ADMIN = "lanyard_admin"
ADMIN_PASSWORD = "test-admin-password"  # noqa: S105 - throwaway test container
ROLE_PASSWORDS = {
    "lanyard_api": "test-api-password",
    "lanyard_workflow": "test-workflow-password",
    "lanyard_ingestion": "test-ingestion-password",
}


def compose_image(name: str) -> str:
    compose = (REPO_ROOT / "deploy" / "compose" / "infra.yml").read_text(encoding="utf-8")
    match = re.search(rf"image:\s*(\S*{re.escape(name)}\S*)", compose)
    if match is None:
        raise RuntimeError(f"no {name} image in deploy/compose/infra.yml")
    return match.group(1)


@dataclass(frozen=True)
class Seed:
    kasun: uuid.UUID
    priya: uuid.UUID
    kasun_lumio: uuid.UUID
    priya_northbank: uuid.UUID
    dilini: uuid.UUID
    tom: uuid.UUID


SETTINGS = '{"urgent_window_working_days": %d, "review_time_limit_hours": 8}'


def seed(admin: Engine, *, kasun_start: date | None = None) -> Seed:
    """TalentBridge with three clients, two coordinators, Kasun at Lumio and Priya at Northbank."""
    start = kasun_start or date.today() + timedelta(days=21)
    with admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(text("INSERT INTO tenants VALUES (:t, 'TalentBridge', 'TB')"), {"t": TENANT})
        for client, country, window in (
            ("lumio", "LK", 3),
            ("northbank", "GB", 5),
            ("orbit", "LK", 3),
        ):
            conn.execute(
                text(
                    "INSERT INTO clients (tenant_id, id, name, country, auto_approval, "
                    "automation_enabled, settings, settings_version) "
                    "VALUES (:t, :id, :name, :country, false, true, CAST(:s AS jsonb), 1)"
                ),
                {
                    "t": TENANT,
                    "id": client,
                    "name": client.title(),
                    "country": country,
                    "s": SETTINGS % window,
                },
            )
        conn.execute(
            text(
                "INSERT INTO client_contacts (tenant_id, client_id, email, name, kind) "
                "VALUES (:t, 'lumio', 'hiring@lumio.example.test', 'Lumio hiring', "
                "'hiring_manager')"
            ),
            {"t": TENANT},
        )

        def one(sql: str, **params: Any) -> uuid.UUID:
            return uuid.UUID(str(conn.execute(text(sql), {"t": TENANT, **params}).scalar_one()))

        argon = "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$RdescudvJCsgt3ub+b+dWRWJTmaaJObG"
        dilini = one(
            "INSERT INTO users (tenant_id, email, display_name, role, password_hash) "
            "VALUES (:t, 'dilini@talentbridge.example.test', 'Dilini', 'coordinator', :h) "
            "RETURNING id",
            h=argon,
        )
        tom = one(
            "INSERT INTO users (tenant_id, email, display_name, role, password_hash) "
            "VALUES (:t, 'tom@talentbridge.example.test', 'Tom', 'coordinator', :h) RETURNING id",
            h=argon,
        )
        conn.execute(
            text(
                "INSERT INTO user_client_assignments (tenant_id, user_id, client_id) "
                "VALUES (:t, :d, 'lumio'), (:t, :d, 'orbit'), (:t, :tom, 'northbank')"
            ),
            {"t": TENANT, "d": dilini, "tom": tom},
        )
        kasun = one(
            "INSERT INTO candidates (tenant_id, external_ref, full_name, email) "
            "VALUES (:t, 'CA-1', 'Kasun Perera', 'kasun.perera@example.test') RETURNING id"
        )
        priya = one(
            "INSERT INTO candidates (tenant_id, external_ref, full_name, email) "
            "VALUES (:t, 'CA-2', 'Priya Nair', 'priya.nair@example.test') RETURNING id"
        )
        place = (
            "INSERT INTO placements (tenant_id, external_ref, candidate_id, client_id, role, "
            "contract_type, country, start_date) VALUES (:t, :ref, :c, :client, 'Engineer', "
            "'contractor', :country, :start) RETURNING id"
        )
        kasun_lumio = one(place, ref="PL-1", c=kasun, client="lumio", country="LK", start=start)
        priya_northbank = one(
            place, ref="PL-2", c=priya, client="northbank", country="GB", start=start
        )
    return Seed(kasun, priya, kasun_lumio, priya_northbank, dilini, tom)


def add_placement(admin: Engine, candidate: uuid.UUID, client: str, ref: str) -> uuid.UUID:
    with admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        return uuid.UUID(
            str(
                conn.execute(
                    text(
                        "INSERT INTO placements (tenant_id, external_ref, candidate_id, client_id, "
                        "role, contract_type, country, start_date) VALUES (:t, :ref, :c, :client, "
                        "'Engineer', 'fixed_term', 'GB', current_date + 30) RETURNING id"
                    ),
                    {"t": TENANT, "ref": ref, "c": candidate, "client": client},
                ).scalar_one()
            )
        )


@dataclass(frozen=True)
class TestFile:
    name: str
    reason: FailureReason | None = None  # None: passed
    pages: int = 1
    rejected_at_intake: bool = False


@dataclass(frozen=True)
class Upload:
    upload_id: uuid.UUID
    email_id: uuid.UUID | None
    message_id: str | None
    verdicts: list[PassedVerdict | FailedVerdict]

    def envelope(self, *, case_id: str | None = None) -> FilesReadyEnvelope:
        envelope = build_envelope(
            FilesReady(upload_id=self.upload_id, verdicts=self.verdicts),
            tenant_id=TENANT,
            idempotency_key=f"case.files_ready:{self.upload_id}",
            case_id=case_id,
        )
        assert isinstance(envelope, FilesReadyEnvelope)
        return envelope


def add_upload(
    admin: Engine,
    files: list[TestFile],
    *,
    sender: str | None = "kasun.perera@example.test",
    subject: str = "My documents",
    in_reply_to: str | None = None,
    forwarded_from: str | None = None,
    links: list[dict[str, str]] | None = None,
    placement_id: uuid.UUID | None = None,
    uploaded_by: uuid.UUID | None = None,
    thread_id: str | None = None,
    sender_verified: bool = True,
) -> Upload:
    """An email (or a manual upload when `sender` is None) with its files, as the API stores it.

    `sender_verified` stands for SPF or DKIM passing aligned to the From domain: the API then
    stores that domain in `auth_domain`, and only then is the sender trusted to match (SPEC-30).
    """
    upload_id, email_id = uuid.uuid4(), uuid.uuid4() if sender else None
    message_id = f"<{uuid.uuid4()}@example.test>" if sender else None
    verdicts: list[PassedVerdict | FailedVerdict] = []
    with admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        if sender:
            conn.execute(
                text(
                    """
                    INSERT INTO inbound_emails (id, tenant_id, message_id, in_reply_to,
                        provider_thread_id, from_address, to_addresses, subject, body_text,
                        received_at, spf, dkim, links_found, is_forward, forwarded_from,
                        auth_domain)
                    VALUES (:id, :t, :mid, :irt, :thread, :sender, ARRAY['compliance@example.test'],
                            :subject, 'hello', now(), :auth, :auth, CAST(:links AS jsonb),
                            :forward, :forwarded, :domain)
                    """
                ),
                {
                    "id": email_id,
                    "t": TENANT,
                    "mid": message_id,
                    "irt": in_reply_to,
                    "thread": thread_id,
                    "sender": sender,
                    "subject": subject,
                    "links": json.dumps(links or []),
                    "forward": forwarded_from is not None,
                    "forwarded": forwarded_from,
                    "auth": "pass" if sender_verified else "fail",
                    "domain": sender.rsplit("@", 1)[-1].lower() if sender_verified else None,
                },
            )
        scanned = [f for f in files if not f.rejected_at_intake]
        conn.execute(
            text(
                "INSERT INTO uploads (id, tenant_id, purpose, inbound_email_id, placement_id, "
                "uploaded_by, expected_file_count) VALUES (:id, :t, 'case', :e, :p, :u, :n)"
            ),
            {
                "id": upload_id,
                "t": TENANT,
                "e": email_id,
                "p": placement_id,
                "u": uploaded_by,
                "n": len(scanned),
            },
        )
        for file in files:
            file_id = uuid.uuid4()
            sha = hashlib.sha256(f"{file.name}{file_id}".encode()).hexdigest()
            conn.execute(
                text(
                    """
                    INSERT INTO upload_files (id, tenant_id, upload_id, sha256, filename,
                        declared_type, size, source, quarantine_key, intake_rejection_reason,
                        scan_status, scan_failure_reason)
                    VALUES (:id, :t, :u, :sha, :name, 'application/pdf', 1000, :source, :key,
                            :rejection, :status, :failure)
                    """
                ),
                {
                    "id": file_id,
                    "t": TENANT,
                    "u": upload_id,
                    "sha": sha,
                    "name": file.name,
                    "source": "attachment" if sender else "manual_upload",
                    "key": None if file.rejected_at_intake else f"{TENANT}/{upload_id}/{sha}",
                    "rejection": file.reason.value
                    if file.rejected_at_intake and file.reason
                    else None,
                    "status": "failed" if file.rejected_at_intake else "pending",
                    "failure": file.reason.value
                    if file.rejected_at_intake and file.reason
                    else None,
                },
            )
            if file.rejected_at_intake:
                continue
            common: dict[str, Any] = {
                "file_id": file_id,
                "filename": file.name,
                "sha256": sha,
                "source": FileSource.ATTACHMENT if sender else FileSource.MANUAL_UPLOAD,
            }
            if file.reason is None:
                verdicts.append(
                    PassedVerdict(
                        **common,
                        clean_key=f"{TENANT}/{upload_id}/{file_id}.pdf",
                        true_type="application/pdf",
                        page_count=file.pages,
                    )
                )
            else:
                verdicts.append(FailedVerdict(**common, reason=file.reason))
    return Upload(upload_id, email_id, message_id, verdicts)


def scalar(admin: Engine, sql: str, **params: Any) -> Any:
    with admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        return conn.execute(text(sql), params).scalar()


def rows(admin: Engine, sql: str, **params: Any) -> list[Any]:
    with admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        return list(conn.execute(text(sql), params).all())


def now() -> datetime:
    return datetime.now(UTC)
