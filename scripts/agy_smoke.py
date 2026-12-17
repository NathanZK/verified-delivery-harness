"""Step-2 evidence: drive Google Antigravity's agent non-interactively (agentapi) with a model, let it write and test
a small Python task, then read back what happened from Antigravity's own per-conversation store.

Local only (needs the Antigravity desktop app running and signed in). The step-2 evidence script; the harness's own
adapter is harness/agent.py.

    python scripts/agy_smoke.py --model gemini-4-hydrogen-low --out evidence/step2/agy

Writes <out>/result.json: the conversation id, the model Antigravity recorded for every call, the raw per-call usage
counters, wall-clock latency, the generated files, the agent's command output and the test exit status.
Antigravity's usage counters are unlabeled protobuf fields; they are reported raw with their field numbers, not renamed.
"""
import argparse, glob, json, os, shutil, sqlite3, subprocess, tempfile, time

AGENTAPI = os.path.expanduser("~/.gemini/antigravity/bin/agentapi")
STORE = os.path.expanduser("~/.gemini/antigravity/conversations")
TASK = ("In the directory {w} create two files: temperature.py containing a function celsius_to_fahrenheit(c: float) -> float, "
        "and test_temperature.py containing pytest tests for it (include 0->32, 100->212, -40->-40, 37->98.6 with pytest.approx). "
        "Then run: cd {w} && python3 -m pytest -q test_temperature.py ; echo EXIT=$? > {w}/exit_status.txt. "
        "Do not ask questions. When finished, reply with the pytest output.")


from harness.agent import decode, env  # noqa: E402  (the driver now lives in the harness)


def read_store(cid, tmp):
    for f in glob.glob(os.path.join(STORE, cid + ".db*")):
        shutil.copy(f, tmp)
    db = sqlite3.connect(os.path.join(tmp, cid + ".db"))
    calls = []
    for (blob,) in db.execute("select data from gen_metadata order by idx"):
        d = decode(blob) or []
        calls.append({"model_id": next((v for p, v in d if p == (1, 19)), None),
                      "model_display": next((v for p, v in d if p == (1, 21)), None),
                      "usage_raw_fields_1_4": {".".join(map(str, p[2:])): v for p, v in d if p[:2] == (1, 4) and isinstance(v, int)}})
    stamps, outputs = [], []
    for meta, payload in db.execute("select metadata, step_payload from steps order by idx"):
        for p, v in decode(meta or b"") or []:
            if p in ((1, 1),):
                stamps.append(v)
        outputs += [v for p, v in decode(payload or b"") or [] if p[-1] == 1 and isinstance(v, str) and v.startswith("Command exited")]
    done = db.execute("select count(*) from steps where status != 3").fetchone()[0] == 0
    return calls, stamps, outputs, done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gemini-4-hydrogen-low")
    ap.add_argument("--out", default="evidence/step2/agy")
    ap.add_argument("--timeout", type=float, default=300)
    a = ap.parse_args()
    work = tempfile.mkdtemp(prefix="agy-task-")
    t0 = time.time()
    r = subprocess.run([AGENTAPI, "new-conversation", f"--model={a.model}", "--title=c2f-smoke", TASK.format(w=work)],
                       capture_output=True, text=True, env=env(), timeout=60)
    cid = json.loads(r.stdout)["response"]["newConversation"]["conversationId"]
    tmp = tempfile.mkdtemp()
    while time.time() - t0 < a.timeout:
        time.sleep(3)
        if os.path.exists(os.path.join(work, "exit_status.txt")):
            time.sleep(8)                                # let the agent write its final reply step
            break
    calls, stamps, outputs, done = read_store(cid, tmp)
    files = {f: open(os.path.join(work, f)).read() for f in sorted(os.listdir(work)) if f.endswith((".py", ".txt"))}
    # re-run the test ourselves: the agent's claim is not our evidence
    check = subprocess.run(["python3", "-m", "pytest", "-q", "test_temperature.py"], cwd=work, capture_output=True, text=True)
    res = {"harness": "Google Antigravity agentapi (language_server agentapi new-conversation)", "requested_model": a.model,
           "conversation_id": cid, "agentapi_stdout": json.loads(r.stdout), "work_dir": work,
           "wall_clock_s": round(time.time() - t0, 2), "agent_steps_span_s": (max(stamps) - min(stamps)) if stamps else None,
           "all_steps_done": done, "model_calls": calls, "agent_command_outputs": outputs, "files": files,
           "independent_rerun": {"exit_status": check.returncode, "stdout": check.stdout[-2000:]},
           "cost_usd": None, "cost_note": "Antigravity reports no price for its plan quota; none recorded, none estimated."}
    os.makedirs(a.out, exist_ok=True)
    json.dump(res, open(os.path.join(a.out, "result.json"), "w"), indent=2)
    print(json.dumps({k: res[k] for k in ("conversation_id", "wall_clock_s", "all_steps_done", "independent_rerun")}, indent=2))
    print("models:", sorted({c["model_display"] for c in calls}))


if __name__ == "__main__":
    main()
