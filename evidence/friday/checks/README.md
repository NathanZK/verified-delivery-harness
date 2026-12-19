# Hidden checks of the Friday releases

Copies of `checks.json` from the private checks repository, made after the runs had closed, so they can be read from here. `run-ab75a5.json` judged
release 1.0.0, `run-8cea7b.json` release 2.0.0, `run-b54ca7.json` the earlier unsubmitted release. The builders did not have them during the runs
(written after the freeze; no OS isolation, `CLAIMS.md`).

Written by the examiner (`openai/gpt-oss-120b` on Groq; prompt and coverage rule in `harness/examiner.py`; model recorded in the `checks` ledger lines).
Results and repeats per case are in `pipeline/run-<run>.json`.

## What each rule's cases really test (submitted runs)

The harness only requires that every rule id appears in some case's `covers`. It does not check that the case tests the rule. Read by hand:

| Rule | Text (short) | Case calls | Tests the rule? | What it misses |
|---|---|---|---|---|
| `E-1` | packing cutoffs | `cutoff_for`, `applies_to` | yes | Saturday; exactly 18:00 |
| `E-2` | missing item refunded to card at meal price | `missing_item_resolution` | yes, the helper only | whether the handler passes the real price |
| `E-3` | spoiled: store credit, only with photo | `spoiled_item_resolution` (photo) | yes, the helper only | whether money moves on a real ticket |
| `E-4` | never swap into a declared allergen | `swap_decision` | yes, the helper only | telling the customer |
| `C-1` | sign-off and tone of replies | `swap_decision` | **no**: tests allergens | everything about replies |
| `C-2` | EUR 300 or more needs approval first | `missing_item_resolution` | **no**: tests the refund amount; in 2.0.0 expects EUR 350 to go to card | the approval |
| `C-3` | packing cutoffs (same text as `E-1`) | `cutoff_for`, `applies_to` | yes | as `E-1` |
| `C-4` | office orders need approval | `spoiled_item_resolution` (no photo) | **no**: tests the photo rule | the approval |

Every case calls one of the five functions in `evidence/friday/inputs/larkspur-interface.json`. None of them can express an approval or a reply, and no
case calls the app's handling of a delivery.
