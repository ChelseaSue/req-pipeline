"""Design and verification tasks and the remote (user request 2026-12-24): before a task starts, the local branch catches
up with the remote one (others' pushes are read); after the commit it is pushed, a failed push is tried again with
重新推送. 新建项目 lists the remote's branches too: choosing one makes the local branch that follows it."""
from pathlib import Path

import pytest

from orchestrator import gitops
from orchestrator.design import ActionError
from orchestrator.web import Backend
from tests.test_branch_projects import NO_HARA, git, sad_task, two_branches
from tests.test_design import run_all
from tests.test_gitops import write


def remote_of(tmp_path: Path, r: Path) -> Path:
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(r, "remote", "add", "origin", str(bare))
    git(r, "push", "-q", "origin", "develop", "feature")
    return bare


def colleague_pushes(tmp_path: Path, bare: Path, branch: str, rel: str, text: str) -> str:
    other = tmp_path / f"other-{branch.replace('/', '-')}"
    if not other.exists():
        git(tmp_path, "clone", "-q", str(bare), str(other))
        git(other, "config", "user.name", "o"); git(other, "config", "user.email", "o@example.invalid")
    git(other, "checkout", "-q", "-B", branch, f"origin/{branch}") if git(other, "ls-remote", "--heads", "origin", branch) \
        else git(other, "checkout", "-q", "-b", branch)
    write(other / rel, text)
    git(other, "add", "-A"); git(other, "commit", "-qm", f"colleague {rel}"); git(other, "push", "-q", "origin", branch)
    return git(other, "rev-parse", "HEAD")


def test_a_design_task_starts_from_the_remotes_latest_and_pushes_its_commit(tmp_path):
    r, h, cfg, store, flow = two_branches(tmp_path)
    bare = remote_of(tmp_path, r)
    theirs = colleague_pushes(tmp_path, bare, "develop", "docs/SRS.md", "# SRS from a colleague\n")
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], NO_HARA)
    flow.tick()                                                                   # started: caught up first
    started = store.load(t["id"])
    assert started["work"]["base"] == theirs and "开始前已把本地 develop 快进到 origin/develop" in started["work"]["sync"]
    run_all(flow, push=True)
    t = store.load(t["id"])
    assert t["status"] == "done" and not t["push_pending"]
    pub = t["results"]["published"]
    assert pub["pushed"] == "origin/develop" and git(bare, "rev-parse", "develop") == git(r, "rev-parse", "develop")
    assert "（假）" in git(bare, "show", "develop:docs/SAD.md")
    done = t["history"][-1]["note"]
    assert "已推送到 origin" in done and "开始前已把本地 develop 快进到 origin/develop" in done


def test_a_push_that_fails_is_tried_again_and_others_pushes_meanwhile_are_merged_first(tmp_path):
    def runner(agent, spec, prompt, **kw):
        git(r, "remote", "set-url", "origin", str(tmp_path / "gone.git"))           # the connection is lost meanwhile
        return fake(agent, spec, prompt, **kw)
    from orchestrator.fake import fake_design_runner as fake
    r, h, cfg, store, flow = two_branches(tmp_path, runner)
    bare = remote_of(tmp_path, r)
    t = sad_task(store, cfg, "fw-feature")
    flow.confirm(t["id"], NO_HARA)
    run_all(flow, push=True)
    t = store.load(t["id"])
    assert t["status"] == "done" and t["push_pending"] and t["results"]["published"]["push_error"]
    assert "没有推送到 origin" in t["history"][-1]["note"]
    h.config.write_text("projects: {}\n", encoding="utf-8")                        # the page reads the registered ones
    b = Backend(h)
    assert any(a["id"] == t["id"] and a["label"] == "未推送" for a in b.attention())
    # back online; a colleague pushed to feature meanwhile (another file): merged in, then pushed
    git(r, "remote", "set-url", "origin", str(bare))
    colleague_pushes(tmp_path, bare, "feature", "README.md", "readme\n")
    assert flow.repush(t["id"]) == "已推送到 origin/feature"
    t = store.load(t["id"])
    assert not t["push_pending"] and git(bare, "rev-parse", "feature") == git(r, "rev-parse", "feature")
    assert git(bare, "show", "feature:README.md") == "readme" and "（假）" in git(bare, "show", "feature:docs/SAD.md")
    assert any("分叉" in n for n in t["results"]["published"]["sync"])


