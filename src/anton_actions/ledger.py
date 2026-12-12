"""SQLite action ledger; each method uses a short local transaction.

The provider lives in a separate database. There is deliberately no transaction
covering both the ledger and the external effect.
"""

import json
import sqlite3
import uuid
from contextlib import contextmanager

from .model import Conflict, canonical, digest, normalize


class Ledger:
    def __init__(self, path):
        self.path = str(path)
        with self.tx() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS actions (
                    tenant TEXT, id TEXT, workflow_step TEXT,
                    payload TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    approval TEXT NOT NULL, approved_until REAL NOT NULL,
                    provider_key TEXT NOT NULL, state TEXT NOT NULL,
                    token TEXT, lease_until REAL, attempts INTEGER DEFAULT 0,
                    first_attempt REAL, result TEXT, reason TEXT,
                    PRIMARY KEY (tenant, id), UNIQUE (tenant, workflow_step)
                );
                CREATE TABLE IF NOT EXISTS history (
                    tenant TEXT, id TEXT, state TEXT, at REAL, reason TEXT
                );
            """)

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def accept(self, tenant, action_id, workflow_step, payload, approval, approved_until, now=0):
        """Caller is trusted application code after approval, never model-supplied approval."""
        if not all(isinstance(x, str) and x.strip() for x in
                   (tenant, action_id, workflow_step, approval)):
            raise ValueError("Action identity and approval reference are required")
        if approved_until <= now:
            raise ValueError("Approval already expired")
        body = canonical(normalize(payload))
        with self.tx() as db:
            existing = db.execute(
                "SELECT * FROM actions WHERE tenant=? AND (id=? OR workflow_step=?)",
                (tenant, action_id, workflow_step),
            ).fetchall()
            if existing:
                row = existing[0]
                if (len(existing) != 1 or row["id"] != action_id or
                        row["workflow_step"] != workflow_step or row["payload"] != body):
                    raise Conflict("Identity, workflow step or approved payload changed")
                return dict(row)
            key = digest(canonical([tenant, action_id, "calendar.create"]))
            db.execute("""INSERT INTO actions
                (tenant,id,workflow_step,payload,fingerprint,approval,approved_until,
                 provider_key,state) VALUES (?,?,?,?,?,?,?,?, 'prepared')""",
                (tenant, action_id, workflow_step, body, digest(body), approval, approved_until, key))
            self._history(db, tenant, action_id, "prepared", now, "Approved payload persisted")
        return self.get(tenant, action_id)

    def get(self, tenant, action_id):
        with self.tx() as db:
            row = db.execute("SELECT * FROM actions WHERE tenant=? AND id=?",
                             (tenant, action_id)).fetchone()
            if row is None:
                raise KeyError((tenant, action_id))
            return dict(row)

    @staticmethod
    def _history(db, tenant, action_id, state, now, reason):
        db.execute("INSERT INTO history VALUES (?,?,?,?,?)", (tenant, action_id, state, now, reason))

    def claim(self, tenant, action_id, expected, target, now, lease=10):
        token = uuid.uuid4().hex
        with self.tx() as db:
            row = db.execute("SELECT * FROM actions WHERE tenant=? AND id=?",
                             (tenant, action_id)).fetchone()
            if row is None or row["state"] != expected:
                return None
            db.execute("""UPDATE actions SET state=?, token=?, lease_until=?
                WHERE tenant=? AND id=?""", (target, token, now + lease, tenant, action_id))
            self._history(db, tenant, action_id, target, now, "Worker claimed action")
            return dict(db.execute("SELECT * FROM actions WHERE tenant=? AND id=?",
                                   (tenant, action_id)).fetchone())

    def begin_attempt(self, action, now):
        with self.tx() as db:
            changed = db.execute("""UPDATE actions SET attempts=attempts+1,
                first_attempt=COALESCE(first_attempt, ?) WHERE tenant=? AND id=? AND token=?
                AND state IN ('executing','reconciling')""",
                (now, action["tenant"], action["id"], action["token"])).rowcount
            if not changed:
                raise Conflict("Worker claim is stale")

    def finish(self, action, state, now, reason, result=None):
        with self.tx() as db:
            changed = db.execute("""UPDATE actions SET state=?,result=?,reason=?,token=NULL,
                lease_until=NULL WHERE tenant=? AND id=? AND token=?
                AND state IN ('executing','reconciling')""",
                (state, json.dumps(result) if result is not None else None, reason,
                 action["tenant"], action["id"], action["token"])).rowcount
            if changed:
                self._history(db, action["tenant"], action["id"], state, now, reason)
            return bool(changed)

    def recover_expired(self, now):
        with self.tx() as db:
            rows = db.execute("""SELECT tenant,id FROM actions WHERE
                state IN ('executing','reconciling') AND lease_until<=?""", (now,)).fetchall()
            for row in rows:
                db.execute("""UPDATE actions SET state='unknown',token=NULL,lease_until=NULL
                    WHERE tenant=? AND id=?""", (row["tenant"], row["id"]))
                self._history(db, row["tenant"], row["id"], "unknown", now, "Worker lease expired")
            return len(rows)
