"""What was filled in on a 新建 page, kept for 返回 (user request 2026-12-31).

Every opening of a page is built from nothing, so going to another page (去生成, 项目信息, a task) and back lost it. Now the
address of an opened 新建 page carries ?keep=<id>, and what is filled in stays here under that id: 返回, 前进 and a reload
ask for the same address and get it back; the side bar's links have no id and open an empty page. Kept in memory only:
until the task is submitted, the server restarts, or newer pages need the place.
"""
from __future__ import annotations

import copy
import json
import secrets
from collections import OrderedDict
from typing import Any

MAX_PAGES = 40
MAX_BYTES = 300 * 1024 * 1024                 # attachments of 新建任务


def _sig(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


class Kept:
    """One opened page."""

    def __init__(self, keeper: "Keeper", kid: str, page: str, stamp: str):
        self.keeper, self.id, self.page, self.stamp = keeper, kid, page, stamp
        self.restored = False                   # opened again: take() may give something back
        self.project, self.settings = "", ""
        self.changed = False                    # 项目信息 was changed since: scan again
        self.data: dict[str, Any] | None = None

    def take(self, project: str, settings: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """What was filled in, None when there is nothing or it belongs to another project or repository. A copy: a
        scan of the page that was left may still be writing into the old one."""
        settings = settings or {}
        old, before = self.data if self.restored else None, json.loads(self.settings or "{}")
        same = project == self.project and str(before.get("repo") or "") == str(settings.get("repo") or "")
        now = _sig(settings)
        self.changed = bool(old) and now != self.settings
        self.project, self.settings, self.data = project, now, None
        return copy.deepcopy(old) if old and same else None

    def hold(self, **data: Any) -> None:
        """The page's own objects: what it changes in them later is kept without another call."""
        self.data = data

    def done(self) -> None:
        """Submitted: 返回 opens an empty page."""
        self.keeper.pages.pop(self.id, None)

    def size(self) -> int:
        return sum(len(d) for _, d in (self.data or {}).get("files") or [])


class Keeper:
    def __init__(self) -> None:
        self.pages: OrderedDict[str, Kept] = OrderedDict()

    def open(self, kid: str, page: str, stamp: Any = None) -> Kept:
        """The kept page `kid`, or a new one. `page`: its address without the id; `stamp`: the task it changes or
        copies, as it is now: when that has changed since, what was filled in is out of date."""
        k = self.pages.get(kid)
        if k is not None and k.page == page and k.stamp == _sig(stamp):
            k.restored = True
            self.pages.move_to_end(kid)
            return k
        k = Kept(self, secrets.token_hex(8), page, _sig(stamp))
        self.pages[k.id] = k
        while len(self.pages) > 1 and (len(self.pages) > MAX_PAGES
                                       or sum(p.size() for p in self.pages.values()) > MAX_BYTES):
            self.pages.popitem(last=False)
        return k
