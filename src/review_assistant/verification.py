"""Post-task review of the actual saved brief; protected fields cannot be repaired here."""
import json
from .document_tools import digest


def findings(project, sources, required_note):
    state = project.store.load(project.current["source_task_id"])
    observed = project.documents.read(state.task["principal"], project.current["document_id"])
    task, body = state.task, observed["brief"]
    event = sources.call(task, "verify_event", {"event_id": task["event_id"]})
    note = sources.call(task, "read_notes", {"note_id": body.get("notes_id")})
    issues = []
    if event["status"] != "ok" or note["status"] != "ok":
        issues.append({"id": "source_access", "repairable": False})
    else:
        current_event, current_note = event["event"], note["notes"]
        checks = {"event_identity": body["event_id"] == current_event["id"],
                  "event_version": body.get("event_revision") == current_event["revision"],
                  "meeting_start": body.get("meeting_start") == current_event["start"],
                  "note_version": body.get("notes_revision") == current_note["revision"],
                  "note_quote": body.get("notes_quote") == current_note["text"],
                  "note_applicability": current_note["event_id"] == task["event_id"]}
        issues.extend({"id": key, "repairable": False} for key, good in checks.items() if not good)
    if body.get("editor_note") != required_note:
        issues.append({"id": "editor_note", "repairable": True})
    return {"revision": observed["document"]["revision"], "issues": issues,
            "accepted": not issues, "source_task_id": task["task_id"]}


def repair(project, sources, required_note, *, max_repairs=2, propose=None, review_id=None):
    """A durable post-task review, separate from the original completed execution.

    The host fixes the literal note obligation. Model arguments cannot expand it.
    Crash during dispatch stays unknown; no automatic retry of a pending write.
    """
    if type(max_repairs) is not int or max_repairs < 0:
        raise ValueError("Nonnegative repair budget required")
    state = project.store.load(project.current["source_task_id"])
    principal, task_id = state.task["principal"], state.task["task_id"]
    review_id = review_id or task_id + "/editor-review"
    binding = digest([principal, task_id, project.current["document_id"]])
    db = project.store.connection
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS brief_reviews (id TEXT PRIMARY KEY, obligation TEXT, "
                   "max_repairs INTEGER, attempts INTEGER, status TEXT, ledger TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS brief_review_bindings (id TEXT PRIMARY KEY, binding TEXT)")
        old = db.execute("SELECT 1 FROM brief_reviews WHERE id=?", (review_id,)).fetchone()
        bound = db.execute("SELECT binding FROM brief_review_bindings WHERE id=?", (review_id,)).fetchone()
        if bound and bound[0] != binding:
            raise ValueError("Review identity already belongs to another task/document")
        if old and not bound and (principal != "reader" or task_id != "review-1"):
            raise ValueError("Legacy review can only be resumed in its original fixed scope")
        db.execute("INSERT OR IGNORE INTO brief_review_bindings VALUES (?,?)", (review_id,binding))
        db.execute("INSERT OR IGNORE INTO brief_reviews VALUES (?,?,?,0,'ready','[]')",
                   (review_id,digest(required_note),max_repairs))
    obligation, limit, attempts, status, raw = db.execute(
        "SELECT obligation,max_repairs,attempts,status,ledger FROM brief_reviews WHERE id=?",(review_id,)).fetchone()
    if obligation != digest(required_note) or limit != max_repairs:
        raise ValueError("A resumed review cannot change its requirement or budget")
    ledger = json.loads(raw)
    def finish(result_status, reason=""):
        with db:
            db.execute("UPDATE brief_reviews SET attempts=?,status=?,ledger=? WHERE id=?",
                       (attempts,result_status,json.dumps(ledger),review_id))
        return {"status":result_status,"reason":reason,"repairs":attempts,"ledger":ledger}
    if status in {"dispatching", "unknown"}:
        return finish("unknown","inspect_before_retry")
    seen = {x["revision"] for x in ledger if not x["accepted"]}
    while True:
        check = findings(project,sources,required_note)
        ledger.append(check)
        if check["accepted"]:
            return finish("accepted")
        if any(not x["repairable"] for x in check["issues"]):
            return finish("unresolved","protected_evidence")
        if check["revision"] in seen:
            return finish("repeated")
        seen.add(check["revision"])
        if attempts >= max_repairs:
            return finish("unresolved","budget")
        scope = project.documents.bind(principal,task_id,required_note)
        if scope.expected_revision != check["revision"]:
            return finish("unresolved","concurrent_revision")
        arguments = {"document_id":scope.document_id,"expected_revision":scope.expected_revision,
                     "editor_note":required_note}
        if propose:
            arguments = propose(dict(arguments))
        attempts += 1
        finish("dispatching")  # Durable reservation precedes file dispatch.
        result = project.documents.replace_note(scope,arguments)
        if result["status"] != "confirmed":
            return finish(result["status"])
        finish("ready")
