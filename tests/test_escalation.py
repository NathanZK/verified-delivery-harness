"""Optional, bounded model escalation (route `implement.escalate`) and its spending tiers. Scripted agents and mocked HTTP only: no model,
no network, no quota."""
import json

import pytest

from harness import agent_api, pipeline as pl
from harness.agent import ADAPTERS, make_agent
from harness.agentbase import AgentError
from harness.router import RouteError, load_routes
from tests.pipeline_support import BUGGY, GOOD, ROUTES, TESTS, Rig, ScriptAgent

FAILING = {"temperature.py": GOOD, "test_temperature.py": "def test_x():\n    assert False\n"}
FIXED = {"temperature.py": GOOD, "test_temperature.py": TESTS}
ESC = {"agent": "fake", "model": "m-strong", "accepts": ["id-strong"], "tier": "free"}


class Raising(ScriptAgent):
    """Raises the given AgentError code on every run."""
    def __init__(self, code, **kw):
        super().__init__(**kw)
        self.code = code

    def run(self, prompt, workdir, title="", stop=None):
        self.prompts.append(prompt)
        raise AgentError(f"scripted {self.code}", code=self.code)


class PaidAgent(ScriptAgent):
    """A paid agent double: it can be bounded, and it spends through the budget it is given, as the API agent does."""
    spend = max_price = None

    def paid(self, model):
        return True

    def cost_bound(self, prompt, max_out):
        return 0.10

    def run(self, prompt, workdir, title="", stop=None):
        self.spend.reserve(0.10)
        rec = super().run(prompt, workdir, title, stop)
        rec["cost_usd"] = self.spend.settle(0.10, 0.04)
        return rec


def rig(tmp_path, monkeypatch, builder=None, esc=None, esc_route=ESC, files=FAILING, **cfg):
    routes = {**ROUTES, **({"implement.escalate": esc_route} if esc_route else {})}
    r = Rig(tmp_path, monkeypatch, routes=routes, builder_files=files, **cfg)
    if builder is not None:
        r.agents["implement"] = r.builder = builder
    r.esc = esc if esc is not None else ScriptAgent(model_id="id-strong", scripts=[FIXED])
    r.agents["implement.escalate"] = r.esc
    r.pipeline = r.make()
    return r


def implement_lines(r, out):
    return [l for l in r.ledger(out["run_id"]) if l.get("stage") in ("implement", "escalation") and not l.get("summary")]


# 1. no route: unchanged
def test_without_an_escalation_route_three_failed_rounds_fail_as_before(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch, builder_files=FAILING)
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "tests_failed" and len(r.builder.prompts) == 3
    assert [o for s, o in r.stages(out["run_id"]) if s in ("implement", "escalation")] == ["tests_failed"] * 3


