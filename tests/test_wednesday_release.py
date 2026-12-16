"""The Wednesday (interim) release: answer every delivery from the brief, nothing else on the critical path.

Assignment, interim page: "What sits behind the front door is your choice this week ... a model that answers each delivery directly from the
brief without building anything." The only world call the contract requires before the shift is mark_build_complete; the change order must
end in report_change_live. These tests pin the lifecycle, order-id handling, retry of the build report, and the served-commit rule.
"""
import subprocess
import time

import pytest

from harness.release import DirtyTree, served_commit, snapshot
from tests.fakes import FakeWorld
from tests.test_pipeline_interim import CHANGE, Env, REAL
from tests.test_relay import Rig as RelayRig  # noqa: F401  (fixture below)

NOT_REQUIRED = ("view", "ask_person", "policy_list", "policy_read", "practice_reset", "__list_tools__")


def world_tools(env):
    return [c[1] for c in env.fw.calls]


def change(env, oid="c1", run="run1", now="2025-12-14T10:00:00Z"):
    env.order(oid, run, kind="change", product_id="P-" + run, request_text=CHANGE, virtual_now=now)
    return env.wait(oid, "live")


# ---- the lifecycle -------------------------------------------------------------------------------------------------
def test_a_new_order_goes_live_on_mark_build_complete_alone(tmp_path):
    env = Env(tmp_path)
    states = []
    env.fw.on_factory = lambda tool, a: states.append((tool, env.core.order_status("o1")["state"]))
    st = env.live()
    assert st["state"] == "live" and st["release"] == "1.0.0"
    assert [t for t in world_tools(env) if t in NOT_REQUIRED] == []                    # no interview, no policy pages, no practice check
    assert world_tools(env) == ["mark_build_complete"]
    assert states == [("mark_build_complete", "deploying")]                            # reported while still deploying, then live
    rel = env.calls("mark_build_complete")[0][2]
    assert rel["order_id"] == "o1" and rel["release"]["commit_sha"] == "abc1234" and rel["release"]["version"] == "1.0.0"
    assert "webhook_url" not in rel["release"] and "endpoints" not in rel["release"]    # relay transport


def test_the_world_s_view_and_tool_listing_are_not_needed_to_go_live(tmp_path):
    fw = FakeWorld()
    fw.view_hook = lambda: (_ for _ in ()).throw(RuntimeError("view must not be called"))
    fw.fail["__list_tools__"] = ["refuse"] * 5
    fw.fail["ask_person"] = ["refuse"] * 5
    env = Env(tmp_path, fw=fw)
    assert env.live()["state"] == "live"


def test_the_mold_says_the_brief_is_the_only_source(tmp_path):
    env = Env(tmp_path)
    env.live()
    text = (tmp_path / "ev" / "mold" / "halden.md").read_text()
    assert "beyond the brief" in text and "Confirmed by discovery" in text


def test_the_change_order_is_scheduled_reported_and_strict_by_default(tmp_path):
    env = Env(tmp_path)
    env.live()
    st = change(env)
    assert st["state"] == "live" and st["release"] == "1.1.0"
    assert env.store.policy_params("2", "run1") == {"year": 2025}                     # approval boundary strict: nothing asked, nothing inferred
    assert not env.core.desk("run1").policy("2").approval_at_or_above
    tools = world_tools(env)
    assert tools == ["mark_build_complete", "report_change_live"] and "ask_person" not in tools
    rep = env.calls("report_change_live")[0][2]
    assert rep["order_id"] == "c1" and rep["commit_sha"] == "abc1234" and rep["version"] == "1.1.0"


