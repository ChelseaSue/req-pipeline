"""返回 to a 新建 page finds what was filled in (user request 2026-12-31, lesson 176)."""
import inspect

from orchestrator import web_design, web_integrate, web_keep, web_pages, web_verify

CFG = {"repo": "D:/w/fw", "target_branch": "dev"}


def opened(keeper, **data):
    k = keeper.open("", "/verify/new/ut?")
    assert k.take("fw", CFG) is None                          # a page opened for the first time is empty
    k.hold(**data)
    return k


def test_going_back_gives_what_was_filled_in_and_a_new_page_nothing():
    keeper = web_keep.Keeper()
    st = {"title": ""}
    k = opened(keeper, st=st)
    st["title"] = "诊断"                                        # changed after hold(): kept as well
    back = keeper.open(k.id, "/verify/new/ut?")
    assert back is k and back.restored and back.project == "fw"
    old = back.take("fw", CFG)
    assert old == {"st": {"title": "诊断"}} and not back.changed
    st["title"] = "late"                                      # the page that was left, still finishing its scan
    assert old["st"]["title"] == "诊断"
    assert keeper.open("", "/verify/new/ut?").take("fw", CFG) is None                 # from the side bar
    assert keeper.open(k.id, "/verify/new/it?").take("fw", CFG) is None               # the id of another page
    assert keeper.open("gone after a restart", "/verify/new/ut?").take("fw", CFG) is None


def test_another_project_or_a_submitted_task_starts_empty():
    keeper = web_keep.Keeper()
    k = opened(keeper, st={"title": "a"})
    new = {**CFG, "module_roots": ["src"]}
    assert keeper.open(k.id, "/verify/new/ut?").take("fw", new) == {"st": {"title": "a"}} and k.changed    # scan again
    k.hold(st={"title": "a"})
    assert keeper.open(k.id, "/verify/new/ut?").take("fw", {**new, "repo": "D:/w/other"}) is None
    k.hold(st={"title": "a"})
    assert keeper.open(k.id, "/verify/new/ut?").take("other", {**new, "repo": "D:/w/other"}) is None
    k.done()
    again = keeper.open(k.id, "/verify/new/ut?")
    assert again.id != k.id and again.take("other", CFG) is None


def test_a_task_changed_meanwhile_is_read_again():
    keeper = web_keep.Keeper()
    k = keeper.open("", "/design/new/sad?edit=1&from=DS-001", {"title": "x"})
    k.take("fw", CFG)
    k.hold(st={})
    assert keeper.open(k.id, "/design/new/sad?edit=1&from=DS-001", {"title": "x"}) is k
    assert keeper.open(k.id, "/design/new/sad?edit=1&from=DS-001", {"title": "y"}) is not k


def test_the_oldest_pages_go_first(monkeypatch):
    keeper = web_keep.Keeper()
    first = opened(keeper, st={})
    for _ in range(web_keep.MAX_PAGES):
        opened(keeper, st={})
    assert len(keeper.pages) == web_keep.MAX_PAGES and first.id not in keeper.pages
    monkeypatch.setattr(web_keep, "MAX_BYTES", 10)
    big = opened(keeper, files=[("a.bin", b"x" * 11)])
    last = keeper.open("", "/new?")
    assert big.id not in keeper.pages and last.id in keeper.pages


def test_all_new_task_pages_keep_and_forget():
    """开发 has two forms on one page; each page keeps what it holds and drops it once the task is submitted."""
    for mod, forms in ((web_pages, 2), (web_design, 1), (web_verify, 1), (web_integrate, 1)):
        src = inspect.getsource(mod)
        assert src.count("filled.hold(") == forms and src.count("filled.done()") >= forms, mod.__name__
        assert "filled.take(" in src, mod.__name__
