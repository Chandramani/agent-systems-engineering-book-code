"""Small executable contrasts; keep separate from the original 33-trial benchmark."""
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile

from .completion import Acceptance, accept_candidate, bounded_call, submission_proposal
from .contracts import Task
from .policies import choose
from .runtime import Runtime
from .store import Store
from .tools import DraftSink, Sources


@contextmanager
def example(**kwargs):
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        store = Store(base / "checkpoints.sqlite")
        store.create(Task(**kwargs), "state_aware")
        try:
            yield store, Sources(), DraftSink(base / "drafts")
        finally:
            store.close()


def run_examples():
    rows = []

    def record(name, expected, observed):
        rows.append({"case": name, "expected": expected, "observed": observed,
                     "passed": expected == observed})

    for mode in ("explicit", "structured", "goal", "terminal_tool"):
        with example(completion_mode=mode) as (store, sources, sink):
            state = Runtime(store, sources, sink).run("review-1")
            record(mode, ["completed", 3 if mode in {"goal", "terminal_tool"} else 4, 1],
                   [state.status, state.steps, sink.replacements])

    def corrected(state, remaining):
        bad = any(o["result"]["status"] == "invalid_output" for o in state["observations"])
        if state["artifact"] and not bad:
            return submission_proposal("not valid JSON")
        return choose(state, remaining)

    with example(completion_mode="structured") as (store, sources, sink):
        state = Runtime(store, sources, sink, policy=corrected).run("review-1")
        record("schema-feedback", ["completed", 1, 5], [state.status,
               sum(o["result"]["status"] == "invalid_output" for o in state.observations), state.steps])

    def wrong_task(state, remaining):
        if state["artifact"]:
            return submission_proposal(json.dumps({"event_id": "wrong", "notes_id": "primary",
                                                   "draft_sha256": state["artifact"]["sha256"]}))
        return choose(state, remaining)

    with example(completion_mode="structured", max_steps=4) as (store, sources, sink):
        state = Runtime(store, sources, sink, policy=wrong_task).run("review-1")
        record("valid-shape-wrong-task", ["stopped", "invalid_output"],
               [state.status, state.observations[-1]["result"]["status"]])

    with example(require_review=True) as (store, sources, sink):
        runtime = Runtime(store, sources, sink)
        state = runtime.run("review-1")
        record("review-pauses", "awaiting_review", state.status)
        store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        state = runtime.run("review-1")
        record("review-resumes", ["completed", 4, 1], [state.status, state.steps, sink.replacements])

    with example(require_review=True) as (store, sources, sink):
        runtime = Runtime(store, sources, sink)
        state = runtime.run("review-1")
        store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        sources.denied.add("primary")
        record("approval-cannot-override-revocation", "needs_input", runtime.run("review-1").status)

    with example(deadline=10) as (store, sources, sink):
        state = Runtime(store, sources, sink, clock=lambda: 11).run("review-1")
        record("deadline-before-dispatch", ["stopped", 0, 0], [state.status, state.steps, len(sources.calls)])

    with example(completion_mode="goal", deadline=11) as (store, sources, sink):
        now = [10]
        def after_tool(item, result):
            if item["tool"] == "draft_brief":
                now[0] = 12
        state = Runtime(store, sources, sink, clock=lambda: now[0], after_tool=after_tool).run("review-1")
        record("late-effect-retained", ["stopped", True, 1],
               [state.status, state.artifact is not None, sink.replacements])

    with example(max_errors=2) as (store, sources, sink):
        sources.transient_failures = 3
        state = Runtime(store, sources, sink).run("review-1")
        record("consecutive-error-breaker", ["stopped", 2], [state.status, state.error_streak])

    decision = accept_candidate({"time": "wrong"},
        lambda candidate: Acceptance(candidate["time"] == "10:00", "Expected fixture time"),
        self_check=lambda candidate: True)
    record("confident-self-check-is-not-evidence", False, decision.accepted)

    async def timeout_example():
        async def blocked():
            await asyncio.Event().wait()
        return await bounded_call(blocked, 0.001)
    record("cooperative-call-timeout", {"status": "timed_out", "outcome": "unknown"},
           asyncio.run(timeout_example()))
    return {"schema_version": 1, "kind": "scripted-completion-boundary-examples",
            "model_calls": 0, "external_mutations": 0,
            "limitations": "Constructed local examples, not live-model or human-decision rates. "
                           "Deadlines are cooperative, final review uses a trusted local caller, "
                           "and real token/dollar accounting is not implemented.",
            "cases": rows, "total": len(rows), "passed": sum(r["passed"] for r in rows)}
