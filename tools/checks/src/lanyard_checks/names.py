"""Name matching that allows normal variation and flags real differences (PRD D15, R11-4).

Normal variation, which passes with a note:

- order: passports print the surname first ("NAIR PRIYA SURESH" is "Priya Suresh Nair");
- initials: "Priya S. Nair", and Sri Lankan initials such as "K. M. Perera" or "H.M.K. Perera";
- a middle name present on one document only ("Kasun Perera" and "Kasun Madushanka Perera");
- a small spelling difference in one name ("Madushanka" and "Madushankha"), via RapidFuzz.

A full name on one side with no counterpart on the other ("Priya Nair" and "Priya Menon") is a
real difference and fails. A match resting on a single shared name ("Perera" and "Kasun Perera")
is too weak to prove anything and is inconclusive.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from lanyard_contracts.documents import CheckOutcome, CheckResult
from rapidfuzz import fuzz

from lanyard_checks.results import result

_FUZZY_MIN = 88.0
_TITLES = frozenset({"mr", "mrs", "ms", "miss", "dr", "prof", "rev", "sir", "madam"})


def normalise_name(name: str) -> str:
    """Lower case, accents removed, punctuation turned into spaces, single spaces."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = re.sub(r"[^\w\s.]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def name_tokens(name: str) -> list[str]:
    """Tokens of a name; initials become one-letter tokens ("H.M.K." -> h, m, k)."""
    tokens: list[str] = []
    for word in normalise_name(name).split(" "):
        if not word:
            continue
        parts = [p for p in word.split(".") if p]
        if len(parts) > 1 and all(len(p) == 1 for p in parts):
            tokens.extend(parts)  # "h.m.k" -> h m k
            continue
        for part in parts:
            if part.isdigit() or part in _TITLES:
                continue
            tokens.append(part)
    return tokens


@dataclass(frozen=True)
class NameMatch:
    """The outcome of comparing two names, with what variation was allowed."""

    outcome: CheckOutcome
    score: float
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def matched(self) -> bool:
        return self.outcome is CheckOutcome.PASS

    def describe(self) -> str:
        return "; ".join(self.notes)


@dataclass
class _Pairing:
    exact: int = 0
    fuzzy: list[tuple[str, str]] = field(default_factory=list)
    initials: list[tuple[str, str]] = field(default_factory=list)
    unmatched_short: list[str] = field(default_factory=list)
    extra_long: list[str] = field(default_factory=list)


def _pair(short: list[str], long: list[str]) -> _Pairing:
    """Match each token of the shorter name to a distinct token of the longer one."""
    pairing = _Pairing()
    remaining = list(long)
    full_short = [t for t in short if len(t) > 1]
    initials_short = [t for t in short if len(t) == 1]
    for token in full_short:
        if token in remaining:
            remaining.remove(token)
            pairing.exact += 1
    for token in [t for t in full_short if t not in long]:
        candidates = [(fuzz.ratio(token, other), other) for other in remaining if len(other) > 1]
        best = max(candidates, default=(0.0, ""))
        initial = next((o for o in remaining if len(o) == 1 and token.startswith(o)), None)
        if best[0] >= _FUZZY_MIN:
            remaining.remove(best[1])
            pairing.fuzzy.append((token, best[1]))
        elif initial is not None:  # a full name here, its initial on the other document
            remaining.remove(initial)
            pairing.initials.append((initial, token))
        else:
            pairing.unmatched_short.append(token)
    for initial in initials_short:
        match = next((o for o in remaining if o.startswith(initial)), None)
        if match is None:
            pairing.unmatched_short.append(initial)
        else:
            remaining.remove(match)
            if len(match) > 1:
                pairing.initials.append((initial, match))
            else:
                pairing.exact += 1  # initial against the same initial
    pairing.extra_long = remaining
    return pairing


def _order_changed(a: list[str], b: list[str]) -> bool:
    common = [t for t in a if t in b and len(t) > 1]
    return common != [t for t in b if t in common]


def compare_names(a: str, b: str) -> NameMatch:
    """Compare two names as written on two documents."""
    ta, tb = name_tokens(a), name_tokens(b)
    score = float(fuzz.token_set_ratio(" ".join(ta), " ".join(tb)))
    if not ta or not tb:
        return NameMatch(CheckOutcome.INCONCLUSIVE, score, ("A name is empty.",))
    # The side with fewer full names is matched into the other one.
    full_a = sum(1 for t in ta if len(t) > 1)
    full_b = sum(1 for t in tb if len(t) > 1)
    short, long = (ta, tb) if (full_a, len(ta)) <= (full_b, len(tb)) else (tb, ta)
    pairing = _pair(short, long)
    extra_full = [t for t in pairing.extra_long if len(t) > 1]
    unmatched_full = [t for t in pairing.unmatched_short if len(t) > 1]
    unmatched_initials = [t for t in pairing.unmatched_short if len(t) == 1]
    # A full name with no counterpart is a real difference. So is an initial when the other
    # document still has an unmatched name it contradicts ("K. Perera" and "Nimal Perera").
    if unmatched_full or (unmatched_initials and extra_full):
        return NameMatch(
            CheckOutcome.FAIL,
            score,
            (f"No counterpart for: {', '.join(pairing.unmatched_short)}.",),
        )
    notes: list[str] = []
    if _order_changed(ta, tb):
        notes.append("Name order differs (surname first on one document).")
    for initial, full in pairing.initials:
        notes.append(f"Initial {initial.upper()} read as {full.title()}.")
    for token, other in pairing.fuzzy:
        notes.append(f"Spelling differs: {token.title()} and {other.title()}.")
    if unmatched_initials:
        notes.append(
            "Initial "
            + ", ".join(t.upper() for t in unmatched_initials)
            + " is on one document only (a middle name the other leaves out)."
        )
    if extra_full:
        notes.append(
            "Present on one document only: " + ", ".join(t.title() for t in extra_full) + "."
        )
    strong = pairing.exact + len(pairing.fuzzy)
    if strong == 0 or (strong == 1 and not pairing.initials and len(short) == 1):
        notes.append("Only one name is shared, which is too weak to confirm a match.")
        return NameMatch(CheckOutcome.INCONCLUSIVE, score, tuple(notes))
    if strong == 1 and not pairing.initials and extra_full:
        notes.append("Only one name is shared, which is too weak to confirm a match.")
        return NameMatch(CheckOutcome.INCONCLUSIVE, score, tuple(notes))
    return NameMatch(CheckOutcome.PASS, score, tuple(notes or ["Names are identical."]))


def check_name_match(
    a: str, b: str, *, subject: str, labels: tuple[str, str] = ("first", "second")
) -> CheckResult:
    """`name_match`: the same person's name on two documents; the note says what varied."""
    match = compare_names(a, b)
    detail = f"{labels[0]} vs {labels[1]}: {match.describe()}"
    return result("name_match", subject, match.outcome, detail)
