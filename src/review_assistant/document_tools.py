"""Chapter 3 extends real completed drafts from the Chapter 2 runtime.

The local catalog shares its SQLite store and DraftSink. The lock serializes
cooperating edit callers; the file and change log are not one atomic transaction.
No MCP transport, cloud write or general filesystem tool is exposed here.
"""
from contextlib import contextmanager
import copy
from dataclasses import dataclass
import hashlib
import json
import re
import sqlite3

from .operations_gate import admit, OperationsPaused


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


CONTRACT = {
    "server": "local.review-assistant", "name": "replace_editor_note", "version": 1,
    "effect": "Replace one editor_note in a completed local brief; no network or notifications",
    "inputSchema": {"type": "object", "additionalProperties": False,
        "required": ["document_id", "expected_revision", "editor_note"],
        "properties": {"document_id": {"type": "string", "pattern": "^draft:[a-f0-9]{64}$"},
                       "expected_revision": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                       "editor_note": {"type": "string", "minLength": 1, "maxLength": 2000}}},
}


@dataclass(frozen=True)
class EditScope:
    """Trusted task binding, not fields the proposal model may set or expand."""
    principal: str
    source_task_id: str
    document_id: str
    expected_revision: str
    desired_note: str
    contract_digest: str


def outcome(status, next_step, message, **details):
    return {"status": status, "next_step": next_step, "message": message, **details}


