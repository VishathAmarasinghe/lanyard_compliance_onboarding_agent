"""Write the validated config and demo records in one transaction, upserting by natural key.

Re-running the seed leaves one copy of everything. Client settings get a new version only when
they change. A rule set version is immutable: changing its content without bumping the version
fails, because running cases are judged by the version they started under (architecture §19).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from lanyard_contracts.settings import RuleSet
from sqlalchemy import Connection, text

from lanyard_db.identity import IdentityCipher
from lanyard_db.seed.config import SeedConfig
from lanyard_db.seed.demo import CASE_PREFIX, TENANT_ID, TENANT_NAME, DemoData, DemoUser


class SeedConflictError(ValueError):
    """The config disagrees with what is already in the database in a way a seed cannot fix."""


@dataclass
class SeedReport:
    """What the seed did, per kind of record: inserted, updated or unchanged."""

    counts: Counter[str] = field(default_factory=Counter)

    def note(self, kind: str, outcome: str) -> None:
        self.counts[f"{kind} {outcome}"] += 1

    def lines(self) -> list[str]:
        return [f"{key}: {value}" for key, value in sorted(self.counts.items())]


def _sha256(data: Any) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _rule_set_hash(rule_set: RuleSet) -> str:
    return _sha256(rule_set.model_dump(mode="json"))


class _Writer:
    def __init__(self, connection: Connection, report: SeedReport) -> None:
        self.db = connection
        self.report = report

    def one(self, sql: str, **params: Any) -> Any:
        return self.db.execute(text(sql), params).first()

    def run(self, sql: str, **params: Any) -> None:
        self.db.execute(text(sql), params)

    # ------------------------------------------------------------------------ tenant, clients

    def tenant(self, config: SeedConfig) -> None:
        defaults = config.client_defaults.model_dump(mode="json")
        row = self.one(
            """
            INSERT INTO tenants (id, name, case_prefix, client_defaults)
            VALUES (:id, :name, :prefix, CAST(:defaults AS jsonb))
            ON CONFLICT (id) DO UPDATE SET
                name = EXCLUDED.name, client_defaults = EXCLUDED.client_defaults
            RETURNING (xmax = 0) AS inserted
            """,
            id=TENANT_ID,
            name=TENANT_NAME,
            prefix=CASE_PREFIX,
            defaults=json.dumps(defaults),
        )
        self.report.note("tenants", "inserted" if row.inserted else "unchanged")

    def client(self, config: SeedConfig) -> None:
        for client in config.clients:
            settings = client.settings
            payload = settings.model_dump(mode="json")
            current = self.one(
                "SELECT settings, settings_version FROM clients WHERE tenant_id = :t AND id = :id",
                t=TENANT_ID,
                id=settings.client_id,
            )
            if current is not None and current.settings == payload:
                self.report.note("clients", "unchanged")
                continue
            version = 1 if current is None else current.settings_version + 1
            self.run(
                """
                INSERT INTO clients (tenant_id, id, name, country, auto_approval,
                                     automation_enabled, settings, settings_version)
                VALUES (:t, :id, :name, :country, :auto, :automation,
                        CAST(:settings AS jsonb), :version)
                ON CONFLICT (tenant_id, id) DO UPDATE SET
                    name = EXCLUDED.name, country = EXCLUDED.country,
                    auto_approval = EXCLUDED.auto_approval,
                    automation_enabled = EXCLUDED.automation_enabled,
                    settings = EXCLUDED.settings, settings_version = EXCLUDED.settings_version,
                    updated_at = now()
                """,
                t=TENANT_ID,
                id=settings.client_id,
                name=settings.name,
                country=settings.country.value,
                auto=settings.auto_approval_allowed,
                automation=settings.automation_enabled,
                settings=json.dumps(payload),
                version=version,
            )
            self.run(
                """
                INSERT INTO client_settings_versions
                    (tenant_id, client_id, version, settings, effective_from, source)
                VALUES (:t, :id, :version, CAST(:settings AS jsonb), now(), :source)
                """,
                t=TENANT_ID,
                id=settings.client_id,
                version=version,
                settings=json.dumps(payload),
                source=client.settings_source,
            )
            self.report.note("clients", "inserted" if current is None else "updated")

    def templates(self, config: SeedConfig) -> None:
        for client in config.clients:
            for template in client.templates:
                digest = _sha256([template.subject, template.body])
                row = self.one(
                    """
                    INSERT INTO email_templates
                        (tenant_id, client_id, purpose, subject, body, content_sha256)
                    VALUES (:t, :client, :purpose, :subject, :body, :sha)
                    ON CONFLICT (tenant_id, client_id, purpose) DO UPDATE SET
                        subject = EXCLUDED.subject, body = EXCLUDED.body,
                        content_sha256 = EXCLUDED.content_sha256, updated_at = now()
                    WHERE email_templates.content_sha256 <> EXCLUDED.content_sha256
                    RETURNING (xmax = 0) AS inserted
                    """,
                    t=TENANT_ID,
                    client=client.settings.client_id,
                    purpose=template.purpose.value,
                    subject=template.subject,
                    body=template.body,
                    sha=digest,
                )
                outcome = "unchanged" if row is None else "inserted" if row.inserted else "updated"
                self.report.note("email_templates", outcome)

    def rule_sets(self, config: SeedConfig) -> None:
        for rule_set, source in config.all_rule_sets():
            digest = _rule_set_hash(rule_set)
            existing = self.one(
                """
                SELECT content_sha256 FROM rule_sets
                 WHERE tenant_id = :t AND scope = :scope AND layer = :layer
                   AND country IS NOT DISTINCT FROM :country AND version = :version
                """,
                t=TENANT_ID,
                scope=rule_set.scope,
                layer=rule_set.layer.value,
                country=rule_set.country.value if rule_set.country else None,
                version=rule_set.version,
            )
            if existing is not None:
                if existing.content_sha256 != digest:
                    raise SeedConflictError(
                        f"{source}: rule set {rule_set.scope}/{rule_set.layer.value} "
                        f"version {rule_set.version} changed; give the change a new version"
                    )
                self.report.note("rule_sets", "unchanged")
                continue
            row = self.one(
                """
                INSERT INTO rule_sets
                    (tenant_id, scope, layer, country, version, effective_date, content_sha256)
                VALUES (:t, :scope, :layer, :country, :version, :effective, :sha)
                RETURNING id
                """,
                t=TENANT_ID,
                scope=rule_set.scope,
                layer=rule_set.layer.value,
                country=rule_set.country.value if rule_set.country else None,
                version=rule_set.version,
                effective=rule_set.effective_date,
                sha=digest,
            )
            for requirement in rule_set.requirements:
                self.run(
                    """
                    INSERT INTO requirements
                        (tenant_id, rule_set_id, requirement_id, title, document_type,
                         contract_types, conditions, required_checks, coordinator_verification)
                    VALUES (:t, :rule_set, :rid, :title, :doc, :contracts,
                            CAST(:conditions AS jsonb), :checks, :coordinator)
                    """,
                    t=TENANT_ID,
                    rule_set=row.id,
                    rid=requirement.requirement_id,
                    title=requirement.title,
                    doc=requirement.document_type.value,
                    contracts=[c.value for c in requirement.contract_types],
                    conditions=requirement.conditions.model_dump_json(),
                    checks=list(requirement.required_checks),
                    coordinator=requirement.coordinator_verification,
                )
            self.report.note("rule_sets", "inserted")

    # ------------------------------------------------------------------------- people

    def users(self, users: tuple[DemoUser, ...], passwords: dict[str, str]) -> None:
        hasher = PasswordHasher()
        for user in users:
            existing = self.one(
                "SELECT id, password_hash FROM users "
                "WHERE tenant_id = :t AND lower(email) = lower(:e)",
                t=TENANT_ID,
                e=user.email,
            )
            password = passwords[user.email]
            keep_hash = False
            if existing is not None:
                try:
                    keep_hash = hasher.verify(existing.password_hash, password)
                except (VerificationError, InvalidHashError):
                    keep_hash = False
            password_hash = existing.password_hash if keep_hash else hasher.hash(password)
            row = self.one(
                """
                INSERT INTO users (tenant_id, email, display_name, role, password_hash)
                VALUES (:t, :e, :name, :role, :hash)
                ON CONFLICT (tenant_id, lower(email)) DO UPDATE SET
                    display_name = EXCLUDED.display_name, role = EXCLUDED.role,
                    password_hash = EXCLUDED.password_hash, active = true
                RETURNING id
                """,
                t=TENANT_ID,
                e=user.email,
                name=user.display_name,
                role=user.role,
                hash=password_hash,
            )
            self.report.note("users", "inserted" if existing is None else "unchanged")
            self.run(
                """
                DELETE FROM user_client_assignments
                 WHERE user_id = :u AND NOT (client_id = ANY(:clients))
                """,
                u=row.id,
                clients=list(user.client_ids),
            )
            for client_id in user.client_ids:
                self.run(
                    """
                    INSERT INTO user_client_assignments (tenant_id, user_id, client_id)
                    VALUES (:t, :u, :c) ON CONFLICT DO NOTHING
                    """,
                    t=TENANT_ID,
                    u=row.id,
                    c=client_id,
                )

    def contacts(self, demo: DemoData) -> None:
        for contact in demo.contacts:
            row = self.one(
                """
                INSERT INTO client_contacts (tenant_id, client_id, email, name, kind)
                VALUES (:t, :c, :e, :name, :kind)
                ON CONFLICT (tenant_id, client_id, lower(email)) DO UPDATE SET
                    name = EXCLUDED.name, kind = EXCLUDED.kind
                RETURNING (xmax = 0) AS inserted
                """,
                t=TENANT_ID,
                c=contact.client_id,
                e=contact.email,
                name=contact.name,
                kind=contact.kind,
            )
            self.report.note("client_contacts", "inserted" if row.inserted else "unchanged")

    def candidates(self, demo: DemoData, cipher: IdentityCipher) -> dict[str, Any]:
        ids: dict[str, Any] = {}
        for candidate in demo.candidates:
            nic_hmac = cipher.keyed_hash(candidate.nic) if candidate.nic else None
            passport_hmac = cipher.keyed_hash(candidate.passport) if candidate.passport else None
            existing = self.one(
                "SELECT id, nic_hmac, passport_hmac FROM candidates "
                "WHERE tenant_id = :t AND external_ref = :ref",
                t=TENANT_ID,
                ref=candidate.external_ref,
            )
            same_numbers = existing is not None and (
                (bytes(existing.nic_hmac) if existing.nic_hmac else None) == nic_hmac
                and (bytes(existing.passport_hmac) if existing.passport_hmac else None)
                == passport_hmac
            )
            if existing is not None and same_numbers:
                self.run(
                    """
                    UPDATE candidates SET full_name = :name, email = :email, phone = :phone,
                                          updated_at = now()
                     WHERE id = :id
                       AND (full_name, email, phone) IS DISTINCT FROM (:name, :email, :phone)
                    """,
                    id=existing.id,
                    name=candidate.full_name,
                    email=candidate.email,
                    phone=candidate.phone,
                )
                ids[candidate.external_ref] = existing.id
                self.report.note("candidates", "unchanged")
                continue
            row = self.one(
                """
                INSERT INTO candidates (tenant_id, external_ref, full_name, email, phone,
                                        nic_ciphertext, nic_hmac,
                                        passport_ciphertext, passport_hmac)
                VALUES (:t, :ref, :name, :email, :phone, :nic, :nic_hmac,
                        :passport, :passport_hmac)
                ON CONFLICT (tenant_id, external_ref) DO UPDATE SET
                    full_name = EXCLUDED.full_name, email = EXCLUDED.email,
                    phone = EXCLUDED.phone,
                    nic_ciphertext = EXCLUDED.nic_ciphertext, nic_hmac = EXCLUDED.nic_hmac,
                    passport_ciphertext = EXCLUDED.passport_ciphertext,
                    passport_hmac = EXCLUDED.passport_hmac, updated_at = now()
                RETURNING id
                """,
                t=TENANT_ID,
                ref=candidate.external_ref,
                name=candidate.full_name,
                email=candidate.email,
                phone=candidate.phone,
                nic=cipher.encrypt(candidate.nic) if candidate.nic else None,
                nic_hmac=nic_hmac,
                passport=cipher.encrypt(candidate.passport) if candidate.passport else None,
                passport_hmac=passport_hmac,
            )
            ids[candidate.external_ref] = row.id
            self.report.note("candidates", "inserted" if existing is None else "updated")
        return ids

    def placements(self, demo: DemoData, candidate_ids: dict[str, Any]) -> None:
        for placement in demo.placements:
            row = self.one(
                """
                INSERT INTO placements (tenant_id, external_ref, candidate_id, client_id, role,
                                        contract_type, country, location, start_date,
                                        end_date, status)
                VALUES (:t, :ref, :candidate, :client, :role, :contract, :country, :location,
                        :start, :end, :status)
                ON CONFLICT (tenant_id, external_ref) DO UPDATE SET
                    candidate_id = EXCLUDED.candidate_id, client_id = EXCLUDED.client_id,
                    role = EXCLUDED.role, contract_type = EXCLUDED.contract_type,
                    country = EXCLUDED.country, location = EXCLUDED.location,
                    start_date = EXCLUDED.start_date, end_date = EXCLUDED.end_date,
                    status = EXCLUDED.status, updated_at = now()
                WHERE (placements.start_date, placements.end_date, placements.status,
                       placements.role) IS DISTINCT FROM
                      (EXCLUDED.start_date, EXCLUDED.end_date, EXCLUDED.status, EXCLUDED.role)
                RETURNING (xmax = 0) AS inserted
                """,
                t=TENANT_ID,
                ref=placement.external_ref,
                candidate=candidate_ids[placement.candidate_ref],
                client=placement.client_id,
                role=placement.role,
                contract=placement.contract_type,
                country=placement.country,
                location=placement.location,
                start=placement.start_date,
                end=placement.end_date,
                status=placement.status,
            )
            outcome = "unchanged" if row is None else "inserted" if row.inserted else "updated"
            self.report.note("placements", outcome)


def seed_database(
    connection: Connection,
    config: SeedConfig,
    demo: DemoData,
    *,
    cipher: IdentityCipher,
    passwords: dict[str, str],
) -> SeedReport:
    """Write everything inside the caller's transaction; raise before any partial commit."""
    report = SeedReport()
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT_ID})
    writer = _Writer(connection, report)
    writer.tenant(config)
    writer.client(config)
    writer.templates(config)
    writer.rule_sets(config)
    writer.users(demo.users, passwords)
    writer.contacts(demo)
    candidate_ids = writer.candidates(demo, cipher)
    writer.placements(demo, candidate_ids)
    return report


def seed_bootstrap(
    connection: Connection,
    config: SeedConfig,
    users: tuple[DemoUser, ...],
    passwords: dict[str, str],
) -> SeedReport:
    """The production start (SPEC-31 build 6): the tenant with its client defaults, the shared
    country and agency rule layers, and the two users. Nothing else."""
    report = SeedReport()
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT_ID})
    writer = _Writer(connection, report)
    writer.tenant(config)
    writer.rule_sets(config)
    writer.users(users, passwords)
    return report
