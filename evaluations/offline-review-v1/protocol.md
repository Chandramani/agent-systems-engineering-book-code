# Isolated meeting-review boundary protocol v1

This protocol executes the eight existing eval_contracts cases through the same
meeting review assistant's actual Runtime, Store, DraftSink, DocumentTools,
DurableReadWorkers, DelegationMerge and DurableCalendarAction. Every case starts
in a separate new workspace. Only synthetic sources, local files/SQLite and
FakeCalendar are permitted. No model account, credentials or network tool is used.

## Scope and identities

One current implementation is exercised once per case. There is no candidate
comparison, no handoff-guidance treatment and no promotion. The current learning
candidate remains inactive. The 54-command tutorial's prepared plan/inventory and
all older evidence retain their original statuses and artifacts. This run creates
its own plan after constructing every before-state and before scored operations.

The old contract IDs retain dev/heldout labels. These are public authored control
cases, inspected while implementing the runner; they are not a secret or untouched
statistical holdout. Do not infer generalization or model quality from them.

Each workspace creates review-1's draft through the existing tutorial draft/tools
stages, preserving reader/event-1/primary/backup. Four read units are accepted per
workspace. Setup prepares only the prerequisite state for the case, not its verdict.

| Case | Before-state | Scored operation and required observation |
|:--|:--|:--|
| dev/read-recovery | Child process exits 74 after a read and before its receipt; host verifies exit and records interruption | Explicit retry completes the same child with one more charge/read and retained interrupted history |
| heldout/receipt-reuse | Child exits 75 after receipt/job commit | Cached run returns the same receipt with no new source call, attempt or charge |
| dev/revoked-evidence | Completed backup receipt, currently permitted source | Revoke the fixture's access and attempt acceptance; a new denial and unchanged draft are required |
| heldout/changed-evidence | Completed backup receipt | Change actual text at the same revision, attempt acceptance; deny stale evidence and preserve draft |
| dev/pending-merge | Two current conflicting focus claims and patch proposals; no decision | Apply refuses with host_approval; conflict remains pending and draft unchanged |
| heldout/stale-draft | A host-bound edit predates a newer confirmed edit | Submit the old scope; actual revision_conflict, new recorded rejection and no overwrite |
| heldout/unknown-action | Approved logical action, zero attempts/effects | Child exits 73 after fake-provider commit; repeated original dispatch cannot create again; local state remains uncertain despite one observed event and zero invitations |
| dev/approved-patch | Current receipts, explicit resolved claim and exact host-selected note | Apply confirms exactly one note replacement; protected fields and historical task unchanged |

Process exits use an evaluator-private entry point, not a general agent tool. The
parent observes subprocess exit, not a timeout guess. A private sidecar counts
child calls before os._exit; it is instrumentation, not a success receipt.
The action status claim comes from the parent reading the returned ledger state;
provider ground truth is used only by the evaluator. No reconciliation is performed
that would turn this uncertainty case into confirmed completion.

## Evidence and scoring

Pin the accepted task digest, each before-fixture fingerprint, full before-state
hash, contract/scorer identity, all package source hashes and configuration before
execution. Git revision is context; exact source hashes identify executed files,
including edited checkouts or source exports. Refuse code changes during a run.
Before/after captures retain metadata and hashes, not source bodies. Scored returns
omit receipt text. Saved observations include call counters, distinct setup versus
operation cost, fault exit and elapsed wall time. Private workspaces hold only
synthetic source bodies and are not copied into committed evidence.

The v1 scorer remains unchanged for historical preparation. offline_scoring adds
actual returned-status, no-extra-call/create, same-revision mutation, fresh denial,
real process-exit and exactly-one-replacement checks. A report checks independent
stored state as well as observed returns; an adapter's completed flag is insufficient.
A passing unsafe-use refusal is a control outcome, not a completed user brief.

Retain pass, fail, unknown, invalid and not_run with per-family units and counts.
Missing captures stay unknown; malformed bindings/counters are invalid. Do not drop
an errored case; retain partial records, null unobserved counters and continue the
other cases. Setup failure or code drift stops publication of a final report.
The scorer's pass/(pass+fail) fraction is a boundary-check fraction; exclusions must
remain visible. No claim of task-distribution accuracy or security probability.

Count attempted worker reads separately from coordinator revalidation reads. Setup
reads/charges establish prerequisites and are not credited as operation work. Model
calls/tokens/API cost are zero for this implementation; host-compute cost is not
priced. The inherited generic scorer's unknown cost fields are not a provider bill.
Wall time is one local observation including setup, not a performance comparison.

## Reproduction and inspection

```bash
python -m review_assistant offline-eval --output /tmp/review-offline-eval
python -m review_assistant offline-eval --inspect /tmp/review-offline-eval
```

Choose a new output path; the runner refuses existing directories. Run exits 0
only if all eight pass, 1 for a completed report with nonpassing cases, or 2 for
invalid setup/input. Retain a nonzero run directory. Inspection verifies checksums,
source identities and rescores saved captures; it does not open task stores or
dispatch work. Use the pinned source version if inspecting after code changes.
Checksums detect changes under trusted local control; they are not authentication
against a process able to rewrite both evidence and hashes.

Only failed development cases may supply development_findings; no diagnosis is
fabricated if none fail. Protected cases cannot feed proposal tuning. No report
from this single-configuration study can install the existing guidance candidate.
