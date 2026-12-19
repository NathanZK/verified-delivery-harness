"""The product seam: the one place the generic core meets a client's business rules.

A product is any object with the attributes below; `Core` never imports client code. To build for a client, write a module with
a class like `NullProduct`, then point `HARNESS_PRODUCT=package.module:Class` at it. There is NO default: an unset HARNESS_PRODUCT refuses to
start (`HARNESS_PRODUCT=null` is the explicit opt-in to the do-nothing NullProduct). The harness interprets none of the product's domain
semantics; it validates the shape below, records what it received, and fails closed (ProductError) when a required input is absent or malformed.

  name            str; its first word names the mold file under evidence/
  notes           str; the release note reported with mark_build_complete
  tools           harness.world.Tools; which world tools mutate state, are consequential (their success must be confirmed) or are worth recording the shape of
  version_label(v)                 -> the label the world is told for internal version `v` ("1" is the first)
  mold(discovery)                  -> markdown describing what was built, and what discovery found
  change_from_text(text, now)      -> {"version", "params"} for a recognised change order, else None
  make_desk(store, world, run, emit) -> a desk (below)
  plan_questions(personas)         -> optional: ([(persona_id, topic, question)], not_asked); fixed questions when the model fails
  rules(brief, findings)           -> required for PIPELINE=1: {rule_id: text}, the acceptance criteria the hidden checks must cover; none => the build is refused
  high_risk(rules)                 optional: the ids (from that dict) of the rules whose failure is costly. Every case checking one is executed at least twice,
                                   separately, and release needs both on record. The harness gives the label no other meaning; no method => none is high-risk
  rules_version                    str, optional: the product's own version of those rules (recorded beside their digest)
  rules_source                     str, optional: where the rules come from (provenance: a document, a person, a commit); recorded, never interpreted
  instructions                     str, optional: how to build and test it (shown to the builder; the harness runs only its fixed visible-test command)
  constraints                      dict, optional: {"budget_seconds", "budget_agent_runs"}; can only tighten the harness's own budget, never raise it
  app                              str "module:function", optional: the entry point the BUILT code must provide (the product's instructions/rules say so). With PIPELINE=1
                                   the released snapshot is run as a process (harness/apphost.py) and every delivery, event and change order goes to it instead of the desk.
                                   `function(message, world) -> dict`; message is {"op": "deliver", "kind", "request_id", "payload", "virtual_now"} (reply
                                   {"status": handled|deferred|rejected, "summary"}) or {"op": "event", "type", "data", "msg_id"} (reply {"handled": bool}; msg_id is the world delivery id, to dedupe on); `world.call(tool, args)`
                                   is its only way to the world, and a mutating tool needs an `idempotency_key` in args

A desk answers one run's deliveries and events:

  handle_delivery(kind, request_id, payload, virtual_now) -> Result, or None for a kind it does not handle
  handle_event(event_type, data)  -> True if the world webhook was handled
  retry_pending()                 -> finish work an earlier crash or timeout left half done (idempotent)
"""
from __future__ import annotations

import hashlib
import math
import importlib
import json
import re
from dataclasses import dataclass, field

from harness.world import Tools

APP_ENTRY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
RULE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_RULES, MAX_RULE_TEXT, MAX_FIELD = 200, 4000, 4000
CONSTRAINT_KEYS = ("budget_seconds", "budget_agent_runs")
REQUIRED_METHODS = ("version_label", "mold", "change_from_text", "make_desk")


