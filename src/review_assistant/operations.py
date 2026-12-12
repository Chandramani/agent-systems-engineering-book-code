"""Local version admission exercise; no deployment backend or autonomous promotion."""
import json
from dataclasses import asdict
from .evaluation import Harness
from .operations_gate import admit


class Releases:
    def __init__(self, store, initial):
        self.db = store.connection
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS review_release (slot INTEGER PRIMARY KEY, "
                            "current TEXT, previous TEXT, paused INTEGER)")
            self.db.execute("INSERT OR IGNORE INTO review_release VALUES (1,?,NULL,0)",(json.dumps(asdict(initial)),))

    def state(self):
        current, previous, paused = self.db.execute("SELECT current,previous,paused FROM review_release WHERE slot=1").fetchone()
        return {"current":json.loads(current),"previous":None if previous is None else json.loads(previous),"paused":bool(paused)}

    def install(self, candidate, report, *, checkpoint_schema=1):
        # Trusted release controller owns report input and explicit install decision.
        if (type(checkpoint_schema) is not int or checkpoint_schema != 1 or not report["promote"] or report["artifact"] != candidate.artifact
                or report["baseline_artifact"] != Harness(**self.state()["current"]).artifact):
            raise ValueError("Candidate, baseline, gate or checkpoint schema mismatch")
        with self.db:
            self.db.execute("UPDATE review_release SET previous=current,current=? WHERE slot=1",
                            (json.dumps(asdict(candidate)),))

    def pause(self):
        with self.db:
            self.db.execute("UPDATE review_release SET paused=1 WHERE slot=1")

    def admit(self):
        admit(self.db,"reader")
        if self.state()["paused"]:
            raise PermissionError("New task admission paused; reconciliation remains separate")
        return Harness(**self.state()["current"])

    def rollback(self):
        current = self.state()
        if current["previous"] is None:
            raise ValueError("No previous compatible release")
        with self.db:
            self.db.execute("UPDATE review_release SET current=previous,previous=NULL,paused=1 WHERE slot=1")
        return self.state()
