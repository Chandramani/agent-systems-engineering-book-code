"""Persistent fake calendar with explicit, configurable guarantees.

This is not Google Calendar's API contract. Strong keyed deduplication and its
retention period are simulation capabilities, not claims about a real service.
"""

import json
import sqlite3
import threading
from contextlib import closing

from .model import Conflict, DefinitiveNoEffect, canonical


class FakeCalendar:
    def __init__(self, path, keyed=True, lookup=True, retention=100, visibility_delay=0):
        self.path = str(path)
        self.keyed, self.lookup_enabled = keyed, lookup
        self.retention, self.visibility_delay = retention, visibility_delay
        self.faults = []
        self.lock = threading.Lock()
        self.calls = 0
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, reference TEXT, payload TEXT,
                    created REAL, visible REAL, invitations INTEGER
                );
                CREATE TABLE IF NOT EXISTS keys (
                    key TEXT PRIMARY KEY, event_id INTEGER, payload TEXT, expires REAL
                );
            """)

    def create(self, payload, key, now):
        with self.lock:
            self.calls += 1
            fault = self.faults.pop(0) if self.faults else None
        if fault == "before":
            raise TimeoutError("Connection lost before provider received request")
        if fault == "reject":
            raise DefinitiveNoEffect("Calendar permission denied; no event created")
        body = canonical(payload)
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT event_id,payload FROM keys WHERE key=? AND expires>?",
                                  (key, now)).fetchone() if self.keyed else None
            if previous:
                if previous[1] != body:
                    raise Conflict("Provider key reused with changed payload")
                event_id = previous[0]
            else:
                count = len(payload["attendees"]) if payload["send_updates"] == "all" else 0
                event_id = db.execute("""INSERT INTO events
                    (reference,payload,created,visible,invitations) VALUES (?,?,?,?,?)""",
                    (key, body, now, now + self.visibility_delay, count)).lastrowid
                if self.keyed:
                    db.execute("INSERT OR REPLACE INTO keys VALUES (?,?,?,?)",
                               (key, event_id, body, now + self.retention))
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
        if fault == "after":
            raise TimeoutError("Event committed; response lost")
        return {"event_id": event_id, "url": f"https://calendar.example.test/events/{event_id}"}

    def lookup(self, key, now):
        if not self.lookup_enabled:
            return []
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT id,payload FROM events WHERE reference=? AND visible<=?",
                              (key, now)).fetchall()
        return [{"event_id": row[0], "payload": json.loads(row[1]),
                 "url": f"https://calendar.example.test/events/{row[0]}"} for row in rows]

    def effects(self):
        """Ground truth for tests only; never available to the executor/model."""
        with closing(sqlite3.connect(self.path)) as db:
            count, invites = db.execute("SELECT COUNT(*),COALESCE(SUM(invitations),0) FROM events").fetchone()
        return {"events": count, "invitations": invites}