def test_without_an_escalation_route_an_unusable_answer_still_ends_the_stage_at_once(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.agents["implement"] = r.builder = Raising("bad_answer")
    r.pipeline = r.make()
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "bad_answer" and len(r.builder.prompts) == 1


# 2 and 3. three task failures -> exactly one escalation, which then passes every normal gate
def test_three_failed_rounds_escalate_once_and_the_fix_goes_through_the_hidden_checks_and_release(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch)
    out = r.run()
    assert out["state"] == "released", out
    assert len(r.builder.prompts) == 3 and len(r.esc.prompts) == 1 and len(r.checker.prompts) == 1
    p = r.esc.prompts[0]
    assert "Another model could not complete this in 3 rounds" in p and "assert False" in p and "Build a temperature converter." in p
    assert "98.186" not in p and "cases" not in p                           # nothing of the hidden checks, which do not exist yet
    last = implement_lines(r, out)[-1]
    assert last["role"] == "implement.escalate" and last["outcome"] == "ok" and last["escalation"]["tier"] == "free"
    assert last["escalation"]["reason"] == "tests_failed" and last["escalation"]["model"] == "m-strong"
    assert {"checks_stored", "evaluate", "release"} <= {s for s, o in r.stages(out["run_id"])}


def test_repeated_unusable_answers_also_escalate(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, builder=Raising("bad_answer"))
    out = r.run()
    assert out["state"] == "released" and len(r.builder.prompts) == 3 and len(r.esc.prompts) == 1
    assert "could not be used" in r.builder.prompts[1]


# 4. a failed escalation stops the run
def test_a_failed_escalation_fails_the_run_after_exactly_one_attempt(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=ScriptAgent(model_id="id-strong", scripts=[FAILING]))
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "tests_failed" and len(r.esc.prompts) == 1 and not r.checker.prompts


# 5. provider failures never escalate
@pytest.mark.parametrize("code", ["provider_quota", "provider_auth", "provider_timeout", "provider_unavailable", "provider_invalid", "budget_calls"])
def test_a_provider_failure_is_reported_as_itself_and_never_escalates(tmp_path, monkeypatch, code):
    r = rig(tmp_path, monkeypatch, builder=Raising(code))
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == code and len(r.builder.prompts) == 1 and not r.esc.prompts


def test_a_provider_failure_during_the_escalation_is_reported_and_nothing_else_is_tried(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=Raising("provider_unavailable", model_id="id-strong"))
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "provider_unavailable" and len(r.esc.prompts) == 1


# 6. hidden-check failures never escalate
def test_a_hidden_check_failure_escalates_within_the_limit_and_resume_adds_no_call(tmp_path, monkeypatch):
    broken = {"temperature.py": BUGGY, "test_temperature.py": TESTS}
    r = rig(tmp_path, monkeypatch, files=broken, esc=ScriptAgent(model_id="id-strong", scripts=[broken]))
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and len(r.esc.prompts) == 1
    assert r.run(resume=True)["state"] == "failed" and len(r.esc.prompts) == 1 and len(r.checker.prompts) == 1


# 7. budgets prevent escalation
def test_an_exhausted_agent_run_budget_stops_before_the_escalation(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, budget_runs=5)                             # analyse, plan and three implement rounds use all of it
    out = r.run()
    assert out["state"] == "stopped" and out["reason"] == "budget_runs" and not r.esc.prompts


# 8. model substitution is still refused
def test_an_escalation_that_runs_on_another_model_is_refused(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=ScriptAgent(model_id="id-strong", models=["something-else"], scripts=[FIXED]))
    out = r.run()
    assert out["state"] == "refused" and out["reason"] == "model_substituted"


def test_the_escalation_model_may_not_be_the_checks_model(tmp_path, monkeypatch):
    with pytest.raises(RouteError, match="model_overlap_config"):
        load_routes({**ROUTES, "implement.escalate": {**ESC, "accepts": ["id-check"]}}, ["fake"])


# 9. the run limit holds
def test_a_limit_of_zero_disables_escalation_and_the_limit_is_capped_at_one(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, escalate_runs=0)
    assert r.run()["reason"] == "tests_failed" and not r.esc.prompts
    assert pl.PipelineConfig.from_env({"ESCALATE_MAX_RUNS": "5"}).escalate_runs == 2
    assert pl.PipelineConfig.from_env({}).escalate_runs == 1


def test_a_resumed_task_never_escalates_a_second_time(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=ScriptAgent(model_id="id-strong", scripts=[FAILING]))
    out = r.run()
    assert out["reason"] == "tests_failed" and len(r.esc.prompts) == 1
    again = r.run(resume=True)
    assert again["state"] == "failed" and len(r.esc.prompts) == 1
    assert any(l.get("refused") == "task_limit" for l in implement_lines(r, again))


# 10. Antigravity stays an ordinary route, and can be the escalation route
def test_antigravity_is_still_selectable_as_the_builder_and_as_a_free_escalation_route(tmp_path, monkeypatch):
    routes = {**ROUTES, "implement": {"agent": "antigravity", "model": "gemini-4-hydrogen-low", "accepts": ["gemini-4-hydrogen-low"]},
              "implement.escalate": {"agent": "antigravity", "model": "flash", "accepts": ["gemini-3.5-flash"], "tier": "free"}}
    rt = load_routes(routes, list(ADAPTERS) + ["fake"])
    assert rt.resolve("implement").agent == "antigravity" and rt.optional("implement.escalate").agent == "antigravity"
    r = Rig(tmp_path, monkeypatch)
    agy = make_agent("antigravity", "flash")
    assert r.pipeline._escalation_refused(_FakeRun(), rt.optional("implement.escalate"), agy, "tests_failed", {}) is None
    lowcost = load_routes({**routes, "implement.escalate": {**routes["implement.escalate"], "tier": "lowcost", "max_price": {"in": 1, "out": 1}}},
                          list(ADAPTERS) + ["fake"]).optional("implement.escalate")
    r.pipeline.cfg.allow_paid = True
    assert r.pipeline._escalation_refused(_FakeRun(), lowcost, agy, "tests_failed", {}) == "cost_unbounded"     # no way to bound its cost


class _FakeRun:
    def __init__(self, key="run-x"):
        self.kv, self.id, self.spec = {}, key, {"run_key": key}

    def get(self, k, d=None):
        return self.kv.get(k, d)

    def set(self, k, v):
        self.kv[k] = v


# ---- spending tiers --------------------------------------------------------------------------------------------------

def paid_route(tier="lowcost", price=True):
    return {"agent": "fake", "model": "m-strong", "accepts": ["id-strong"], "tier": tier, **({"max_price": {"in": 1.0, "out": 4.0}} if price else {})}


def test_paid_escalation_is_disabled_unless_explicitly_enabled(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route())
    out = r.run()
    assert out["reason"] == "tests_failed" and not r.esc.prompts
    assert implement_lines(r, out)[-1]["refused"] == "paid_disabled"


def test_premium_needs_its_own_flag(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route("premium"), allow_paid=True)
    out = r.run()
    assert not r.esc.prompts and implement_lines(r, out)[-1]["refused"] == "premium_disabled"


def test_a_free_tier_route_naming_a_paid_model_is_refused(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=ESC)
    out = r.run()
    assert not r.esc.prompts and implement_lines(r, out)[-1]["refused"] == "free_tier_model_is_paid"


def test_a_paid_route_without_max_price_cannot_be_bounded_and_is_refused(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route(price=False), allow_paid=True)
    out = r.run()
    assert not r.esc.prompts and implement_lines(r, out)[-1]["refused"] == "cost_unbounded"


def test_an_enabled_lowcost_escalation_spends_from_its_tier_and_records_it(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route(), allow_paid=True)
    out = r.run()
    assert out["state"] == "released" and len(r.esc.prompts) == 1
    line = [l for l in implement_lines(r, out) if l.get("role") == "implement.escalate"][0]
    e = line["escalation"]
    assert line["requested_agent"] == "fake" and line["requested_model"] == "m-strong"
    assert line["harness"] == "fake" and line["model"] == ["id-strong"]
    assert e["tier"] == "lowcost" and e["reason"] == "tests_failed"
    assert isinstance(e["reservation_id"], str) and e["reservation_id"].startswith("res-")
    assert e["reserved_usd"] == pytest.approx(0.10)
    assert e["cost_usd"] == 0.04 and e["budget_usd_before"] == 0.70 and e["remaining_usd"] == pytest.approx(0.66)
    assert r.store.kv_get(pl.Spend.KEY) == {"lowcost": pytest.approx(0.04)}
    ledger_rows = r.store.escalation_ledger_entries()
    claim_row = next(x for x in ledger_rows if x["event"] == "claim")
    assert claim_row["reason"] == "tests_failed" and claim_row["remaining_micro"] == 700_000
    res_row = next(x for x in ledger_rows if x["event"] == "reserve")
    assert res_row["reservation_id"] == e["reservation_id"] and res_row["remaining_micro"] == 600_000


def test_an_exhausted_tier_is_never_replaced_by_a_dearer_one(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route(), allow_paid=True, allow_premium=True)
    r.store.kv_set(pl.Spend.KEY, {"lowcost": 0.70})
    out = r.run()
    assert out["reason"] == "tests_failed" and not r.esc.prompts
    ref = implement_lines(r, out)[-1]
    assert ref["refused"] == "budget_usd_exhausted" and ref["tier"] == "lowcost"
    assert ref["requested_agent"] == "fake" and ref["requested_model"] == "m-strong"
    assert ref["reason"] == "tests_failed" and ref["remaining_usd"] == 0.0


def test_the_paid_ceiling_keeps_the_rest_of_the_account_out_of_reach(tmp_path):
    from harness.store import Store
    st = Store(str(tmp_path / "s.db"))
    st.kv_set(pl.Spend.KEY, {"premium": 0.30, "lowcost": 0.50})
    low = pl.Spend(st, "lowcost", 0.70, 1.00)
    assert low.remaining() == pytest.approx(0.20)
    with pytest.raises(AgentError) as e:
        low.reserve(0.25)                                                      # refused BEFORE the request
    assert e.value.code == "budget_usd" and low.remaining() == pytest.approx(0.20)
    with pytest.raises(ValueError, match="exceeds hard ceiling"):
        pl.Spend(st, "lowcost", 5.0, 0.9)                                      # raising tier cap is explicitly rejected
    assert pl.Spend(st, "lowcost", 0.70, 0.9).remaining() == pytest.approx(0.10)   # valid tier cap still bounded by ceiling


def test_paid_escalation_is_limited_per_overall_run(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FAILING]), esc_route=paid_route(), allow_paid=True)
    reasons = []
    for i in range(3):                                                         # an order and two change orders of the same Sim Hours run
        r.spec = {**r.spec, "order_id": f"order-{i}", "run_key": f"simrun-1:order-{i}" if i else "simrun-1"}
        out = r.run()
        reasons.append(next((l.get("refused") for l in implement_lines(r, out) if l.get("stage") == "escalation"), "escalated"))
    assert reasons == ["escalated", "escalated", "paid_run_limit"] and len(r.esc.prompts) == 2


