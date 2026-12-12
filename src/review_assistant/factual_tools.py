"""A separate evidence-bound capability; the Chapter 3 note contract is unchanged."""
import copy
from dataclasses import dataclass
from datetime import datetime
import sqlite3

from .document_tools import DocumentTools, digest, outcome
from .operations_gate import admit, OperationsPaused

SCHEDULE_FIELDS = {"meeting_start", "event_revision", "schedule_resolution"}
SCHEDULE_CONTRACT = {
    "server": "local.review-assistant", "name": "refresh_brief_schedule", "version": 1,
    "effect": "Replace only the local brief's derived start, event revision and resolution; no calendar mutation",
    "inputSchema": {"type": "object", "additionalProperties": False,
        "required": ["document_id", "expected_revision", "meeting_start", "event_revision", "evidence_digest"],
        "properties": {"document_id": {"type": "string"}, "expected_revision": {"type": "string"},
            "meeting_start": {"type": "string"}, "event_revision": {"type": "integer", "minimum": 1},
            "evidence_digest": {"type": "string"}}},
}


@dataclass(frozen=True)
class ScheduleScope:
    principal: str
    source_task_id: str
    document_id: str
    expected_revision: str
    meeting_start: str
    event_revision: int
    evidence_digest: str
    preserved_digest: str
    contract_digest: str


def protected_digest(body):
    return digest({key: value for key, value in body.items() if key not in SCHEDULE_FIELDS})