def test_a_change_order_waits_for_the_original_release_and_is_reported_after_it(tmp_path):
    env = Env(tmp_path)
    env.fw.fail["mark_build_complete"] = ["503"] * 3
    env.order("o1", "run1")
    env.order("c1", "run1", kind="change", product_id="P-run1", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    env.wait("c1", "live", timeout=15)
    order = [c[1] for c in env.fw.calls if c[1] in ("mark_build_complete", "report_change_live")]
    assert order == ["mark_build_complete"] * 4 + ["report_change_live"]


# ---- the build report is retried ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["503", "drop"])
def test_transient_failures_of_mark_build_complete_are_retried_beyond_five_attempts(tmp_path, mode):
    env = Env(tmp_path)
    env.fw.fail["mark_build_complete"] = [mode] * 8
    env.order("o1", "run1")
    assert env.wait("o1", "live", timeout=15)["state"] == "live"
    assert len(env.calls("mark_build_complete")) == 9


def test_a_build_report_that_never_succeeds_fails_visibly_after_the_deadline(tmp_path):
    env = Env(tmp_path)
    env.cfg.build_deadline_s = 0.3
    env.fw.fail["mark_build_complete"] = ["503"] * 10_000
    env.order("o1", "run1")
    st = env.wait("o1", "failed")
    assert "Unavailable" in st["note"] and env.store.diags("pipeline.failed")


def test_a_refused_build_report_is_retried_a_fixed_small_number_of_times_then_fails_with_the_worlds_message(tmp_path):
    env = Env(tmp_path)
    env.fw.fail["mark_build_complete"] = ["refuse"] * 50
    env.order("o1", "run1")
    st = env.wait("o1", "failed")
    assert len(env.calls("mark_build_complete")) == 1 + env.cfg.build_refusal_retries           # not 50, not until the deadline
    assert st["note"].startswith("Refused: refused")                                           # the world's own message, class named
    tries = env.store.diags("build.retry")
    assert [t["attempt"] for t in tries] == [1, 2, 3, 4] and [t["will_retry"] for t in tries] == [True, True, True, False]
    assert all(t["class"] == "Refused" and t["retryable_until_deadline"] is False for t in tries)


def test_a_refusal_that_clears_within_the_limit_still_succeeds(tmp_path):
    env = Env(tmp_path)
    env.fw.fail["mark_build_complete"] = ["refuse"] * env.cfg.build_refusal_retries
    env.order("o1", "run1")
    assert env.wait("o1", "live")["state"] == "live"


def test_transient_retries_are_diagnosed_without_credentials(tmp_path):
    from harness.world import Unavailable
    env = Env(tmp_path)
    token = "tok_live_0123456789abcdef"
    seen = {"n": 0}

    class Once:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, n):
            return getattr(self.inner, n)

        def call(self, tool, args=None, **k):
            if tool == "mark_build_complete" and not seen["n"]:
                seen["n"] = 1
                raise Unavailable(f"503 for {token}")
            return self.inner.call(tool, args, **k)
    env.core.world_factory = lambda w: Once(env.fw.pair())
    env.order("o1", "run1", world=dict(REAL, factory_token=token))
    env.wait("o1", "live")
    d = env.store.diags("build.retry")
    assert len(d) == 1 and d[0]["class"] == "Unavailable" and d[0]["retryable_until_deadline"] is True and d[0]["will_retry"] is True
    assert token not in str(d) and "[redacted]" in d[0]["err"]


def test_the_failure_note_never_carries_a_credential(tmp_path):
    env = Env(tmp_path)
    token = "tok_live_0123456789abcdef"
    env.cfg.build_refusal_retries = 0
    env.fw._apply = lambda t, a: (_ for _ in ()).throw(__import__("harness.world", fromlist=["x"]).Refused(f"bad token {token}"))
    env.order("o1", "run1", world=dict(REAL, factory_token=token))
    st = env.wait("o1", "failed")
    assert token not in st["note"] and token not in str(env.store.diags("pipeline.failed")) and "[redacted]" in st["note"]


# ---- order ids ---------------------------------------------------------------------------------------------------------
def test_the_same_order_twice_in_the_same_run_is_one_order(tmp_path):
    env = Env(tmp_path)
    first = env.order("o1", "run1")
    again = env.order("o1", "run1")
    assert first == again and first["accepted"] is True
    env.wait("o1", "live")
    again = env.order("o1", "run1")
    assert again["accepted"] is True and len(env.calls("mark_build_complete")) == 1
    n = env.store.db.execute("SELECT count(*) FROM orders").fetchone()[0]
    assert n == 1 and not env.store.diags("order.id_reused")