def test_the_limits_are_configuration(tmp_path):
    c = pl.PipelineConfig.from_env({"ESCALATE_ALLOW_PAID": "1", "ESCALATE_ALLOW_PREMIUM": "1", "ESCALATE_LOWCOST_USD": "0.5",
                                    "ESCALATE_PREMIUM_USD": "0.2", "ESCALATE_PAID_CEILING_USD": "0.6", "ESCALATE_PAID_PER_RUN": "1"})
    assert (c.allow_paid, c.allow_premium, c.lowcost_usd, c.premium_usd, c.paid_ceiling_usd, c.paid_per_run) == (True, True, 0.5, 0.2, 0.6, 1)
    d = pl.PipelineConfig.from_env({})
    assert (d.allow_paid, d.allow_premium, d.lowcost_usd, d.premium_usd, d.paid_ceiling_usd, d.paid_per_run) == (False, False, 0.70, 0.30, 1.00, 2)


# ---- the API agent: structured codes, and the spending gate before every request (mocked HTTP) --------------------------

class R:
    def __init__(self, code, data):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d


def answer(cost=None, finish="stop", content=None):
    usage = {"prompt_tokens": 10, "completion_tokens": 5, **({"cost": cost} if cost is not None else {})}
    return R(200, {"model": "z/strong", "usage": usage, "choices": [{"finish_reason": finish, "message": {
        "content": content if content is not None else json.dumps({"files": [{"path": "a.py", "content": "x = 1\n"}]})}}]})