class ScheduleTools(DocumentTools):
    """Shares DocumentTools' catalog, lock, sink and change log; adds no generic patch."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.schedule_contract = copy.deepcopy(SCHEDULE_CONTRACT)

    def discover_schedule(self):
        return {**copy.deepcopy(self.schedule_contract), "digest": digest(self.schedule_contract)}

    def _observe_schedule(self, principal, task_id, document_id, sources):
        state, body, current = self._entry(principal, document_id)
        if state.task["task_id"] != task_id:
            raise PermissionError("Document is not the accepted task's artifact")
        event_result = sources.call(state.task, "verify_event", {"event_id": state.task["event_id"]})
        note_result = sources.call(state.task, "read_notes", {"note_id": body.get("notes_id")})
        if event_result["status"] != "ok" or note_result["status"] != "ok":
            raise PermissionError("Current scoped sources are unavailable")
        event, note = event_result["event"], note_result["notes"]
        if (event.get("id") != state.task["event_id"] or event.get("tenant") != principal
                or type(event.get("revision")) is not int or event["revision"] < 1
                or not isinstance(event.get("start"), str)):
            raise ValueError("Invalid authoritative event evidence")
        if datetime.fromisoformat(event["start"]).utcoffset() is None:
            raise ValueError("Schedule evidence needs an offset-aware timestamp")
        if (type(body.get("event_revision")) is not int or body["event_revision"] < 1
                or event["revision"] < body["event_revision"]):
            raise ValueError("Refuse malformed or regressed event revision")
        if (type(note.get("revision")) is not int or note["revision"] < 1
                or not isinstance(note.get("text"), str) or note.get("event_id") != state.task["event_id"] or note.get("id") != body.get("notes_id")
                or note.get("revision") != body.get("notes_revision") or note.get("text") != body.get("notes_quote")
                or note.get("superseded", False)):
            raise ValueError("Note evidence changed; this capability cannot repair it")
        evidence = {key: event[key] for key in ("id", "tenant", "revision", "start")}
        return state, body, current, evidence, note

    def bind_schedule(self, principal, task_id, sources):
        state = self.store.load(task_id)
        if state.task["principal"] != principal:
            raise PermissionError("Task is outside the principal's scope")
        document_id = "draft:" + self.sink.path(state.task).stem
        _, body, current, evidence, _ = self._observe_schedule(principal, task_id, document_id, sources)
        return ScheduleScope(principal, task_id, document_id, current["revision"], evidence["start"],
            evidence["revision"], digest(evidence), protected_digest(body), self.discover_schedule()["digest"])

    def check_schedule(self, scope, sources):
        try:
            _, body, current, evidence, note = self._observe_schedule(
                scope.principal, scope.source_task_id, scope.document_id, sources)
        except PermissionError:
            return {"accepted": False, "status": "denied", "issues": ["source_or_document_access"]}
        except (ValueError, KeyError, TypeError, OSError):
            return {"accepted": False, "status": "unresolved", "issues": ["source_evidence"]}
        if scope.meeting_start != evidence["start"] or scope.event_revision != evidence["revision"]:
            return {"accepted": False, "status": "evidence_changed", "issues": ["bound_target"]}
        if digest(evidence) != scope.evidence_digest:
            return {"accepted": False, "status": "evidence_changed", "issues": ["source_snapshot"]}
        if protected_digest(body) != scope.preserved_digest:
            return {"accepted": False, "status": "scope_changed", "issues": ["protected_content"]}
        issues = []
        if body.get("meeting_start") != evidence["start"]:
            issues.append("meeting_start")
        if body.get("event_revision") != evidence["revision"]:
            issues.append("event_revision")
        resolution = body.get("schedule_resolution")
        if resolution not in {"agrees", "calendar_rechecked"} or (
                note.get("start") != evidence["start"] and resolution != "calendar_rechecked"):
            issues.append("schedule_resolution")
        return {"accepted": not issues, "status": "accepted" if not issues else "repairable",
                "issues": issues, "revision": current["revision"], "evidence_digest": digest(evidence)}

    @staticmethod
    def arguments(scope):
        return {"document_id": scope.document_id, "expected_revision": scope.expected_revision,
                "meeting_start": scope.meeting_start, "event_revision": scope.event_revision,
                "evidence_digest": scope.evidence_digest}

    def refresh_schedule(self, scope, arguments, sources):
        if self.discover_schedule()["digest"] != scope.contract_digest:
            return outcome("contract_changed", "refresh_contract", "Schedule contract changed")
        if (not isinstance(arguments, dict) or set(arguments) != set(self.arguments(scope))
                or type(arguments.get("event_revision")) is not int
                or any(not isinstance(arguments.get(k), str) for k in arguments if k != "event_revision")):
            return outcome("invalid_arguments", "correct_arguments", "Exact schedule fields required")
        if arguments != self.arguments(scope):
            return outcome("out_of_scope", "rebind_evidence", "Proposal exceeds the accepted evidence snapshot")
        effect_started = False
        try:
            with self._locked():
                check = self.check_schedule(scope, sources)
                if check["status"] not in {"accepted", "repairable"}:
                    return outcome(check["status"], "inspect", "Source, access or protected content changed")
                state, body, current = self._entry(scope.principal, scope.document_id)
                if current["revision"] != scope.expected_revision:
                    return outcome("revision_conflict", "refresh_revision", "Document changed after binding")
                if check["accepted"]:
                    return outcome("unchanged", "none", "Current brief already meets the schedule contract")
                admit(self.store.connection,scope.principal)
                updated = {**body, "meeting_start": scope.meeting_start, "event_revision": scope.event_revision,
                           "schedule_resolution": "calendar_rechecked"}
                effect_started = True
                artifact = self.sink.replace(state.task, current["revision"], updated)
                if self.after_replace:
                    self.after_replace(scope.document_id)
                cursor = self.store.connection.execute("INSERT INTO draft_changes "
                    "(document_id, principal, previous_revision, new_revision) VALUES (?, ?, ?, ?)",
                    (scope.document_id, scope.principal, current["revision"], artifact["sha256"]))
                return outcome("confirmed", "none", "Derived schedule refreshed locally", revision=artifact["sha256"],
                               change_id=cursor.lastrowid, evidence_digest=scope.evidence_digest)
        except OperationsPaused:
            return outcome("paused", "inspect", "Workspace paused; no schedule edit dispatched")
        except PermissionError:
            return outcome("denied", "ask_owner", "Scoped sources or document unavailable")
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, RuntimeError):
            return outcome("unknown" if effect_started else "unavailable", "inspect", "Inspect before another attempt")
