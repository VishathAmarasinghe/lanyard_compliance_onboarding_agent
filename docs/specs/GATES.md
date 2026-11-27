# Gates

A phase starts only when the gate above it passes. A missed gate triggers the cut lines below; the gate checks themselves are never cut.

| Gate | After | Check | Tag | Wall-clock hour |
| --- | --- | --- | --- | --- |
| A | Phase 0 | `make up` and `make check` pass; a message goes from outbox to queue to consumer exactly once, even when redelivered | `v0.1.0` | 4 |
| B | Phase 1 | The EICAR file is rejected; a clean PDF sent to the webhook appears as a case in the inbox | `v0.2.0` | 14 |
| C | Phase 2 | Act 1: Kasun's PDF reaches Ready for Lumio and Needs review for Northbank, with cited reasons | `v0.3.0` | 24 |
| D | Phase 3 | Acts 1 to 3 run end to end on a laptop, including review, approval and sign-off | `v0.4.0` | 33 |
| E | Phase 4 | CI fails on a planted wrong-Ready; one case shows as one trace in Langfuse and Tempo | `v0.5.0` | 40 |
| F | Phase 5 | Deployed on the VM; the smoke test passes; the video is recorded | `v1.0.0` | 50 |

**Time rule.** If Act 1 does not run end to end by hour 24 (Gate C), stop adding scope and cut from the top of the cut list.

## Gate checklists

Tick every line before tagging. Commands assume a fresh `make down -v && make up && make migrate && make seed`.

### Gate A · Foundation (`v0.1.0`)

- [ ] `make up` reports every infrastructure service healthy (SPEC-02).
- [ ] `make check` passes on the whole workspace (SPEC-00).
- [ ] `make migrate` builds the schema from empty; `make seed` twice leaves one copy of everything (SPEC-03).
- [ ] The SPEC-04 integration test shows an outbox row published, consumed once, and a redelivery doing nothing.
- [ ] `make gen-check` passes (SPEC-01).

### Gate B · Intake and scan (`v0.2.0`)

- [ ] `make send-email FILE=<generated EICAR>` ends with the file in quarantine, `scan.failed` (infected), nothing in `clean`.
- [ ] `make send-email FILE=data/samples/act1/kasun.pdf` produces a case visible in `/inbox` for the seeded coordinator, without a page reload.
- [ ] A redelivered webhook or message creates no second case.
- [ ] An email with no attachment creates or matches a case and leaves a drafted request (review addition G05; the draft may be a stub until SPEC-14).

### Gate C · Intelligence (`v0.3.0`)

- [ ] Kasun's PDF for Lumio reaches Ready with real models; database record written, sheet row and Slack message sent (faked locally).
- [ ] The same PDF for Northbank reaches Needs review; every reason cites a Northbank clause or a code check.
- [ ] Every extracted value in the case record has source, confidence and status.
- [ ] Gate rule tests pass with full branch coverage on the gate module.

### Gate D · People and flows (`v0.4.0`)

- [ ] Act 1 and the twist run end to end, including Northbank's client sign-off to Ready.
- [ ] Act 2 runs: photos read, names matched, BRP rule quoted, urgent, drafted email approved, reply with share code joins the case, right-to-work check recorded by the coordinator, client sign-off requested.
- [ ] Act 3 runs: 25 cases from one roster; duplicates merged; returning contractor linked; formula neutralised; flagged rows in review; batch approval of the drafted requests works; an Orbit Ready case creates one ticket through MCP.
- [ ] Bad-day inputs each end in the expected route: no attachment, corrupt file, password-protected file, unsupported format, ZIP, hidden instructions, EICAR quarantined.
- [ ] A coordinator assigned only to Lumio sees no Northbank case (review addition G03).

### Gate E · Quality (`v0.5.0`)

- [ ] `make eval` produces the report; wrong-Ready is 0 on `main`.
- [ ] A pull request with a planted wrong-Ready fails CI.
- [ ] One emailed case shows as one trace in Tempo, with agent steps in Langfuse; no NIC appears in exported spans.
- [ ] The retrieval on/off report shows the Act 1 decisions flipping.

### Gate F · Ship (`v1.0.0`)

- [ ] A release tag deployed to the VM after approval; `/readyz` green on every service.
- [ ] The deploy smoke test passes (one synthetic case from intake to a route).
- [ ] `check_public_holiday` added and shown changing a decision.
- [ ] README answers every judging criterion; video (6 to 8 minutes) recorded and linked.
- [ ] Submitted with at least 2 hours to spare.

## Cut lines

Cut from the top of this list until the plan fits again; never cut from the protected list.

**Cut in this order**

1. Load test with 200 placements (SPEC-23, Could)
2. Adding a fourth client live (SPEC-27, Could)
3. Hosted deployment (SPEC-25) — record the video locally instead
4. Lanyard as an MCP server (SPEC-19 review addition); the MCP client connection stays
5. Scheduled follow-ups (SPEC-18 timers); keep them as documented rules
6. Client sign-off by email link (SPEC-18); the coordinator records the client's approval instead
7. Northbank's email destination (SPEC-15); the result is recorded on the case only

**Never cut**

- The three acts running end to end from real emails
- Source, confidence and status on every extracted value
- Knowledge lookups and the same-documents, different-client run
- Review with corrections and approvals, and the case continuing afterwards
- Bad-file handling
- Virus scanning and the other file-security checks
- The live tool extension and the MCP client connection
- Evaluation with vs. without knowledge
- The client separation test