class Budget:
    def __init__(self, left):
        self.left, self.events = left, []

    def reserve(self, usd):
        self.events.append(("reserve", round(usd, 6)))
        if usd > self.left:
            raise AgentError("over", code="budget_usd")
        self.left -= usd

    def settle(self, reserved, reported):
        charged = reserved if reported is None else reported
        self.left += reserved - charged
        self.events.append(("settle", reported))
        return charged


@pytest.fixture
def api(monkeypatch):
    agent_api._calls["n"] = 0
    monkeypatch.setenv("OPENROUTER_API_KEY", "k-test")
    monkeypatch.setenv("API_AGENT_MAX_OUTPUT_TOKENS", "1000")
    monkeypatch.setenv("API_AGENT_RETRY_WAIT_S", "1")


@pytest.mark.parametrize("resp,code", [(R(429, {}), "provider_quota"), (R(401, {}), "provider_auth"), (R(503, {}), "provider_unavailable"),
                                       (R(400, {}), "provider_invalid"), (answer(content="not json"), "bad_answer"), (answer(finish="length"), "bad_answer")])
def test_api_agent_failures_carry_a_structured_code(tmp_path, api, resp, code):
    a = make_agent("api", "openrouter:z/strong")
    a._post, a._sleep = (lambda url, **kw: resp), (lambda s: None)
    with pytest.raises(AgentError) as e:
        a.run("t", str(tmp_path))
    assert e.value.code == code


def test_the_spend_gate_runs_before_the_request_and_refuses_what_the_tier_cannot_afford(tmp_path, api):
    a = make_agent("api", "openrouter:z/strong")
    a.max_price, a.spend, sent = {"in": 1.0, "out": 4.0}, Budget(0.001), []
    a._post = lambda url, **kw: sent.append(kw) or answer(cost=0.0001)
    with pytest.raises(AgentError) as e:
        a.run("t", str(tmp_path))
    assert e.value.code == "budget_usd" and not sent                          # nothing was sent


def test_the_spend_gate_settles_to_the_providers_cost_and_sends_the_price_cap(tmp_path, api):
    a = make_agent("api", "openrouter:z/strong")
    a.max_price, a.spend, sent = {"in": 1.0, "out": 4.0}, Budget(1.0), []
    a._post = lambda url, **kw: sent.append(kw) or answer(cost=0.0012)
    rec = a.run("t", str(tmp_path))
    assert rec["cost_usd"] == 0.0012 and a.spend.events[0][0] == "reserve" and a.spend.events[1] == ("settle", 0.0012)
    body = sent[0]["json"]
    assert body["provider"]["max_price"] == {"prompt": 1.0, "completion": 4.0} and body["usage"] == {"include": True} and not body["provider"]["allow_fallbacks"]


