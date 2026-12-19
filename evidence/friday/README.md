# Friday run evidence (2026-12-19)

Public copies made after the runs; the originals are kept unchanged and private.

- `debrief-ab75a5.txt`: the Sim Hours debrief of the submitted run, as pasted by the operator. `debrief-b54ca7.txt`: excerpt for an earlier run.
- `inputs/`: what the operator supplied to the harness. `launchers/`: start scripts and the sandbox wrapper, stored as `.txt`; they show the routing history.
- `operations-ab75a5.json`: counts taken read-only from the private run database.
- `MANIFEST.tsv`: every copied record with its SHA-256 before and after redaction. Redaction replaces local directory and user names with `<workspace>`,
  `<home>`, `<tmp>` and `<user>`; nothing else was changed.

Where two runs wrote the same file name, the submitted run keeps the plain name and earlier ones follow the harness's `.prev-N` convention.
`RELEASES.md` rows were appended verbatim from the run directories.
