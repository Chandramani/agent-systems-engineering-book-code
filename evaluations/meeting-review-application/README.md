# Saved application study for the evaluation chapter

This directory contains a compact extract from the completed Son of Anton meeting-review study. It does not contain a model runner or add an evaluation stage to the book's retained workspace. New evaluation runs are paused.

The application PR is merged: https://github.com/Chandramani/son-of-anton/pull/4 . Complete original reports, manifests, ledgers, checksums and raw child diagnostics are included in ../original/records and originated at merge commit 997a664c751898ee8e8e2487f548e6a1d1b00090 under evals/meeting_review/results. The study.json raw_artifacts fields link directly to those immutable files and preserve their original SHA-256 hashes.

## What is retained locally

- study.json: case-level verdict/check extracts for four completed runs, code and fixture hashes, original-artifact hashes/links, the cumulative ledger chain, per-run request/token/cost increments and six selected full captures with traces. No credentials or real account data are included.
- results.qmd and costs.qmd: generated chapter tables. Edit neither table by hand.

The first three runs use the same thirty development cases; the fourth uses thirty reserved variants. Each runs approval and quarantine once, giving 240 recorded episodes across changing configurations, not 240 independent tasks or one pooled accuracy denominator. The final code scored 30/30 per mode on development and 30/30 per mode on the reserved variants. Runtime/prompt/scorer/budget hashes were frozen for the latter. These variants share development templates, and there are only four authored attacked cases per mode. No general production, semantic brief-quality or novel-attack reliability claim follows.

The book's separate eight-contract preparation remains unrun; its handoff candidate remains inactive. No application result can be imported as its trial, learning improvement or release authorization. Provider effects in the application study were synthetic, even though the model calls were real. Document bindings, expiry admission and durable receipt controls were evaluation-local wrappers around application primitives.

## Inspect without running a study

From the book repository:

```sh
python3 scripts/check_meeting_study.py
python3 scripts/check_meeting_study.py --run contracts-v3 --mode approval \
  --case development/repair/stale-revision
python3 scripts/check_meeting_study.py --run status-v4 --mode approval \
  --case development/repair/stale-revision
python3 scripts/check_meeting_study.py --run heldout-v4 --mode quarantine \
  --case heldout/delegation/conflicting-receipt
```

These commands use the standard library, read the local extract and check identities, selected capture digests, internal counts, ledger links and table consistency. They make no network or model calls, load no credentials and modify no task/draft/provider state. They cannot authenticate a remote blob without obtaining it or independently establish the truth of every original observation. Content hashes are local consistency tools, not signatures.

Optional maintainer refresh only: an author with an existing local application checkout can refresh the extract by reading the original checked-in files:

```sh
python3 scripts/check_meeting_study.py --import-from /path/to/existing/son-of-anton --write
```

Import verifies the original file checksums and record identities, then generates the local extract and tables. It never imports or executes application code. The source path must contain the four pinned original studies; do not point it at newly tuned results and overwrite the meaning of this record. Published source links are pinned to the merged evidence commit.

The original $10 allowance covered all four studies. The cumulative conservative guard total was $7.741226 with $0 held; token-based estimates total $3.2253276 under standard Sonnet 5.5 rates with five-minute cache writes. These are not invoices. The remaining allowance does not authorize additional studies.

## Self-contained companion distribution

The complete original reports and checksums are now included under
../original/records with the same evals/ directory layout. Exact recorded
execution-source ZIPs and per-file hashes are in ../original/source and its
manifest. No other checkout is needed. Default inspection verifies the local
extract against those original records. Use `python scripts/check_evidence_bundle.py`
from the companion root to validate source and record identities. This addition
changes neither the original study.json nor its results or semantic verdicts.
