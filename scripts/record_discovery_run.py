"""Records the scripted discovery run committed under evidence/discovery-run/: a fake world, a fake person who answers from a script and a scripted
model, driven through the real Discovery, freeze and render code. It shows every provenance class in use, the completeness judgement and the open
questions. It is NOT a real discovery run: nothing here was said by a client, and no model took part.

    python scripts/record_discovery_run.py [--out evidence/discovery-run]

tests/test_recorded_run.py regenerates the run in memory and fails when the committed files differ, so they cannot drift from the code.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from harness.discovery import Discovery  # noqa: E402
from harness.requirements import freeze, render_record  # noqa: E402

BRIEF = "Build a desk that handles returns. Returns are accepted within 14 days."
DOCUMENT = "Policy 4.2: a refund above 500 requires a manager's signature."
PEOPLE = [{"id": "p-fin", "name": "Finance", "role": "finance-lead"}, {"id": "p-ops", "name": "Operations", "role": "head-of-operations"}]
ANSWERS = {"Who approves a refund?": "A manager signs refunds above 500. For the receipt format, you decide.",
           "How long do customers have to return an item?": "Returns are accepted within 30 days here.",
           "What can go wrong when a customer returns an item?": "Damaged items are refused at the desk."}

DECK = [   # interview replies, one per model call; the last repeats
    {"updates": [
        {"id": "j1", "kind": "confirmed", "type": "journey", "text": "Returns are accepted within 14 days", "sources": [{"ref": "brief", "quote": "Returns are accepted within 14 days"}]},
        {"id": "ev1", "kind": "confirmed", "type": "rule", "text": "A refund above 500 requires a manager's signature", "sources": [{"ref": "d1", "quote": "a refund above 500 requires a manager's signature"}]},
        {"id": "a1", "kind": "assumption", "type": "constraint", "text": "Amounts are in one currency"},
        {"id": "u1", "kind": "unresolved", "type": "rule", "text": "who approves a refund"},
        {"id": "u2", "kind": "unresolved", "type": "rule", "text": "who pays the return shipping"}],
     "next": {"action": "ask", "persona_id": "p-fin", "question": "Who approves a refund?", "unknown_id": "u1"}},
    {"updates": [
        {"id": "c1", "kind": "confirmed", "type": "rule", "text": "A manager signs refunds above 500", "sources": [{"ref": "a1", "quote": "A manager signs refunds above 500"}], "resolves": ["u1"]},
        {"id": "g1", "kind": "delegated", "type": "constraint", "text": "The factory decides the receipt format", "sources": [{"ref": "a1", "quote": "For the receipt format, you decide"}]},
        {"id": "u3", "kind": "unresolved", "type": "rule", "text": "the length of the return window"}],
     "next": {"action": "ask", "persona_id": "p-ops", "question": "How long do customers have to return an item?", "unknown_id": "u3"}},
    {"updates": [
        {"id": "k1", "kind": "conflict", "type": "rule", "text": "The return window is 14 days or 30 days",
         "sources": [{"ref": "brief", "quote": "Returns are accepted within 14 days"}, {"ref": "a2", "quote": "Returns are accepted within 30 days"}]}],
     "next": {"action": "stop", "reason": "the open items need a person to decide", "coverage": [
         {"area": "approvals", "status": "covered", "item_id": "c1", "note": ""}, {"area": "return window", "status": "unresolved", "item_id": "k1", "note": ""},
         {"area": "shipping costs", "status": "unresolved", "item_id": "u2", "note": ""}]}}]
STAGES = {"derivation": {"updates": [
              {"id": "d1", "kind": "derived", "type": "quality", "text": "Record who signed every refund above 500", "triggers": ["c1"], "needs_client_decision": False},
              {"id": "d2", "kind": "derived", "type": "quality", "text": "Require two signatures above 5000", "triggers": ["c1"], "needs_client_decision": True}]},
          "omission": {"persona_id": "p-ops", "question": "What can go wrong when a customer returns an item?"},
          "recording": {"updates": [{"id": "e1", "kind": "confirmed", "type": "exception", "journey": "j1", "text": "Damaged items are refused",
                                     "sources": [{"ref": "a3", "quote": "Damaged items are refused"}]}]},
          "verification": {"demote": []}}


class ScriptedModel:
    def __init__(self):
        self.n = 0

    def generate(self, system, prompt):
        for word, reply in STAGES.items():
            if word in system:
                return json.dumps(reply)
        reply = DECK[min(self.n, len(DECK) - 1)]
        self.n += 1
        return json.dumps(reply)


def record() -> tuple[dict, str]:
    d = Discovery(ScriptedModel(), lambda pid, q: ANSWERS[q], BRIEF, PEOPLE, max_questions=8, sleep=lambda s: None, documents=(DOCUMENT,), omission=True)
    rec = freeze(d.run())
    return rec, render_record(rec)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "evidence", "discovery-run"))
    out = ap.parse_args().out
    rec, mold = record()
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "requirements.json"), "w") as f:
        json.dump(rec, f, indent=1, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    with open(os.path.join(out, "mold.md"), "w") as f:
        f.write(mold.lstrip())
    print(f"wrote {out}: verdict {rec['judgement']['verdict']}, classes {sorted({r['class'] for r in rec['requirements']})}")


if __name__ == "__main__":
    main()
