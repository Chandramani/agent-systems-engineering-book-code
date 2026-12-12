"""Read-only first stage of the shared project; policies are scripted, not LLMs."""
import tempfile
from pathlib import Path

from .contracts import Task
from .policies import choose, proposal
from .runtime import Runtime
from .store import Store
from .tools import DraftSink, Sources


def linear_policy(state, remaining):
    plan = ("read_event", "read_notes", "prepare_brief", "finish")
    tool = plan[state["steps"] - 1]
    if tool == "read_event":
        return proposal(tool, event_id=state["task"]["event_id"])
    if tool == "read_notes":
        return proposal(tool, note_id=state["event"]["note_id"])
    if not state["notes"]:
        return proposal("wait", reason="Linked notes are not applicable")
    return proposal(tool)


def state_policy(state, remaining):
    # Foundation scope has only the linked document, not search/fallback work.
    state["approach"] = "fixed"
    return choose(state, remaining)


def run_foundations():
    rows = []
    for mismatch in (False, True):
        for name, policy in (("linear_workflow", linear_policy), ("proposal_loop", state_policy)):
            with tempfile.TemporaryDirectory() as directory:
                store = Store(Path(directory) / "checkpoints.sqlite")
                try:
                    task = Task(output_mode="answer", allowed_notes=["primary"])
                    store.create(task, "step_cap")
                    sink = DraftSink(Path(directory) / "drafts")
                    state = Runtime(store, Sources(mismatch=mismatch), sink, policy=policy).run(task.task_id)
                    rows.append({"approach": name, "mismatched_source": mismatch,
                                 "status": state.status, "brief": state.brief,
                                 "artifact_writes": sink.replacements, "trace": state.trace})
                finally:
                    store.close()
    return {"kind": "shared-project-scripted-foundations", "model_calls": 0,
            "external_mutations": 0, "rows": rows}
