"""Reconcile the ledger and delivery records into the figures RESULTS.md quotes. Reads only; prints markdown.

Usage: python scripts/totals.py [root]        (root holds ledger/ and deliveries/, default ".")

A run's total is the `seconds` of its LAST summary line (a resumed run writes one per attempt, each cumulative): never add summaries together.
Stage seconds are added once each; "other" is the run total minus them (waiting, tests, git). Tokens and cost are sums of what providers reported;
lines that called a model but carry none are counted, never estimated.
"""
import collections
import glob
import json
import os
import sys


def read(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


def run_figures(lines):
    stages = [x for x in lines if not x.get("summary")]
    model = [x for x in stages if x.get("requested_model") or x.get("model")]
    summaries = [x for x in lines if x.get("summary")]
    staged = round(sum(x.get("seconds") or 0 for x in stages), 2)
    total = summaries[-1].get("seconds") if summaries else None
    return {"state": summaries[-1].get("state") if summaries else "-", "total_s": total, "stage_s": staged,
            "other_s": None if total is None else round(total - staged, 2),
            "in": sum((x.get("tokens") or {}).get("input") or 0 for x in model), "out": sum((x.get("tokens") or {}).get("output") or 0 for x in model),
            "cost_usd": round(sum(x["cost_usd"] for x in model if x.get("cost_usd") is not None), 6),
            "no_tokens": sum(not x.get("tokens") for x in model), "no_cost": sum(x.get("cost_usd") is None for x in model),
            "released": any(x.get("stage") == "release" and x.get("outcome") == "ok" for x in stages),
            "sim_run": next((x["sim_run"] for x in lines if x.get("sim_run")), "-")}


def main(root="."):
    print("## Runs\n\n| Ledger | Sim Hours run | State | Released | Total s | Stage s | Other s | Tokens in/out | Cost USD | Lines without tokens/cost |\n|---|---|---|---|---|---|---|---|---|---|")
    for path in sorted(glob.glob(os.path.join(root, "ledger", "*.jsonl"))):
        r = run_figures(read(path))
        print(f"| {os.path.basename(path)} | {r['sim_run']} | {r['state']} | {'yes' if r['released'] else 'no'} | {r['total_s']} | {r['stage_s']} | {r['other_s']} "
              f"| {r['in']}/{r['out']} | {r['cost_usd']} | {r['no_tokens']}/{r['no_cost']} |")
    print("\n## Deliveries\n\n| Sim Hours run | Version | Status | Disposition | Count | Seconds (sum) |\n|---|---|---|---|---|---|")
    for path in sorted(glob.glob(os.path.join(root, "deliveries", "*.jsonl"))):
        groups = collections.defaultdict(list)
        for x in read(path):
            if "status" in x:
                groups[(x.get("served_by_version", ""), x["status"], x.get("disposition", "not recorded"))].append(x.get("seconds"))
        for (version, status, disposition), secs in sorted(groups.items()):
            total = "not recorded" if None in secs else round(sum(secs), 3)
            print(f"| {os.path.basename(path)[:-6]} | {version} | {status} | {disposition} | {len(secs)} | {total} |")


if __name__ == "__main__":
    main(*sys.argv[1:2])