def test_a_second_run_reusing_an_order_id_is_a_new_order_not_ignored(tmp_path):
    env = Env(tmp_path)
    env.live("halden-order-1", "run-A")
    assert len(env.calls("mark_build_complete")) == 1
    res = env.order("halden-order-1", "run-B")
    assert res["accepted"] is True
    env.wait("halden-order-1", "live")
    assert len(env.calls("mark_build_complete")) == 2                                  # the second run was really built and reported
    rows = {r["order_id"]: (r["run_id"], r["state"]) for r in env.store.db.execute("SELECT order_id, run_id, state FROM orders")}
    assert rows == {"halden-order-1@run-A": ("run-A", "live"), "halden-order-1": ("run-B", "live")}      # the earlier run is kept, not overwritten
    d = env.store.diags("order.id_reused")
    assert len(d) == 1 and d[0]["earlier_run"] == "run-A" and d[0]["new_run"] == "run-B"
    assert env.store.kv_get("active_run") == "run-B" and env.store.kv_get("serving:run-B") is True and env.store.kv_get("serving:run-A") is False


def test_a_reused_order_id_that_had_failed_still_starts_the_new_run(tmp_path):
    env = Env(tmp_path)
    env.cfg.build_deadline_s = 0.2
    env.fw.fail["mark_build_complete"] = ["503"] * 10_000
    env.order("halden-order-1", "run-A")
    env.wait("halden-order-1", "failed")
    env.fw.fail["mark_build_complete"] = []
    env.order("halden-order-1", "run-B")
    assert env.wait("halden-order-1", "live")["state"] == "live"
    assert env.store.get_order("halden-order-1@run-A")["state"] == "failed"


def test_a_change_order_id_reused_by_a_second_run_gets_its_own_schedule(tmp_path):
    env = Env(tmp_path)
    env.live("o1", "run-A")
    change(env, "c1", "run-A")
    env.live("o1", "run-B")
    change(env, "c1", "run-B", now="2025-12-14T11:00:00Z")
    assert env.store.policy_params("2", "run-A") == {"year": 2025} and env.store.policy_params("2", "run-B") == {"year": 2025}
    assert len(env.calls("report_change_live")) == 2
    rows = env.store.db.execute("SELECT order_id, run_id FROM policy_schedule ORDER BY id").fetchall()
    assert [(r["order_id"], r["run_id"]) for r in rows] == [("c1@run-A", "run-A"), ("c1", "run-B")]


def test_the_check_contract_s_repeated_synthetic_ids_stay_one_order(tmp_path):
    env = Env(tmp_path)
    syn = {"mcp_url": "synthetic://check", "factory_token": "F", "app_token": "A", "webhook_secret": "s"}
    for _ in range(2):
        env.order("check-order_id", "check-run_id", world=syn)
    assert env.store.db.execute("SELECT count(*) FROM orders").fetchone()[0] == 1 and env.fw.calls == []


# ---- a superseded pipeline thread must not touch the order that replaced it -------------------------------------------------
class Gated:
    """A world client whose mark_build_complete waits on `gate`, then either answers normally or fails like a 503."""

    def __init__(self, inner, gate, entered, fail=False):
        self.inner, self.gate, self.entered, self.fail = inner, gate, entered, fail

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def call(self, tool, args=None, **k):
        if tool == "mark_build_complete":
            self.entered.set()
            assert self.gate.wait(10), "test gate never opened"
            if self.fail:
                from harness.world import Unavailable
                raise Unavailable("503 after the run was over")
        return self.inner.call(tool, args, **k)


def gated_env(tmp_path, fail_a):
    import threading
    env = Env(tmp_path)
    ev = {n: (threading.Event(), threading.Event()) for n in ("A", "B")}               # (gate, entered)
    tok = {"tokA_0123456789": "A", "tokB_0123456789": "B"}
    env.core.world_factory = lambda w: Gated(env.fw.pair(), *ev[tok[w["factory_token"]]], fail=fail_a and tok[w["factory_token"]] == "A")
    env.cfg.build_deadline_s = 0.2
    world = lambda t: dict(REAL, factory_token=t)
    return env, ev, world


def row(env, order_id):
    r = env.store.db.execute("SELECT order_id, run_id, state, stage, note, release FROM orders WHERE order_id=?", (order_id,)).fetchone()
    return dict(r) if r else None


