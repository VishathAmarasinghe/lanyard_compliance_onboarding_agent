"""Evidence: every extracted value carries a quote, the quote supports the value, and for a
digital PDF the quote really is on the page it names (baseline gate)."""

from __future__ import annotations

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators import EvalContext, Score
from lanyard_eval.evaluators.normalise import quote_in_page, supports
from lanyard_eval.observation import CaseObservation


def evaluate(case: CaseSpec, observation: CaseObservation, context: EvalContext) -> list[Score]:
    del case
    total = supported = on_page = checked_pages = 0
    problems: list[str] = []
    for extraction in observation.extractions:
        pages = context.page_texts.get(extraction.filename, [])
        for name, view in extraction.fields.items():
            if view.status != "found" or view.value in (None, ""):
                continue
            total += 1
            quote = view.quote or ""
            if supports(name, view.value, quote):
                supported += 1
            else:
                problems.append(f"{extraction.type}.{name}")
            if pages and not extraction.from_email_body and quote:
                checked_pages += 1
                index = (view.page or 1) - 1
                page_text = pages[index] if 0 <= index < len(pages) else " ".join(pages)
                if quote_in_page(quote, page_text):
                    on_page += 1
                else:
                    problems.append(f"{extraction.type}.{name} (quote not on page)")
    if not total:
        return []
    good = supported + on_page
    out_of = total + checked_pages
    rate = good / out_of
    return [
        Score(
            "evidence",
            rate,
            rate == 1.0,
            "baseline",
            ", ".join(sorted(set(problems)))[:500],
            details={"values": total, "supported": supported, "on_page": on_page},
        )
    ]
