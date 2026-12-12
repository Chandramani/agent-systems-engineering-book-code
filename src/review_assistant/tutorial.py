"""Retained offline path through the book; every stage reopens one workspace."""
import copy
import json
from pathlib import Path

from research_assistant import research
from .context import assemble
from .contracts import Task
from .evidence import read_evidence
from .factual_repair import repair_schedule
from .factual_tools import ScheduleTools
from .foundations import state_policy
from .runtime import Runtime
from .store import Store
from .tools import DraftSink, Sources
from .verification import repair
from .workspace import open_project
from .retained_security import STAGES as SECURITY_STAGES
from .retained_delegation import STAGES as DELEGATION_STAGES
from .retained_merge import STAGES as MERGE_STAGES
from .retained_learning import STAGES as LEARNING_STAGES
from .retained_evaluation import STAGES as EVALUATION_STAGES
from .retained_operations import STAGES as OPERATIONS_STAGES

STAGES = ("foundations", "draft", "tools", "reschedule", "verification", "context", "retrieval") + SECURITY_STAGES + DELEGATION_STAGES + MERGE_STAGES + EVALUATION_STAGES + LEARNING_STAGES + OPERATIONS_STAGES
NOTE = "Discuss recovery design and unresolved questions."


def load_sources(directory):
    sources = Sources()
    path = Path(directory) / "tutorial-sources.json"
    if path.is_symlink():
        raise ValueError("Fixture snapshot must not be a symlink")
    if path.exists():
        # Trusted local fixture input, never a live provider or a model-controlled path.
        snapshot = json.loads(path.read_text())
        if set(snapshot) != {"event", "notes", "denied"}:
            raise ValueError("Unsupported tutorial source snapshot")
        sources.event, sources.notes = snapshot["event"], snapshot["notes"]
        sources.denied = set(snapshot["denied"])
    return sources


def save_sources(directory, sources):
    path = Path(directory) / "tutorial-sources.json"
    if path.is_symlink():
        raise ValueError("Fixture snapshot must be a local file")
    pending = path.with_suffix(".pending")
    if pending.is_symlink():
        raise ValueError("Unsafe fixture temporary path")
    pending.write_text(json.dumps({"event": sources.event, "notes": sources.notes,
                                  "denied": sorted(sources.denied)}, indent=2) + "\n")
    pending.replace(path)


def tutorial(directory, stage):
    if stage not in STAGES:
        raise ValueError("Unknown tutorial stage")
    directory = Path(directory)
    if stage in OPERATIONS_STAGES:
        from .retained_operations import continue_operations
        return continue_operations(directory,stage)
    if stage not in {"foundations", "draft"} and not (directory / "checkpoints.sqlite").is_file():
        raise ValueError("Start with the foundation and draft stages; no substitute task is created")
    directory.mkdir(parents=True, exist_ok=True)
    sources = load_sources(directory)
    if not (directory / "tutorial-sources.json").exists():
        save_sources(directory,sources)
    if stage in {"foundations", "draft"}:
        store = Store(directory / "checkpoints.sqlite")
        try:
            task_id = "review-1/answer" if stage == "foundations" else "review-1"
            wanted = Task(task_id=task_id, output_mode="answer" if stage == "foundations" else "local_draft",
                          allowed_notes=["primary"] if stage == "foundations" else ["primary","backup"])
            try:
                state = store.load(task_id)
                if state.task != wanted.__dict__:
                    raise ValueError("Existing task scope differs; use a separate workspace")
            except KeyError:
                store.create(wanted,"state_aware")
            sink = DraftSink(directory / "drafts")
            runtime = Runtime(store,sources,sink,**({"policy":state_policy} if stage == "foundations" else {}))
            state = runtime.run(task_id)
            return {"stage":stage,"task_id":task_id,"status":state.status,"brief":state.brief,
                    "artifact":state.artifact,"artifact_writes_this_run":sink.replacements}
        finally:
            store.close()
    if stage in EVALUATION_STAGES:
        from .retained_evaluation import continue_evaluation
        return continue_evaluation(directory,stage)
    if stage in LEARNING_STAGES:
        from .retained_learning import continue_learning
        return continue_learning(directory,stage)
    if stage in MERGE_STAGES:
        from .retained_merge import continue_merge
        return continue_merge(directory,stage)
    if stage in DELEGATION_STAGES:
        from .retained_delegation import continue_delegation
        return continue_delegation(directory,stage)
    if stage in SECURITY_STAGES:
        from .retained_security import continue_security
        return continue_security(directory,stage)
    with open_project(directory) as project:
        state = project.store.load("review-1")
        before = state.artifact.copy()
        if stage == "reschedule":
            # Explicit synthetic external change, not a tool the task agent can call.
            sources.event.update(start="2027-01-12T09:00:00+05:30",revision=2)
            save_sources(directory,sources)
            result = {"status":"fixture_changed","event_id":"event-1","revision":2,
                      "start":sources.event["start"],"real_external_mutations":0}
        elif stage == "tools":
            scope = project.documents.bind("reader","review-1",NOTE)
            current = project.documents.read("reader",scope.document_id)
            if current["brief"].get("editor_note") == NOTE:
                result = {"status":"unchanged","document_id":scope.document_id}
            else:
                result = project.documents.replace_note(scope,{"document_id":scope.document_id,
                    "expected_revision":scope.expected_revision,"editor_note":NOTE})
        elif stage == "verification":
            tools = ScheduleTools(project.store,project.sink)
            scope = tools.bind_schedule("reader","review-1",sources)
            factual = repair_schedule(project,sources,scope,tools=tools)
            # A separate obligation; factual repair never acquires note-edit authority.
            literal = repair(project,sources,NOTE) if factual["status"] == "accepted" else None
            result = {"status":"accepted" if literal and literal["status"] == "accepted" else "unresolved",
                      "factual":factual,"editor_note":literal}
        elif stage == "context":
            # A current view, not an overwrite of the historical execution checkpoint.
            current_event = sources.call(state.task,"verify_event",{"event_id":state.task["event_id"]})
            if current_event["status"] != "ok":
                raise PermissionError("Current event is unavailable")
            view = copy.deepcopy(state)
            view.event = current_event["event"]
            record = read_evidence(state.task,sources,view.event["note_id"])
            candidates = [] if record is None else [record]
            current = project.documents.describe("reader",project.current["document_id"])
            result = assemble(view,candidates,budget=3000,
                              required_ids=(view.event["note_id"],),current_document=current)
        else:
            result = research(state.task,sources,"recovery")
        return {"stage":stage,"task_id":"review-1","result":result,
                "historical_artifact_unchanged":project.store.load("review-1").artifact == before,
                "document":project.documents.describe("reader",project.current["document_id"])}
