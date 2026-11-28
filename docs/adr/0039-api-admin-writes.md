# ADR-0039 · The API writes admin changes directly, narrowly granted, versioned and audited

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-28 | Vishath | — |

## Context and problem

SPEC-20 lets an admin and the compliance lead change client settings, rule sets, tool switches and MCP connections from the web app. Until now the API wrote only its own tables (sessions, uploads, the outbox); every other change flowed through the workflow. Admin changes are not case work: there is no case to lock, no graph to resume, and the person expects the screen to show the new version at once. Each change must still be validated against the contracts, kept as a version (running cases keep the version they started under, R20-1) and written to `audit_log`.

## Decision drivers

- An admin sees the saved version, or a problem naming the field and rule, in the same request.
- A case never changes rules mid-flight; old versions stay readable for the case record.
- The API role stays as small as it can be: it may add versions, never rewrite history.
- Every change has an audit entry in the same transaction.

## Considered options

1. The API publishes an admin command; a workflow consumer applies it.
2. The API writes the change itself, with grants limited to the admin tables and columns.

## Decision

Option 2.

- Migration 0008 grants `lanyard_api` `INSERT` on the version tables (`client_settings_versions`, `rule_sets`, `requirements`), `INSERT` and `DELETE` on `mcp_tool_grants`, and column-level `UPDATE` only where a current value moves (`clients.settings`, `settings_version`, `automation_enabled`; tool switches; MCP connection status and grant pins; `knowledge_documents.active`; audit-sample verdicts). It cannot update or delete a version row.
- Every write validates the body with the generated Zod schemas (the same contracts the workers load) plus the cross-field rules of `ClientSettings` and `RuleSet`, and answers a problem response naming the field on failure.
- Settings and rules are saved as a new version with an effective time; `cases.settings_version` and `rule_set_version` are fixed when a case starts.
- `audit()` runs in the same transaction as each change.
- Policy activation and MCP discovery need a worker (the Qdrant write key, the MCP client); they go over request and reply (ADR-0040), and the API writes the audit entry once the worker answers.

## Consequences

- **Good:** immediate feedback; one place validates admin input; history is append-only by grant, not by convention.
- **Bad:** the API role is larger than in Phase 2; the grants list is a security boundary and is reviewed with every migration. Validation rules exist in Pydantic and Zod (generated from one source, so they cannot drift silently: `make gen-check`).

## Confirmation

`apps/api/src/people.int.test.ts` (a new rule set version, validated and audited; the automation switch as a new settings version; removing an assignment hides a client's cases; MCP pins; tool switches), `services/workflow/tests/test_review_flows.py::test_a_rules_change_does_not_change_a_running_cases_rule_set`, and the grants in migration 0008 (no `UPDATE` or `DELETE` on a version table).

## Links

- `docs/architecture.md` §18, §19, §20
- SPEC-20 (R20-1, R20-2); ADR-0040