@pytest.mark.parametrize("old_pipeline_ends", ["success", "failure"])
def test_an_old_pipeline_that_finishes_late_cannot_write_to_the_order_that_replaced_it(tmp_path, old_pipeline_ends):
    env, ev, world = gated_env(tmp_path, fail_a=old_pipeline_ends == "failure")
    env.order("halden-order-1", "run-A", world=world("tokA_0123456789"))
    assert ev["A"][1].wait(5)                                                           # run A is inside its world call
    env.order("halden-order-1", "run-B", world=world("tokB_0123456789"))                 # Sim Hours reuses the id for a new run
    assert ev["B"][1].wait(5)                                                           # run B is inside its own call
    before = row(env, "halden-order-1")
    assert before["run_id"] == "run-B" and before["state"] == "deploying"
    ev["A"][0].set()                                                                    # the OLD thread now finishes (or fails)
    deadline = time.time() + 5
    while time.time() < deadline and not env.store.diags("pipeline.superseded"):
        time.sleep(0.02)
    assert env.store.diags("pipeline.superseded"), "the old thread never noticed it was superseded"
    assert row(env, "halden-order-1") == before                                         # B's row: untouched (not live, not failed)
    assert row(env, "halden-order-1@run-A")["state"] == "deploying"                      # and A's own row was not rewritten either
    assert not env.store.diags("pipeline.failed") and env.store.kv_get("serving:run-A") is False and env.store.kv_get("serving:run-B") is True
    ev["B"][0].set()                                                                    # B finishes on its own
    assert env.wait("halden-order-1", "live")["release"] == "1.0.0" and row(env, "halden-order-1")["run_id"] == "run-B"


def test_an_old_pipeline_that_is_superseded_before_its_world_call_makes_none_and_does_not_serve(tmp_path):
    import threading
    env = Env(tmp_path)
    gate, entered, first = threading.Event(), threading.Event(), {"n": 0}

    def commit():
        first["n"] += 1
        if first["n"] == 1:                                                              # run A, paused between its checks and its world call
            entered.set(); assert gate.wait(10)
        return "abc1234"
    env.core.commit_fn = commit
    env.order("halden-order-1", "run-A")
    assert entered.wait(5)
    env.order("halden-order-1", "run-B")
    env.wait("halden-order-1", "live")
    assert len(env.calls("mark_build_complete")) == 1                                    # run B's
    gate.set()
    deadline = time.time() + 5
    while time.time() < deadline and not env.store.diags("pipeline.superseded"):
        time.sleep(0.02)
    assert env.store.diags("pipeline.superseded")
    assert len(env.calls("mark_build_complete")) == 1 and env.store.kv_get("serving:run-A") is False   # no further world call, no serving
    assert row(env, "halden-order-1")["run_id"] == "run-B" and row(env, "halden-order-1")["state"] == "live"


def test_a_superseded_change_order_thread_stops_without_a_report(tmp_path):
    env = Env(tmp_path)
    env.live("o1", "run-A")
    env.order("c1", "run-A", kind="change", product_id="P-run-A", request_text=CHANGE, virtual_now="2025-12-14T10:00:00Z")
    env.wait("c1", "live")
    n = len(env.calls("report_change_live"))
    env.store.supersede_order("c1")                                                     # another run takes the id
    env.core._finish_change("c1", "run-A", "P-run-A", "2", "2025-12-14T10:00:00Z")      # the old thread's loop, run synchronously
    assert len(env.calls("report_change_live")) == n and env.store.diags("change.superseded")


def test_set_order_state_with_a_run_id_only_updates_that_runs_order(tmp_path):
    env = Env(tmp_path)
    env.store.create_order("o1", "run-A", "new_product", {})
    assert env.store.set_order_state("o1", "live", run_id="run-B") is False and row(env, "o1")["state"] == "queued"
    assert env.store.set_order_state("o1", "live", run_id="run-A") is True and row(env, "o1")["state"] == "live"


# ---- the served commit ---------------------------------------------------------------------------------------------------
def git(repo, *a):
    subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "harness").mkdir(parents=True)
    (r / "harness" / "a.py").write_text("x = 1\n")
    (r / "pyproject.toml").write_text("[project]\nname='x'\n")
    git(r, "init", "-q"); git(r, "config", "user.email", "t@t"); git(r, "config", "user.name", "t")
    git(r, "add", "."); git(r, "commit", "-qm", "one")
    return r