def test_without_a_reported_cost_the_whole_reservation_stays_spent_and_each_retry_reserves_again(tmp_path, api):
    a = make_agent("api", "openrouter:z/strong")
    a.max_price, a.spend = {"in": 1.0, "out": 4.0}, Budget(1.0)
    replies = iter([R(503, {}), answer()])
    a._post, a._sleep = (lambda url, **kw: next(replies)), (lambda s: None)
    rec = a.run("t", str(tmp_path))
    reserves = [x for k, x in a.spend.events if k == "reserve"]
    assert len(reserves) == 2 and rec["cost_usd"] == pytest.approx(sum(reserves)) and a.spend.left == pytest.approx(1.0 - sum(reserves))


@pytest.mark.parametrize("model,price", [("groq:m", {"in": 1, "out": 1}), ("openrouter:z/strong", None)])
def test_a_request_whose_cost_cannot_be_bounded_is_refused_before_sending(tmp_path, api, monkeypatch, model, price):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    a = make_agent("api", model)
    a.max_price, a.spend, sent = price, Budget(1.0), []
    a._post = lambda url, **kw: sent.append(kw) or answer()
    with pytest.raises(AgentError) as e:
        a.run("t", str(tmp_path))
    assert e.value.code == "budget_usd" and not sent


def test_only_openrouter_free_models_count_as_free():
    paid = agent_api.ApiAgent.paid
    assert not paid("openrouter:z-ai/glm-5.3:free") and paid("openrouter:z-ai/glm-5.3") and paid("gemini:gemini-3.8-flash") and paid("groq:openai/gpt-oss-120b")


# ---- hard ceilings, reservation ledger, discrepancy blocking, concurrency, recovery ----------------------------------

def test_hard_ceilings_cannot_be_raised_by_env_or_direct_construction(tmp_path):
    from harness.store import Store
    # Valid boundary values succeed
    c_ok = pl.PipelineConfig.from_env({
        "ESCALATE_LOWCOST_USD": "0.70",
        "ESCALATE_PREMIUM_USD": "0.30",
        "ESCALATE_PAID_CEILING_USD": "1.00",
    })
    assert (c_ok.lowcost_usd, c_ok.premium_usd, c_ok.paid_ceiling_usd) == (0.70, 0.30, 1.00)
    c_zero = pl.PipelineConfig.from_env({
        "ESCALATE_LOWCOST_USD": "0.0",
        "ESCALATE_PREMIUM_USD": "0",
        "ESCALATE_PAID_CEILING_USD": "0.0",
    })
    assert (c_zero.lowcost_usd, c_zero.premium_usd, c_zero.paid_ceiling_usd) == (0.0, 0.0, 0.0)

    # Env values above hard ceilings or invalid/malformed are explicitly rejected (never silently clamped or defaulted)
    for key, val in [
        ("ESCALATE_LOWCOST_USD", "0.71"),
        ("ESCALATE_LOWCOST_USD", "5.0"),
        ("ESCALATE_LOWCOST_USD", "-0.1"),
        ("ESCALATE_LOWCOST_USD", "nan"),
        ("ESCALATE_LOWCOST_USD", "inf"),
        ("ESCALATE_LOWCOST_USD", "abc"),
        ("ESCALATE_LOWCOST_USD", ""),
        ("ESCALATE_PREMIUM_USD", "0.31"),
        ("ESCALATE_PREMIUM_USD", "2.0"),
        ("ESCALATE_PREMIUM_USD", "-1.0"),
        ("ESCALATE_PREMIUM_USD", "nan"),
        ("ESCALATE_PREMIUM_USD", "inf"),
        ("ESCALATE_PREMIUM_USD", "xyz"),
        ("ESCALATE_PREMIUM_USD", ""),
        ("ESCALATE_PAID_CEILING_USD", "1.01"),
        ("ESCALATE_PAID_CEILING_USD", "3.0"),
        ("ESCALATE_PAID_CEILING_USD", "-1.0"),
        ("ESCALATE_PAID_CEILING_USD", "nan"),
        ("ESCALATE_PAID_CEILING_USD", "inf"),
        ("ESCALATE_PAID_CEILING_USD", "nope"),
        ("ESCALATE_PAID_CEILING_USD", ""),
    ]:
        with pytest.raises(ValueError):
            pl.PipelineConfig.from_env({key: val})

    # Boolean env values rejected
    with pytest.raises(ValueError):
        pl.PipelineConfig.from_env({"ESCALATE_LOWCOST_USD": True})

    # Direct PipelineConfig construction rejects invalid values
    for kw in [
        {"lowcost_usd": 0.71},
        {"premium_usd": 0.31},
        {"paid_ceiling_usd": 1.01},
        {"lowcost_usd": -0.01},
        {"premium_usd": float("nan")},
        {"paid_ceiling_usd": float("inf")},
        {"lowcost_usd": True},
        {"premium_usd": "0.20"},
    ]:
        with pytest.raises(ValueError):
            pl.PipelineConfig(**kw)

    # Direct Spend construction rejects invalid values and unknown tier
    st = Store(str(tmp_path / "hard.db"))
    for args in [
        ("lowcost", 0.71, 1.00),
        ("premium", 0.31, 1.00),
        ("lowcost", 0.70, 1.01),
        ("lowcost", -0.10, 1.00),
        ("lowcost", float("nan"), 1.00),
        ("lowcost", float("inf"), 1.00),
        ("lowcost", True, 1.00),
        ("lowcost", "0.50", 1.00),
        ("unknown", 0.10, 1.00),
    ]:
        with pytest.raises(ValueError):
            pl.Spend(st, *args)

    low = pl.Spend(st, "lowcost", 0.70, 1.00)
    prem = pl.Spend(st, "premium", 0.30, 1.00)
    assert low.remaining() == pytest.approx(0.70)
    assert prem.remaining() == pytest.approx(0.30)
    with pytest.raises(AgentError) as e:
        low.reserve(0.71)
    assert e.value.code == "budget_usd"
    with pytest.raises(AgentError) as e:
        prem.reserve(0.31)
    assert e.value.code == "budget_usd"
    # Reserve exact hard limits; $2 reserve remains completely inaccessible
    low.reserve(0.70)
    prem.reserve(0.30)
    assert low.remaining() == 0.0 and prem.remaining() == 0.0
    with pytest.raises(AgentError) as e:
        low.reserve(0.01)
    assert e.value.code == "budget_usd"


