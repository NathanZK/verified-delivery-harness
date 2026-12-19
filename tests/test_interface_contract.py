"""One interface for the builder and the hidden checks. The run that prompted this built a stub deferring everything, while the checks
writer, given no interface, invented modules, functions and exceptions the builder had never heard of."""
import json
from pathlib import Path

import pytest

from harness import contract as ct
from harness import examiner
from tests.pipeline_support import CASES, ROUTES, Rig, ScriptAgent

SAMPLE = ct.load(Path(__file__).parent / "larkspur_interface.json")
STUB = {"app.py": "def handle(message, world):\n    return {'status': 'deferred', 'summary': 'received'}\n"}

# a deliberately small app: the five mandatory functions, and every other request deferred
SMALL = '''from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

CUTOFF = {"Tuesday": "Sunday", "Thursday": "Tuesday", "Saturday": "Thursday"}
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def cutoff_for(delivery_day):
    return {"cutoff_day": CUTOFF[delivery_day], "cutoff_time": "18:00"}


def applies_to(delivery_day, changed_at):
    at = datetime.fromisoformat(changed_at.replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/Dublin"))
    offset = (at.weekday() - DAYS.index(CUTOFF[delivery_day]) + 1) % 7 - 1
    late = offset > 0 or (offset == 0 and at.hour >= 18)
    return {"applies": "following_week" if late else "this_delivery"}


def missing_item_resolution(meal_price):
    return {"refund_amount": meal_price, "method": "card"}


def spoiled_item_resolution(meal_price, has_photo):
    return {"credit_amount": meal_price if has_photo else 0, "ask_for_photo": not has_photo}


def swap_decision(new_meal_allergens, subscription_allergens):
    return {"allowed": not set(new_meal_allergens) & set(subscription_allergens)}


DECIDE = {"cutoff": cutoff_for, "change": applies_to, "missing": missing_item_resolution}


def handle(message, world):
    kind = message.get("kind")
    if kind in DECIDE:
        DECIDE[kind](**message["payload"])
    elif kind == "spoiled":
        spoiled_item_resolution(**message["payload"])
    elif kind == "swap":
        swap_decision(**message["payload"])
    return {"status": "deferred", "summary": "optional"}
'''


def case(fn, args, expect, rule="r"):
    return {"call": f"app:{fn}", "args": args, "expect": expect, "covers": rule}


CHECKS = [
    case("cutoff_for", ["Tuesday"], {"cutoff_day": "Sunday", "cutoff_time": "18:00"}),
    case("cutoff_for", ["Saturday"], {"cutoff_day": "Thursday", "cutoff_time": "18:00"}),
    case("applies_to", ["Tuesday", "2026-03-08T17:59:00Z"], {"applies": "this_delivery"}),
    case("applies_to", ["Tuesday", "2026-03-08T18:00:00Z"], {"applies": "following_week"}),
    case("applies_to", ["Tuesday", "2026-06-07T17:00:00Z"], {"applies": "following_week"}),        # 18:00 in Irish summer time
    case("missing_item_resolution", [950], {"refund_amount": 950, "method": "card"}),
    case("missing_item_resolution", [1200], {"refund_amount": 1200, "method": "card"}),
    case("spoiled_item_resolution", [950, True], {"credit_amount": 950, "ask_for_photo": False}),
    case("spoiled_item_resolution", [950, False], {"credit_amount": 0, "ask_for_photo": True}),
    case("swap_decision", [["nuts"], ["nuts"]], {"allowed": False}),
    case("swap_decision", [["egg"], ["nuts"]], {"allowed": True}),
]


def verdict(tmp_path, source):
    (tmp_path / "app.py").write_text(source)
    return examiner.examine(CHECKS, str(tmp_path))


def test_the_all_deferred_stub_is_rejected_before_any_check_is_written():
    problems = ct.missing(STUB, SAMPLE)
    assert len(problems) == len(SAMPLE) and all("not defined" in p for p in problems)


def test_constant_answers_behind_the_right_names_fail_the_checks(tmp_path):
    constant = "".join(f"def {c['function'][4:]}({', '.join(c['args'])}):\n    return {{{', '.join(f'{k!r}: None' for k in c['returns'])}}}\n\n" for c in SAMPLE)
    assert verdict(tmp_path, constant)["failed"] == len(CHECKS)


def test_a_small_app_with_only_the_mandatory_workflows_passes(tmp_path):
    assert ct.missing({"app.py": SMALL}, SAMPLE) == [] and ct.check_cases(CHECKS, SAMPLE) == []
    v = verdict(tmp_path, SMALL)
    assert v["passed"] and v["cases"] == len(CHECKS), v


def test_functions_that_handle_never_reaches_or_that_take_other_arguments_are_rejected():
    unreached = SMALL.replace("        swap_decision(**message[\"payload\"])\n", "        pass\n")
    assert [p for p in ct.missing({"app.py": unreached}, SAMPLE) if "swap_decision" in p and "handle" in p]
    renamed = SMALL.replace("def missing_item_resolution(meal_price):\n    return {\"refund_amount\": meal_price", "def missing_item_resolution(price):\n    return {\"refund_amount\": price")
    assert [p for p in ct.missing({"app.py": renamed}, SAMPLE) if "arguments" in p]


@pytest.mark.parametrize("bad,why", [
    ({"call": "refunds:refund_missing", "args": [1], "expect": {"refunded": 1}, "covers": "r"}, "not in the interface"),
    ({"call": "app:swap_decision", "args": [["nuts"], ["nuts"]], "raises": "AllergenSwapError", "covers": "r"}, "raises"),
    (case("swap_decision", [["nuts"]], {"allowed": False}), "arguments"),
    (case("swap_decision", [["nuts"], ["nuts"]], {"ok": False}), "returns")])
