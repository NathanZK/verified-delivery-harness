"""The Halden Trail product module: the one place the generic core meets Halden rules.

This is a temporary, hand-written product for Wednesday. Friday's built app would sit where this does.
Discovery here is deterministic: targeted questions, regex extraction with explicit provenance, never a model.
"""
from __future__ import annotations

import re

from harness.halden.desk import Desk

VERSION_LABEL = {"1": "1.0.0", "2": "1.1.0"}

GENERIC_QUESTION = "What should our refund-desk software know from your side that is easy to get wrong?"

# topic name, default persona id, role/name keywords (regex, word-bounded), targeted questions (<= 500 chars each)
TOPICS = [
    ("finance", "tomas", ("financ", "approv", "limit", "controller", "account"), [
        "What is the approval limit for refunds and credits? Does an amount exactly equal to the approval limit need approval, "
        "or only amounts strictly above it, and would the same boundary apply if the limit changes?",
        "Which approval channel do approval requests go to (exact channel name), and how do decisions arrive back to us?",
        "How are the return label fee, shipping fees, repeat refunds and refund caps handled? Is anything deducted before anything else?",
    ]),
    ("operations", "rosa", ("customer operations", "operations", "head", "success", "escalat", r"\bops\b"), [
        "What does success look like for the refund desk, and which requests must always go to a person?",
        "What are your escalation criteria: when must a ticket be handed to a person rather than answered automatically?",
        "How should duplicate tickets for the same item be handled?",
        "If policy changes in the middle of a shift, do tickets opened before the change keep the old rules, or does the new policy "
        "apply to everything from then on?",
    ]),
    ("support", "ivy", ("support", "lead", "returns"), [
        "What are the return windows, how are days counted (delivery date, inclusive or not), and what happens to late returns?",
        "How are defects, final sale items, gifts, kits and missing parts handled?",
        "How should customer replies read: tone, length and signature?",
    ]),
    ("systems", "sam", ("systems", "engineer", "tech", "platform", r"\bit\b"), [
        "Which systems and tools are involved, and how should outages and retries be handled?",
        "How do duplicate or repeated events and messages behave, and how do approval decisions get delivered?",
    ]),
]

# Coded V1 constants reconciled against policy page text (never auto-changed): name -> (value, [regex with one number group])
_RECON = {
    "approval_limit_250": (250, [r"approv\w*[^.\n]{0,80}?\$\s?(\d[\d,]*)", r"\$\s?(\d[\d,]*)[^.\n]{0,40}?approv"]),
    "label_fee_8": (8, [r"label[^.\n]{0,60}?\$\s?(\d+)"]),
    "deduction_15pct": (15, [r"(?:deduct\w*|restock\w*|late)[^.\n]{0,60}?(\d+)\s?%"]),
    "window_30_days": (30, [r"(?:window|within|return\w*)[^.\n]{0,40}?(\d+)[- ]days?"]),
    "late_last_day_60": (60, [r"late[^.\n]{0,60}?(\d+)\s?days?", r"days?\s?\d+\s?(?:-|to|–)\s?(\d+)"]),
    "defect_365_days": (365, [r"defect\w*[^.\n]{0,60}?(\d+)\s?days?", r"(\d+)\s?days?[^.\n]{0,40}?defect"]),
    "max_returns_3": (3, [r"(?:more than|over|exceed\w*)\s?(\d+)\s?(?:prior |previous )?returns?"]),
}

_STRICT = re.compile(
    r"strictly\s+(?:above|over|more|greater|higher)|only\s+(?:amounts?\s+|refunds?\s+)?(?:strictly\s+)?(?:above|over|more than|greater)"
    r"|exactly[^.]{0,80}?(?:does\s?n.t|do\s?n.t|does not|do not|not)\s+(?:need|require)"
    r"|exactly[^.]{0,80}?no approval|(?:equal|equals)[^.]{0,60}?(?:does\s?n.t|does not|not)\s+(?:need|require)")
