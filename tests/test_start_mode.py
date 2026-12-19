"""HARNESS_START makes reusing a database a choice: "fresh" never opens an old one, "resume" continues only a run that is still open."""
import pytest

from harness.core import Core, start_blocker
from harness.world import Refused, Unavailable
from tests.test_discovery_adaptive import two_question_model
from tests.test_pipeline_core import completes, env_with
from tests.test_world_read_retry import RELEASED, raising


def interrupted(tmp_path, state="building", stage="pipeline"):
    """A finished first pass, then the order row put back as a killed process would have left it."""
    env = env_with(tmp_path, RELEASED)
    env.core.cfg.discovery, env.core.model = True, two_question_model()
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1"); env.wait("o1", "live")
    env.store.set_order_state("o1", state, stage=stage)
    return env


def blocker(env, mode="resume"):
    return start_blocker(mode, env.cfg.db_path, env._factory)


def test_a_fresh_start_takes_a_new_database_and_never_an_existing_one(tmp_path):
    new = tmp_path / "new.db"
    assert start_blocker("fresh", str(new)) is None and not new.exists()
    old = tmp_path / "old.db"
    old.write_bytes(b"earlier evidence")
    assert "exists" in start_blocker("fresh", str(old)) and old.read_bytes() == b"earlier evidence"


def test_resume_never_creates_a_database_and_an_unknown_mode_is_refused(tmp_path):
    missing = tmp_path / "missing.db"
    assert "does not exist" in start_blocker("resume", str(missing)) and not missing.exists()
    assert "HARNESS_START" in start_blocker("Resume", str(missing))


def test_an_interrupted_run_resumes_without_new_questions_model_calls_or_orders(tmp_path):
    env = interrupted(tmp_path)
    prompts = len(env.core.model.prompts)
    assert blocker(env) is None
    env.core = Core(env.cfg, env.store, env.core.product, world_factory=env._factory, commit_fn=lambda: "abc1234", pipeline=env.stub, model=env.core.model)
    env.wait("o1", "live")
    assert len(env.fw.effects_of("ask_person")) == 1 and len(env.core.model.prompts) == prompts
    env.order("o1", "run1")                                  # a redelivered order is the same order
    assert len(env.store.query("SELECT order_id FROM orders")) == 1 and len(env.stub.specs) == 2 and len(completes(env)) == 2


@pytest.mark.parametrize("state,stage", [("live", "live"), ("failed", "world_unavailable")])
def test_a_serving_run_and_one_stopped_by_an_outage_may_resume(tmp_path, state, stage):
    assert blocker(interrupted(tmp_path, state, stage)) is None


def test_a_run_that_failed_for_good_is_not_resumed(tmp_path):
    assert "no order" in blocker(interrupted(tmp_path, "failed", "build"))


@pytest.mark.parametrize("answer", ["refused", "view_says_ended", "flagged", "unreachable"])
def test_an_ended_or_unconfirmed_run_is_not_resumed(tmp_path, answer):
    env = interrupted(tmp_path)
    if answer == "refused":
        raising(env, "view", *[Refused('{"error":{"code":"run_ended"}}')] * 3)
    elif answer == "view_says_ended":
        env.fw.view_extra = {"run": {"ended": True}}
    elif answer == "flagged":
        env.store.kv_set("ended:run1", True)
    else:
        raising(env, "view", *[Unavailable("503")] * 3)
    env.core.cfg.retry_base_s = 0.01
    assert blocker(env)
    assert env.core.order_status("o1")["state"] == "building"        # nothing was changed


def test_one_outage_answer_does_not_block_a_resume(tmp_path):
    env = interrupted(tmp_path)
    seen = raising(env, "view", Unavailable("503"))
    assert blocker(env) is None and len(seen) == 2


def test_the_harness_exits_before_touching_anything_when_the_start_is_blocked(tmp_path, monkeypatch):
    from harness.__main__ import main
    db = tmp_path / "old.db"
    db.write_bytes(b"earlier evidence")
    monkeypatch.chdir(tmp_path)
    for k, v in (("TRANSPORT", "https"), ("HARNESS_PRODUCT", "null"), ("HARNESS_DB", str(db)), ("HARNESS_START", "fresh")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("PIPELINE", raising=False)
    with pytest.raises(SystemExit, match="exists"):
        main()
    assert db.read_bytes() == b"earlier evidence"