def test_without_a_remote_nothing_is_pushed(tmp_path):
    r, h, cfg, store, flow = two_branches(tmp_path)
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], NO_HARA)
    run_all(flow, push=True)
    t = store.load(t["id"])
    assert t["status"] == "done" and not t.get("push_pending") and "pushed" not in t["results"]["published"]
    assert "推送" not in t["history"][-1]["note"]


def test_an_acceptance_interrupted_while_pushing_can_be_given_again_and_pushes_the_commit(tmp_path, monkeypatch):
    """User request 2026-12-30: with a repository 验收通过 pushes. The workbench closed during the push: the commit is on
    the local branch, the task still waits; accepted again it is pushed and closed, not refused, not left unpushed."""
    r, h, cfg, store, flow = two_branches(tmp_path)
    bare = remote_of(tmp_path, r)
    git(r, "checkout", "-q", "develop"); write(r / "notes.txt", "mine\n")
    git(r, "add", "-A"); git(r, "commit", "-qm", "my own commit"); git(r, "checkout", "-q", "main")
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], NO_HARA)
    run_all(flow, accept=False)

    def closed(*a, **k):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(gitops, "push", closed)
        with pytest.raises(KeyboardInterrupt):
            flow.accept(t["id"], push=True)
    t, tip = store.load(t["id"]), git(r, "rev-parse", "develop")
    assert t["status"] == "review" and Path(t["work"]["worktree"]).is_dir()
    assert t["id"] in git(r, "log", "-1", "--format=%s", "develop") and git(bare, "rev-parse", "develop") != tip
    flow.accept(t["id"], push=True)
    t = store.load(t["id"])
    assert t["status"] == "done" and t["results"]["published"]["pushed"] == "origin/develop"
    assert git(bare, "rev-parse", "develop") == git(r, "rev-parse", "develop") == tip              # one commit only
    note = t["history"][-1]["note"]
    assert "没有新提交，已推送到 origin" in note
    assert "原有的 1 个未推送提交" in note and "my own commit" in note                       # not the task's own


def test_without_a_project_acceptance_only_closes_the_task(tmp_path):
    r, h, cfg, store, flow = two_branches(tmp_path)
    remote_of(tmp_path, r)
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], NO_HARA)
    run_all(flow, accept=False)
    before = git(r, "rev-parse", "develop")
    t = store.load(t["id"])
    t["project"] = ""
    store.save(t)
    flow.accept(t["id"])
    t = store.load(t["id"])
    assert t["status"] == "done" and not t.get("push_pending") and "published" not in t["results"]
    assert git(r, "rev-parse", "develop") == before and "提交到" not in t["history"][-1]["note"]


def test_the_person_chooses_not_to_push_and_can_do_it_later(tmp_path):
    """User request 2026-12-30: nothing is pushed by itself any more. Not pushed is no failure: the task is closed, not
    marked 未推送, and its page still offers the push."""
    r, h, cfg, store, flow = two_branches(tmp_path)
    bare = remote_of(tmp_path, r)
    before = git(bare, "rev-parse", "develop")
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], NO_HARA)
    run_all(flow, accept=False)
    assert "按你的选择没有推送到 origin" in flow.accept(t["id"])
    t = store.load(t["id"])
    pub = t["results"]["published"]
    assert t["status"] == "done" and pub["commit"] == git(r, "rev-parse", "develop") and pub["push_declined"]
    assert not t.get("push_pending") and git(bare, "rev-parse", "develop") == before
    assert flow.repush(t["id"]) == "已推送到 origin/develop"
    t = store.load(t["id"])
    assert git(bare, "rev-parse", "develop") == pub["commit"] and "push_declined" not in t["results"]["published"]
    with pytest.raises(ActionError):
        flow.repush(t["id"])


