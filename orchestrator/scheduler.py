"""One processing slot for every board (user rule 2026-12-18): development items (machine.Workflow), design tasks
(design.DesignFlow), verification tasks (verify.VerifyFlow, 2026-12-19) and integration tasks (integrate.IntegrateFlow,
2026-12-21) take turns, only one agent works at a time.

Each tick: reviews that are due are approved first (they hold nothing); then the item holding the slot goes on; when
the slot is free, the next item of any queue starts: items coming back into the queue before items that never
started, then the earlier one.

A task paused at an account's limit (quota.py) goes back into its queue when the limit is over; until then nothing starts
that needs the same account first (2026-12-30)."""
from __future__ import annotations

from typing import Any

from orchestrator import quota


class Scheduler:
    def __init__(self, wf: Any, *boards: Any):
        self.wf, self.boards = wf, [b for b in boards if b is not None]
        link(wf, *self.boards)

    @property
    def designs(self) -> Any:                # the design board (the first one), for callers that ask for it by name
        return self.boards[0] if self.boards else None

    @property
    def store(self) -> Any:                  # cmd_run reports what waits for a person
        return self.wf.store

    def tick(self) -> str | None:
        what = self.wf.tick_reviews()
        for b in (self.wf, *self.boards):
            what = what or b.go_on_due()
        if what:
            return what
        if self.wf.active():
            return self.wf.tick()
        for b in self.boards:
            if b.active():
                return b.tick()
        reached = quota.limits(self._all())
        ready = {id(b): (lambda t, cfg=getattr(b, "cfg", None) or self._cfg(): not quota.held_by(t, cfg, reached))
                 for b in (self.wf, *self.boards)}
        best, key = None, None
        dev = self.wf.next_queued(ready[id(self.wf)])
        if dev is not None:
            best, key = (self.wf, dev), (self._key(self.wf.queue_key(dev)), 0)
        for i, b in enumerate(self.boards, 1):           # a tie goes to development, then design, verification, integration
            t = b.next_queued(ready[id(b)])
            if t is not None and (key is None or (self._key(b.queue_key(t)), i) < key):
                best, key = (b, t), (self._key(b.queue_key(t)), i)
        if best is None:
            return None
        return best[0].start(best[1])

    @staticmethod
    def _key(k: tuple) -> tuple:
        return k[0], k[1]                    # (returning first, queued / created time): comparable across boards

    def _all(self) -> list[dict[str, Any]]:
        return [t for b in (self.wf, *self.boards) for t in b.store.all()]

    def _cfg(self) -> dict[str, Any]:
        """The settings, for the development workflow, which holds none itself."""
        return next((c for b in self.boards if (c := getattr(b, "cfg", None))), None) \
            or getattr(getattr(self.wf, "ex", None), "cfg", None) or {}

    def next_auto_approve_s(self) -> float | None:
        """Seconds until something happens by itself: a review approved, or a task paused at an account's limit going on."""
        times = [s for s in (self.wf.next_auto_approve_s(), quota.next_resume_s(self._all())) if s is not None]
        return min(times) if times else None

    def waiting_for(self) -> str:
        """What the loop says while it waits for that."""
        s, review = quota.next_resume_s(self._all()), self.wf.next_auto_approve_s()
        if s is None or (review is not None and review <= s):
            return ""
        return f"agent 的用量用完了：约 {s / 60:.0f} 分钟后自动继续暂停的任务，期间继续等待"


def queue_order(reqs: list[dict[str, Any]], tasks: list[dict[str, Any]],
                verifies: list[dict[str, Any]] | None = None,
                integrations: list[dict[str, Any]] | None = None) -> list[str]:
    """The IDs of every queued development item, design task and verification task, in the order Scheduler.tick
    starts them (for the 排队第 N 位 of the shared 任务列表): (returning first, time) across the boards, development
    first on a tie, then design, then verification, each board's own order within."""
    from orchestrator.design import DesignFlow
    from orchestrator.machine import QUEUED, Workflow
    from orchestrator.integrate import IntegrateFlow
    from orchestrator.verify import VerifyFlow
    keyed = [((Workflow._queue_rank(r), r.get("created_at", "")), 0, (r.get("created_at", ""), r.get("seq", 0)), r["id"])
             for r in reqs if r["status"] == QUEUED]
    keyed += [((k := DesignFlow.queue_key(t))[0:2], 1, k[2:], t["id"]) for t in tasks if t["status"] == "queued"]
    keyed += [((k := VerifyFlow.queue_key(t))[0:2], 2, k[2:], t["id"]) for t in verifies or [] if t["status"] == "queued"]
    keyed += [((k := IntegrateFlow.queue_key(t))[0:2], 3, k[2:], t["id"]) for t in integrations or []
              if t["status"] == "queued"]
    return [x[3] for x in sorted(keyed, key=lambda x: (x[0], x[1], x[2]))]


def link(wf: Any, *boards: Any) -> None:
    """Share the slot: each board starts nothing while another one holds it."""
    everyone = [wf, *[b for b in boards if b is not None]]
    for me in everyone:
        rest = [o for o in everyone if o is not me]
        me.others = (lambda rest=rest: next((a for o in rest if (a := o.active())), None))
