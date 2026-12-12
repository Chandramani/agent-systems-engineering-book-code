"""Bounded local read workers using the same source scope and SQLite store."""
from .evidence import EvidenceSearch


class ReadWorkers:
    def __init__(self, store, sources, task_id, *, units=4):
        self.store, self.sources, self.task_id = store, sources, task_id
        self.state = store.load(task_id)
        if type(units) is not int or units < 0:
            raise ValueError("Nonnegative budget required")
        with store.connection:
            store.connection.execute("CREATE TABLE IF NOT EXISTS worker_budgets (task TEXT PRIMARY KEY, remaining INTEGER)")
            store.connection.execute("CREATE TABLE IF NOT EXISTS read_workers (parent TEXT, child TEXT, note TEXT, "
                "PRIMARY KEY(parent,child))")
            store.connection.execute("INSERT OR IGNORE INTO worker_budgets VALUES (?,?)",(task_id,units))

    @property
    def remaining(self):
        return self.store.connection.execute("SELECT remaining FROM worker_budgets WHERE task=?",(self.task_id,)).fetchone()[0]

    def run(self, child_id, note_id, *, capabilities=("read_notes",)):
        if set(capabilities) != {"read_notes"} or note_id not in self.state.task["allowed_notes"]:
            raise PermissionError("Worker scope must be a permitted read subset")
        with self.store.connection:
            old = self.store.connection.execute("SELECT note FROM read_workers WHERE parent=? AND child=?",
                                                (self.task_id,child_id)).fetchone()
            if old:
                raise ValueError("Child identity already used; inspect rather than relaunch")
            changed = self.store.connection.execute("UPDATE worker_budgets SET remaining=remaining-1 "
                "WHERE task=? AND remaining>=1",(self.task_id,)).rowcount
            if not changed:
                raise ValueError("Worker budget exhausted")
            self.store.connection.execute("INSERT INTO read_workers VALUES (?,?,?)",(self.task_id,child_id,note_id))
        result = self.sources.call(self.state.task, "read_notes", {"note_id": note_id})
        evidence = []
        if result["status"] == "ok":
            n = result["notes"]
            evidence = [{"id": n["id"], "revision": n["revision"], "text": n["text"]}]
        return {"parent_id": self.task_id, "child_id": child_id, "status": result["status"], "evidence": evidence}

    def accept(self, result):
        if (not isinstance(result, dict) or set(result) != {"parent_id","child_id","status","evidence"}
                or result["parent_id"] != self.task_id or result["status"] != "ok"
                or not isinstance(result["evidence"],list) or len(result["evidence"]) != 1):
            return False
        record = self.store.connection.execute("SELECT note FROM read_workers WHERE parent=? AND child=?",
                                               (self.task_id,result["child_id"])).fetchone()
        ref = result["evidence"][0]
        return bool(record and isinstance(ref,dict) and set(ref) == {"id","revision","text"}
                    and ref["id"] == record[0] and EvidenceSearch(self.sources).check_reference(self.state.task,ref))