class ProductError(Exception):
    """A product input is missing, unknown or malformed. `code` is a short reason the order is refused with; the message names no value."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def validate_product(p) -> object:
    if not isinstance(getattr(p, "name", None), str) or not p.name.strip():
        raise ProductError("bad_product", "a product needs a non-empty string `name`")
    for m in REQUIRED_METHODS:
        if not callable(getattr(p, m, None)):
            raise ProductError("bad_product", f"a product needs a callable `{m}`")
    if not isinstance(getattr(p, "tools", Tools()), Tools):
        raise ProductError("bad_product", "`tools` must be a harness.world.Tools")
    app = getattr(p, "app", None)
    if app is not None and not (isinstance(app, str) and APP_ENTRY.fullmatch(app)):
        raise ProductError("bad_product", "`app` must look like module:function")
    return p


def load_product(spec: str):
    """HARNESS_PRODUCT -> a validated product instance. `package.module:Class` selects one; `null` is the explicit do-nothing product.
    An empty or unresolvable value is an error: there is no silent fallback to an unrelated default."""
    spec = (spec or "").strip()
    if not spec:
        raise ProductError("no_product", "HARNESS_PRODUCT is not set (package.module:Class, or `null` for the do-nothing product)")
    if spec == "null":
        return NullProduct()
    module, sep, attr = spec.partition(":")
    if not sep or not module or not attr:
        raise ProductError("unknown_product", "HARNESS_PRODUCT must look like package.module:Class")
    try:
        cls = getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError) as e:
        raise ProductError("unknown_product", f"{type(e).__name__} resolving the product") from None
    return validate_product(cls())


@dataclass(frozen=True)
class ProductInputs:
    """What the harness received from the product for one build, as recorded in the ledger and the evidence. Domain meaning stays in `rules`' text."""
    rules: dict
    digest: str                 # sha256 of the canonical rules: the identity of the acceptance criteria this build was judged against
    version: str = ""
    source: str = ""
    instructions: str = ""
    constraints: dict = field(default_factory=dict)
    high_risk: tuple = ()       # rule ids the product names high-risk, sorted
    evidence: dict | None = None    # rule id -> the client's quoted words behind it; None: the product's rules are their own source

    def record(self) -> dict:
        return {"rules_digest": self.digest, "rules_version": self.version, "rules_source": self.source, "rule_ids": sorted(self.rules),
                "high_risk_rules": list(self.high_risk), "constraints": dict(self.constraints)}


