"""The retention run deletes the original files of deleted policy versions (migration 0015)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from lanyard_workflow.retention.job import RetentionJob
from pipeline_kit import configure_clients
from review_kit import execute
from workflow_testkit import TENANT, scalar

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration


class FlakyStore:
    """Deletes every key except the ones it was told to fail on."""

    def __init__(self, failing: set[str]) -> None:
        self.failing = failing
        self.deleted: list[tuple[str, str]] = []

    async def delete(self, bucket: str, key: str) -> None:
        if key in self.failing:
            raise OSError("the store did not answer")
        self.deleted.append((bucket, key))


def queue(env: Env, *keys: str) -> None:
    for key in keys:
        execute(
            env,
            "INSERT INTO knowledge_file_purges (tenant_id, clean_key) VALUES (:t, :k)",
            t=TENANT,
            k=key,
        )


async def test_queued_policy_files_are_deleted_and_a_failure_is_retried(env: Env) -> None:
    configure_clients(env.admin)
    queue(env, "talentbridge/policies/a.pdf", "talentbridge/policies/b.md")
    now = datetime.now(UTC)

    dry = await RetentionJob(env.db, store=FlakyStore(set())).run(TENANT, now=now, dry_run=True)
    assert sorted(dry.policy_files) == ["talentbridge/policies/a.pdf", "talentbridge/policies/b.md"]
    assert scalar(env.admin, "SELECT count(*) FROM knowledge_file_purges") == 2

    flaky = FlakyStore({"talentbridge/policies/b.md"})
    report = await RetentionJob(env.db, store=flaky).run(TENANT, now=now)
    assert report.policy_files == ["talentbridge/policies/a.pdf"]
    assert flaky.deleted == [("clean", "talentbridge/policies/a.pdf")]
    assert scalar(env.admin, "SELECT clean_key FROM knowledge_file_purges") == (
        "talentbridge/policies/b.md"
    )

    healthy = FlakyStore(set())
    again = await RetentionJob(env.db, store=healthy).run(TENANT, now=now)
    assert again.policy_files == ["talentbridge/policies/b.md"]
    assert scalar(env.admin, "SELECT count(*) FROM knowledge_file_purges") == 0
    # Nothing queued: the next run never opens the store.
    assert (await RetentionJob(env.db, store=None).run(TENANT, now=now)).policy_files == []
