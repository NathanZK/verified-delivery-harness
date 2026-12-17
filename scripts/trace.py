"""Print one delivery's full trace from the stores: the request pin, its steps, and evidence lines.

Usage: python scripts/trace.py <request_id> [db_path] [evidence_dir]
For the interview: Sim Hours deliver -> front door (request cache) -> desk steps -> world calls -> answer.
"""
import glob
import json
import sqlite3
import sys

request = sys.argv[1]
db = sys.argv[2] if len(sys.argv) > 2 else "data/harness.db"
ev = sys.argv[3] if len(sys.argv) > 3 else "."
con = sqlite3.connect(db); con.row_factory = sqlite3.Row
print(f"== request {request}")
for r in con.execute("SELECT request, version, opened, state, data FROM pins WHERE request LIKE ?", (f"%.{request}",)):
    d = json.loads(r["data"])
    print(f"state={r['state']} version={r['version']} opened={r['opened']} summary={d.get('summary')}")
print("== steps (write-ahead rows: INTENT -> SENT -> DONE)")
for r in con.execute("SELECT action, state, value, key, version FROM steps WHERE request LIKE ? ORDER BY at", (f"%.{request}",)):
    print(f"{r['action']:<22} {r['state']:<12} value={r['value']:<8} version={r['version']} key={r['key'][:12]}")
print("== approvals")
for r in con.execute("SELECT approval_id, action, value, decision FROM approvals WHERE request LIKE ?", (f"%.{request}",)):
    print(dict(r))
print("== delivery evidence")
for path in glob.glob(f"{ev}/deliveries/*.jsonl"):
    for line in open(path):
        if request in line:
            print(line.strip())
