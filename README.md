# Agent Systems Engineering — Companion Code

**Contracts, State, and Durable Execution** by Chandramani Tiwary.

This repository contains the companion source code, unit tests, synthetic fixtures, walkthrough examples, evaluation records, and offline verification scripts for *Agent Systems Engineering*.

## Contents

- `src/review_assistant/` — Canonical meeting review assistant evolved across all thirteen chapters.
- `src/research_assistant/` — Extractive research baseline sharing the scoped evidence adapter.
- `src/atrm_actions/` — Offline calendar action, idempotency, and early pattern helpers.
- `tests/` — 299 unit and contract tests.
- `examples/` — Saved command walkthrough observations for the retained tutorial stages.
- `evaluations/` — Saved evaluation records, offline contract runs, and inert historical source snapshots (`evaluations/original/`).
- `chapters/` — Chapter source files (included because tutorial walkthrough checks read canonical CLI commands from them).
- `scripts/` — Offline walkthrough, evaluation, and evidence-bundle verification scripts.

## Setup

Requires Python 3.10 or later (runtime uses the Python standard library only; no third-party runtime dependencies, API keys, or network access are needed).

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

## Run tests and checks

```bash
# Run all 299 unit tests
python -m unittest discover -s tests

# Run the complete 54-command retained tutorial walkthrough
python scripts/check_operations_tutorial.py

# Run offline evaluation and saved-evidence checks
python scripts/check_offline_evaluation.py
python scripts/check_brief_quality.py
python scripts/check_meeting_study.py
python scripts/check_evidence_bundle.py --list
python scripts/check_brief_semantic_review.py
```

If running without installing the package (`pip install -e .`), prefix commands with `PYTHONPATH=src`.

## License

MIT License — see [LICENSE](LICENSE).


## ATRM naming and preserved evidence

Current code uses `atrm_actions`; the main teaching project remains the meeting
review assistant. No ATRM checkout, model account or network access is required.
The application is now called ATRM — Assistant to the Regional Manager. Original
Son of Anton names and source paths remain in historical archives and provenance.
The original offline run is preserved byte for byte, with its exact execution
source bundled as an inert ZIP. Inspection hashes that source without importing
or executing it. See `evaluations/offline-review-v1/README.md`.
