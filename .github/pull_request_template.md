## What changed

<!-- The spec and commit point, and what this pull request does. -->

## Why

<!-- The problem, the requirement, or the root cause it fixes (with the evidence). -->

## How it was tested

<!-- The tests added or changed, and the commands run with their results (`make check`, ...). -->

## Evaluation

<!-- For changes to prompts, the agent, tools, retrieval or the gate: the evaluation smoke result
CI posts on this pull request (wrong-Ready, missed legal problems, route accuracy), and anything
it shows that you expected. Otherwise: "not affected". -->

## Checklist

- [ ] `make check` passes
- [ ] Shapes come from `packages/contracts`; `make gen` run after any contract change
- [ ] New settings are in `.env.example` with safe dummy values; no secrets in files
- [ ] Synthetic data only, watermarked "SPECIMEN – SYNTHETIC"
- [ ] Personal data masked before any log line
- [ ] The spec's decisions log records any decision this change made
