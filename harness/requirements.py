"""The requirements record: what discovery found, with every requirement's provenance class, frozen once so the rules built from it never change.

The discovery ledger (harness/discovery.py) keeps its own kind vocabulary; this module maps a kind to a provenance class, computes the completeness
judgement, freezes the record, builds the rules the hidden checks must cover, and traces requirements to checks. It knows no product and no scenario.
Harness-enforced: the verdict is computed here from the ledger, never taken from a model; only client_stated, evidence and unflagged derived items
become rules; rule ids and rule text are fixed at freeze and never recomputed.
"""
from __future__ import annotations

import re

from harness.product import MAX_RULES, MAX_RULE_TEXT

SCHEMA = 1
CLASSES = ("client_stated", "evidence", "derived", "delegated", "assumption", "unresolved", "conflict")
TYPES = ("journey", "rule", "exception", "quality", "constraint")
NEG = re.compile(r"\b(?:no|not|none|never|without|cannot|neither|nor|undefined|unspecified|unknown)\b|n't\b", re.I)
DEMOTE = {"confirmed": "assumption", "derived": "unresolved", "delegated": "assumption"}      # what verification may do: only ever lower trust
PURPOSE = "The build can be specified without guessing any decision the client owns."


def klass(item: dict) -> str:
    """Ledger item -> provenance class. A confirmed item is `evidence` only when every source is a supplied document (ref d<N>)."""
    kind = item.get("kind")
    if kind == "confirmed":
        refs = [s.get("ref", "") for s in item.get("sources", [])]
        return "evidence" if refs and all(r.startswith("d") for r in refs) else "client_stated"
    return kind if kind in CLASSES else "unresolved"


def item_type(item: dict) -> str:
    return item["type"] if item.get("type") in TYPES else "rule"


