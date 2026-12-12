# Eight isolated offline meeting-review cases

The current saved run (`run/`) records **8 pass, 0 fail, 0 unknown, 0 invalid and
0 not_run**. One current implementation, one execution per authored case; no
candidate comparison, live model, cloud action or promotion. These are local
contract observations, not representative task accuracy or a security rate.

- Executed source: `63356ef8752e4241af7b286d96a6ee09b49f782b`.
- Exact configuration/code hashes and Python/SQLite: `run/execution.json`.
- Frozen before-fixture identities and measuring contract: `run/plan.json`.
- Per-case before/after captures, observed returns/counters and check records:
  `run/cases/<split>/<case>/`.
- Family counts, exclusions, empty development-findings export and resource scope:
  `run/report.json`. Integrity manifest: `run/checksums.json`.
- Protocol, setup versus scored work and known limits: [protocol.md](protocol.md).

The initial infrastructure-validation run at `runs/e4a0594/` also has eight passes.
It is preserved rather than overwritten. The runner subsequently gained explicit
setup-failure retention (no scoring rule or task changed), then all eight cases
were rerun with the new exact source identity. Do not pool these two reports as
sixteen independent cases. Use the corresponding source version to rescore old
records; the current checker intentionally refuses a code-identity mismatch.

## Reproduce or inspect

After installing the book package from its source checkout:

```bash
python -m review_assistant offline-eval --output /tmp/review-offline-eval
python -m review_assistant offline-eval --inspect /tmp/review-offline-eval
python scripts/check_offline_evaluation.py
```

Use a new output directory. The run refuses to overwrite prior/partial evidence.
The first command executes cases. The second only validates/rescores that run.
The last command checks committed evidence and the generated summary; it runs no
cases. `--write` on that script refreshes only the table from those saved records.
Private SQLite workspaces and synthetic source snapshots stay in the chosen run
output; committed records contain metadata/hashes and safe return fields only.

The original 54-stage tutorial and its inventory remain unchanged and unrun as a
plan: these executions belong to a separately pinned plan with fresh workspaces.
The inherited dev/heldout labels are public mechanical contract partitions, not
an untouched holdout or generalization claim. The existing handoff candidate was
not evaluated or activated. No failed development case exists to justify an
improvement claim, and this report cannot pass a candidate-release gate.

Model calls, model tokens and model API cost are zero. Host compute is unpriced;
local wall time is one observation including setup, not a performance guarantee.
The approved patch does two coordinator source reads despite zero new worker
units; receipt reuse does no source read. The unknown-action case retains local
uncertainty beside one committed fake event and no invitations.

This revision extends the manuscript after the frozen review draft. Its old pack,
proposal counts, source identity and freeze receipt remain historical and unchanged.
A future review pack must use the new working-draft identity and commit.


## ATRM rename and original execution

The current companion uses `atrm_actions`. The saved `run/` records retain the
original `anton_actions` names, execution hashes, Python/SQLite versions and
measurements byte for byte from book commit `5463249`. They are not a new run of
the renamed code. `original-execution-source.zip` contains the exact source files
bound by that run's execution manifest, including the original package names.
The inspector reads and hashes this inert archive without importing it. Rescoring
requires the current scoring, contract and evidence modules to match the original
hashes; changed scoring code must use its own pinned revision. The archive ships
with the companion, so inspection needs no other checkout or network access.
