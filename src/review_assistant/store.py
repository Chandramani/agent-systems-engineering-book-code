"""SQLite checkpoints with compare-and-swap; single active worker, local storage."""
import json
import sqlite3

from .contracts import ConcurrentUpdate, State, Task
from .operations_gate import admission_lock, exists, require_compatible


class Store:
    def __init__(self, path):
        self.connection = sqlite3.connect(path)
        try:
            if exists(self.connection,"workspace_operations"):
                require_compatible(self.connection)
        except BaseException:
            self.connection.close()
            raise
        self.connection.execute("CREATE TABLE IF NOT EXISTS tasks "
                                "(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, state TEXT NOT NULL)")
        self.connection.commit()

    def close(self):
        self.connection.close()

    def create(self, task: Task, approach: str):
        if approach not in {"fixed", "step_cap", "state_aware"}:
            raise ValueError("Unknown controller")
        state = State(task=task.__dict__.copy(), approach=approach)
        with admission_lock(self.connection,task.principal):
            self.connection.execute("INSERT INTO tasks VALUES (?, ?, ?)",
                                    (task.task_id, 0, json.dumps(state.record())))
        return state

    def load(self, task_id):
        row = self.connection.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return State(**json.loads(row[0]))

    def save(self, state, *, admission=False):
        revision = state.revision
        data = state.record()
        data["revision"] = revision + 1
        from contextlib import nullcontext
        gate = admission_lock(self.connection,state.task["principal"]) if admission else nullcontext()
        with gate, self.connection:
            changed = self.connection.execute(
                "UPDATE tasks SET revision=?, state=? WHERE id=? AND revision=?",
                (revision + 1, json.dumps(data), state.task["task_id"], revision)).rowcount
            if changed != 1:
                raise ConcurrentUpdate("Stale worker cannot overwrite newer task state")
        state.revision += 1

    def cancel(self, task_id):
        # A separate control connection may request cancellation during a tool call.
        while True:
            state = self.load(task_id)
            if state.status in {"completed", "cancelled", "stopped", "needs_input"}:
                return state
            state.cancel_requested = True
            state.trace.append({"kind": "cancel_requested", "step": state.steps})
            try:
                self.save(state)
                return state
            except ConcurrentUpdate:
                continue

    def review(self, task_id, *, principal, draft_sha256, approved):
        """Local control-plane example; principal must come from a trusted caller.

        This is final-artifact review, not permission for a new tool capability.
        A service must authenticate the caller before invoking this method.
        """
        state = self.load(task_id)
        if (state.status != "awaiting_review" or not state.review_request
                or state.review_request["task_id"] != task_id
                or state.review_request["principal"] != principal
                or principal != state.task["principal"]
                or draft_sha256 != state.review_request["draft_sha256"]
                or type(approved) is not bool or state.cancel_requested):
            raise ValueError("Decision must match the current principal and review request")
        state.review_decision = {"principal": principal, "draft_sha256": draft_sha256,
                                 "approved": approved}
        state.status = "ready"
        self.save(state)
        return state
