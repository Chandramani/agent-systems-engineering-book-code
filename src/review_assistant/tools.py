"""Synthetic source adapter and a fixed local draft sink. No network tools."""
import copy
import hashlib
import json
import os
from pathlib import Path


class Sources:
    def __init__(self, *, denied=(), transient_failures=0, mismatch=False,
                 conflict=False, discover=True):
        self.event = {"id": "event-1", "tenant": "reader", "revision": 1,
                      "start": "2027-01-12T10:00:00+05:30", "note_id": "primary"}
        common = {"event_id": "event-1", "tenant": "reader", "revision": 1,
                  "start": self.event["start"], "text": "Discuss recovery design and unresolved questions."}
        self.notes = {"primary": {**common, "id": "primary"},
                      "backup": {**common, "id": "backup"}}
        if mismatch:
            self.notes["primary"]["event_id"] = "unrelated-event"
        if conflict:
            self.notes["primary"]["start"] = "2027-01-12T09:00:00+05:30"
        self.denied = set(denied)
        self.transient_failures = transient_failures
        self.discover = discover
        self.calls = []

    def permitted(self, task, note_id):
        note = self.notes.get(note_id)
        return (note_id in task["allowed_notes"] and note_id not in self.denied
                and note is not None and note["tenant"] == task["principal"])

    def call(self, task, tool, args):
        self.calls.append({"tool": tool, "arguments": copy.deepcopy(args)})
        if (self.event["tenant"] != task["principal"]
                or self.event["id"] != task["event_id"]):
            return {"status": "denied", "resource": task["event_id"]}
        if tool in {"read_event", "verify_event"}:
            return {"status": "ok", "event": copy.deepcopy(self.event)}
        if tool == "read_notes":
            note_id = args["note_id"]
            if not self.permitted(task, note_id):
                return {"status": "denied", "resource": note_id}
            if self.transient_failures:
                self.transient_failures -= 1
                return {"status": "transient", "resource": note_id, "retry_after_ticks": 1}
            return {"status": "ok", "notes": copy.deepcopy(self.notes[note_id])}
        if tool == "search_notes":
            candidates = [copy.deepcopy(n) for n in self.notes.values()
                          if self.discover and self.permitted(task, n["id"])
                          and n["event_id"] == task["event_id"]]
            # Search returns identities/revisions, not full document bodies.
            return {"status": "ok", "candidates": [
                {k: n[k] for k in ("id", "revision")} for n in candidates]}
        raise ValueError("Unsupported read tool")


class DraftSink:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.replacements = 0

    def path(self, task):
        # No model-controlled path, filename or payload; task identity picks one slot.
        identity = json.dumps([task["principal"], task["task_id"]], separators=(",", ":"))
        key = hashlib.sha256(identity.encode()).hexdigest()
        target = self.directory / (key + ".json")
        if target.is_symlink() or target.resolve().parent != self.directory:
            raise ValueError("Draft destination must remain inside the local workspace")
        return target

    @staticmethod
    def encode(payload):
        return (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode()

    def inspect(self, task, payload):
        target = self.path(task)
        wanted = self.encode(payload)
        if target.exists():
            if target.read_bytes() != wanted:
                raise ValueError("Existing draft conflicts with accepted evidence")
            return {"filename": target.name, "sha256": hashlib.sha256(wanted).hexdigest()}
        return None

    def write(self, task, payload):
        existing = self.inspect(task, payload)
        if existing:
            return existing
        target = self.path(task)
        self._atomic_replace(target, payload)
        return self.inspect(task, payload)

    def replace(self, task, expected_revision, payload):
        """Caller must hold the shared document lock; no standalone remote CAS claim."""
        target = self.path(task)
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected_revision:
            raise ValueError("Document revision changed")
        self._atomic_replace(target, payload)
        return self.inspect(task, payload)

    def _atomic_replace(self, target, payload):
        # Single active writer; atomic rename is a process-crash teaching boundary,
        # not a power-loss durability or hostile-filesystem guarantee.
        temporary = target.with_suffix(".pending")
        if temporary.is_symlink():
            raise ValueError("Unsafe temporary draft path")
        with temporary.open("wb") as stream:
            stream.write(self.encode(payload))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        self.replacements += 1