def test_reservation_ledger_tracks_settle_unknown_duplicate_and_idempotency(tmp_path):
    from harness.store import Store
    st = Store(str(tmp_path / "ledger.db"))
    sp = pl.Spend(st, "lowcost", 0.70, 1.00, run_id="run-1", model="openrouter:z/strong")

    rid1 = sp.reserve(0.10, reservation_id="req-1")
    assert rid1 == "req-1"
    with pytest.raises(AgentError) as dup:
        sp.reserve(0.10, reservation_id="req-1")
    assert dup.value.code == "budget_duplicate"
    assert sp.remaining() == pytest.approx(0.60)

    charged = sp.settle(0.10, 0.04, reservation_id="req-1")
    assert charged == pytest.approx(0.04)
    assert sp.remaining() == pytest.approx(0.66)
    # Repeat settle is idempotent
    assert sp.settle(0.10, 0.01, reservation_id="req-1") == pytest.approx(0.04)
    assert sp.remaining() == pytest.approx(0.66)

    # Unknown cost keeps reservation whole
    sp.reserve(0.15, reservation_id="req-2")
    assert sp.settle(0.15, None, reservation_id="req-2") == pytest.approx(0.15)
    assert sp.remaining() == pytest.approx(0.51)

    entries = st.escalation_ledger_entries()
    events = [e["event"] for e in entries]
    assert events == ["reserve", "reserve_duplicate", "settle", "reserve", "settle_unknown_kept"]
    by_event = {e["event"]: e for e in entries if e["event"] in ("settle", "settle_unknown_kept")}
    assert by_event["settle"]["remaining_micro"] == 660_000
    assert by_event["settle_unknown_kept"]["remaining_micro"] == 510_000
    statuses = {r["reservation_id"]: r["status"] for r in st.escalation_reservations()}
    assert statuses == {"req-1": "settled", "req-2": "unsettled_kept"}


def test_cost_overrun_records_discrepancy_and_blocks_until_reconciled(tmp_path):
    from harness.store import Store
    db = str(tmp_path / "overrun.db")
    st = Store(db)
    sp = pl.Spend(st, "lowcost", 0.70, 1.00, run_id="run-o", model="openrouter:z/strong")
    rid = sp.reserve(0.10)
    with pytest.raises(AgentError) as e:
        sp.settle(0.10, 0.25, reservation_id=rid)
    assert e.value.code == "budget_discrepancy"
    assert sp.is_blocked()[0] is True
    assert sp.remaining() == pytest.approx(0.45)  # true liability ($0.25) recorded, never hidden
    overrun = [x for x in st.escalation_ledger_entries() if x["event"] == "discrepancy"][-1]
    assert overrun["reason"] == "cost_overrun" and overrun["remaining_micro"] == 450_000

    # Simulate process restart: block and actual liability persist
    st2 = Store(db)
    sp2 = pl.Spend(st2, "lowcost", 0.70, 1.00, run_id="run-o2", model="openrouter:z/strong")
    assert sp2.is_blocked()[0] is True
    with pytest.raises(AgentError) as blocked:
        sp2.reserve(0.01)
    assert blocked.value.code == "budget_reconciliation_required"

    # Reconcile clears block and records audit entry
    sp2.reconcile("operator verified invoice")
    assert sp2.is_blocked()[0] is False
    assert any(x["event"] == "reconcile" for x in st2.escalation_ledger_entries())
    rid2 = sp2.reserve(0.05)
    assert rid2 and sp2.remaining() == pytest.approx(0.40)


