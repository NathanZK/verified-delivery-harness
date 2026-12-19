"""Which planted bugs do a run's hidden checks catch? Offline, after a release; it gates nothing.

Usage: python scripts/planted.py <released code dir> <checks.json> <mutants.json> > planted.json

mutants.json: [{"id", "rule", "file", "old", "new"}] (exact-text replacement in the released code). checks.json comes from the private checks
repository: keep it outside this repository. The output holds ids, rule ids and caught/missed/invalid only, no case content.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from harness import examiner  # noqa: E402

if __name__ == "__main__":
    code, checks, mutants = sys.argv[1:4]
    with open(checks) as f:
        cases = examiner.validate_cases(json.load(f)["cases"])
    with open(mutants) as f:
        planted = json.load(f)
    rules = sorted({c["covers"] for c in cases})
    print(json.dumps({"note": "run after release, by hand; not part of the gate", "planted": examiner.planted_report(cases, code, planted, rules)}, indent=1))
