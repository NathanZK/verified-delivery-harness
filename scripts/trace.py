"""Print one delivery's full trace from the stores: the ticket record, its money/reply steps, and evidence lines.

Usage: python scripts/trace.py <ticket_id> [db_path] [evidence_dir]
For the interview: Sim Hours deliver -> front door (request cache) -> desk steps -> world calls -> answer.
"""
import glob
import json
import sqlite3
import sys

ticket = sys.argv[1]
db = sys.argv[2] if len(sys.argv) > 2 else "data/harness.db"
ev = sys.argv[3] if len(sys.argv) > 3 else "."
con = sqlite3.connect(db); con.row_factory = sqlite3.Row
print(f"== ticket {ticket}")
for r in con.execute("SELECT ticket, version, opened, state, data FROM tickets WHERE ticket LIKE ?", (f"%:{ticket}",)):
    d = json.loads(r["data"])
    print(f"state={r['state']} policy_version={r['version']} opened={r['opened']} summary={d.get('summary')}")
print("== steps (write-ahead rows: INTENT -> SENT -> DONE)")
for r in con.execute("SELECT action, state, amount, key, version FROM steps WHERE ticket LIKE ? ORDER BY at", (f"%:{ticket}",)):
    print(f"{r['action']:<22} {r['state']:<12} amount={r['amount']:<8} policy={r['version']} key={r['key'][:12]}")
print("== approvals")
for r in con.execute("SELECT approval_id, action, amount, decision FROM approvals WHERE ticket LIKE ?", (f"%:{ticket}",)):
    print(dict(r))
print("== delivery evidence")
for path in glob.glob(f"{ev}/deliveries/*.jsonl"):
    for line in open(path):
        if ticket in line:
            print(line.strip())
