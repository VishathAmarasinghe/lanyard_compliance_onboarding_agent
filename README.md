# Lanyard

Lanyard is an onboarding compliance agent for staffing agencies. It reads the documents a placed candidate emails in, checks them against each client's rules, and gets every placement ready for day one. Uncertain cases always go to a person.

> **Status:** under construction. Built spec by spec; see the build order in [`docs/specs/README.md`](docs/specs/README.md).

## Documents

| Document | What it covers |
| --- | --- |
| [Product requirements](docs/product/prd.md) | The scenario, users, requirements and edge cases |
| [Build scope](docs/product/build-scope.md) | What is built in 72 hours, and what is cut first |
| [Architecture](docs/architecture.md) | How Lanyard works and why |
| [Specs](docs/specs/README.md) | The 28 build specs, gates and rules |

## Running it locally

Needs Docker, Python 3.12 with uv, and Node 22 with pnpm. `make help` lists every target.

```sh
make setup                 # Python and Node dependencies, git hooks
make up                    # the whole stack: stores, ClamAV, API, scan, workflow, ingestion, web
make migrate && make seed  # schema, checkpoint tables and the demo records
make ingest-demo           # index data/policies and the entity lists (needs a real OPENAI_API_KEY)
make send-email FILE=path/to/document.pdf FROM=priya.nair@example.test
```

The web app is at <http://localhost:3000> and the API's OpenAPI page at
<http://localhost:4000/v1/docs>. `make check` runs lint, types and unit tests;
`make test-integration`, `make test-stack` and `make test-e2e` run the tests that need Docker
or the running stack.

The full setup guide, the demo and evaluation results are added to this README in SPEC-27.

All people, clients and documents in this repository are fictional and synthetic.

## Licence

[MIT](LICENSE)