# words that say an earlier answer no longer holds; without them in the quoted words, both answers are rules and a contradiction blocks
CHANGED = re.compile(r"\b(?:no longer|has changed|have changed|changed to|not any ?more)\b", re.I)
UNCHANGED = re.compile(r"(?:\b(?:nothing|not|never)\b|n't\b)[^.;!?]{0,60}\b(?:changed|no longer)\b", re.I)
FILLER = {"that", "this", "with", "from", "when", "then", "they", "them", "have", "will", "only", "into", "never", "changed", "longer"}
FIGURES = {w: str(n) for n, w in enumerate("two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(), 2)}
FIGURES.update({w: str(n) for n, w in zip(range(30, 101, 10), "thirty forty fifty sixty seventy eighty ninety hundred".split())})


def _words(text: str) -> set:
    return set(re.findall(r"[a-z0-9]{4,}", text.lower())) - FILLER


def superseded(carried: list, items: list, turns: list) -> set:
    """Ids of carried answers {id, who, quote} that this interview explicitly replaced. The model names the pair; the harness also requires a verified
    quote from the same person that itself says something changed and shares at least two words with the old answer."""
    by_n, out = {t["n"]: t for t in turns}, set()
    for c in carried:
        for i in items:
            if i["kind"] != "confirmed" or c["id"] not in i.get("replaces", []):
                continue
            for s in i.get("sources", []):
                turn = by_n.get(int(s["ref"][1:])) if s["ref"].startswith("a") else None
                if turn and str(turn.get("persona_id", "")).casefold() == c["who"].strip().casefold() and CHANGED.search(s["quote"]) \
                        and not UNCHANGED.search(turn.get("answer") or "") and len(_words(c["quote"]) & _words(s["quote"])) >= 2:
                    out.add(c["id"])
    return out


def _no_rule(r: dict, why: str) -> dict:
    return {**r, "rule_id": None, "rule_text": None, "why_no_rule": why}


def retire(record: dict, ids: set) -> dict:
    """The record with the replaced carried answers kept, and no longer rules."""
    return {**record, "requirements": [_no_rule(r, "replaced by the client's later answer") if r["id"] in ids else r for r in record["requirements"]]}


def _figures(text: str) -> set:
    return {FIGURES.get(w, w) for w in re.findall(r"\d+|[a-z]+", text.lower()) if w.isdigit() or w in FIGURES}


def release_scope(record: dict, deferrable: list) -> dict:
    """The frozen record with only mandatory requirements left as rules. Derived ones are unconfirmed. One is deferred when every quote behind it is a
    whole statement the operator listed, or one clause of it quoted from the brief. Carried answers (d<N>) are never deferred. Everything else the client
    said stays a rule; a figure that only the model's wording has is marked unconfirmed beside the client's own words."""
    bare = lambda x: _one(x).casefold().rstrip(".!? ")
    listed = [bare(x) for x in deferrable]
    clauses = {bare(c) for x in deferrable for c in re.split(r",|\band\b", x)}

    def optional(s):
        q = bare(s["quote"])
        return not s["ref"].startswith("d") and (q in listed or (s["ref"] == "brief" and q in clauses))
    out = []
    for r in record["requirements"]:
        said = " ".join(s["quote"] for s in r.get("sources", []))
        if r.get("rule_id") and r["class"] == "derived":
            r = _no_rule(r, "unconfirmed: derived by engineering, not stated by the client")
        elif r.get("rule_id") and r["sources"] and all(optional(s) for s in r["sources"]):
            r = _no_rule(r, "deferred: the operator listed this statement as optional")
        elif r.get("rule_id") and _figures(r["text"]) - _figures(said):
            text = f'{r["text"]} (the client\'s words: "{said}"; a figure these words do not contain is unconfirmed: test what the client\'s words say)'
            r = {**r, "rule_text": _one(text)[:MAX_RULE_TEXT], "note": "doubtful figure, unconfirmed: ask the client"}
        out.append(r)
    return {**record, "requirements": out}


def usable(record) -> bool:
    """A record this code can read: a dict with the current schema. Anything else yields no rules, never a guess."""
    return isinstance(record, dict) and record.get("schema") == SCHEMA and isinstance(record.get("requirements"), list)


def journey_state(items, jid: str) -> str:
    """explored: a verified exception item is linked to the journey; none_confirmed: a verified item quotes the client saying there are none; else unexplored."""
    linked = [i for i in items if i.get("journey") == jid and item_type(i) == "exception" and i["kind"] == "confirmed"]
    if any(not i.get("no_exceptions") for i in linked):
        return "explored"
    if any(i.get("no_exceptions") and any(NEG.search(s["quote"]) for s in i.get("sources", [])) for i in linked):
        return "none_confirmed"
    return "unexplored"


STAGES = ("derive", "omission", "verify")
LIMITS = "No method reliably detects omissions (research #18): this judges only what was explored, not what nobody thought to ask."


def judgement(items: list, status: str, coverage, stage_errors: list, stages_done: list, fallback: bool = False) -> dict:
    """The completeness judgement, computed here and never by a model. `sufficient` only when the run completed, every stage ran, coverage was assessed
    and nothing the client owns is still open; a failed, partial, degraded or fallback run is `undetermined` at best."""
    journeys = [{"id": i["id"], "exceptions": journey_state(items, i["id"])} for i in items if item_type(i) == "journey" and i["kind"] in ("confirmed", "derived", "delegated")]
    areas = [dict(a) for a in coverage or []]
    open_q = [{"item_id": i["id"], "text": i["text"]} for i in items if i["kind"] in ("unresolved", "conflict")]
    pending = [i["id"] for i in items if i["kind"] == "derived" and i.get("needs_client_decision")]
    undetermined = [w for w, bad in (("run status is " + str(status), status != "complete"), ("fixed-question fallback", fallback), ("a stage failed", bool(stage_errors)),
                                     ("a stage did not run", bool(set(STAGES) - set(stages_done))), ("no coverage assessment", coverage is None)) if bad]
    insufficient = [w for w, bad in (("open questions", bool(open_q)), ("decisions pending", bool(pending)), ("unresolved area", any(a.get("status") == "unresolved" for a in areas)),
                                     ("unexplored journey", any(j["exceptions"] == "unexplored" for j in journeys))) if bad]
    return {"purpose": PURPOSE, "verdict": "undetermined" if undetermined else "insufficient" if insufficient else "sufficient", "why": undetermined or insufficient,
            "areas": areas, "journeys": journeys, "open_questions": open_q, "decisions_pending": pending, "stage_errors": list(stage_errors), "limits": LIMITS}


PREFIX = {"client_stated": "C", "evidence": "E", "derived": "D"}        # the classes whose requirements the hidden checks must cover
TRIGGER_QUOTE = 200


def _one(x) -> str:
    return " ".join(str(x).split())


def _same_quote(a: str, b: str) -> bool:
    a, b = _one(a).casefold(), _one(b).casefold()
    return len(a) >= 8 and len(b) >= 8 and (a in b or b in a)


def disputed_by(items: list) -> dict:
    """{item id: [open conflict ids]} for every item an unresolved conflict puts in doubt: the items the conflict names, any item resting on one of the
    conflict's own sources (the same quote from the same source), and any derived item that rests on a disputed item. A disputed item is not checked."""
    out: dict = {}
    for c in (i for i in items if i["kind"] == "conflict"):
        for i in items:
            if i is c:
                continue
            if i["id"] in c.get("disputes", []) or any(a["ref"] == b["ref"] and _same_quote(a["quote"], b["quote"]) for a in i.get("sources", []) for b in c.get("sources", [])):
                out.setdefault(i["id"], []).append(c["id"])
    grew = True
    while grew:                                                 # a derived item stands on its triggers: if one is in doubt, so is it
        grew = False
        for i in items:
            ids = sorted({c for t in i.get("triggers", []) for c in out.get(t, [])} - set(out.get(i["id"], [])))
            if i["kind"] == "derived" and ids:
                out.setdefault(i["id"], []).extend(ids)
                grew = True
    return out


def freeze(res: dict) -> dict:
    """The requirements record, built once from a finished discovery result and stored with it. Rule ids (`C-n`, `E-n`, `D-n`, n = position among
    the requirements of that class) and rule text are fixed here and never recomputed, so a resumed run is judged against identical rules."""
    items = res.get("items") or []
    by_id, counts, eligible, reqs, disputed = {i["id"]: i for i in items}, {}, 0, [], disputed_by(items)
    for i in items:
        c = klass(i)
        counts[c] = n = counts.get(c, 0) + 1
        flagged = c == "derived" and bool(i.get("needs_client_decision"))
        req = {"id": i["id"], "class": c, "type": item_type(i), "text": i.get("text", ""), "sources": i.get("sources", []), "triggers": list(i.get("triggers", [])),
               "journey": i.get("journey"), "rule_id": None, "rule_text": None, "why_no_rule": None, "needs_client_decision": flagged,
               "decided_by": i.get("decided_by"), "note": i.get("note"), "supersedes": i.get("supersedes", [])}
        req["disputed_by"] = disputed.get(i["id"], [])
        if c not in PREFIX:
            req["why_no_rule"] = "class not checkable"
        elif req["disputed_by"]:
            req["why_no_rule"] = "disputed by " + ", ".join(req["disputed_by"])
        elif flagged:
            req["why_no_rule"] = "flagged decision"
        elif eligible >= MAX_RULES:
            req["why_no_rule"] = "over rule cap"
        else:
            text = req["text"]
            if c == "derived":
                why = "; ".join(f'"{_one(by_id[t]["sources"][0]["quote"])[:TRIGGER_QUOTE]}"' for t in req["triggers"] if by_id.get(t, {}).get("sources"))
                text = f"{text} (because: {why})" if why else text
            req["rule_id"], req["rule_text"] = f"{PREFIX[c]}-{n}", _one(text)[:MAX_RULE_TEXT]
            eligible += 1
        reqs.append(req)
    jd = res.get("judgement") or judgement(items, res.get("status", "degraded"), res.get("coverage"), res.get("stage_errors") or [], res.get("stages_done") or [])
    if any(r["why_no_rule"] == "over rule cap" for r in reqs) and jd["verdict"] == "sufficient":
        jd = {**jd, "verdict": "insufficient", "why": jd["why"] + ["over rule cap"]}
    jd = {**jd, "disputed_requirements": {k: v for k, v in disputed.items() if k in by_id}}
    return {**{k: v for k, v in res.items() if k not in ("requirements", "judgement")}, "schema": SCHEMA, "purpose": PURPOSE, "requirements": reqs, "judgement": jd}


def rules_from(record) -> dict:
    """{rule_id: text} for the hidden checks, from a frozen record. An unreadable or unknown-schema record yields no rules, never a guess."""
    return {r["rule_id"]: r["rule_text"] for r in record["requirements"] if r.get("rule_id") and r.get("rule_text")} if usable(record) else {}


def _provenance(r: dict) -> str:
    """Where one mold decision came from: DISCOVERED (cited), DERIVED (from cited facts) or DEFAULT (nobody stated it), and why."""
    quotes = "; ".join(f'{s["ref"]} "{_one(s["quote"])[:TRIGGER_QUOTE]}"' for s in r.get("sources", []) if s.get("quote"))
    if r["class"] in ("client_stated", "evidence"):
        return f"DISCOVERED | Reason: {quotes or 'no quote recorded'}"
    if r["class"] == "derived":
        return f"DERIVED | Reason: engineering consequence of {', '.join(r.get('triggers') or []) or 'no recorded trigger'}"
    said = {"delegated": "the client delegated it", "conflict": "the client's statements conflict"}.get(r["class"])
    why = r.get("note") or (f"{said}: {quotes}" if said and quotes else "no client statement supports it")
    return f"DEFAULT | Reason: {_one(why)}"


def render_record(record) -> str:
    """Markdown for the mold: the verdict, then every requirement with its class and, where it has one, the id of the rule that checks it."""
    if not usable(record):
        return ""
    jd = record["judgement"]
    out = ["\n\n## Requirements record", f"Verdict: {_one(jd['verdict'])}" + (f" ({_one('; '.join(jd['why']))})" if jd.get("why") else "") + f". Purpose: {_one(jd['purpose'])} {_one(jd['limits'])}", ""]
    for r in record["requirements"]:
        out.append(f"- [{r['rule_id'] or 'no rule: ' + _one(r['why_no_rule'])}] {r['class']} {r['type']}: {_one(r['rule_text'] if str(r.get('note')).startswith('doubtful') else r['text'])} | {_provenance(r)}")
    out += [f"- open question {q['item_id']}: {_one(q['text'])}" for q in jd["open_questions"]]
    out += [f"- decision pending (the client must decide; no rule): {_one(i)}" for i in jd["decisions_pending"]]
    return "\n".join(out) + "\n"


def trace(record, outcome: dict, evidence: dict):
    """requirement -> rule -> verdict, from the frozen record and the pipeline's own harness evidence (its verdict names failed rule ids; the checks
    themselves stay private). None when the run ended before a verdict existed or the record is unusable. Reads; changes nothing in the pipeline."""
    verdict = (evidence or {}).get("verdict")
    if not usable(record) or not isinstance(verdict, dict):
        return None
    failed = {str(f) for f in verdict.get("failed_rules") or []}
    ruled = {r["rule_id"]: r["id"] for r in record["requirements"] if r.get("rule_id")}
    return {"schema": SCHEMA, "run_id": outcome.get("run_id"), "state": outcome.get("state"), "reason": outcome.get("reason"),
            "requirements": {r["id"]: {"rule_ids": [r["rule_id"]], "failed": r["rule_id"] in failed} for r in record["requirements"] if r.get("rule_id")},
            "unruled": {r["id"]: r["why_no_rule"] for r in record["requirements"] if not r.get("rule_id")},
            "failed_requirements": sorted(ruled[f] for f in failed if f in ruled), "unmapped_failed_rules": sorted(failed - set(ruled)),
            "cases": verdict.get("cases"), "stages_reached": [k for k in ("product_inputs", "frozen", "verdict", "planted", "outcome") if k in evidence]}