def rules_digest(rules: dict) -> str:
    return hashlib.sha256(json.dumps(rules, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def validate_rules(rules) -> dict:
    if not isinstance(rules, dict) or not rules:
        raise ProductError("no_rules", "the product defines no rules to check")
    if len(rules) > MAX_RULES:
        raise ProductError("bad_rules", f"more than {MAX_RULES} rules")
    for k, v in rules.items():
        if not isinstance(k, str) or not RULE_ID.fullmatch(k):
            raise ProductError("bad_rules", "a rule id must match " + RULE_ID.pattern)
        if not isinstance(v, str) or not v.strip() or len(v) > MAX_RULE_TEXT:
            raise ProductError("bad_rules", f"rule {k!r} needs non-empty text of at most {MAX_RULE_TEXT} characters")
    return dict(rules)


def _text(p, name) -> str:
    v = getattr(p, name, "")
    if not isinstance(v, str) or len(v) > MAX_FIELD:
        raise ProductError("bad_product", f"`{name}` must be a string of at most {MAX_FIELD} characters")
    return v


def resolve_inputs(product, brief: str, findings) -> ProductInputs:
    """The acceptance criteria and optional instructions/constraints this product supplies for this build, validated. Raises ProductError."""
    fn = getattr(product, "rules", None)
    if not callable(fn):
        raise ProductError("no_rules", "the product defines no rules to check")
    try:
        rules = validate_rules(fn(brief, findings))
    except ProductError:
        raise
    except Exception as e:                                    # a product's own failure is a refusal, never a build on guessed rules
        raise ProductError("rules_failed", type(e).__name__) from None
    constraints = getattr(product, "constraints", None) or {}
    if not isinstance(constraints, dict) or set(constraints) - set(CONSTRAINT_KEYS) \
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in constraints.values()) \
            or not float(constraints.get("budget_agent_runs", 1)).is_integer():
        raise ProductError("bad_constraints", f"constraints may only set positive numbers for {list(CONSTRAINT_KEYS)}")
    return ProductInputs(rules, rules_digest(rules), _text(product, "rules_version"), _text(product, "rules_source"), _text(product, "instructions"), dict(constraints),
                         _high_risk(product, rules), _evidence(product, findings))


def _evidence(product, findings) -> dict | None:
    fn = getattr(product, "evidence", None)
    if fn is None:
        return None
    try:
        return dict(fn(findings))
    except Exception:
        return {}           # unreadable evidence supports nothing: no critical rule is then escalated


def _high_risk(product, rules: dict) -> tuple:
    """The product's high-risk rule ids. A declaration that cannot be read exactly refuses the build: a typo must not silently drop protection."""
    fn = getattr(product, "high_risk", None)
    if fn is None:
        return ()
    try:
        ids = fn(dict(rules))
        if not isinstance(ids, (list, tuple, set, frozenset)) or not all(isinstance(i, str) and i in rules for i in ids):
            raise ProductError("bad_risk", "`high_risk` must return ids of the product's own rules")
    except ProductError:
        raise
    except Exception as e:
        raise ProductError("bad_risk", type(e).__name__) from None
    return tuple(sorted(set(ids)))


@dataclass
class Result:
    status: str                 # handled | deferred | rejected (the delivery contract's statuses)
    summary: str
    version: str = "1"          # internal version that served it; the core turns it into version_label
    clauses: tuple = ()         # rule ids applied, kept in the delivery evidence


class NullDesk:
    """Acknowledges every delivery and does nothing: the smallest desk that satisfies the contract."""

    def __init__(self, store, world, run_id, emit):
        self.store, self.world, self.run_id, self.emit = store, world, run_id, emit

    def handle_delivery(self, kind, request_id, payload, virtual_now):
        return None

    def handle_event(self, event_type, data) -> bool:
        return False

    def retry_pending(self):
        return None


class NullProduct:
    name = "Generic product"
    notes = "Product-neutral harness build: acknowledges deliveries, performs no actions."
    tools = Tools()

    def version_label(self, version: str) -> str:
        return {"1": "1.0.0"}.get(version, version)

    def mold(self, discovery: dict) -> str:
        return "# Generic product mold\n\nNo client rules are built in. Replace NullProduct with a client product (harness/product.py)."

    def change_from_text(self, text: str, virtual_now: str, findings: dict | None = None):
        return None

    def make_desk(self, store, world, run_id, emit):
        return NullDesk(store, world, run_id, emit)


DEPLOYED_APP = """Write `app.py` in the workspace root, standard library only. Put the pytest tests in a separate file, `test_app.py`, also in the
workspace root: pytest does not collect tests written inside `app.py`.
The harness runs the released code as a process and calls `app.handle(message: dict, world) -> dict` for each message:
- {"op": "deliver", "kind", "request_id", "payload", "virtual_now"}: answer {"status": "handled" | "deferred" | "rejected", "summary": str}.
  The same request_id can arrive again: the second answer must change nothing in the world. Dates are counted from `virtual_now`, never the clock.
- {"op": "event", "type", "data", "msg_id"}: answer {"handled": bool}; the same event can arrive twice or out of order, so deduplicate on msg_id and the event's own ids.
`world.call(tool, args)` is the app's only way to the client's systems (the tools and their argument schemas are listed in the brief). Every call that
changes something must pass an `idempotency_key` in `args` derived from the business action (not a random value), so a retry repeats the same key.
A service may answer 503: retry with the same key. Keep each decision a pure function the hidden checks can call: public (no leading underscore),
at module level, taking and returning only JSON values, and name its module and function in the code's docstrings. Read ids, amounts, dates and other
business facts from the message and from the world's tools; never invent or hard-code them. When a fact cannot be read, defer instead of acting.
Build the smallest safe product: the client rules must work. A request the app does not support, or cannot classify with certainty, is answered
`deferred` with no changing call. Never treat one kind of request as another."""


class DiscoveredProduct(NullProduct):
    """A client the repository has never seen. The acceptance criteria are the frozen discovery record and nothing else
    (harness/requirements.py::rules_from): no usable record means no rules, and the build is refused. Every change order is
    rebuilt from the original order plus the change text, so the product needs PIPELINE=1 (the built app serves; there is no desk)."""
    name = "Discovered product"
    notes = "Built from the client's own answers; acceptance criteria are the frozen discovery record."
    rules_source = "discovery: the client's people (ask_person), frozen requirements record"
    app = "app:handle"
    instructions = DEPLOYED_APP
    requires_pipeline = True

    def version_label(self, version: str) -> str:
        return f"{version}.0.0" if str(version).isdigit() else str(version)

    def mold(self, discovery: dict) -> str:
        return "# Discovered product mold\n\nThe client's requirements come from discovery; see the requirements record below."

    def rules(self, brief, findings):
        from harness.requirements import rules_from          # requirements imports this module
        record = (findings or {}).get("requirements") if isinstance(findings, dict) else None
        return rules_from(record) if isinstance(record, dict) else {}

    def evidence(self, findings):
        record = (findings or {}).get("requirements") if isinstance(findings, dict) else None
        reqs = record.get("requirements") if isinstance(record, dict) else None
        out = {}
        for r in reqs or []:
            quotes = "; ".join(f'{s["ref"]} "{s["quote"]}"' for s in r.get("sources", []) if s.get("quote"))
            if r.get("rule_id") and quotes and r.get("class") in ("client_stated", "evidence"):
                out[r["rule_id"]] = quotes
        return out

    def high_risk(self, rules):
        return list(rules)          # nothing here can tell which of an unseen client's rules are costly to get wrong, so all of them are

    def change_from_text(self, text, virtual_now, findings=None):
        return {"version": "next", "params": {}} if isinstance(text, str) and text.strip() else None