def test_a_new_project_offers_the_remotes_branches_and_makes_the_local_one(tmp_path):
    r, h, cfg, store, flow = two_branches(tmp_path)
    h.config.write_text("projects: {}\n", encoding="utf-8")
    bare = remote_of(tmp_path, r)
    colleague_pushes(tmp_path, bare, "cust/x", "docs/SRS.md", "# SRS cust\n")
    b = Backend(h)
    pick = b.project_view(r.as_posix(), new=True)
    assert pick["branch_unset"] and pick["remote_name"] == "origin" and pick["remote_only"] == ["cust/x"]
    assert "cust/x" not in pick["branches"] and pick["taken"] == {"develop": "fw-develop", "feature": "fw-feature"}
    assert b.track_branch(r.as_posix(), "origin", "cust/x") == ""
    assert git(r, "rev-parse", "cust/x") == git(bare, "rev-parse", "cust/x")
    assert git(r, "rev-parse", "--abbrev-ref", "cust/x@{upstream}") == "origin/cust/x"
    view = b.project_view(r.as_posix(), "cust/x", new=True)
    assert view["target_branch"] == "cust/x" and view["name"] == "fw-cust-x" and view["docs"]["srs"]["value"] == ""
    # the loaded page's branch list marks the registered branches too, a project's own branch not
    assert view["taken"] == {"develop": "fw-develop", "feature": "fw-feature"}
    assert b.project_view(r.as_posix(), name="fw-develop")["taken"] == {"feature": "fw-feature"}
    assert "cust/x" not in b.project_view(r.as_posix(), new=True)["remote_only"]
    # offline: only the local branches, not what was fetched last time, and said so
    colleague_pushes(tmp_path, bare, "cust/y", "docs/SRS.md", "# SRS y\n")
    assert b.project_view(r.as_posix(), new=True)["remote_only"] == ["cust/y"]
    git(r, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    off = b.project_view(r.as_posix(), new=True)
    assert off["fetch_note"].startswith("没能读取远程 origin 的分支，下拉框里只列出本地分支") and off["remote_only"] == []
    assert "cust/y" not in off["branches"]
    assert gitops.has_remote(r, "origin")


def test_unit_test_deliverables_are_pushed_too(tmp_path):
    from orchestrator import verify as vz
    from orchestrator.config import Home
    from orchestrator.fake import FakeVerifyScripts, fake_verify_runner
    from tests.test_verify import project, ut_task
    root = project(tmp_path)
    git(root.parent, "init", "-q", "-b", "main", str(root))
    git(root, "config", "user.name", "t"); git(root, "config", "user.email", "t@t")
    git(root, "add", "-A"); git(root, "commit", "-q", "-m", "base")
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(root, "remote", "add", "origin", str(bare)); git(root, "push", "-q", "origin", "main")
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    cfg = {"agent_retry": 0, "agents": {"agent2": {"cli": "claude"}},
           "projects": {"fw": {"repo": root.as_posix(), "target_branch": "main", "worktree_root": (tmp_path / "wt").as_posix(),
                               "docs": {"swdd_dir": "aspice/swe.3"}}}}
    store = vz.VerifyStore(h)
    flow = vz.VerifyFlow(store, cfg, runner=fake_verify_runner, scripts=FakeVerifyScripts())
    t = ut_task(h, store, root)
    t["project"] = "fw"
    store.save(t)
    flow.submit(t["id"])
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done" and not t["push_pending"], t.get("fail_reason")
    assert t["results"]["published"]["pushed"] == "origin/main"
    assert git(bare, "rev-parse", "main") == git(root, "rev-parse", "main")
    assert git(bare, "cat-file", "-e", "main:aspice/swe.4/Diag/ut_spec.json") == ""
    assert "已推送到 origin" in t["history"][-1]["note"]
