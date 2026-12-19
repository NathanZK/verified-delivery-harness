"""Runtime configuration from the environment. Secrets live only in the environment, never in git."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _clamp(v, default, lo, hi) -> int:
    try:
        n = int(v) if v not in (None, "") else default
    except ValueError:
        n = default
    return max(lo, min(hi, n))


@dataclass
class Config:
    signing_secret: str = ""            # endpoint registration secret (whsec_...), for calls from Sim Hours to us
    public_base_url: str = ""           # public https address, used to build the release webhook_url
    db_path: str = "data/harness.db"
    evidence_dir: str = "."             # deliveries/, conversations/, mold/, RELEASES.md are written under here
    repo_dir: str = "."                 # git repository whose HEAD is reported as commit_sha
    repo_url: str = ""
    name: str = "verified-delivery-harness"
    version: str = "1.0.0"
    deliver_budget_s: float = 45.0
    webhook_wait_s: float = 8.0
    port: int = 8000
    retry_base_s: float = 1.0           # backoff base for mark_build_complete / report_change_live
    change_deadline_s: float = 600.0
    build_deadline_s: float = 1800.0    # transient failures of mark_build_complete are retried this long (the world allows hours)
    build_refusal_retries: int = 3      # a refused mark_build_complete is retried this many times (its meaning is undocumented), then fails
    allow_dirty: bool = False           # ALLOW_DIRTY=1: report a commit even when the served code differs from it (never for a real run)
    transport: str = "relay"            # "relay" (outbound MCP to Sim Hours) or "https" (inbound front door)
    relay_url: str = ""
    relay_key: str = ""                  # swrelay.v1... secret: environment only, never logged
    relay_pollers: int = 2               # 1..4
    relay_wait_s: int = 20               # 0..25
    discovery: bool = False              # DISCOVERY=1: ask the client's people (model-driven) before building; off keeps the brief-only behaviour
    discovery_max_questions: int = 20    # harness ceiling, itself capped at the world's 60 per order
    discovery_deadline_s: float = 600.0
    discovery_model_source: str = "agent"   # DISCOVERY_MODEL_SOURCE=agent|api. Default `agent` (no harness key). GEMINI_API_KEY alone does NOT select `api`: set it explicitly
    discovery_agent_model: str = ""      # DISCOVERY_AGENT_MODEL: the model the coding agent is asked for; unset means no discovery model on the agent source
    carried_answers_file: str = ""       # HARNESS_CARRIED_ANSWERS_FILE: JSON [{"who", "quote"}], client answers from an earlier interview; each is a checked rule
    reference_file: str = ""             # HARNESS_REFERENCE_FILE: operator context for discovery and the builder; never quotable, never a rule
    deferrable_file: str = ""            # HARNESS_DEFERRABLE_FILE: JSON list of client statements that are optional scope; recorded, never a release rule
    pipeline: bool = False               # PIPELINE=1: build through harness/pipeline.py (routed agents, hidden checks, gated release); off = brief-only behaviour

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ
        source = (e.get("DISCOVERY_MODEL_SOURCE") or "agent").strip().lower()
        if source not in ("agent", "api"):
            raise ValueError("DISCOVERY_MODEL_SOURCE must be `agent` or `api`")
        return cls(
            signing_secret=e.get("HARNESS_SIGNING_SECRET", ""), public_base_url=e.get("PUBLIC_BASE_URL", "").rstrip("/"),
            db_path=e.get("HARNESS_DB", "data/harness.db"), evidence_dir=e.get("EVIDENCE_DIR", "."),
            repo_dir=e.get("REPO_DIR", "."), name=e.get("HARNESS_NAME") or "verified-delivery-harness", repo_url=e.get("REPO_URL", ""), port=int(e.get("PORT", "8000")),
            allow_dirty=e.get("ALLOW_DIRTY") == "1", build_refusal_retries=_clamp(e.get("BUILD_REFUSAL_RETRIES"), 3, 0, 10), build_deadline_s=float(e.get("BUILD_DEADLINE_S") or 1800),
            transport=e.get("TRANSPORT", "relay").strip().lower() or "relay", relay_url=e.get("SIMHOURS_RELAY_URL", "").strip(),
            relay_key=e.get("SIMHOURS_RELAY_KEY", "").strip(), relay_pollers=_clamp(e.get("RELAY_POLLERS"), 2, 1, 4),
            relay_wait_s=_clamp(e.get("RELAY_WAIT_S"), 20, 0, 25), discovery=e.get("DISCOVERY") == "1", discovery_model_source=source, discovery_agent_model=(e.get("DISCOVERY_AGENT_MODEL") or "").strip(),
            discovery_max_questions=_clamp(e.get("DISCOVERY_MAX_QUESTIONS"), 20, 0, 60), discovery_deadline_s=float(e.get("DISCOVERY_DEADLINE_S") or 600), pipeline=e.get("PIPELINE") == "1",
            carried_answers_file=e.get("HARNESS_CARRIED_ANSWERS_FILE", ""), reference_file=e.get("HARNESS_REFERENCE_FILE", ""),
            deferrable_file=e.get("HARNESS_DEFERRABLE_FILE", ""))
