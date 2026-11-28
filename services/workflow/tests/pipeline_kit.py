"""The real client configuration in the test database, and an agent checker on fakes."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from agent_harness_kit import kit, layer_with
from lanyard_agent_tools import CaseFacts, ToolServices
from lanyard_workflow.agent.harness import AgentHarness
from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.checking import AgentChecker
from py_common.db import Database
from py_common.llm.fake import ScriptedFakeChatModel
from sqlalchemy import Engine, text
from workflow_testkit import TENANT

RULE_SETS = ("country-lk", "country-gb", "agency-standard", "northbank", "orbit")


def configure_clients(admin: Engine) -> None:
    """Every client's validated settings, rule sets, templates and Northbank's HR contact."""
    with admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        for client in ("lumio", "northbank", "orbit"):
            settings = json.loads((kit.FIXTURES / "ClientSettings" / f"{client}.json").read_text())
            conn.execute(
                text(
                    "UPDATE clients SET settings = CAST(:s AS jsonb), "
                    "auto_approval = :auto WHERE id = :id"
                ),
                {
                    "s": json.dumps(settings),
                    "auto": settings["auto_approval_allowed"],
                    "id": client,
                },
            )
            for purpose, template in kit.templates(client).items():
                conn.execute(
                    text(
                        "INSERT INTO email_templates (tenant_id, client_id, purpose, subject, "
                        "body, content_sha256) VALUES (:t, :c, :p, :s, :b, :h)"
                    ),
                    {
                        "t": TENANT,
                        "c": client,
                        "p": purpose.value,
                        "s": template.subject,
                        "b": template.body,
                        "h": hashlib.sha256(template.body.encode()).hexdigest(),
                    },
                )
        conn.execute(
            text(
                "INSERT INTO client_contacts (tenant_id, client_id, email, name, kind) "
                "VALUES (:t, 'northbank', 'hr@northbank.example.test', 'Northbank HR', 'hr')"
            ),
            {"t": TENANT},
        )
        for name in RULE_SETS:
            rules = kit.rule_set(name)
            rule_id = conn.execute(
                text(
                    """
                    INSERT INTO rule_sets (tenant_id, scope, layer, country, version,
                                           effective_date, content_sha256)
                    VALUES (:t, :scope, :layer, :country, :version, :eff, :sha) RETURNING id
                    """
                ),
                {
                    "t": TENANT,
                    "scope": rules.scope,
                    "layer": rules.layer.value,
                    "country": rules.country.value if rules.country else None,
                    "version": rules.version,
                    "eff": rules.effective_date,
                    "sha": hashlib.sha256(rules.model_dump_json().encode()).hexdigest(),
                },
            ).scalar_one()
            for req in rules.requirements:
                conn.execute(
                    text(
                        """
                        INSERT INTO requirements (tenant_id, rule_set_id, requirement_id, title,
                            document_type, contract_types, conditions, required_checks,
                            coordinator_verification)
                        VALUES (:t, :rs, :rid, :title, :dt, :ct, CAST(:cond AS jsonb), :checks,
                                :coord)
                        """
                    ),
                    {
                        "t": TENANT,
                        "rs": rule_id,
                        "rid": req.requirement_id,
                        "title": req.title,
                        "dt": req.document_type.value,
                        "ct": [c.value for c in req.contract_types],
                        "cond": req.conditions.model_dump_json(),
                        "checks": list(req.required_checks),
                        "coord": req.coordinator_verification,
                    },
                )


def agent_checker(
    db: Database, script: list[Any], *, reader: Any = None, fallback: Any = None, **settings: Any
) -> tuple[AgentChecker, ScriptedFakeChatModel]:
    fake = ScriptedFakeChatModel(script=script)
    harness = AgentHarness(
        layer_with(fake, fallback),
        settings=AgentSettings(**{"max_model_calls": 30, **settings}),
    )

    def services(facts: CaseFacts) -> ToolServices:
        return kit.services(facts, reader=reader)

    return AgentChecker(db, harness, services, clock=lambda: kit.NOW), fake
