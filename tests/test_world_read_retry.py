"""A passing outage on the two read calls a build depends on (`view`, tool inventory) is retried, and never becomes a silent gap."""
import threading
import time

import pytest

from harness.core import Core
from harness.world import Refused, Transient, Unavailable
from tests.test_discovery_adaptive import DEnv, two_question_model
from tests.test_pipeline_core import completes, env_with

RELEASED = {"state": "released", "reason": "", "release": {"commit": "f" * 40, "repo_url": "https://github.com/bot/p"}}


def raising(env, tool, *errors):
    """The next calls of `tool` raise these errors, then the fake world answers as usual. Returns the list of attempts."""
    real, left, seen = env.fw.transport, list(errors), []

    def transport(token, name, args):
        if name == tool:
            seen.append(name)
            if left:
                raise left.pop(0)
        return real(token, name, args)
    env.fw.transport = transport
    return seen


def waits(env):
    env.waited = []
    env.core.read_sleep = env.waited.append


def interview(tmp_path, *errors):
    env = DEnv(tmp_path, two_question_model())
    waits(env)
    env.fw.people = [{"id": "tomas", "name": "T"}]
    return env, raising(env, "view", *errors)


@pytest.mark.parametrize("error", [Unavailable("503 service unavailable"), Transient("TimeoutError: "), Transient("ConnectError: reset"),
                                   Transient("HTTPStatusError: Bad Gateway (HTTP 502)"), Refused("upstream gateway timeout (504)")])
def test_a_passing_failure_of_view_is_retried_and_the_interview_runs(tmp_path, error):
    env, seen = interview(tmp_path, error)
    env.order("o1", "run1"); env.wait("o1", "live")
    assert len(seen) == 2 and len(env.fw.effects_of("ask_person")) == 1
    assert env.store.diags("discovery.result")[0]["status"] == "complete"


def test_view_that_stays_unavailable_fails_the_order_and_a_restart_resumes_it(tmp_path):
    env, seen = interview(tmp_path, *[Unavailable("503 service unavailable")] * 3)
    env.order("o1", "run1"); st = env.wait("o1", "failed")
    assert env.waited == [2, 4]
    assert len(seen) == 3 and "view" in st["note"] and "503" in st["note"] and st["stage"] == "world_unavailable"
    assert not env.fw.effects_of("ask_person") and not env.fw.effects_of("mark_build_complete") and not env.store.diags("discovery.result")
    env.core = Core(env.cfg, env.store, env.core.product, world_factory=env._factory, commit_fn=lambda: "abc1234", model=env.core.model)
    env.wait("o1", "live")
    assert len(env.fw.effects_of("ask_person")) == 1 and len(env.fw.effects_of("mark_build_complete")) == 1


@pytest.mark.parametrize("error", [Refused("forbidden: not allowed"), Transient("HTTPStatusError: Unauthorized (HTTP 401)"), Refused("run_ended: the run has ended")])
def test_a_permanent_refusal_is_not_retried_and_is_reported_as_said(tmp_path, error):
    env, seen = interview(tmp_path, *[error] * 3)
    env.order("o1", "run1"); st = env.wait("o1", "failed")
    assert len(seen) == 1 and str(error)[:20] in st["note"] and st["stage"] == "build"
    assert not env.fw.effects_of("ask_person") and env.store.diags("world.read_failed")[0]["will_retry"] is False


def built(tmp_path, *errors):
    env = env_with(tmp_path, RELEASED)
    waits(env)
    return env, raising(env, "__list_tools__", *errors)


@pytest.mark.parametrize("error", [Unavailable("503 service unavailable"), Transient("TimeoutError: ")])
def test_a_passing_failure_of_the_tool_inventory_is_retried(tmp_path, error):
    env, seen = built(tmp_path, error)
    env.order("o1", "run1"); env.wait("o1", "live")
    assert len(seen) == 2 and "ledger_charge" in env.stub.specs[0]["brief"] and len(completes(env)) == 1


def test_a_missing_tool_inventory_stops_the_build_and_resume_repeats_no_interview(tmp_path):
    env = env_with(tmp_path, RELEASED)
    waits(env)
    env.core.cfg.discovery, env.core.model = True, two_question_model()
    env.fw.people = [{"id": "tomas", "name": "T"}]
    seen = raising(env, "__list_tools__", *[Unavailable("503 service unavailable")] * 3)
    env.order("o1", "run1"); st = env.wait("o1", "failed")
    calls = len(env.core.model.prompts)
    assert len(seen) == 3 and "tool" in st["note"] and env.stub.specs == [] and not completes(env)
    core = Core(env.cfg, env.store, env.core.product, world_factory=env._factory, commit_fn=lambda: "abc1234", pipeline=env.stub,
                model=env.core.model)
    env.core = core
    env.wait("o1", "live")
    assert len(env.fw.effects_of("ask_person")) == 1 and len(core.model.prompts) == calls
    assert len(env.stub.specs) == 1 and len(completes(env)) == 1


def test_both_order_kinds_are_acknowledged_while_the_world_hangs(tmp_path):
    env = env_with(tmp_path, RELEASED)
    env.order("o1", "run1"); env.wait("o1", "live")
    hung = threading.Event()
    env.fw.transport = lambda *a: hung.wait(30) and {}
    began = time.time()
    env.order("o2", "run2")
    env.order("o3", "run1", kind="change", request_text="From now on, post every refund in #approvals too.", virtual_now="2026-01-05T09:02:30Z")
    assert time.time() - began < 1 and env.core.order_status("o3")["state"] != "failed"
    hung.set()
