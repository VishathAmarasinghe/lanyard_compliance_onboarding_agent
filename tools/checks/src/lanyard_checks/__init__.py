"""Code checks for extracted documents (SPEC-11, architecture section 11, PRD D15 and D16).

These checks prove values were read, not guessed: the model never decides them. Every check
returns a `CheckResult` from `packages/contracts` with a stable `check_id` that reasons cite.

| Module | Checks |
| --- | --- |
| `mrz` | `mrz_check_digits`, `mrz_matches_visual` (TD3 passports, TD1 cards and BRPs) |
| `nic` | `nic_birth_date` (old and new formats, encoded birth date and sex) |
| `dates` | `document_not_expired`, `issue_age`, `date_order`, `birth_date_plausible`, |
|         | `date_unambiguous` |
| `formats` | `nic_format`, `passport_number_format`, `share_code_format`, `email_format`, |
|           | `phone_format` |
| `names` | `name_match` (order, initials, middle names, spelling) |
| `consistency` | `date_of_birth_consistent`, `start_date_consistent`, `names_consistent` |
| `image_quality` | `image_quality` and the confidence cap it implies |
| `security` | `security` (instruction-like and hidden text) |
"""

from lanyard_checks.consistency import (
    check_birth_dates,
    check_names_consistent,
    check_pay,
    check_same_value,
    check_sites,
    check_start_dates,
)
from lanyard_checks.dates import (
    DateParseError,
    ParsedDate,
    check_ambiguous,
    check_birth_date,
    check_date_order,
    check_issue_age,
    check_issue_date,
    check_not_expired,
    parse_date,
)
from lanyard_checks.formats import (
    check_email,
    check_nic_format,
    check_passport_number,
    check_phone,
    check_share_code,
    normalise_share_code,
)
from lanyard_checks.image_quality import ImageAssessment, assess, check_image_quality
from lanyard_checks.mrz import (
    MrzData,
    MrzFormatError,
    check_mrz,
    compare_with_visual,
    format_td1,
    format_td3,
    parse_mrz,
)
from lanyard_checks.names import NameMatch, check_name_match, compare_names, name_tokens
from lanyard_checks.nic import NicCheck, NicError, NicInfo, check_nic, decode_nic, encode_nic
from lanyard_checks.results import ConsistencyResult, SourcedValue, check_id
from lanyard_checks.security import (
    SecurityFinding,
    SecurityScan,
    TextSpan,
    instruction_matches,
    scan_text,
)

__all__ = [
    "ConsistencyResult",
    "DateParseError",
    "ImageAssessment",
    "MrzData",
    "MrzFormatError",
    "NameMatch",
    "NicCheck",
    "NicError",
    "NicInfo",
    "ParsedDate",
    "SecurityFinding",
    "SecurityScan",
    "SourcedValue",
    "TextSpan",
    "assess",
    "check_ambiguous",
    "check_birth_date",
    "check_birth_dates",
    "check_date_order",
    "check_email",
    "check_id",
    "check_image_quality",
    "check_issue_age",
    "check_issue_date",
    "check_mrz",
    "check_name_match",
    "check_names_consistent",
    "check_nic",
    "check_nic_format",
    "check_not_expired",
    "check_passport_number",
    "check_pay",
    "check_phone",
    "check_same_value",
    "check_share_code",
    "check_sites",
    "check_start_dates",
    "compare_names",
    "compare_with_visual",
    "decode_nic",
    "encode_nic",
    "format_td1",
    "format_td3",
    "instruction_matches",
    "name_tokens",
    "normalise_share_code",
    "parse_date",
    "parse_mrz",
    "scan_text",
]
