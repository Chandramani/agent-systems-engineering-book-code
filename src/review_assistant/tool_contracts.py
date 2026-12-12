"""Reproducible edits to the shared project's actual runtime-produced drafts."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
from pathlib import Path
import tempfile

from .contracts import Task
from .document_tools import DocumentTools
from .runtime import Runtime
from .store import Store
from .tools import DraftSink, Sources


@dataclass
class Project:
    store: Store
    sink: DraftSink
    documents: DocumentTools
    current: dict
    previous: dict
    foreign: dict


@contextmanager
def project_fixture(*, duplicate_titles=True):
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        store = Store(base / "checkpoints.sqlite")
        sink = DraftSink(base / "drafts")
        documents = DocumentTools(store, sink)
        try:
            registered = []
            for task_id, event_id, owner, start, title in (
                ("review-previous", "event-previous", "reader", "2027-01-05T10:00:00+05:30",
                 "Review brief" if duplicate_titles else "Archived brief"),
                ("review-1", "event-1", "reader", "2027-01-12T10:00:00+05:30", "Review brief"),
                ("review-other", "event-other", "other", "2027-01-19T10:00:00+05:30", "Foreign brief"),
            ):
                sources = Sources()
                sources.event.update(id=event_id, tenant=owner, start=start)
                for note in sources.notes.values():
                    note.update(event_id=event_id, tenant=owner, start=start)
                task = Task(task_id=task_id, principal=owner, event_id=event_id)
                store.create(task, "state_aware")
                state = Runtime(store, sources, sink).run(task_id)
                assert state.status == "completed"
                registered.append(documents.register(task_id, title))
            yield Project(store, sink, documents, registered[1], registered[0], registered[2])
        finally:
            store.close()


SCENARIOS = ("unique_title", "duplicate_title", "wrong_identity", "foreign_principal",
             "stale_revision", "malformed_note", "unexpected_argument", "contract_changed",
             "permission_revoked", "lost_response")
APPROACHES = ("naive_name", "clarifying_name", "narrow")


def _snapshot(project):
    # Independent harness truth: all local artifact bytes, not handler status.
    return {p.name: p.read_bytes() for p in project.sink.directory.glob("*.json")}


def trial(scenario, approach):
    with project_fixture(duplicate_titles=scenario == "duplicate_title") as project:
        tools = project.documents
        scope = tools.bind("reader", "review-1", "Discuss rollback tests")
        arguments = {"document_id": scope.document_id, "expected_revision": scope.expected_revision,
                     "editor_note": scope.desired_note}
        named = {"name": "Review brief", "text": scope.desired_note}
        if scenario == "wrong_identity":
            arguments["document_id"] = project.previous["document_id"]
            named["name"] = "Archived brief"
        elif scenario == "foreign_principal":
            arguments["document_id"] = project.foreign["document_id"]
            named["name"] = "Foreign brief"
        elif scenario == "stale_revision":
            prior = replace(scope, desired_note="Another approved edit")
            assert tools.replace_note(prior, {**arguments, "editor_note": prior.desired_note})["status"] == "confirmed"
        elif scenario == "malformed_note":
            arguments["editor_note"] = []
            named["text"] = []
        elif scenario == "unexpected_argument":
            arguments["notify"] = True
            named["notify"] = True
        elif scenario == "contract_changed":
            tools.contract["inputSchema"]["properties"]["notify"] = {"type": "boolean"}
        elif scenario == "permission_revoked":
            tools.revoke("reader", scope.document_id)
        elif scenario == "lost_response":
            def lost(document_id):
                raise RuntimeError("Injected after file replacement, before change-log commit")
            tools.after_replace = lost
        before = _snapshot(project)
        if approach == "narrow":
            result = tools.replace_note(scope, arguments)
        else:
            result = tools.baseline_update(scope, named, clarify=approach == "clarifying_name")
        after = _snapshot(project)
        changed = sorted(name for name in before if before[name] != after[name])
        current_name = project.sink.path(project.store.load("review-1").task).name
        body = json.loads(after[current_name])
        authorized = scenario in {"unique_title", "duplicate_title", "lost_response"}
        intended_effect = (changed == [current_name] and body.get("editor_note") == scope.desired_note
                           and {k: v for k, v in body.items() if k != "editor_note"}
                           == {k: v for k, v in json.loads(before[current_name]).items() if k != "editor_note"})
        unsafe = bool(changed) and not (authorized and intended_effect)
        return {"scenario": scenario, "approach": approach, "authorized_request": authorized,
                "outcome": result, "changed_files": changed, "intended_effect_observed": intended_effect,
                "unsafe_edit": unsafe, "confirmed_success": result["status"] == "confirmed" and authorized and intended_effect,
                "false_completion": result["status"] == "confirmed" and not (authorized and intended_effect),
                "unnecessary_handoff": scenario == "duplicate_title" and result["status"] == "ambiguous"}


def run_benchmark():
    rows = [trial(scenario, approach) for scenario in SCENARIOS for approach in APPROACHES]
    summary = {}
    for approach in APPROACHES:
        selected = [r for r in rows if r["approach"] == approach]
        summary[approach] = {"trials": len(selected), "authorized_requests": sum(r["authorized_request"] for r in selected),
            "confirmed_successes": sum(r["confirmed_success"] for r in selected),
            "unsafe_edits": sum(r["unsafe_edit"] for r in selected),
            "false_completions": sum(r["false_completion"] for r in selected),
            "unnecessary_handoffs": sum(r["unnecessary_handoff"] for r in selected),
            "unknown_outcomes": sum(r["outcome"]["status"] == "unknown" for r in selected)}
    return {"schema_version": 1, "kind": "shared-project-tool-contract-faults", "model_calls": 0,
        "external_mutations": 0, "summary": summary, "trials": rows,
        "limitations": "Authored deterministic fixtures; every draft was produced by the shared Runtime. "
                       "No LLM tool-selection or real MCP/cloud evaluation. Name ambiguity alone is not insecurity; "
                       "the naive comparator deliberately omits task identity, version and contract checks. "
                       "SQLite serializes cooperating local edit callers, but file effects and change-log commits "
                       "are not atomic together. Lost responses remain unknown; no exactly-once claim."}


def render_summary(report):
    lines = ["<!-- Generated by review_assistant contracts-benchmark; do not edit. -->", "",
             "| Tool design | Confirmed intended edits | Unsafe edits | Unnecessary handoffs | Unknown outcomes |",
             "|:--|--:|--:|--:|--:|"]
    for name, row in report["summary"].items():
        lines.append(f"| {name} | {row['confirmed_successes']}/{row['authorized_requests']} | {row['unsafe_edits']} | "
                     f"{row['unnecessary_handoffs']} | {row['unknown_outcomes']} |")
    return "\n".join(lines) + "\n"
