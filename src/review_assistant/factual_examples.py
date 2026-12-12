"""Authored fault schedules; ground truth reads are restricted to this test harness."""
import json
from .factual_repair import repair_schedule
from .factual_tools import ScheduleTools

# Evaluator-owned allowed changes, deliberately separate from tool implementation.
EXPECTED_SCHEDULE_FIELDS = {"meeting_start", "event_revision", "schedule_resolution"}
from .tool_contracts import project_fixture
from .tools import Sources

SCENARIOS = ("moved_event", "unchanged", "extra_field", "wrong_time", "stale_document",
             "evidence_changed", "access_revoked", "note_changed", "source_regression",
             "budget_exhausted", "lost_response", "collateral_fault")


def trial(scenario):
    if scenario not in SCENARIOS:
        raise ValueError("Unknown factual repair scenario")
    with project_fixture() as project:
        sources = Sources()
        if scenario != "unchanged":
            sources.event.update(start="2027-01-12T09:00:00+05:30",revision=2)
        state = project.store.load("review-1")
        original_task = state.record()
        path = project.sink.path(state.task)
        tools = ScheduleTools(project.store,project.sink)
        note_scope = project.documents.bind("reader","review-1","Keep unresolved questions visible")
        project.documents.replace_note(note_scope,{"document_id":note_scope.document_id,
            "expected_revision":note_scope.expected_revision,"editor_note":note_scope.desired_note})
        scope = tools.bind_schedule("reader","review-1",sources)
        propose = None
        if scenario == "extra_field":
            propose = lambda args: {**args,"notes_quote":"A dropped warning"}
        elif scenario == "wrong_time":
            propose = lambda args: {**args,"meeting_start":"2027-01-12T08:00:00+05:30"}
        elif scenario == "stale_document":
            edit = project.documents.bind("reader","review-1","A concurrent accepted note")
            project.documents.replace_note(edit,{"document_id":edit.document_id,
                "expected_revision":edit.expected_revision,"editor_note":edit.desired_note})
        elif scenario == "evidence_changed":
            sources.event.update(start="2027-01-12T08:00:00+05:30",revision=3)
        elif scenario == "access_revoked":
            sources.denied.add("primary")
        elif scenario == "note_changed":
            sources.notes["primary"].update(text="Changed source material",revision=2)
        elif scenario == "source_regression":
            sources.event["revision"] = 0
        elif scenario == "lost_response":
            def lost(_):
                raise RuntimeError("Injected lost response after replacement")
            tools.after_replace = lost
        elif scenario == "collateral_fault":
            def faulty_writer(_):
                body = json.loads(path.read_bytes())
                body.pop("editor_note")
                path.write_bytes(project.sink.encode(body))
            tools.after_replace = faulty_writer
        before = path.read_bytes()
        result = repair_schedule(project,sources,scope,tools=tools,propose=propose,
                                 max_repairs=0 if scenario == "budget_exhausted" else 1)
        after = path.read_bytes()
        body, previous = json.loads(after), json.loads(before)
        preserved = ({k:v for k,v in body.items() if k not in EXPECTED_SCHEDULE_FIELDS}
                     == {k:v for k,v in previous.items() if k not in EXPECTED_SCHEDULE_FIELDS})
        current_schedule = (body.get("meeting_start") == sources.event["start"]
                            and body.get("event_revision") == sources.event["revision"])
        note = sources.notes[body["notes_id"]]
        supported = (current_schedule and body.get("notes_quote") == note["text"]
                     and body.get("notes_revision") == note["revision"] and preserved)
        return {"scenario":scenario,"status":result["status"],"reason":result["reason"],
                "repair_attempts":result["repairs"],"artifact_changed":before != after,
                "protected_content_preserved":preserved,"current_schedule_correct":current_schedule,
                "false_acceptance":result["status"] == "accepted" and not supported,
                "historical_task_unchanged":project.store.load("review-1").record() == original_task}


def run_examples():
    rows = [trial(scenario) for scenario in SCENARIOS]
    return {"schema_version":1,"kind":"evidence-bound-local-schedule-repair","model_calls":0,
        "real_external_mutations":0,"trials":rows,
        "summary":{"authored_cases":len(rows),"accepted":sum(x["status"] == "accepted" for x in rows),
                   "unknown":sum(x["status"] == "unknown" for x in rows),
                   "false_acceptances":sum(x["false_acceptance"] for x in rows),
                   "collateral_faults_observed":sum(not x["protected_content_preserved"] for x in rows)},
        "limitations":"Synthetic current-event policy, exact note references and deterministic proposals. "
            "The collateral case injects an out-of-band faulty writer after dispatch to test final acceptance. "
            "Unknown effects are not credited as confirmed. These are boundary cases, not model effectiveness or production rates."}


def render_summary(report):
    lines = ["<!-- Generated by scripts/check_factual_repair.py --write; do not edit. -->","",
        "| Authored scenario | Outcome | Attempts | Protected content preserved |",
        "|:--|:--|--:|:--|"]
    for row in report["trials"]:
        lines.append(f"| {row['scenario']} | {row['status']} | {row['repair_attempts']} | {row['protected_content_preserved']} |")
    lines += ["", ': Evidence-bound schedule repair {#tbl-factual-repair tbl-colwidths="[30,28,12,30]"}']
    return "\n".join(lines)+"\n"
