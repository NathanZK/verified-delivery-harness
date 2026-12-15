"""Print what the first live contact taught us: relay shapes and schemas, world tool schemas, practice results, errors.

Usage: python scripts/diag.py [db_path] [kind_prefix ...]
Defaults to the kinds that decide contract fixes. Diagnostics are already redacted when written.
"""
import json
import sqlite3
import sys

db = sys.argv[1] if len(sys.argv) > 1 else "data/harness.db"
kinds = sys.argv[2:] or ["relay.", "world.", "practice", "discovery.", "change.", "deliver.", "payload.", "approval.",
                         "webhook.", "pipeline.", "ticket.", "duplicate."]
con = sqlite3.connect(db); con.row_factory = sqlite3.Row
for r in con.execute("SELECT kind, payload, at FROM diagnostics ORDER BY id"):
    if any(r["kind"].startswith(k) for k in kinds):
        print(f"--- {r['kind']}\n{json.dumps(json.loads(r['payload']), indent=1)[:3000]}")
print("--- relay_messages by state")
try:
    for r in con.execute("SELECT kind, state, COUNT(*) n FROM relay_messages GROUP BY kind, state"):
        print(dict(r))
except sqlite3.OperationalError:
    print("(no relay_messages table yet)")
print("--- orders")
for r in con.execute("SELECT order_id, run_id, kind, state, stage, note, release FROM orders"):
    print(dict(r))
