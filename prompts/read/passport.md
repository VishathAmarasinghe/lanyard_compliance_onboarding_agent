---
name: lanyard/read/passport
version: 1
---
Document type: passport

A passport's data page. Fields:

- `surname`, `given_names`: as printed in the visual zone, in printed order.
- `nationality`, `issuing_country`: as printed (a country name or a three-letter code).
- `passport_number`: the document number.
- `date_of_birth`, `issue_date`, `expiry_date`.
- `sex`.
- `mrz_line_1`, `mrz_line_2`: the two machine-readable lines at the bottom, 44 characters each, every `<` kept. If a line is partly hidden, mark it `unreadable`; never complete it.
