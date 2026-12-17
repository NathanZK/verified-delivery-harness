import json

import pytest

from harness.router import REQUIRED, IdentityError, RouteError, Separation, identity_check, load_routes

AD = ["antigravity", "claude-code", "fake"]


def cfg(**over):
    c = {"checks": {"agent": "fake", "model": "m-check", "accepts": ["id-check"]},
         "analyse": {"agent": "fake", "model": "m-build", "accepts": ["id-build"]},
         "plan": {"agent": "fake", "model": "m-build", "accepts": ["id-build"]},
         "implement": {"agent": "claude-code", "model": "m-build", "effort": "low", "accepts": ["id-build"]}}
    c.update(over)
    return c


def rec(models=("id-build",), source="execution_record", harness="claude-code"):
    return {"models_used": list(models), "identity_source": source, "harness": harness}


def test_resolve_and_extra_roles():
    r = load_routes(json.dumps(cfg(review={"agent": "claude-code", "model": "opus", "accepts": ["claude-opus-x"]})), AD)
    assert r.resolve("implement").effort == "low" and r.resolve("checks").agent == "fake"
    assert "review" in r.roles() and "review" not in REQUIRED
    with pytest.raises(RouteError, match="no route"):
        r.resolve("nope")


@pytest.mark.parametrize("bad", ["{", "[]", '{"checks": 1}'])
def test_bad_json_or_shape(bad):
    with pytest.raises(RouteError) as e:
        load_routes(bad, AD)
    assert e.value.code == "bad_routes"


def test_each_failure_is_bad_routes():
    for mutate in (lambda c: c.pop("plan"), lambda c: c["plan"].update(agent="nope"), lambda c: c["plan"].update(model=" "),
                   lambda c: c["plan"].update(accepts=[]), lambda c: c["plan"].pop("accepts"), lambda c: c["plan"].update(effort=3)):
        c = cfg()
        mutate(c)
        with pytest.raises(RouteError) as e:
            load_routes(c, AD)
        assert e.value.code == "bad_routes"


def test_overlap_by_config_includes_aliases():
    c = cfg(); c["checks"]["model"] = "m-build"
    with pytest.raises(RouteError) as e:
        load_routes(c, AD)
    assert e.value.code == "model_overlap_config"
    c = cfg(); c["checks"]["accepts"] = ["ID-BUILD"]
    with pytest.raises(RouteError) as e:
        load_routes(c, AD)
    assert e.value.code == "model_overlap_config"


def test_identity_table():
    route = load_routes(cfg(), AD).resolve("implement")
    assert identity_check(route, rec()) == ("id-build",)
    for bad in (rec(source="request_echo"), rec(source="none"), rec(models=()), rec(harness="antigravity"), rec(models=("other",)),
                rec(models=("id-build", "id-check")), {"models_used": ["id-build"]}):
        with pytest.raises(IdentityError):
            identity_check(route, bad)


def test_separation_compares_actual_ids_not_aliases():
    s = Separation()
    s.observe("checks", ["id-x"])
    s.observe("implement", ["id-y"])
    with pytest.raises(IdentityError, match="separation"):
        s.observe("plan", ["ID-X"])                      # a different alias asked for the checks model
    s2 = Separation()
    s2.observe("implement", ["id-y"])
    with pytest.raises(IdentityError):
        s2.observe("checks", ["id-y"])                   # the checks agent landed on the builder's model
    assert Separation.restore(s.snapshot()).checks == {"id-x"}


def test_router_names_no_agent_or_model():
    import harness.router as m
    src = open(m.__file__).read().lower()
    for word in ("sonnet", "opus", "haiku", "gemini", "antigravity", "claude"):
        assert word not in src, word