def served(repo, **kw):
    """served_commit for a temporary repository: the 'imported harness package' is the one inside that repository."""
    return served_commit(str(repo), module_file=str(repo / "harness" / "a.py"), **kw)


def head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def test_a_clean_checkout_reports_its_head(repo):
    assert served(repo)() == head(repo)
    assert snapshot(str(repo), str(repo / "harness" / "a.py"))["dirty"] == []


def test_a_modified_served_file_refuses_to_report_a_commit(repo):
    (repo / "harness" / "a.py").write_text("x = 2\n")
    with pytest.raises(DirtyTree, match="differs from commit"):
        served(repo)()
    assert served(repo, allow_dirty=True)() == head(repo)                  # explicit, per-process override


@pytest.mark.parametrize("path", ["harness/new_module.py", "pyproject.toml"])
def test_an_untracked_served_file_or_changed_metadata_counts_as_dirty(repo, path):
    (repo / path).write_text("y = 1\n")
    with pytest.raises(DirtyTree):
        served(repo)()


def test_files_that_do_not_change_a_delivery_do_not_count(repo):
    (repo / "data").mkdir(); (repo / "data" / "harness.db").write_text("x")
    (repo / "evidence").mkdir(); (repo / "evidence" / "n.md").write_text("x")
    (repo / "notes.txt").write_text("x")
    assert served(repo)() == head(repo)


def test_the_reported_commit_is_the_one_the_process_started_with(repo):
    commit = served(repo)                                                   # captured at start
    first = head(repo)
    (repo / "harness" / "a.py").write_text("x = 3\n"); git(repo, "commit", "-qam", "two")     # a checkout after the worker started
    assert head(repo) != first and commit() == first                                    # the running code is still the old one
    (repo / "harness" / "a.py").write_text("x = 4\n")
    assert commit() == first                                                            # and later edits do not change what was captured


def test_a_process_that_started_dirty_stays_refused_even_if_the_tree_is_cleaned_later(repo):
    (repo / "harness" / "a.py").write_text("x = 2\n")
    commit = served(repo)
    git(repo, "checkout", "--", "harness/a.py")
    with pytest.raises(DirtyTree):
        commit()


def test_a_directory_that_is_not_a_repository_reports_nothing(tmp_path):
    seen = []
    commit = served_commit(str(tmp_path), on_snapshot=seen.append)
    with pytest.raises(DirtyTree, match="cannot identify"):
        commit()
    assert "error" in seen[0]


def test_whether_a_remote_has_the_commit_is_recorded(repo):
    assert snapshot(str(repo), str(repo / "harness" / "a.py"))["pushed"] is False                                       # no remote branch contains it: recorded, not blocking


def test_a_dirty_worker_fails_the_build_loudly_and_never_reports_a_hash(tmp_path, repo):
    (repo / "harness" / "a.py").write_text("x = 2\n")
    env = Env(tmp_path)
    env.core.commit_fn = served(repo)
    env.order("o1", "run1")
    st = env.wait("o1", "failed")
    assert "differs from commit" in st["note"] and env.calls("mark_build_complete") == []


def test_a_checkout_that_is_not_the_imported_package_fails_visibly_even_when_clean(tmp_path, repo):
    """The identity check: REPO_DIR names a clean repository, but this process imported `harness` from somewhere else."""
    from harness.config import Config
    from harness.core import Core
    from harness.halden.product import HaldenProduct
    from harness.release import ServedCodeMismatch
    from harness.store import Store
    cfg = Config(db_path=str(tmp_path / "h.db"), evidence_dir=str(tmp_path / "ev"), repo_dir=str(repo))
    core = Core(cfg, Store(cfg.db_path), HaldenProduct())                               # the real harness package is NOT inside `repo`
    snap = core.s.diags("release.served_code")[0]
    assert snap["sha"] == head(repo) and snap["dirty"] == [] and "not inside the repository" in snap["mismatch"]
    with pytest.raises(ServedCodeMismatch, match="not inside the repository"):
        core.commit_fn()
    with pytest.raises(ServedCodeMismatch):
        served_commit(str(repo), allow_dirty=True)()                                      # ALLOW_DIRTY does not excuse a different package


