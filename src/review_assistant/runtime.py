"""Durable bounded loop with a single active worker and explicit crash recovery."""
import copy
import hashlib
import json
import time

from .contracts import ConcurrentUpdate, SimulatedCrash
from .completion import Acceptance, validate_submission
from .policies import choose
from .operations_gate import admission_lock


TERMINAL = {"completed", "cancelled", "stopped", "needs_input"}
RESERVATION = 3  # Synthetic units: one policy unit plus at most two tool units.
READS = {"read_event", "read_notes", "search_notes", "verify_event"}


class Runtime:
    def __init__(self, store, sources, sink, *, policy=choose, after_tool=None, after_step=None,
                 clock=time.time):
        self.store, self.sources, self.sink = store, sources, sink
        self.policy = policy
        self.after_tool, self.after_step = after_tool, after_step
        self.clock = clock

    def _stop(self, state, status, reason):
        state.status, state.reason, state.pending = status, reason, None
        self.store.save(state)
        return state

    def _usable(self, state):
        return (state.event is not None and state.notes is not None
                and self.sources.event["tenant"] == state.task["principal"]
                and self.sources.event["id"] == state.task["event_id"]
                and self.sources.event["revision"] == state.event["revision"]
                and self.sources.permitted(state.task, state.notes["id"])
                and self.sources.notes[state.notes["id"]]["revision"] == state.notes["revision"]
                and state.notes["event_id"] == state.task["event_id"]
                and (state.notes["start"] == state.event["start"] or state.verified))

    def _payload(self, state):
        if not self._usable(state):
            raise ValueError("Applicable, currently permitted evidence required")
        return {"event_id": state.task["event_id"], "meeting_start": state.event["start"],
                "event_revision": state.event["revision"], "notes_id": state.notes["id"],
                "notes_revision": state.notes["revision"], "notes_quote": state.notes["text"],
                "schedule_resolution": "calendar_rechecked" if state.verified else "agrees"}

    def _expired(self, state):
        deadline = state.task.get("deadline")
        return deadline is not None and self.clock() >= deadline

    def _completion_ready(self, state):
        try:
            if state.task.get("output_mode") == "answer":
                return bool(self._usable(state) and state.brief == self._payload(state)
                            and state.steps <= state.task["max_steps"]
                            and state.spent_units <= state.task["max_units"])
            return bool(state.steps <= state.task["max_steps"]
                        and state.spent_units <= state.task["max_units"]
                        and state.artifact and self._usable(state)
                        and self.sink.inspect(state.task, self._payload(state)) == state.artifact)
        except (ValueError, KeyError, OSError):
            return False

    def _submission_decision(self, state, arguments):
        if not self._completion_ready(state):
            return Acceptance(False, "Establish applicable evidence and a verified draft first")
        return validate_submission(arguments, {
            "event_id": state.task["event_id"], "notes_id": state.notes["id"],
            "draft_sha256": state.artifact["sha256"]})

    def _request_completion(self, state, cause):
        if not self._completion_ready(state):
            state.status, state.reason = "needs_input", "Completion evidence no longer holds"
        elif state.task.get("require_review", False):
            state.review_request = {"task_id": state.task["task_id"], "principal": state.task["principal"],
                                    "draft_sha256": state.artifact["sha256"], "cause": cause}
            state.review_decision = None
            state.status, state.reason = "awaiting_review", "Verified draft awaits final-artifact review"
            state.trace.append({"kind": "review_requested", **state.review_request})
        else:
            reason = "Verified brief prepared; no artifact write" if state.task.get("output_mode") == "answer" else "Verified brief saved locally"
            state.status, state.reason = "completed", reason

    def _resume_review(self, state):
        decision, request = state.review_decision, state.review_request
        if (not request or request["task_id"] != state.task["task_id"]
                or request["principal"] != state.task["principal"]
                or decision["draft_sha256"] != request["draft_sha256"]
                or decision["principal"] != state.task["principal"]
                or not self._completion_ready(state)
                or state.artifact["sha256"] != request["draft_sha256"]):
            return self._stop(state, "needs_input", "Review is stale or completion evidence changed")
        if not decision["approved"]:
            return self._stop(state, "needs_input", "Final artifact rejected; task not accepted")
        state.review_request = None
        return self._stop(state, "completed", "Verified brief accepted after final review")

    def _validate(self, state, item):
        if not isinstance(item, dict) or set(item) != {"tool", "arguments"}:
            raise ValueError("Proposal requires exactly tool and arguments")
        tool, args = item["tool"], item["arguments"]
        if not isinstance(tool, str) or not isinstance(args, dict):
            raise ValueError("Invalid proposal types")
        if tool in {"read_event", "verify_event"}:
            if args != {"event_id": state.task["event_id"]}:
                raise ValueError("Event scope denied")
            if tool == "verify_event" and not state.event:
                raise ValueError("Read event before verification")
        elif tool == "read_notes":
            if (not state.event or set(args) != {"note_id"}
                    or not isinstance(args["note_id"], str)
                    or args["note_id"] not in state.task["allowed_notes"]):
                raise ValueError("Document scope denied")
            discovered = {c["id"] for c in state.candidates} | {state.event["note_id"]}
            if args["note_id"] not in discovered:
                raise ValueError("Document identity has not been observed")
        elif tool == "search_notes":
            if (not state.event or set(args) != {"query"} or not isinstance(args["query"], str)
                    or not 1 <= len(args["query"]) <= 200):
                raise ValueError("Bounded search after event identification required")
        elif tool in {"prepare_brief", "draft_brief", "finish", "submit_brief"}:
            if tool == "draft_brief" and state.task.get("output_mode") == "answer":
                raise ValueError("Read-only stage cannot create a draft artifact")
            if tool == "prepare_brief" and state.task.get("output_mode") != "answer":
                raise ValueError("Answer-only operation is not this task's output contract")
            if tool == "submit_brief":
                if state.task.get("completion_mode", "explicit") != "structured":
                    raise ValueError("Structured completion not configured for this task")
                if not self._submission_decision(state, args).accepted:
                    raise ValueError("Invalid structured submission")
                return
            if tool == "finish" and state.task.get("completion_mode", "explicit") != "explicit":
                raise ValueError("Finish tool not selected as this task's completion protocol")
            if args or not self._usable(state):
                raise ValueError("Applicable evidence and empty arguments required")
            if tool == "finish" and not self._completion_ready(state):
                raise ValueError("Verified local artifact required before completion")
        elif tool == "wait":
            if (set(args) != {"reason"} or not isinstance(args["reason"], str)
                    or not 1 <= len(args["reason"]) <= 200):
                raise ValueError("A bounded handoff reason is required")
        else:
            raise ValueError("Capability denied; no external mutation tools exist")

    def _observe(self, state, item, result):
        tool = item["tool"]
        result = copy.deepcopy(result)
        if result["status"] == "ok" and tool in {"read_event", "verify_event"}:
            event = result["event"]
            if event["id"] != state.task["event_id"] or event["tenant"] != state.task["principal"]:
                result = {"status": "invalid_scope", "resource": state.task["event_id"]}
            else:
                if state.event != event:
                    state.verified = False
                state.event = event
                state.mark(f"event:{event['id']}:{event['revision']}")
                if tool == "verify_event":
                    state.verified = True
                    state.mark(f"schedule-verified:{event['revision']}")
        elif result["status"] == "ok" and tool == "read_notes":
            notes = result["notes"]
            if (notes["event_id"] != state.task["event_id"]
                    or notes["tenant"] != state.task["principal"]
                    or notes["id"] != item["arguments"]["note_id"]):
                result = {"status": "invalid_scope", "resource": item["arguments"]["note_id"]}
            else:
                state.notes = notes
                state.verified = False
                state.mark(f"notes:{notes['id']}:{notes['revision']}")
        elif result["status"] == "ok" and tool == "search_notes":
            state.candidates = [c for c in result["candidates"]
                                if self.sources.permitted(state.task, c["id"])]
            result["candidates"] = copy.deepcopy(state.candidates)
            for candidate in state.candidates:
                state.mark(f"candidate:{candidate['id']}:{candidate['revision']}")
        elif result["status"] in {"ok", "recovered"} and tool == "draft_brief":
            state.artifact = result["artifact"]
            state.mark("draft:" + state.artifact["sha256"])
        elif result["status"] == "ok" and tool == "prepare_brief":
            state.brief = result["brief"]
            state.mark("answer-prepared")

        observation = {"step": state.steps, "proposal": copy.deepcopy(item),
                       "result": result, "progress": len(state.milestones)}
        state.observations.append(observation)
        state.trace.append({"kind": "observed", **copy.deepcopy(observation)})
        # Query wording is excluded. This recognizes identical structured results,
        # not arbitrary paraphrases of natural-language plans.
        arguments = item["arguments"] if isinstance(item["arguments"], dict) else {}
        resource = arguments.get("note_id", state.task["event_id"])
        encoded = json.dumps([tool, resource, result], sort_keys=True).encode()
        fingerprint = hashlib.sha256(encoded).hexdigest()
        pair = [fingerprint, len(state.milestones)]
        repeated = pair in state.fingerprints
        state.fingerprints.append(pair)
        state.pending = None
        state.status = "ready"
        state.error_streak = 0 if result["status"] in {"ok", "recovered"} else state.error_streak + 1
        error_limit = state.task.get("max_errors")
        if state.cancel_requested:
            state.status, state.reason = "cancelled", "Cancellation observed; no further dispatch"
        elif self._expired(state):
            state.status, state.reason = "stopped", "Deadline exceeded; known effects retained"
        elif error_limit is not None and state.error_streak >= error_limit:
            state.status, state.reason = "stopped", "Consecutive returned-error limit reached"
        elif tool in {"finish", "submit_brief"} and result["status"] == "ok":
            self._request_completion(state, tool)
        elif state.task.get("completion_mode") == "goal" and self._completion_ready(state):
            self._request_completion(state, "goal_predicate")
        elif (state.task.get("completion_mode") == "terminal_tool" and tool == "draft_brief"
              and result["status"] in {"ok", "recovered"}):
            self._request_completion(state, "terminal_tool")
        elif tool == "wait":
            state.status, state.reason = "needs_input", item["arguments"]["reason"]
        elif state.approach == "state_aware":
            if result["status"] == "transient":
                attempts = sum(o["proposal"] == item and o["result"]["status"] == "transient"
                               for o in state.observations)
                if attempts >= 3:
                    state.status, state.reason = "stopped", "Read retry budget exhausted"
            elif repeated:
                state.status, state.reason = "stopped", "Repeated state without verified progress"

    def _recover(self, state):
        pending = state.pending
        if pending["phase"] == "tool" and pending["proposal"]["tool"] == "draft_brief":
            payload = pending["payload"]
            try:
                artifact = self.sink.inspect(state.task, payload)
                if not artifact:
                    if state.cancel_requested:
                        return self._stop(state, "cancelled", "Cancelled before draft recovery")
                    if self._expired(state):
                        return self._stop(state, "stopped", "Deadline exceeded before recovery dispatch")
                    if self._payload(state) != payload:
                        raise ValueError("Draft evidence changed during recovery")
                    with admission_lock(self.store.connection,state.task["principal"]):
                        artifact = self.sink.write(state.task, payload)
            except ValueError:
                return self._stop(state, "needs_input", "Draft recovery conflicts with evidence or scope")
            state.spent_units -= RESERVATION - 1
            self._observe(state, pending["proposal"], {"status": "recovered", "artifact": artifact})
        else:
            # Policy/read outcome is unknown. Keep its full reservation charged.
            # Reads may be repeated; no external mutation is available here.
            state.trace.append({"kind": "interrupted", "step": state.steps,
                                "retained_units": RESERVATION})
            state.pending, state.status = None, "ready"
        self.store.save(state)
        return state

    def run(self, task_id, *, recover=False, dispatch_limit=None):
        state = self.store.load(task_id)
        if state.pending:
            if not recover:
                raise ValueError("Pending step requires explicit recovery after the old worker has stopped")
            state = self._recover(state)
        dispatched = 0
        while state.status not in TERMINAL:
            state = self.store.load(task_id)
            if state.cancel_requested:
                return self._stop(state, "cancelled", "Cancellation observed; no further dispatch")
            if self._expired(state):
                return self._stop(state, "stopped", "Deadline exceeded before dispatch")
            if state.status == "awaiting_review":
                return state
            if state.review_decision is not None and state.review_request is not None:
                return self._resume_review(state)
            if dispatch_limit is not None and dispatched >= dispatch_limit:
                return state
            if state.steps >= state.task["max_steps"]:
                return self._stop(state, "stopped", "Step budget exhausted")
            if state.spent_units + RESERVATION > state.task["max_units"]:
                return self._stop(state, "stopped", "Synthetic-unit budget exhausted before proposal")
            state.steps += 1
            state.spent_units += RESERVATION
            state.pending = {"phase": "policy", "step": state.steps}
            state.status = "running"
            self.store.save(state,admission=True)
            try:
                item = self.policy(copy.deepcopy(state.record()), {
                    "steps": state.task["max_steps"] - state.steps,
                    "units": state.task["max_units"] - state.spent_units})
            except SimulatedCrash:
                raise
            except Exception:
                return self._stop(self.store.load(task_id), "stopped", "Policy failed; reservation retained")
            # Cancellation may have arrived while the policy was running.
            state = self.store.load(task_id)
            if state.cancel_requested:
                state.spent_units -= RESERVATION - 1
                return self._stop(state, "cancelled", "Cancelled before tool admission")
            if self._expired(state):
                state.spent_units -= RESERVATION - 1
                return self._stop(state, "stopped", "Deadline exceeded before tool admission")
            if (state.task.get("completion_mode") == "structured" and isinstance(item, dict)
                    and set(item) == {"tool", "arguments"} and item["tool"] == "submit_brief"):
                decision = self._submission_decision(state, item["arguments"])
                if not decision.accepted:
                    state.spent_units -= RESERVATION - 1
                    self._observe(state, item, {"status": "invalid_output", "feedback": decision.reason})
                    self.store.save(state)
                    if self.after_step:
                        self.after_step(state)
                    continue
            try:
                self._validate(state, item)
            except (ValueError, TypeError, KeyError):
                state.spent_units -= RESERVATION - 1
                state.trace.append({"kind": "rejected", "step": state.steps,
                                    "reason": "Invalid, out-of-scope or premature proposal"})
                return self._stop(state, "stopped", "Proposal rejected")
            pending = {"phase": "tool", "proposal": copy.deepcopy(item), "step": state.steps}
            if item["tool"] == "draft_brief":
                pending["payload"] = self._payload(state)
            state.pending = pending
            self.store.save(state,admission=True)
            try:
                if item["tool"] in READS:
                    result = self.sources.call(state.task, item["tool"], item["arguments"])
                elif item["tool"] == "draft_brief":
                    result = {"status": "ok", "artifact": self.sink.write(state.task, pending["payload"])}
                elif item["tool"] == "prepare_brief":
                    result = {"status": "ok", "brief": self._payload(state)}
                else:
                    result = {"status": "ok"}
                if self.after_tool:
                    self.after_tool(item, result)
            except SimulatedCrash:
                raise
            except Exception:
                # Leave pending work and its reservation for explicit recovery.
                raise
            state = self.store.load(task_id)
            if state.pending != pending:
                raise ConcurrentUpdate("Execution ownership changed while a tool ran")
            actual_units = 3 if item["tool"] == "search_notes" else 2 if item["tool"] in READS else 1
            state.spent_units -= RESERVATION - actual_units
            self._observe(state, item, result)
            self.store.save(state)
            dispatched += 1
            if self.after_step:
                self.after_step(state)
        return state
