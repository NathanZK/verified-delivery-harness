"""What every coding-agent adapter shares: its error type, the two places a process is started, and the costly-model guard.
Kept apart from agent.py so adapters can import it without importing each other."""
from __future__ import annotations

import os
import subprocess


class AgentError(Exception):
    """`code` (optional) is the machine-readable reason. `bad_answer`: the model's own output could not be used (a task failure);
    `provider_<kind>` (quota, auth, timeout, unavailable, invalid): the provider failed; `budget_calls` / `budget_usd`: a limit stopped it."""

    def __init__(self, *args, code: str = ""):
        super().__init__(*args)
        if code:
            self.code = code


# The only two places a coding-agent process is started. Tests replace both (tests/conftest.py) so no test can run a real agent.
def spawn(*a, **k):
    return subprocess.Popen(*a, **k)


def run_cmd(*a, **k):
    return subprocess.run(*a, **k)


# Models whose id contains one of these names cost real quota. Adapters refuse them unless the owner sets VDH_ALLOW_COSTLY=1
# (only for the one explicit smoke test and the live run); routine development and CI never set it.
COSTLY_ENV, ALLOW_COSTLY_ENV = "COSTLY_MODELS", "VDH_ALLOW_COSTLY"


def refuse_costly(model: str, env=None):
    env = os.environ if env is None else env
    names = [n.strip().lower() for n in (env.get(COSTLY_ENV) or "sonnet,opus,xhigh").split(",") if n.strip()]
    if env.get(ALLOW_COSTLY_ENV) != "1" and any(n in (model or "").lower() for n in names):
        raise AgentError(f"costly_model_blocked: {model!r} needs {ALLOW_COSTLY_ENV}=1 (set only by the owner for an explicit check)")