def test_the_imported_package_inside_the_reported_repository_is_accepted():
    import harness, os
    top = subprocess.run(["git", "-C", os.path.dirname(harness.__file__), "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
    snap = snapshot(top)
    assert snap["mismatch"] is None and len(snap["sha"]) == 40


def test_a_mismatched_worker_fails_the_build_and_reports_no_hash(tmp_path, repo):
    env = Env(tmp_path)
    env.core.commit_fn = served_commit(str(repo))                                       # a clean repo, but not the imported package
    env.order("o1", "run1")
    st = env.wait("o1", "failed")
    assert "not inside the repository" in st["note"] and env.calls("mark_build_complete") == []


def test_the_same_commit_is_used_for_the_release_and_the_change_report(tmp_path, repo):
    env = Env(tmp_path)
    env.core.commit_fn = served(repo)
    env.live(); change(env)
    assert env.calls("mark_build_complete")[0][2]["release"]["commit_sha"] == env.calls("report_change_live")[0][2]["commit_sha"] == head(repo)


# ---- relay replies: observe, do not assume ------------------------------------------------------------------------------
@pytest.fixture
def relay_rig(tmp_path):
    return RelayRig(tmp_path)


def test_each_new_reply_and_ack_response_structure_is_recorded_once_and_handling_is_unchanged(relay_rig):
    rig = relay_rig
    answers = iter([{"status": "accepted"}, {"status": "accepted"}, {"status": "duplicate"}, {"status": "expired"}, {"weird": 1}])
    orig = rig.relay.call

    def call(tool, args):
        if tool == "endpoint_reply":
            orig(tool, args)
            return next(answers)
        return orig(tool, args)
    rig.relay.call = call
    for i in range(5):
        rig.runner.process_item(rig.call(f"m{i}", "describe"))
    shapes = [d for d in rig.store.diags("relay.response") if d["tool"] == "endpoint_reply"]
    assert [(d["keys"], d.get("status")) for d in shapes] == [({"status": "str"}, "accepted"), ({"status": "str"}, "duplicate"),
                                                              ({"status": "str"}, "expired"), ({"weird": "int"}, None)]
    assert any(d["tool"] == "endpoint_inbox_ack" for d in rig.store.diags("relay.response"))
    assert all(rig.row(f"m{i}")["state"] == "replied" for i in range(5))              # nothing was retried or re-sent on an unusual status
    assert len(rig.relay.replies) == 5


def test_an_echoed_customer_payload_is_never_recorded(relay_rig):
    rig = relay_rig
    secret_bits = ["jane.doe@example.com", "Order A-1001", "refund me please", "4111111111111111", "tok_live_abcdef0123456789"]
    echo = {"status": "accepted", "acked": True, "echo": {"output": {"customer_email": secret_bits[0], "text": secret_bits[2]}},
            "tickets": [{"order": secret_bits[1], "card": secret_bits[3]}], "bearer": secret_bits[4], "note": secret_bits[2]}
    orig = rig.relay.call
    rig.relay.call = lambda tool, args: (orig(tool, args), echo)[1] if tool in ("endpoint_reply", "endpoint_inbox_ack") else orig(tool, args)
    rig.runner.process_item(rig.call("m1", "describe"))
    logged = str([d for d in rig.store.diags("relay.response")])
    assert logged and all(b not in logged for b in secret_bits)
    d = next(d for d in rig.store.diags("relay.response") if d["tool"] == "endpoint_reply")
    assert d["keys"] == {"status": "str", "acked": "bool", "echo": "dict", "tickets": "list", "bearer": "str", "note": "str"}
    assert d["status"] == "accepted" and d["acked"] is True


def test_a_status_that_is_not_a_short_identifier_is_not_stored(relay_rig):
    rig = relay_rig
    orig = rig.relay.call
    rig.relay.call = lambda tool, args: (orig(tool, args), {"status": "Dear jane.doe@example.com, your refund", "acked": {"x": 1}})[1] \
        if tool == "endpoint_reply" else orig(tool, args)
    rig.runner.process_item(rig.call("m1", "describe"))
    d = next(d for d in rig.store.diags("relay.response") if d["tool"] == "endpoint_reply")
    assert d["status"] == "<str>" and "acked" not in d and "jane" not in str(d)
