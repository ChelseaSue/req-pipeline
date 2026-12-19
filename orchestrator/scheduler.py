"""One processing slot for every board (user rule 2026-12-18): development items (machine.Workflow) and design tasks
(design.DesignFlow) take turns, only one agent works at a time.

Each tick: reviews that are due are approved first (they hold nothing); then the item holding the slot goes on; when
the slot is free, the next item of either queue starts: items coming back into the queue before items that never
started, then the earlier one."""
from __future__ import annotations

from typing import Any


class Scheduler:
    def __init__(self, wf: Any, designs: Any):
        self.wf, self.designs = wf, designs
        wf.others = designs.active
        designs.others = wf.active

    @property
    def store(self) -> Any:                  # cmd_run reports what waits for a person
        return self.wf.store

    def tick(self) -> str | None:
        what = self.wf.tick_reviews()
        if what:
            return what
        if self.wf.active():
            return self.wf.tick()
        if self.designs.active():
            return self.designs.tick()
        dev, des = self.wf.next_queued(), self.designs.next_queued()
        if dev is None and des is None:
            return None
        if des is None or (dev is not None and self._key(self.wf.queue_key(dev)) <= self._key(self.designs.queue_key(des))):
            return self.wf.start(dev)
        return self.designs.start(des)

    @staticmethod
    def _key(k: tuple) -> tuple:
        return k[0], k[1]                    # (returning first, queued / created time): comparable across boards

    def next_auto_approve_s(self) -> float | None:
        return self.wf.next_auto_approve_s()


def queue_order(reqs: list[dict[str, Any]], tasks: list[dict[str, Any]]) -> list[str]:
    """The IDs of every queued development item and design task, in the order Scheduler.tick starts them (for the
    排队第 N 位 of the shared 任务列表): (returning first, time) across the boards, a development item first on a tie,
    each board's own order within."""
    from orchestrator.design import DesignFlow
    from orchestrator.machine import QUEUED, Workflow
    keyed = [((Workflow._queue_rank(r), r.get("created_at", "")), 0, (r.get("created_at", ""), r.get("seq", 0)), r["id"])
             for r in reqs if r["status"] == QUEUED]
    keyed += [((k := DesignFlow.queue_key(t))[0:2], 1, k[2:], t["id"]) for t in tasks if t["status"] == "queued"]
    return [x[3] for x in sorted(keyed, key=lambda x: (x[0], x[1], x[2]))]


def link(wf: Any, designs: Any) -> None:
    """Share the slot without a loop (the web backend acts on one board at a time)."""
    wf.others = designs.active
    designs.others = wf.active
