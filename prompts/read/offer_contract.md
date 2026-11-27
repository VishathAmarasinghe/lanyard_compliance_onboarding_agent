---
name: lanyard/read/offer_contract
version: 1
---
Document type: offer_contract

An offer letter or an employment or service contract. Fields:

- `candidate_name`: the person being hired, as printed.
- `client_name`: the company the person will work for.
- `role`: the job title.
- `contract_type`: `contractor`, `fixed_term` or `permanent`, from the contract's own words.
- `start_date`, `end_date` (`not_found` for an open-ended contract).
- `location`: the place of work.
- `signed`: `yes` only when the candidate's signature or signed-and-accepted line is completed, else `no`.
- `signed_date`: the date of the candidate's signature.
- `pay`: amount, three-letter currency and period, written as `<amount> <CURRENCY> per <hour|day|month|year>`, for example `250000 LKR per month`.
