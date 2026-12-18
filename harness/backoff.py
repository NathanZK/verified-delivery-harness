"""The wait before retry number `attempt` (0 = the first retry): exponential from `base`, capped at `cap`, with jitter in [half, all] of it so
callers that failed together do not retry together. `rand` is injectable for deterministic tests."""
from __future__ import annotations

import random


def backoff(attempt: int, base: float, cap: float, rand=None) -> float:
    d = min(cap, base * 2 ** max(0, attempt))
    return d / 2 + d / 2 * (rand or random.random)()
