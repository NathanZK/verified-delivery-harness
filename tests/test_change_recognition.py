"""The holiday change order is recognised by its three elements, not by literal substrings.

Elements (all three required): a 45-day window, a 10 percent bonus on late store credit, a $150 approval limit. The brief's exact text is
the only wording known to be sent; paraphrases are plausible (a model-written or hand-edited change order). The Nov 15 - Dec 31 dates are
held by the policy, not parsed. An order that is not recognised is never failed and never reported live (the old version keeps serving).
"""
import pytest

from harness.halden.product import HaldenProduct, recognises_holiday_change
from tests.test_pipeline_interim import Env

BRIEF = ("Our holiday returns policy starts now. Orders delivered from November 15 to December 31 get 45 days for a full refund; "
         "other orders keep 30. Store credit for late returns gets a 10% bonus on the credit amount, after the label fee. And finance wants "
         "to see more of the refunds: the approval limit drops to $150. Everything else stays the same.")

RECOGNISED = {
    "the brief verbatim": BRIEF,
    "words for the numbers": BRIEF.replace("45 days", "forty-five days").replace("10%", "ten percent").replace("$150", "one hundred and fifty dollars"),
    "forty five without a hyphen": BRIEF.replace("45 days", "forty five days"),
    "45-day window": BRIEF.replace("get 45 days for a full refund", "get a 45-day window for a full refund"),
    "unicode hyphen": BRIEF.replace("45 days", "45‑day window"),
    "10 percent": BRIEF.replace("10%", "10 percent"),
    "10 per cent": BRIEF.replace("10%", "10 per cent"),
    "10 %": BRIEF.replace("10%", "10 %"),
    "ten per cent": BRIEF.replace("10%", "ten per cent"),
    "$150.00": BRIEF.replace("$150", "$150.00"),
    "$ 150": BRIEF.replace("$150", "$ 150"),
    "150 dollars": BRIEF.replace("$150", "150 dollars"),
    "USD 150": BRIEF.replace("$150", "USD 150"),
    "150 USD": BRIEF.replace("$150", "150 USD"),
    "$150 then a comma": BRIEF.replace("$150.", "$150, and nothing else changes."),
    "upper case": BRIEF.upper(),
    "line breaks and extra spaces": BRIEF.replace(". ", ".\n\n  "),
    "reordered": ("Approval limit: $150. Late store credit gets a 10% bonus. Holiday deliveries (Nov 15 - Dec 31) have 45 days to return."),
}
NOT_RECOGNISED = {
    "no limit": BRIEF.replace("And finance wants to see more of the refunds: the approval limit drops to $150. ", ""),
    "no bonus": BRIEF.replace("Store credit for late returns gets a 10% bonus on the credit amount, after the label fee. ", ""),
    "no window": BRIEF.replace("Orders delivered from November 15 to December 31 get 45 days for a full refund; other orders keep 30. ", ""),
    "a different limit": BRIEF.replace("$150", "$175"),
    "a different window": BRIEF.replace("45 days", "60 days"),
    "a different bonus": BRIEF.replace("10%", "20%"),
    "1500 is not 150": BRIEF.replace("$150", "$1500"),
    "145 is not 45": BRIEF.replace("45 days", "145 days"),
    "$1,500": BRIEF.replace("$150", "$1,500"),
    "$15.0": BRIEF.replace("$150", "$15.0"),
    "a gift wrap option": "Please add a gift wrap option",
    "empty": "",
}


@pytest.mark.parametrize("name", list(RECOGNISED))
def test_wording_variants_of_the_holiday_change_are_recognised(name):
    assert recognises_holiday_change(RECOGNISED[name]) is True


@pytest.mark.parametrize("name", list(NOT_RECOGNISED))
def test_texts_missing_or_changing_an_element_are_not_recognised(name):
    assert recognises_holiday_change(NOT_RECOGNISED[name]) is False


def test_recognition_returns_the_policy_version_and_year():
    got = HaldenProduct().change_from_text("Forty-five days, ten percent bonus, approval over one hundred fifty dollars", "2025-12-14T10:00:00Z")
    assert got == {"version": "2", "params": {"year": 2025}}
    assert HaldenProduct().change_from_text("nothing relevant", "2025-12-14T10:00:00Z") is None


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.mark.parametrize("name", ["words for the numbers", "10 per cent", "150 dollars", "reordered"])
def test_a_paraphrased_change_order_is_applied_and_reported_live(env, name):
    env.live()
    env.order("c1", "run1", kind="change", product_id="P-run1", request_text=RECOGNISED[name], virtual_now="2025-12-14T10:00:00Z")
    env.wait("c1", "live")
    assert len(env.calls("report_change_live")) == 1 and env.store.version_for("2025-12-15T00:00:00Z", "run1") == "2"
    assert env.store.version_for("2025-12-14T09:00:00Z", "run1") == "1"                    # tickets before the change keep version 1


def test_a_change_missing_an_element_is_still_not_failed_and_not_reported(env):
    env.live()
    env.order("c1", "run1", kind="change", product_id="P-run1", request_text=NOT_RECOGNISED["no limit"], virtual_now="2025-12-14T10:00:00Z")
    st = env.core.order_status("c1")
    assert st["state"] == "building" and "not recognised" in st["note"] and env.calls("report_change_live") == []
    assert env.store.diags("change.unrecognised")[-1]["text"] == NOT_RECOGNISED["no limit"]