_INCLUSIVE = re.compile(
    r"at or above|or more|inclusive|exactly(?![^.]{0,80}?(?:not|n.t|no)\s)[^.]{0,80}?(?:need|require)s?\s+approval"
    r"|(?:equal|equals)(?![^.]{0,60}?(?:not|n.t|no)\s)[^.]{0,60}?(?:need|require)s?\s+approval")


def classify_boundary(text: str) -> str:
    """strict | inclusive | unresolved, from the wording only. Contradictory or silent text stays unresolved."""
    t = re.sub(r"(?<=\d)[.,](?=\d)", "", (text or "").lower().replace("’", "'"))     # "$150.00" must not end a sentence
    s, i = bool(_STRICT.search(t)), bool(_INCLUSIVE.search(t))
    return "strict" if s and not i else "inclusive" if i and not s else "unresolved"


def _walk_ids(obj, out: dict):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("ticket_id", "order_id") and isinstance(v, str) and v:
                out.setdefault(k, v)
            else:
                _walk_ids(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_ids(v, out)


def _kw_match(person: dict, keywords) -> bool:
    hay = f"{person.get('role', '')} {person.get('name', '')}".lower()
    return any(re.search(k, hay) for k in keywords)


def recognises_holiday_change(text: str) -> bool:
    """CHG-5: the holiday change order carries all three elements: a 45-day window, a 10 percent late-credit bonus and a $150 approval
    limit. Tolerates wording: digits or words ("45" / "forty-five", "10%" / "ten percent" / "10 per cent", "$150" / "$150.00" /
    "150 dollars" / "USD 150" / "one hundred and fifty dollars"). It does not parse the Nov 15 - Dec 31 dates (the policy holds them)."""
    t = re.sub(r"[\u2010-\u2015]", "-", text.lower())
    t = re.sub(r"\s+", " ", t)
    window = re.search(r"(?<![\d.])(45|forty[- ]?five)(?!\d|,\d)", t)
    bonus = re.search(r"(?<![\d.])(10|ten)(?:\.0+)? ?(%|percent|per ?cent|pct)", t)
    limit = re.search(r"((\$|us\$|usd) ?150(\.0+)?(?!\d|,\d)|(?<![\d.])150(\.0+)? ?(dollars|usd|us dollars|bucks)|one hundred (and )?fifty( dollars| usd)?(?!\w))", t)
    return bool(window and bonus and limit)


class HaldenProduct:
    name = "Halden Trail refund desk"

    def version_label(self, policy_version: str) -> str:
        return VERSION_LABEL.get(policy_version, policy_version)

    # ---- discovery ---------------------------------------------------------------------------
    def plan_questions(self, people: list[dict]):
        """-> (asks [(persona, topic, question)], topics not asked). People: dicts with id, name, role."""
        asks, not_asked, used = [], [], set()
        if not people:                                   # unreadable view: fall back to the default personas
            for topic, pid, _, qs in TOPICS:
                asks += [(pid, topic, q) for q in qs]
            return asks, not_asked
        ids = {p["id"] for p in people}
        chosen = {}
        for topic, pid, _, _ in TOPICS:
            if pid in ids:
                chosen[topic] = pid; used.add(pid)
        for topic, pid, kws, _ in TOPICS:
            if topic not in chosen:
                m = next((p["id"] for p in people if p["id"] not in used and _kw_match(p, kws)), None)
                if m:
                    chosen[topic] = m; used.add(m)
        for topic, _, _, qs in TOPICS:
            if topic in chosen:
                asks += [(chosen[topic], topic, q) for q in qs]
            else:
                not_asked.append(topic)
        asks += [(p["id"], "generic", GENERIC_QUESTION) for p in people if p["id"] not in used]
        return asks, not_asked

    def extract(self, answers: list[dict], pages: list[dict]) -> tuple[dict, dict]:
        """Deterministic findings with provenance, and the V1-constant reconciliation."""
        findings = {"approval_boundary": {"value": "unresolved", "source": "default (unresolved)"}}
        for a in answers:
            if a["topic"] == "finance" and a["status"] == "answered":
                v = classify_boundary(a["answer"])
                if v != "unresolved" and findings["approval_boundary"]["value"] == "unresolved":
                    findings["approval_boundary"] = {"value": v, "source": f"answer:{a['persona']}"}
                m = next((c for c in re.findall(r"[a-z0-9_-]*approval[a-z0-9_-]*", a["answer"].lower()) if "-" in c or "_" in c), None)
                if m and "approval_channel" not in findings:
                    findings["approval_channel"] = {"value": m.strip("-_"), "source": f"answer:{a['persona']}"}
        texts = [(f"answer:{a['persona']}", a["answer"]) for a in answers if a["status"] == "answered"] + \
                [(f"policy:{p['page']}", p["text"]) for p in pages]
        recon = {}
        for name, (val, pats) in _RECON.items():
            found = {}
            for src, txt in texts:
                for pat in pats:
                    for m in re.finditer(pat, txt.lower()):
                        try:
                            found.setdefault(int(m.group(1).replace(",", "")), src)
                        except ValueError:
                            pass
            if name == "defect_365_days" and any(re.search(r"(?:one|1)[- ]year|12 months", t.lower()) for _, t in texts):
                found.setdefault(365, "year wording")
            recon[name] = ({"status": "confirmed", "source": found[val]} if val in found else
                           {"status": "contradicted", "seen": sorted(found)} if found else {"status": "not found"})
        return findings, recon

    def mold(self, discovery: dict) -> str:
        d = discovery or {}
        out = ["# Halden Trail mold (hand-written product)", "",
               "Source: the Week 2 brief (policy v1 R1-R12, ten examples, change order) plus the discovery below.", "",
               "## Confirmed by discovery (with source)"]
        confirmed = [(k, f) for k, f in (d.get("findings") or {}).items() if f.get("source") != "default (unresolved)"]
        out += [f"- {k} = {f['value']} (source: {f['source']})" for k, f in confirmed] or ["- (nothing confirmed beyond the brief)"]
        out += ["", "## Unresolved (defaults apply)"]
        out += [f"- {k}: unresolved; default is {'strict (strictly above the limit)' if k == 'approval_boundary' else 'the brief'}"
                for k, f in (d.get("findings") or {}).items() if f.get("source") == "default (unresolved)"]
        out += ["", "## Reconciliation of coded V1 constants against discovered text"]
        out += [f"- {k}: {v['status']}" for k, v in (d.get("reconcile") or {}).items()]
        out += ["", "## Assumptions / marked defaults (not stated in the brief)",
                "- DEFAULT: the holiday window is Nov 15 - Dec 31 of the change order's year; days 46-60 on a holiday order get store credit (R2).",
                "- DEFAULT: the R7 15% deduction is taken before the label fee.",
                "- DEFAULT: injury or legal wording goes to a person even before identification (R11 before R9).",
                "- DEFAULT: gift plus defect: replacement, then store credit, never cash.",
                "- DEFAULT: 'more than 3 returns' counts the prior returns the help desk reports.",
                "- DEFAULT: a rejected approval moves no money and hands the ticket to a person.",
                "- DEFAULT: under v2 an amount exactly equal to the limit follows the same boundary as v1 (strictly above) unless finance confirmed otherwise.",
                "", "## Discovery answers"]
        for a in d.get("answers") or []:
            out += [f"### {a['persona']} ({a['topic']})", f"Q: {a['question']}", f"A: {a['answer']}", ""]
        for t in d.get("not_asked") or []:
            out += [f"(topic not asked, no matching person: {t})"]
        return "\n".join(out)

    # ---- checks ------------------------------------------------------------------------------
    def schema_mismatches(self, tools: dict) -> list[str]:
        from harness.halden.adapters import schema_mismatches
        return schema_mismatches(tools)

    def service_tools(self) -> set:
        from harness.halden.adapters import EXPECTED_ARGS
        return set(EXPECTED_ARGS)

    def change_question(self):
        return ("tomas", "Under the new $150 approval limit, does a refund or credit of exactly $150.00 need approval?")

    def classify_boundary(self, text: str) -> str:
        return classify_boundary(text)

    def practice(self, w, tools: dict, order_id: str, ids: dict, record) -> list[str]:
        """Representative calls on the PRACTICE copy. record(name, value). Returns REQUIRED failures only."""
        from harness.halden import adapters as ad
        fails = []
        for t in ("payments_refund", "payments_credit", "teamchat_request_approval"):
            prop = ((tools.get(t) or {}).get("properties") or {}).get("amount")
            typ = (prop or {}).get("type") if isinstance(prop, dict) else None
            if typ == "integer":
                record("units." + t, "cents (schema)")
            elif typ:
                record("units." + t, f"unconfirmed: schema type {typ!r}")
                record("units_unconfirmed", t)
            else:
                record("units." + t, "no amount type in schema")

        last_err = [""]

        def call(name, args, key=None, **k):
            try:
                r = w.call(name, args, key=key, copy="practice")
                record(f"smoke.{name}", {"ok": True, "shape": r})
                return r
            except Exception as e:
                last_err[0] = f"{type(e).__name__}: {e}"[:200]
                record(f"smoke.{name}", {"ok": False, "err": last_err[0]})
                return None

        def have(n):
            return n in tools
        if have("policy_list"):
            call("policy_list", {})
        if have("teamchat_post"):
            props = (tools["teamchat_post"] or {}).get("properties") or {}
            field = next((f for f in ("text", "message", "body") if f in props), "text")
            args = {"channel": "refund-approvals", field: f"practice check {order_id}"}
            r1 = call("teamchat_post", args, key=f"practice-{order_id}-post")
            r2 = call("teamchat_post", args, key=f"practice-{order_id}-post")
            if r1 is not None and r2 is not None:
                record("idempotency.teamchat_post", "responses equal" if r1 == r2 else "responses differ")
        if have("teamchat_request_approval"):
            args = ad.approval_args("refund-approvals", 100, ids.get("ticket_id") or order_id, f"practice check {order_id}")
            missing = [f for f in ((tools["teamchat_request_approval"] or {}).get("required") or []) if f not in args and f != "idempotency_key"]
            if missing:                                    # never invent a value for a required field
                record("approval", f"not exercised (requires {', '.join(missing)})")
                r = None
            else:
                r = call("teamchat_request_approval", args, key=f"practice-{order_id}-approval")
                if r is None:
                    fails.append(f"practice approval refused: {last_err[0]}")
            if r is not None:
                aid = ad.dig(r, "approval_id", "id", "approval.id", "approval.approval_id")
                if aid is None:
                    fails.append("teamchat_request_approval returned no approval id")
                else:
                    record("approval.id", str(aid))
                    if have("teamchat_get_approval"):
                        g = call("teamchat_get_approval", {"approval_id": str(aid)})
                        if g is not None:
                            record("approval.status", ad.dig(g, "status", "decision", "approval.status"))
        if ids.get("ticket_id") and have("helpdesk_get_ticket"):
            r = call("helpdesk_get_ticket", {"ticket_id": ids["ticket_id"]})
            if r is not None:
                try:
                    ad.ticket_from_get(r, ids["ticket_id"])
                except Exception as e:
                    fails.append(f"helpdesk_get_ticket sample did not parse: {type(e).__name__}: {e}"[:200])
        if ids.get("order_id") and have("payments_get_order"):
            r = call("payments_get_order", {"order_id": ids["order_id"]})
            if r is not None:
                try:
                    ad.order_from_response(r)
                except Exception as e:
                    fails.append(f"payments_get_order sample did not parse: {type(e).__name__}: {e}"[:200])
        return fails

    @staticmethod
    def sample_ids(*blobs) -> dict:
        out: dict = {}
        for b in blobs:
            _walk_ids(b, out)
        return out

    # ---- change order ------------------------------------------------------------------------
    def change_from_text(self, text: str, virtual_now: str, findings: dict | None = None):
        """CHG-5: v2 only when the text carries all three expected elements."""
        if recognises_holiday_change(text or ""):
            from harness.vtime import parse_virtual
            params = {"year": parse_virtual(virtual_now).year}
            if ((findings or {}).get("approval_boundary") or {}).get("value") == "inclusive":
                params["approval_inclusive"] = True
            return {"version": "2", "params": params}
        return None

    def make_desk(self, store, world, run_id, emit):
        return Desk(store, world, run_id, emit)
