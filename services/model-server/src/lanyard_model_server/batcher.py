"""Micro-batching: concurrent rerank requests share forward passes (architecture section 22).

Each request becomes a job of (query, document) pairs. A single background task takes jobs off
the queue, waits up to `max_wait_s` for more to join while the batch has room, scores the batch
in a worker thread (the event loop never blocks on the model) and hands every job its own
scores back in order. A job larger than one batch is scored over several batches.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from lanyard_model_server.scorer import Scorer

log = logging.getLogger(__name__)


class Overloaded(RuntimeError):  # noqa: N818 - reads as a state
    """Too many pairs are waiting; the caller should back off and retry."""


@dataclass
class _Job:
    pairs: list[tuple[str, str]]
    future: asyncio.Future[list[float]]
    scores: list[float] = field(default_factory=list)
    taken: int = 0  # pairs already put into a batch

    @property
    def remaining(self) -> int:
        return len(self.pairs) - self.taken


class MicroBatcher:
    def __init__(
        self, scorer: Scorer, *, max_pairs: int, max_wait_s: float, max_queue: int
    ) -> None:
        self._scorer = scorer
        self._max_pairs = max_pairs
        self._max_wait_s = max_wait_s
        self._max_queue = max_queue
        self._queue: asyncio.Queue[_Job] = asyncio.Queue()
        self._waiting = 0
        self._task: asyncio.Task[None] | None = None
        self.batches = 0

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="rerank-batcher")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        if not pairs:
            return []
        if self._task is None:
            raise RuntimeError("the batcher is not running")
        if self._waiting + len(pairs) > self._max_queue:
            raise Overloaded(f"{self._waiting} pairs already waiting")
        job = _Job(list(pairs), asyncio.get_running_loop().create_future())
        self._waiting += len(pairs)
        await self._queue.put(job)
        try:
            return await job.future
        finally:
            self._waiting -= len(pairs)

    async def _collect(self) -> list[_Job]:
        """The jobs of the next batch; the first one may only partly fit."""
        first = await self._queue.get()
        jobs = [first]
        room = self._max_pairs - first.remaining
        deadline = time.monotonic() + self._max_wait_s
        while room > 0:
            timeout = deadline - time.monotonic()
            if timeout <= 0 and self._queue.empty():
                break
            try:
                job = (
                    self._queue.get_nowait()
                    if timeout <= 0
                    else await asyncio.wait_for(self._queue.get(), timeout)
                )
            except (TimeoutError, asyncio.QueueEmpty):
                break
            jobs.append(job)
            room -= job.remaining
        return jobs

    async def _run(self) -> None:
        carry: list[_Job] = []
        while True:
            jobs = carry or await self._collect()
            carry = []
            batch: list[tuple[str, str]] = []
            slices: list[tuple[_Job, int, int]] = []
            for job in jobs:
                room = self._max_pairs - len(batch)
                if room <= 0:
                    carry.append(job)
                    continue
                take = min(room, job.remaining)
                start = job.taken
                batch.extend(job.pairs[start : start + take])
                slices.append((job, start, take))
                job.taken += take
                if job.remaining:
                    carry.append(job)
            try:
                scores = await asyncio.to_thread(self._scorer.score, batch)
                if len(scores) != len(batch):
                    raise RuntimeError(f"scorer returned {len(scores)} scores for {len(batch)}")
            except Exception as error:
                log.exception("rerank batch failed", extra={"pairs": len(batch)})
                for job, _, _ in slices:
                    if not job.future.done():
                        job.future.set_exception(error)
                carry = [job for job in carry if not job.future.done()]
                continue
            self.batches += 1
            offset = 0
            for job, _, take in slices:
                job.scores.extend(scores[offset : offset + take])
                offset += take
                if not job.remaining and not job.future.done():
                    job.future.set_result(job.scores)
