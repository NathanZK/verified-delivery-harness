# Releases

Each release of each product: version, commit, time and the Sim Hours run it was made in. Rows are appended by the harness itself
(`harness/evidence.py`, under `EVIDENCE_DIR`, default `.`), from a recorded release, in the table at the end of this file; a row is never written by
hand, and a commit that is not in its product repository must never be listed. Pipeline releases (`PIPELINE=1`) are also in the ledger and in
`<EVIDENCE_DIR>/pipeline/<run>.json`, which name the product repository, the commit and the rules digest it was judged against.

**No product has been released by this harness against Sim Hours, and no product repository has been created by it, for this version.** The only
end-to-end evidence is a local run that pushed a commit to a local bare repository. It is not a product release:

| What | Commit | Time | Where it exists | Evidence |
|---|---|---|---|---|
| Local smoke (temperature module), branch `harness-smoke-20261217T134154Z-d22f08` | `d39ce579d1cfcd869bd98d66c55fc9d1fbe73feb` | run `smoke-20261217T134154Z-d22f08` (2026-12-17) | a local bare repository on the development machine, not published | `evidence/e2e/smoke.json` |

The two products in `examples/` are fixtures used by tests and have no releases.

## Releases (appended by the harness)

| Version | Commit | Time (UTC) | Sim Hours run | Note |
|---|---|---|---|---|
