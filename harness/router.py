"""The router: which agent and model serve a role, and whether the model that actually ran is acceptable. Pure; no I/O; no agent internals.

Configuration only (HARNESS_ROUTES, a JSON object): role -> {"agent": <adapter name>, "model": <requested model>, "effort": <optional>,
"accepts": [<actual model ids the agent's own records show for that model>]}. Nothing here names an agent or model. `accepts` is copied from a
capability-check record (harness/agent_check.py). The pipeline needs the roles in REQUIRED; any other role (for example a manual `review`)
may be present and is never resolved by the pipeline.

Deliberately not here: ranking, scoring, fallbacks, cost optimisation, provider discovery.

identity_check(route, record) accepts an invocation only when the agent that ran is the routed one, its model ids came from its own execution
record (not from the request), and every one is in `accepts`. Separation compares ACTUAL ids: no id seen on the `checks` role may ever be seen
on another required role, whichever alias asked for it.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

REQUIRED = ("checks", "analyse", "plan", "implement")
CHECKS = "checks"
ESCALATE = "implement.escalate"       # optional: ONE more implement attempt on an explicitly named stronger model (harness/build.py)
TIERS = ("free", "lowcost", "premium")


class RouteError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


class IdentityError(Exception):
    """The invocation's model identity is unacceptable. The pipeline maps it to outcome `model_substituted`."""
    code = "model_substituted"


@dataclass(frozen=True)
class Route:
    role: str
    agent: str
    model: str
    effort: str | None
    accepts: tuple
    tier: str | None = None            # escalation route only: which spending budget it draws on
    max_price: dict | None = None      # escalation route only: {"in", "out"} USD per million tokens, the most it may cost


class Routes:
    def __init__(self, routes: dict[str, Route]):
        self._r = routes

    def resolve(self, role: str) -> Route:
        if role not in self._r:
            raise RouteError("bad_routes", f"no route for role {role!r}")
        return self._r[role]

    def optional(self, role: str) -> Route | None:
        return self._r.get(role)

    def roles(self) -> list[str]:
        return sorted(self._r)


def _norm(s) -> str:
    return str(s).strip().lower()


def load_routes(raw, adapters) -> Routes:
    """Parse and validate. `raw` is the JSON text or an already parsed dict; `adapters` the names of the registered adapters."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise RouteError("bad_routes", "HARNESS_ROUTES is not valid JSON") from None
    if not isinstance(raw, dict):
        raise RouteError("bad_routes", "HARNESS_ROUTES must be a JSON object")
    routes = {}
    for role, c in raw.items():
        if not isinstance(c, dict) or not isinstance(c.get("agent"), str) or not isinstance(c.get("model"), str) or not c["model"].strip():
            raise RouteError("bad_routes", f"route {role!r} needs a string `agent` and a non-empty string `model`")
        if c["agent"] not in set(adapters):
            raise RouteError("bad_routes", f"route {role!r}: unknown agent {c['agent']!r}; available {sorted(adapters)}")
        acc = c.get("accepts")
        if not isinstance(acc, list) or not acc or not all(isinstance(a, str) and a.strip() for a in acc):
            raise RouteError("bad_routes", f"route {role!r} needs a non-empty `accepts` list (from a capability check)")
        if c.get("effort") is not None and not isinstance(c["effort"], str):
            raise RouteError("bad_routes", f"route {role!r}: `effort` must be a string")
        tier, price = c.get("tier"), c.get("max_price")
        if role == ESCALATE:
            if tier not in TIERS:
                raise RouteError("bad_routes", f"route {role!r} needs `tier`, one of {list(TIERS)}")
            if price is not None and not (isinstance(price, dict) and set(price) == {"in", "out"} and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v < 1000 for v in price.values())):
                raise RouteError("bad_routes", f"route {role!r}: `max_price` must be {{\"in\": <usd/Mtok>, \"out\": <usd/Mtok>}}")
        elif tier is not None or price is not None:
            raise RouteError("bad_routes", f"route {role!r}: only {ESCALATE!r} takes `tier` and `max_price`")
        routes[role] = Route(role, c["agent"], c["model"], c.get("effort"), tuple(acc), tier, price)
    missing = [r for r in REQUIRED if r not in routes]
    if missing:
        raise RouteError("bad_routes", f"missing route(s): {', '.join(missing)}")
    builder = {_norm(x) for r in (*REQUIRED, ESCALATE) if r != CHECKS and r in routes for x in (routes[r].model, *routes[r].accepts)}
    mine = {_norm(x) for x in (routes[CHECKS].model, *routes[CHECKS].accepts)}
    if builder & mine:
        raise RouteError("model_overlap_config", "the checks route shares a model with another required role")
    return Routes(routes)


def identity_check(route: Route, record: dict) -> tuple:
    """The actual model ids of an invocation, or IdentityError."""
    if record.get("identity_source") != "execution_record":
        raise IdentityError(f"unverifiable: the model was not read from the agent's execution record (source {record.get('identity_source')!r})")
    used = tuple(record.get("models_used") or ())
    if not used:
        raise IdentityError("unverifiable: the agent recorded no model")
    if record.get("harness") != route.agent:
        raise IdentityError(f"agent {record.get('harness')!r} ran instead of {route.agent!r}")
    allowed = {_norm(a) for a in route.accepts}
    bad = [m for m in used if _norm(m) not in allowed]
    if bad:
        raise IdentityError(f"model {bad} is not an accepted identity of {route.model!r} for role {route.role!r}")
    return used


class Separation:
    """Actual ids seen so far in one run: the checks role versus every other role. observe() raises the moment they meet."""

    def __init__(self):
        self.checks: set[str] = set()
        self.other: set[str] = set()

    def observe(self, role: str, actual) -> None:
        mine, theirs = (self.checks, self.other) if role == CHECKS else (self.other, self.checks)
        ids = {_norm(m) for m in actual}
        if ids & theirs:
            raise IdentityError(f"separation: model(s) {sorted(ids & theirs)} are used by both the checks role and another role")
        mine |= ids

    def snapshot(self) -> dict:
        return {"checks": sorted(self.checks), "other": sorted(self.other)}

    @classmethod
    def restore(cls, snap: dict | None) -> "Separation":
        s = cls()
        if snap:
            s.checks, s.other = set(snap.get("checks", [])), set(snap.get("other", []))
        return s
