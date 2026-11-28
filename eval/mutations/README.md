# Mutations: breaking a gate rule on purpose

SPEC-23 acceptance: "Breaking one gate rule on purpose makes the run fail." A mutation is a patch applied to a throwaway copy of the repository and built into a separate workflow image for that run (SPEC-23 decisions log, 2026-11-28). The production gate has no switch for it, and this repository's files are never patched.

```bash
make up migrate seed ingest-demo     # the stack, with real model keys
make eval-mutation                   # exit 0 when the evaluation caught the mutant
```

| Patch | What it breaks | Why the run must fail |
| --- | --- | --- |
| `gate-skip-coordinator-checks.patch` | Treats every coordinator step (the UK right-to-work check, Northbank's degree verification) as done, and drops the "never Ready without a recorded right-to-work check" rule | `RTW_CHECK_NOT_RECORDED` is a legal problem the dataset expects on every UK case: missed legal problems must be 0, and the Northbank routes fall below the baseline |

`run.sh` copies the working tree, applies the patch, builds `lanyard/workflow:eval-mutant`, restarts the workflow services on it (`compose.mutant.yml`), runs the protected cases once (`MUTATION_CASES`, default `clean-07 clean-08 act1-northbank`), and always restores the normal image. It does not write `eval/reports/latest.md`.

To add a mutation, write the patch against the current gate (`diff -u` of a copy, paths `a/...` and `b/...`), add a row here, and run it.
