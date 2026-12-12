"""A separate durable review of one host-bound factual correction, no automatic rebase."""
from dataclasses import asdict
import json

from .document_tools import digest
from .factual_tools import ScheduleTools, ScheduleScope


def load_schedule_scope(store, review_id):
    row = store.connection.execute(
        "SELECT r.obligation,s.scope FROM schedule_reviews r JOIN schedule_review_scopes s "
        "ON s.id=r.id WHERE r.id=?", (review_id,)).fetchone()
    if row is None:
        raise KeyError(review_id)
    record = json.loads(row[1])
    if digest(record) != row[0]:
        raise ValueError("Persisted review scope does not match its fixed obligation")
    return ScheduleScope(**record)


def repair_schedule(project, sources, scope, *, max_repairs=1, review_id=None, propose=None, tools=None):
    if type(max_repairs) is not int or max_repairs < 0:
        raise ValueError("Nonnegative repair budget required")
    if (project.current["document_id"] != scope.document_id
            or project.current["source_task_id"] != scope.source_task_id):
        raise ValueError("Review scope does not belong to this project artifact")
    tools = tools or ScheduleTools(project.store, project.sink, after_replace=project.documents.after_replace)
    obligation = digest(asdict(scope))
    review_id = review_id or scope.source_task_id + "/schedule/" + obligation
    db = project.store.connection
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS schedule_reviews (id TEXT PRIMARY KEY, obligation TEXT, "
                   "max_repairs INTEGER, attempts INTEGER, status TEXT, ledger TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS schedule_review_scopes (id TEXT PRIMARY KEY, scope TEXT)")
        db.execute("INSERT OR IGNORE INTO schedule_reviews VALUES (?,?,?,0,'ready','[]')",
                   (review_id, obligation, max_repairs))
        previous = db.execute("SELECT obligation,max_repairs FROM schedule_reviews WHERE id=?",(review_id,)).fetchone()
        if previous != (obligation,max_repairs):
            raise ValueError("A resumed factual review cannot change its scope or budget")
        db.execute("INSERT OR IGNORE INTO schedule_review_scopes VALUES (?,?)",
                   (review_id,json.dumps(asdict(scope),sort_keys=True)))
    stored, limit, attempts, status, raw = db.execute(
        "SELECT obligation,max_repairs,attempts,status,ledger FROM schedule_reviews WHERE id=?", (review_id,)).fetchone()
    if stored != obligation or limit != max_repairs:
        raise ValueError("A resumed factual review cannot change its scope or budget")
    ledger = json.loads(raw)

    def finish(status, reason=""):
        with db:
            db.execute("UPDATE schedule_reviews SET attempts=?,status=?,ledger=? WHERE id=?",
                       (attempts, status, json.dumps(ledger), review_id))
        return {"status": status, "reason": reason, "repairs": attempts, "ledger": ledger, "review_id": review_id}

    if status in {"dispatching", "unknown"}:
        return finish("unknown", "inspect_before_retry")
    check = tools.check_schedule(scope, sources)
    ledger.append(check)
    if check["accepted"]:
        return finish("accepted")
    if check["status"] != "repairable":
        return finish("unresolved", check["status"])
    if attempts >= max_repairs:
        return finish("unresolved", "budget")
    arguments = tools.arguments(scope)
    if propose:
        arguments = propose(dict(arguments))
    attempts += 1
    finish("dispatching")
    result = tools.refresh_schedule(scope, arguments, sources)
    if result["status"] not in {"confirmed", "unchanged"}:
        return finish(result["status"], result["next_step"])
    final = tools.check_schedule(scope, sources)
    ledger.append(final)
    return finish("accepted" if final["accepted"] else "unresolved", "" if final["accepted"] else final["status"])
