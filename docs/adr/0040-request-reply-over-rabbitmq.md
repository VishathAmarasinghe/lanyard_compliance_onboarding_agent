# ADR-0040 · Request and reply over RabbitMQ for the few reads a worker must answer at once

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-28 | Vishath | — |

## Context and problem

Three questions need a worker's answer while a person waits: the admin test search (only the ingestion worker holds the Qdrant write key and runs the full search with the reranker, R20-4), switching a policy version on or off (the live Qdrant payload, R20-3), and MCP tool discovery (only the action runner holds MCP credentials, R20-6). The read-only Lanyard MCP server's policy lookup (SPEC-19 R19-5) is the same search. Architecture §7 keeps workers off HTTP: nothing calls a worker directly, and workers have no listening ports.

## Decision drivers

- No new network paths into workers; the broker is already the only way in.
- A person gets an answer or a clear timeout within seconds.
- A question is never redone: no retries, no dead letters, no work left behind.
- Only the API may change state through these queues.

## Considered options

1. HTTP endpoints on the ingestion worker and the action runner.
2. Request and reply on RabbitMQ: `rpc.*` queues, direct reply-to, a correlation ID, a short expiration.
3. Write a request row and poll the database for the answer.

## Decision

Option 2.

- Queues `rpc.knowledge` (ingestion worker: `search`, `activate`) and `rpc.mcp.discover` (action runner) are classic, short-TTL queues in the generated definitions, with no retry or dead-letter queues.
- The caller publishes to the `lanyard` exchange with the queue name as routing key, `reply_to: amq.rabbitmq.reply-to`, a correlation ID, the tenant in `x-tenant-id` and an expiration equal to its timeout (10 s by default, `API_RPC_TIMEOUT_MS`), then waits. An expired request is dropped by the broker.
- `py_common.messaging.rpc.RpcServer` answers once and acknowledges whatever happens; failures answer `{"error", "detail"}` with `x-rpc-status: error`, never personal data. `RpcClient` is the Python caller (the MCP server); `apps/api/src/rpc/client.ts` is the API's.
- The API sets the message `user_id` to its broker user; RabbitMQ refuses a `user_id` that is not the connection's own, so `current_sender()` is trustworthy. The ingestion worker answers `activate` only for `lanyard_api`.
- Broker users: `lanyard_api` publishes on `lanyard` and reads direct reply-to only; `lanyard_mcp` also has a topic permission limiting its publishes to the `rpc.knowledge` routing key.

## Consequences

- **Good:** no worker ports; a worker that is down gives a fast 503 or 504, never a hung page; the same search code answers the admin, the agent and the MCP server.
- **Bad:** one more messaging pattern to understand; a slow search near the timeout can answer after the caller gave up (the answer is dropped, which is harmless for reads; `activate` is idempotent).

## Confirmation

`packages/py-common/tests/test_common_rpc_integration.py` (an answer with the sender's name, a timeout, a forged sender refused by the broker), `services/ingestion/tests/test_ingestion_rpc.py` (`activate` refused without the API's sender), `services/workflow/tests/test_mcp.py` (discovery over the queue), `apps/api/src/people.int.test.ts` (test search and discovery through a fake RPC).

## Links

- `docs/architecture.md` §7, §12, §17, §19
- SPEC-13 R13-4, SPEC-19, SPEC-20 (R20-3, R20-4, R20-6); ADR-0039, ADR-0041
