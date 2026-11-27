---
name: lanyard/read/share_code_result
version: 1
---
Document type: share_code_result

The result page of a UK online right-to-work check. Fields:

- `full_name`, `date_of_birth`.
- `share_code`: the code the check was made with.
- `work_permission`: the permission as printed, for example the sentence saying whether the person can work.
- `permission_expiry_date`: when the permission ends; `not_found` when the page says there is no limit.
- `checked_on`: the date of the check.
- `reference_number`: the check's reference.
