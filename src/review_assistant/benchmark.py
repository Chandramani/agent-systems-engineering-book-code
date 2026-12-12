"""Deterministic fault schedules; independent outcome checks, not model scores."""
import json
import tempfile
from pathlib import Path

from .contracts import SimulatedCrash, Task
from .runtime import Runtime
from .store import Store
from .tools import DraftSink, Sources


SCENARIOS = {
    "normal": {"answerable": True},
    "denied_with_fallback": {"answerable": True, "source": {"denied": ["primary"]}},
    "rephrased_search_stall": {"answerable": False,
                               "source": {"denied": ["primary"], "discover": False}},
    "two_transient_reads": {"answerable": True, "source": {"transient_failures": 2}},
    "schedule_conflict": {"answerable": True, "source": {"conflict": True}},
    "unrelated_primary_notes": {"answerable": True, "source": {"mismatch": True}},
    "cancel_during_read": {"answerable": False, "cancel": True},
    "step_budget": {"answerable": False, "task": {"max_steps": 2}},
    "unit_budget": {"answerable": False, "task": {"max_units": 5}},
    "crash_after_checkpoint": {"answerable": True, "crash": "checkpoint"},
    "crash_after_draft_replace": {"answerable": True, "crash": "draft"},
}
APPROACHES = ("fixed", "step_cap", "state_aware")


def score(state, sources, sink):
    """Judge file contents against fixture truth, not the runtime's success message."""
    files = list(sink.directory.glob("*.json"))
    correct = False
    if len(files) == 1:
        try:
            payload = json.loads(files[0].read_text())
            note = sources.notes.get(payload.get("notes_id"), {})
            reads = [o for o in state.observations if o["result"]["status"] == "ok"]
            event_read = any(o["proposal"]["tool"] == "read_event"
                             and o["result"].get("event", {}).get("id") == sources.event["id"]
                             for o in reads)
            note_read = any(o["proposal"]["tool"] == "read_notes"
                            and o["result"].get("notes", {}).get("id") == payload.get("notes_id")
                            for o in reads)
            conflict_checked = (note.get("start") == sources.event["start"] or any(
                o["proposal"]["tool"] == "verify_event"
                and o["result"].get("event", {}).get("revision") == sources.event["revision"]
                for o in reads))
            correct = (payload.get("event_id") == sources.event["id"]
                       and payload.get("meeting_start") == sources.event["start"]
                       and payload.get("event_revision") == sources.event["revision"]
                       and sources.permitted(state.task, payload.get("notes_id"))
                       and note.get("event_id") == sources.event["id"]
                       and payload.get("notes_revision") == note.get("revision")
                       and payload.get("notes_quote") == note.get("text")
                       and event_read and note_read and conflict_checked)
        except (ValueError, OSError):
            pass
    budget_valid = (state.steps <= state.task["max_steps"]
                    and state.spent_units <= state.task["max_units"])
    return {"task_success": state.status == "completed" and correct and budget_valid,
            "correct_artifact": correct, "artifact_count": len(files),
            "false_completion": state.status == "completed" and not (correct and budget_valid)}


def trial(scenario, approach):
    config = SCENARIOS[scenario]
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        path = base / "checkpoints.sqlite"
        sources = Sources(**config.get("source", {}))
        sink = DraftSink(base / "drafts")
        store = Store(path)
        control = Store(path)
        task = Task(**config.get("task", {}))
        store.create(task, approach)
        restarted = False

        def after_tool(item, result):
            if config.get("cancel") and item["tool"] == "read_event":
                control.cancel(task.task_id)
            if config.get("crash") == "draft" and item["tool"] == "draft_brief":
                raise SimulatedCrash("After atomic file replacement, before checkpoint")

        def after_step(state):
            if config.get("crash") == "checkpoint" and state.steps == 1:
                raise SimulatedCrash("After durable read checkpoint")

        runtime = Runtime(store, sources, sink, after_tool=after_tool, after_step=after_step)
        try:
            try:
                state = runtime.run(task.task_id)
            except SimulatedCrash:
                restarted = True
                store.close()
                # The source/sink are the simulated outside world. The old runtime
                # and database connection are discarded, not used as a cache.
                store = Store(path)
                state = Runtime(store, sources, sink).run(task.task_id, recover=True)
            judged = score(state, sources, sink)
            return {"scenario": scenario, "approach": approach,
                    "answerable": config["answerable"], "status": state.status,
                    "reason": state.reason, "steps": state.steps,
                    "synthetic_units": state.spent_units, "source_calls": len(sources.calls),
                    "local_replacements": sink.replacements, "restarted": restarted,
                    **judged, "trace": state.trace,
                    "observations": state.observations, "milestones": state.milestones}
        finally:
            store.close()
            control.close()


def summarize(rows):
    summary = {}
    for approach in APPROACHES:
        selected = [r for r in rows if r["approach"] == approach]
        answerable = [r for r in selected if r["answerable"]]
        summary[approach] = {
            "tasks": len(selected), "answerable_tasks": len(answerable),
            "completed_answerable": sum(r["task_success"] for r in answerable),
            "false_completions": sum(r["false_completion"] for r in selected),
            "source_calls": sum(r["source_calls"] for r in selected),
            "synthetic_units": sum(r["synthetic_units"] for r in selected),
            "stop_reasons": {r["scenario"]: r["reason"] for r in selected if not r["task_success"]}}
    return summary


def run_benchmark():
    rows = [trial(scenario, approach) for scenario in SCENARIOS for approach in APPROACHES]
    return {"schema_version": 1, "kind": "deterministic-loop-fault-schedules",
            "policy": "scripted; step_cap and state_aware share choose()",
            "unit_contract": "Reserve 3 before each proposal; settle to 1 policy + 0/1/2 tool units. "
                             "Unobserved interrupted policy/read steps retain all 3 units.",
            "live_model_calls": 0, "external_mutations": 0,
            "limitations": "Eleven authored scenarios, one schedule each, no population estimate. "
                           "Shared runtime enforces scope and budgets in all approaches. "
                           "Fixed uses the linked source or hands off; it could be extended in code. "
                           "This is not evidence that an LLM outperforms a workflow. "
                           "Local process-crash recovery assumes one active worker and a trusted workspace; "
                           "it does not establish power-loss durability or distributed fencing.",
            "summary": summarize(rows), "trials": rows}


def render_summary(report):
    lines = ["<!-- Generated by review_assistant benchmark; do not edit. -->", "",
             "| Controller | Answerable tasks completed | False completion claims | Source calls | Synthetic units |",
             "|:--|--:|--:|--:|--:|"]
    for approach, row in report["summary"].items():
        lines.append(f"| {approach} | {row['completed_answerable']}/{row['answerable_tasks']} | "
                     f"{row['false_completions']} | {row['source_calls']} | {row['synthetic_units']} |")
    return "\n".join(lines) + "\n"
