# Contract fixtures

Synthetic examples only: every person, client, number and address here is fictional
("SPECIMEN – SYNTHETIC"). Email addresses use the reserved `example.test` domain.

- `<Model>/<name>.json` must validate as the contract model `<Model>`, in Python
  (`tests/test_contracts_fixtures.py`) and with the generated Zod schema
  (`packages/ts-common/src/contracts/fixtures.test.ts`).
- Together the fixtures must instantiate every exported model at least once, directly or nested.
  A new model needs an example here, or the coverage test fails.
- `invalid/<name>.json` holds `{model, error, rejected_by_zod, data}`: data that must be refused,
  the readable message Python must give, and whether Zod refuses it too (cross-field rules are
  checked in Python only).
