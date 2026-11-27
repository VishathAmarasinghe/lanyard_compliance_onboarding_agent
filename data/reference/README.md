# Reference data

Synthetic or public reference lists the agent's code tools read (scope A5, SPEC-12 R12-2). SPECIMEN – SYNTHETIC: bank names and branch codes are fictional; universities are listed by public name only, and the unrecognised ones are fictional.

| File | Schema | Read by |
| --- | --- | --- |
| `universities.yaml` | `lanyard_contracts.knowledge.UniversityList` | `entities__institutions` (SPEC-12), `check_university` (SPEC-14), by exact or alternative-name match |
| `lk-bank-branches.csv` | `bank,branch,code` | The rehearsed backup tool (bank branch lookup) |