class DocumentTools:
    def __init__(self, store, sink, *, after_replace=None):
        self.store, self.sink, self.after_replace = store, sink, after_replace
        self.contract = copy.deepcopy(CONTRACT)
        with store.connection:
            store.connection.execute("CREATE TABLE IF NOT EXISTS draft_catalog "
                "(document_id TEXT PRIMARY KEY, task_id TEXT UNIQUE, principal TEXT, title TEXT, source_revision TEXT)")
            store.connection.execute("CREATE TABLE IF NOT EXISTS draft_revocations "
                "(principal TEXT, document_id TEXT, PRIMARY KEY(principal, document_id))")
            store.connection.execute("CREATE TABLE IF NOT EXISTS draft_changes "
                "(id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT, principal TEXT, "
                "previous_revision TEXT, new_revision TEXT)")

    @contextmanager
    def _locked(self):
        connection = self.store.connection
        if connection.in_transaction:
            raise ValueError("Document edits require their own admission transaction")
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            connection.commit()
        except BaseException:
            connection.rollback()
            raise

    def discover(self):
        return {**copy.deepcopy(self.contract), "digest": digest(self.contract)}

    def register(self, task_id, title="Review brief"):
        if not isinstance(title, str) or not title.strip() or len(title) > 120:
            raise ValueError("Bounded display title required")
        with self._locked():
            state = self.store.load(task_id)
            if state.status != "completed" or state.artifact is None:
                raise ValueError("Only a completed draft-producing task can be registered")
            document_id = "draft:" + self.sink.path(state.task).stem
            existing = self.store.connection.execute(
                "SELECT title FROM draft_catalog WHERE document_id=?", (document_id,)).fetchone()
            if existing:
                if existing[0] != title:
                    raise ValueError("Registration cannot silently rename a document")
                return self.describe(state.task["principal"], document_id)
            content = self.sink.path(state.task).read_bytes()
            revision = hashlib.sha256(content).hexdigest()
            if revision != state.artifact["sha256"]:
                raise ValueError("Initial artifact no longer matches completed-task evidence")
            self.store.connection.execute("INSERT INTO draft_catalog VALUES (?, ?, ?, ?, ?)",
                (document_id, task_id, state.task["principal"], title, revision))
            return self.describe(state.task["principal"], document_id)

    def _entry(self, principal, document_id):
        if self.store.connection.execute("SELECT 1 FROM draft_revocations WHERE principal=? AND document_id=?",
                                         (principal, document_id)).fetchone():
            raise PermissionError("Document is not currently available in scope")
        row = self.store.connection.execute(
            "SELECT task_id, title, source_revision FROM draft_catalog WHERE principal=? AND document_id=?",
            (principal, document_id)).fetchone()
        if row is None:
            raise PermissionError("Document is not currently available in scope")
        state = self.store.load(row[0])
        if state.task["principal"] != principal or state.status != "completed":
            raise PermissionError("Document lineage does not match the principal")
        path = self.sink.path(state.task)
        raw = path.read_bytes()
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("event_id") != state.task["event_id"]:
            raise ValueError("Draft body does not match its task lineage")
        return state, payload, {"document_id": document_id, "source_task_id": row[0],
            "title": row[1], "event_id": payload["event_id"],
            "revision": hashlib.sha256(raw).hexdigest(), "source_revision": row[2]}

    def describe(self, principal, document_id):
        return self._entry(principal, document_id)[2]

    def read(self, principal, document_id):
        _, payload, metadata = self._entry(principal, document_id)
        return {"document": metadata, "brief": copy.deepcopy(payload)}

    def list_documents(self, principal):
        ids = self.store.connection.execute(
            "SELECT document_id FROM draft_catalog WHERE principal=? ORDER BY rowid", (principal,)).fetchall()
        results = []
        for (document_id,) in ids:
            try:
                results.append(self.describe(principal, document_id))
            except PermissionError:
                continue
        return results

    def bind(self, principal, source_task_id, desired_note):
        # Host-side binding occurs before model proposals, using known task identity.
        state = self.store.load(source_task_id)
        if state.task["principal"] != principal:
            raise PermissionError("Task is outside the principal's scope")
        document_id = "draft:" + self.sink.path(state.task).stem
        current = self.describe(principal, document_id)
        if not self._valid_note(desired_note):
            raise ValueError("Editor note must be nonblank, at most 2000 characters, without NUL")
        return EditScope(principal, source_task_id, document_id, current["revision"],
                         desired_note, self.discover()["digest"])

    @staticmethod
    def _valid_note(value):
        return isinstance(value, str) and bool(value.strip()) and len(value) <= 2000 and "\x00" not in value

    def revoke(self, principal, document_id):
        with self.store.connection:
            self.store.connection.execute("INSERT OR IGNORE INTO draft_revocations VALUES (?, ?)",
                                          (principal, document_id))

    def replace_note(self, scope, arguments):
        return self._invoke(scope, arguments, "narrow")

    def baseline_update(self, scope, arguments, *, clarify=False):
        """Deliberately flawed comparison only; not in the normal CLI tool registry."""
        return self._invoke(scope, arguments, "clarifying_name" if clarify else "naive_name")

    def _invoke(self, scope, arguments, mode):
        narrow = mode == "narrow"
        if mode != "naive_name" and self.discover()["digest"] != scope.contract_digest:
            return outcome("contract_changed", "refresh_contract", "Pinned tool contract changed")
        keys = {"document_id", "expected_revision", "editor_note"} if narrow else {"name", "text"}
        if (not isinstance(arguments, dict) or set(arguments) != keys
                or any(not isinstance(v, str) for v in arguments.values())):
            return outcome("invalid_arguments", "correct_arguments", "Exact string fields required")
        text = arguments["editor_note"] if narrow else arguments["text"]
        if not self._valid_note(text):
            return outcome("invalid_arguments", "correct_arguments", "Invalid editor-note value")
        if narrow and (not re.fullmatch(r"draft:[a-f0-9]{64}", arguments["document_id"])
                       or not re.fullmatch(r"[a-f0-9]{64}", arguments["expected_revision"])):
            return outcome("invalid_arguments", "correct_arguments", "Invalid identity or revision format")
        effect_started = False
        try:
            with self._locked():
                if narrow:
                    document_id = arguments["document_id"]
                else:
                    matches = [d for d in self.list_documents(scope.principal) if d["title"] == arguments["name"]]
                    if not matches:
                        return outcome("not_found", "clarify_identity", "No accessible document matches")
                    if mode == "clarifying_name" and len(matches) != 1:
                        return outcome("ambiguous", "clarify_identity", "Choose an observed document identity",
                                       candidates=matches)
                    document_id = matches[0]["document_id"]
                if mode != "naive_name" and (document_id != scope.document_id or text != scope.desired_note):
                    return outcome("out_of_scope", "clarify_identity", "Proposal differs from accepted edit task")
                state, payload, current = self._entry(scope.principal, document_id)
                if mode != "naive_name" and state.task["task_id"] != scope.source_task_id:
                    return outcome("out_of_scope", "clarify_identity", "Source task identity mismatch")
                expected = arguments["expected_revision"] if narrow else scope.expected_revision
                if mode != "naive_name" and (expected != scope.expected_revision or current["revision"] != expected):
                    if expected == scope.expected_revision and current["revision"] != expected:
                        from .learning_signals import record_revision_conflict
                        record_revision_conflict(self.store,scope,current["revision"])
                    return outcome("revision_conflict", "refresh_revision", "Document changed; re-read and re-propose")
                admit(self.store.connection,scope.principal)
                updated = {**payload, "editor_note": text}
                effect_started = True
                artifact = self.sink.replace(state.task, current["revision"], updated)
                if self.after_replace:
                    self.after_replace(document_id)
                cursor = self.store.connection.execute("INSERT INTO draft_changes "
                    "(document_id, principal, previous_revision, new_revision) VALUES (?, ?, ?, ?)",
                    (document_id, scope.principal, current["revision"], artifact["sha256"]))
                return outcome("confirmed", "none", "Local editor note replaced", document_id=document_id,
                               previous_revision=current["revision"], revision=artifact["sha256"], change_id=cursor.lastrowid)
        except OperationsPaused:
            return outcome("paused", "inspect", "Workspace paused; no edit dispatched")
        except PermissionError:
            return outcome("denied", "ask_owner", "Document is not currently available in scope")
        except (OSError, ValueError, sqlite3.Error, RuntimeError):
            if effect_started:
                return outcome("unknown", "reconcile", "Edit may have happened; inspect before another attempt")
            return outcome("unavailable", "stop", "Document operation unavailable; no edit dispatched")
