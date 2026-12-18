# Design

Short design note for the code submission. The authoritative description of the system is [TECHNICAL_SPEC.md](TECHNICAL_SPEC.md); this note says why it
is shaped as it is and points to the sections, so the two cannot drift apart.

**Front door.** An MCP server implementing Factory contract v1 (`describe`, `submit_order`, `order_status`, `deliver`) over the Sim Hours relay or
signed HTTPS, both feeding one `Core`. Orders and deliveries are deduplicated by id, so a retry returns the first result (spec section 9).

**Discovery and the mold.** With `DISCOVERY=1` a model with no tools asks the client's people, one question at a time, within a question and time
budget, and keeps a ledger of confirmed items (with a verbatim quote), assumptions, unresolved items and conflicts. The product turns findings into
its mold and its rules; the harness records both and marks nothing a default on its own.

**The product seam.** The factory knows a product only through a small contract (spec section 3): identity, rules with a version and provenance,
optional instructions and budget constraints, and a desk that serves deliveries. There is no default product, and absent or invalid inputs refuse the
build. This is the whole answer to "what does the factory assume about software": nothing beyond that contract.

**Stages and routing.** `preflight → analyse → plan → implement → freeze → checks → evaluate → planted bugs → release`. Each role is routed to an
agent and model by configuration; the router judges the model that actually ran, not the one requested. The check-writer must differ from every
other role, so the examiner is a second opinion, not a copy. Why this order: the checks are written only after the builder's tree is frozen, so
no examiner content exists while a builder-side session can run.

**Where the checks live and how builders are kept from them.** Written by the examiner agent from the rules alone, stored at once in the bot's
private checks repository, read back into memory only to evaluate; never in a workspace, prompt, ledger or issue. No agent receives the GitHub
credential. What this does and does not give is stated in spec section 10: an ordering and credential separation on a single-user machine, not
operating-system isolation.

**Gate and release.** The examiner runs each case in a new process against a read-only copy of the frozen snapshot and compares in the harness. The
digest of that snapshot must still hold at release, and the pushed commit is made from it: what was judged is what ships (spec section 6).

**Deployment, traffic and change.** A product that declares an `app` entry point has each released snapshot run as its own process; the harness health-checks it, records which version is live (and restores it after a restart), hands every delivery to the live version, and attributes each answer to the version and commit that served it. A change order rebuilds from the mold, starts the new version beside the old, switches only when it is healthy, and lets the old one finish what it accepted before stopping it. The app reaches the world only through the harness (no credentials in its process), so idempotency keys and write-ahead stay in one place. A product without `app` keeps the in-process desk and the version schedule. Unverified: any live run; process isolation beyond an empty environment (CLAIMS.md gap 1).
