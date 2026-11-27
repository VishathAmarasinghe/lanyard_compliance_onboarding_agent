---
name: lanyard/read/police_clearance
version: 1
---
Document type: police_clearance

A police clearance certificate. Fields:

- `full_name`, `identity_number` (the NIC or passport number printed).
- `certificate_number`, `issue_date`.
- `result`: `no_record` when it states no criminal record was found, `record_found` when it lists a record.