def test_the_checks_writer_cannot_invent_an_interface(bad, why):
    assert any(why in p for p in ct.check_cases(CHECKS + [bad], SAMPLE))


def test_every_mandatory_function_needs_checks_that_a_constant_cannot_pass():
    without = [c for c in CHECKS if "swap" not in c["call"]]
    assert any("swap_decision" in p for p in ct.check_cases(without, SAMPLE))
    one_sided = without + [CHECKS[-2]]
    assert any("different" in p for p in ct.check_cases(one_sided, SAMPLE))


@pytest.mark.parametrize("bad", [[], [{"function": "app:_x", "args": {"a": "b"}, "returns": {"k": "v"}}], [{"function": "other:x", "args": {"a": "b"}, "returns": {"k": "v"}}],
                                 [{"function": "app:x", "args": {"world": "w"}, "returns": {"k": "v"}}], [{"function": "app:x", "args": {"a": "b"}}]])
def test_an_unusable_interface_file_is_refused(tmp_path, bad):
    (tmp_path / "i.json").write_text(json.dumps(bad))
    with pytest.raises(ValueError):
        ct.load(tmp_path / "i.json")


# ---- through the pipeline ------------------------------------------------------------------------------------------------
TEMP = [{"function": "app:convert", "args": {"celsius": "a number"}, "returns": {"fahrenheit": "number"}, "behavior": "converts"}]
APP = "def convert(celsius):\n    return {'fahrenheit': celsius * 9 / 5 + 32}\n\n\ndef handle(message, world):\n    return convert(message['c'])\n"
APP_TEST = "from app import convert\ndef test_a():\n    assert convert(100) == {'fahrenheit': 212}\n"
GOOD_CASES = {"cases": [case("convert", [-40], {"fahrenheit": -40}, "c2f"), case("convert", [0], {"fahrenheit": 32}, "body")]}
STUB_FILES = {"app.py": STUB["app.py"], "test_app.py": "def test_nothing():\n    pass\n"}


def rig_with(tmp_path, monkeypatch, files, cases=GOOD_CASES):
    rig = Rig(tmp_path, monkeypatch, builder_files=files, cases=cases)
    rig.pipeline.cfg.interface = TEMP
    return rig


def test_a_stub_whose_own_tests_pass_is_a_failed_build(tmp_path, monkeypatch):
    rig = rig_with(tmp_path, monkeypatch, STUB_FILES)
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "tests_failed" and not rig.checker.prompts
    assert len(rig.builder.prompts) == 3 and "app.convert(celsius) is not defined" in rig.builder.prompts[1]


def test_builder_and_checks_writer_receive_the_same_interface(tmp_path, monkeypatch):
    rig = rig_with(tmp_path, monkeypatch, {"app.py": APP, "test_app.py": APP_TEST})
    assert rig.run()["state"] == "released"
    text = ct.render(TEMP)
    assert text in rig.builder.prompts[0] and text in rig.checker.prompts[0]


def test_checks_that_leave_the_interface_are_refused_and_not_stored(tmp_path, monkeypatch):
    rig = rig_with(tmp_path, monkeypatch, {"app.py": APP, "test_app.py": APP_TEST}, cases=CASES)
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "bad_checks" and not [p for _, p in rig.gh.files if p.endswith("checks.json")]


def test_a_resume_under_a_changed_interface_is_refused(tmp_path, monkeypatch):
    rig = rig_with(tmp_path, monkeypatch, STUB_FILES)
    assert rig.run()["state"] == "failed"
    rig.pipeline.cfg.interface = TEMP + [{**TEMP[0], "function": "app:other"}]
    out = rig.run(resume=True)
    assert out["state"] == "refused" and out["reason"] == "rules_changed"


WRONG = APP.replace("+ 32}", "+ 30}")
WRONG_TEST = "from app import convert\ndef test_a():\n    assert convert(10)\n"


def repaired(tmp_path, monkeypatch, fix):
    """A build that keeps the interface but gets an answer wrong, then one repair by the escalation route."""
    routes = {**ROUTES, "implement.escalate": {"agent": "fake", "model": "m-strong", "accepts": ["id-strong"], "tier": "free"}}
    rig = Rig(tmp_path, monkeypatch, routes=routes, cases=GOOD_CASES, builder_files={"app.py": WRONG, "test_app.py": WRONG_TEST})
    seen = {}
    fixer = ScriptAgent(model_id="id-strong", scripts=[{"app.py": fix}], on_run=lambda n, wd, stop: seen.setdefault("code", open(f"{wd}/app.py").read()))
    rig.agents["implement.escalate"] = fixer
    rig.pipeline = rig.make()
    rig.pipeline.cfg.interface = TEMP
    return rig, fixer, seen


def test_the_repair_gets_the_failed_code_the_failing_calls_and_the_interface(tmp_path, monkeypatch):
    rig, fixer, seen = repaired(tmp_path, monkeypatch, APP)
    out = rig.run()
    assert out["state"] == "released", out
    prompt = fixer.prompts[0]
    assert seen["code"] == WRONG and ct.render(TEMP) in prompt and "app:convert" in prompt and len(rig.checker.prompts) == 1


def test_a_repair_cannot_change_the_interface(tmp_path, monkeypatch):
    rig, fixer, _ = repaired(tmp_path, monkeypatch, APP.replace("convert", "to_f"))
    fixer.scripts[0]["test_app.py"] = "def test_a():\n    pass\n"
    out = rig.run()
    assert out["state"] == "failed" and out["release"] is None and len(rig.checker.prompts) == 1
