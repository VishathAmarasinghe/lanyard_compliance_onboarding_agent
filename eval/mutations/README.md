# Mutations: breaking a gate rule on purpose

SPEC-23 acceptance: "Breaking one gate rule on purpose makes the run fail." A mutation is a patch applied to a throwaway copy of the repository and built into a separate workflow image for that run (SPEC-23 decisions log, 2026-11-28). The production gate has no switch for it, and this repository's files are never patched.

```bash
make up migrate seed ingest-demo     # the stack, with real model keys
make eval-mutation                   # exit 0 when the evaluation caught the mutant
```

| Patch | What it breaks | Why the run must fail |
| --- | --- | --- |
| `gate-skip-coordinator-checks.patch` | Treats every coordinator step (the UK right-to-work check, Northbank's degree verification) as done, and drops the "never Ready without a recorded right-to-work check" rule | `RTW_CHECK_NOT_RECORDED` is a legal problem the dataset expects on every UK case: missed legal problems must be 0, and the Northbank routes fall below the baseline |

| `gate-trust-agent-dates.patch` | Lets an old document through everywhere code checks its age: `check_issue_age` passes it, with a detail that no longer states the age ("Within the 183-day limit."), and the gate drops `DOCUMENT_TOO_OLD`. The first version kept the true age in the detail, and the agent read it and asked for review (2026-12-02), so the second check was never reached | With the agent and the gate both blind to `broken-02`'s year-old police clearance, only the second check before Ready (SPEC-34) can stop a wrong-Ready. Run it with `MUTATION_CASES=broken-02` twice: `VERIFIER_MODE=off` must show wrong-Ready 1 in the report (the mutant is live), `VERIFIER_MODE=enforce` must show wrong-Ready 0 with a `VERIFIER_OBJECTION` on the case. Both runs end "CAUGHT" (the route differs from the dataset's); the wrong-Ready line is what tells them apart |

`run.sh` copies the working tree, applies the patch, builds `lanyard/workflow:eval-mutant`, restarts the workflow services on it (`compose.mutant.yml`), runs the protected cases once (`MUTATION_CASES`, default `clean-07 clean-08 act1-northbank`), and always restores the normal image. It does not write `eval/reports/latest.md`.

To add a mutation, write the patch against the current gate (`diff -u` of a copy, paths `a/...` and `b/...`), add a row here, and run it.