def test_invalid_reported_cost_discrepancy_records_remaining_micro(tmp_path):
    from harness.store import Store
    st = Store(str(tmp_path / "invalid.db"))
    sp = pl.Spend(st, "lowcost", 0.70, 1.00, run_id="run-i", model="openrouter:z/strong")
    rid = sp.reserve(0.10)
    with pytest.raises(AgentError) as e:
        sp.settle(0.10, "not-a-cost", reservation_id=rid)
    assert e.value.code == "budget_discrepancy"
    disc = [x for x in st.escalation_ledger_entries() if x["event"] == "discrepancy"][-1]
    assert disc["reason"] == "invalid_reported_cost" and disc["remaining_micro"] == 600_000


def test_cost_overrun_in_api_agent_aborts_retries_and_blocks_pipeline(tmp_path, api):
    from harness.store import Store
    st = Store(str(tmp_path / "api_overrun.db"))
    sp = pl.Spend(st, "lowcost", 0.70, 1.00, run_id="run-a", model="openrouter:z/strong")
    a = make_agent("api", "openrouter:z/strong")
    a.max_price, a.spend, sent = {"in": 1.0, "out": 4.0}, sp, []
    a._post = lambda url, **kw: sent.append(1) or answer(cost=0.50)  # way over reservation
    with pytest.raises(AgentError) as e:
        a.run("t", str(tmp_path))
    assert e.value.code == "budget_discrepancy" and len(sent) == 1
    assert sp.is_blocked()[0] is True


def test_interrupted_request_and_timeout_preserve_outstanding_reservations(tmp_path, api, monkeypatch):
    import httpx
    from harness.store import Store
    db = str(tmp_path / "crash.db")
    st = Store(db)
    sp = pl.Spend(st, "lowcost", 0.70, 1.00, run_id="run-c", model="openrouter:z/strong")
    # Mid-request crash: reserve() completed, settle() never ran
    sp.reserve(0.20, reservation_id="in-flight-1")

    # Restart opens fresh Store against same SQLite file
    st2 = Store(db)
    sp2 = pl.Spend(st2, "lowcost", 0.70, 1.00, run_id="run-c", model="openrouter:z/strong")
    assert sp2.remaining() == pytest.approx(0.50)
    assert any(r["reservation_id"] == "in-flight-1" and r["status"] == "reserved" for r in st2.escalation_reservations())

    # Timeout during API request keeps reservation whole
    monkeypatch.setenv("API_AGENT_RETRIES", "0")
    a = make_agent("api", "openrouter:z/strong")
    a.max_price, a.spend = {"in": 1.0, "out": 4.0}, sp2

    def boom(url, **kw):
        raise httpx.TimeoutException("timed out")
    a._post = boom
    with pytest.raises(AgentError) as e:
        a.run("t", str(tmp_path))
    assert e.value.code == "provider_timeout"
    assert sp2.remaining() < 0.50
    statuses = [r["status"] for r in st2.escalation_reservations() if r["reservation_id"] != "in-flight-1"]
    assert statuses == ["unsettled_kept"]


