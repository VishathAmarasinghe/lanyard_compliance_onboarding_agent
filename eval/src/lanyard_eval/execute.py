"""Run one case once through the stack: fixture, email, follow, read back.

Never raises for a case-level failure: a timeout or a refused request becomes an observation
with `error` set, which the evaluators score as a failed case. Only a broken configuration
(no webhook secret, the stack down) stops the whole run.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from py_common.masking import mask

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators.leakage import markers_for_others
from lanyard_eval.fixtures import create_fixture
from lanyard_eval.materials import case_files
from lanyard_eval.observation import CaseObservation
from lanyard_eval.observe import (
    CaseTimeoutError,
    read_batch,
    read_observation,
    wait_for_batch,
    wait_for_case,
    wait_until_stable,
)
from lanyard_eval.stack import OutboundFile, Stack, StackError, build_email

log = logging.getLogger(__name__)


def case_key(case_id: str, iteration: int, variant: str = "on") -> str:
    return f"{case_id}#{iteration}" + ("" if variant == "on" else f"@{variant}")


async def run_case(
    stack: Stack,
    case: CaseSpec,
    *,
    run_tag: str,
    iteration: int,
    variant: str = "on",
    extra_files: list[OutboundFile] | None = None,
) -> CaseObservation:
    base = CaseObservation(
        case_key=case_key(case.id, iteration, variant),
        dataset_case=case.id,
        iteration=iteration,
        variant=variant,
        client=case.client,
        other_client_texts=markers_for_others(case.client),
    )
    try:
        fixture = await create_fixture(
            stack, case, run_tag=run_tag, iteration=iteration, variant=variant
        )
        files = case_files(case, run_tag=f"{run_tag}{variant[0]}{iteration}")
        files += extra_files or []
        raw, _message_id = build_email(
            sender=fixture.sender,
            recipient=stack.settings.mailbox,
            subject=case.email.subject,
            body=case.email.body,
            files=files,
        )
        sent_at = datetime.now(UTC)
        accepted = await stack.send_email(raw)
        if accepted.email_id is None:
            return base.model_copy(update={"error": f"webhook status {accepted.status}"})
        base = base.model_copy(update={"email_id": accepted.email_id})
        case_id, upload_id = await wait_for_case(stack, accepted.email_id, roster=case.roster)
        if case.roster:
            await wait_for_batch(stack, upload_id)
            rows = await read_batch(stack, upload_id)
            return base.model_copy(
                update={"batch_rows": rows, "final_route": "batch", "client": "orbit"}
            )
        if case_id is None:
            return base.model_copy(update={"error": "the email did not become a case"})
        await wait_until_stable(stack, case_id)
        return await read_observation(stack, case_id, base=base, sent_at=sent_at)
    except CaseTimeoutError as error:
        log.warning("case %s timed out: %s", base.case_key, error)
        return base.model_copy(update={"timed_out": True, "error": str(error)})
    except (StackError, OSError, KeyError, ValueError) as error:
        log.warning("case %s failed: %s", base.case_key, mask(str(error)))
        return base.model_copy(update={"error": mask(f"{type(error).__name__}: {error}")})


__all__ = ["case_key", "run_case"]
