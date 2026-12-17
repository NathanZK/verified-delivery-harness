# Results

Cost and time per stage, per accepted change and per delivery, and each routing change with its reason and effect. **Every figure below has a file
behind it; where none exists the cell says so. No figure is estimated.**

## Per stage (one local run, not a Sim Hours run)

Source: `evidence/e2e/smoke.json`, run `smoke-20261217T134154Z-d22f08`, Antigravity on a Mac, hidden checks held in memory, local bare remote.

| Stage | Agent / model requested → ran | Seconds | Cost |
|---|---|---|---|
| checks (27 cases written) | antigravity, `pro` → `gemini-4-hydrogen-tiered-xhigh` | 215.45 | none reported by the agent |
| implement (1 round, harness test run passed) | antigravity, `gemini-4-hydrogen-low` → `gemini-4-hydrogen` | 23.48 | none reported by the agent |
| whole run, including verdict (27/27) and push read-back | | 239.39 | none reported |

The ledger's `tokens` and `cost_usd` are `null` for Antigravity and the Desktop bridge: they report no price, and none is estimated here.
(Stage order in that run was the earlier checks-first flow; the pipeline now freezes the build before writing checks.)

## Per accepted change, per delivery

No change order and no delivery has been served by a deployed product version in any recorded run for this version: **no figure**. Cost per delivery
cannot be stated until a live run records deliveries (`deliveries/` does not exist yet).

## Routing changes

| Change | Reason | Measured effect |
|---|---|---|
| *(none recorded)* | | |

Routes are set by the owner in `HARNESS_ROUTES`; there is no default agent or model. A routing change is to be recorded here with the ledger runs
before and after it.