def test_cross_process_concurrent_reservations_are_atomic(tmp_path):
    import subprocess
    import sys
    db = str(tmp_path / "concurrent.db")
    worker = (
        "import sys; "
        "from harness.store import Store; "
        "from harness.pipeline import Spend; "
        "from harness.agentbase import AgentError; "
        "st = Store(sys.argv[1]); "
        "sp = Spend(st, 'lowcost', 0.70, 1.00, run_id=sys.argv[2]); "
        "\ntry:\n sp.reserve(0.10)\n print('OK')\n"
        "except AgentError as e:\n print('ERR:' + e.code)\n"
    )
    procs = [subprocess.Popen([sys.executable, "-c", worker, db, f"p{i}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for i in range(12)]
    results = []
    for p in procs:
        out, err = p.communicate(timeout=15)
        assert p.returncode == 0, err
        results.append(out.strip())
    assert results.count("OK") == 7, results
    assert results.count("ERR:budget_usd") == 5, results
    from harness.store import Store
    st = Store(db)
    sp = pl.Spend(st, "lowcost", 0.70, 1.00)
    assert sp.remaining() == 0.0
    assert len(st.escalation_reservations()) == 7


def test_cross_process_concurrent_task_claim_allows_only_one(tmp_path):
    import subprocess
    import sys
    db = str(tmp_path / "claim.db")
    worker = (
        "import sys; "
        "from harness.store import Store, scope; "
        "st = Store(sys.argv[1]); "
        "status, reason, _ = st.escalation_claim(scope('same-run', 'escalations'), None, 2, 1, False, 'free', 0, 0, run_id='same-run'); "
        "print(status + ':' + (reason or ''))"
    )
    procs = [subprocess.Popen([sys.executable, "-c", worker, db], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(8)]
    results = [p.communicate(timeout=15)[0].strip() for p in procs]
    assert results.count("ok:") == 1, results
    assert results.count("refused:task_limit") == 7, results


def test_storage_failure_fails_closed(tmp_path):
    import sqlite3
    from harness.store import Store
    st = Store(str(tmp_path / "fail.db"))
    sp = pl.Spend(st, "lowcost", 0.70, 1.00)

    def broken(*a, **kw):
        raise sqlite3.OperationalError("database is locked")
    st.escalation_reserve = broken
    with pytest.raises(AgentError) as e:
        sp.reserve(0.05)
    assert e.value.code == "budget_lock_failed"

    st.escalation_blocked = broken
    assert sp.is_blocked()[0] is True
    st.escalation_remaining_micro = broken
    assert sp.remaining() == 0.0


def test_kill_switch_before_escalation_stops_without_consuming_slot(tmp_path, monkeypatch):
    import os
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route(), allow_paid=True)
    calls = {"n": 0}
    orig_run = r.builder.run

    def run_and_kill(prompt, workdir, title="", stop=None):
        calls["n"] += 1
        rec = orig_run(prompt, workdir, title=title, stop=stop)
        if calls["n"] == 3:
            os.makedirs(r.pipeline.control, exist_ok=True)
            open(os.path.join(r.pipeline.control, "KILL"), "w").close()
        return rec
    r.builder.run = run_and_kill
    out = r.run()
    assert out["state"] == "stopped" and out["reason"] == "kill_switch" and not r.esc.prompts
    assert r.store.kv_get(pl.scope(out["run_id"], "escalations")) is None


def test_deadline_before_escalation_stops_without_consuming_slot(tmp_path, monkeypatch):
    clock = {"t": 1000.0}
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route(), allow_paid=True,
            budget_seconds=100.0)
    r.pipeline.now = lambda: clock["t"]
    calls = {"n": 0}
    orig_run = r.builder.run

    def run_and_expire(prompt, workdir, title="", stop=None):
        calls["n"] += 1
        rec = orig_run(prompt, workdir, title=title, stop=stop)
        if calls["n"] == 3:
            clock["t"] += 200.0
        return rec
    r.builder.run = run_and_expire
    out = r.run()
    assert out["state"] == "stopped" and out["reason"] == "budget_time" and not r.esc.prompts
    assert r.store.kv_get(pl.scope(out["run_id"], "escalations")) is None


@pytest.mark.parametrize("code", ["isolation_violation", "scrub_failed"])
def test_isolation_failure_never_escalates_and_is_final_refusal(tmp_path, monkeypatch, code):
    r = rig(tmp_path, monkeypatch, builder=Raising(code))
    out = r.run()
    assert out["state"] == "refused" and out["reason"] == code and not r.esc.prompts


def test_paid_escalation_refused_when_reconciliation_required(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch, esc=PaidAgent(model_id="id-strong", scripts=[FIXED]), esc_route=paid_route(), allow_paid=True)
    sp = pl.Spend(r.store, "lowcost", 0.70, 1.00)
    rid = sp.reserve(0.10)
    with pytest.raises(AgentError):
        sp.settle(0.10, 0.15, reservation_id=rid)
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "tests_failed" and not r.esc.prompts
    ref = implement_lines(r, out)[-1]
    assert ref["refused"] == "budget_reconciliation_required"
    assert ref["requested_agent"] == "fake" and ref["requested_model"] == "m-strong"
    assert ref["tier"] == "lowcost" and ref["reason"] == "tests_failed"
    assert ref["remaining_usd"] == pytest.approx(0.55)


@pytest.mark.parametrize("bad_price", [{"in": -1.0, "out": 1.0}, {"in": float("nan"), "out": 1.0}, {"in": True, "out": 1.0}, {"in": 1.0}])
def test_api_agent_rejects_invalid_max_price(tmp_path, api, bad_price):
    a = make_agent("api", "openrouter:z/strong")
    a.max_price = bad_price
    assert a.cost_bound("prompt", 100) is None
    a.spend = Budget(1.0)
    with pytest.raises(AgentError) as e:
        a.run("t", str(tmp_path))
    assert e.value.code == "budget_usd"
