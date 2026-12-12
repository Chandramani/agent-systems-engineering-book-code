"""Scoped preferences and a rebuildable view in the task store; no semantic index."""
from contextlib import contextmanager
import json
import math


class Preferences:
    ALLOWED = {"brief_style": {"concise", "detailed"}, "timezone": {"UTC", "Asia/Kolkata"}}

    def __init__(self, store):
        self.db = store.connection
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS review_preferences (principal TEXT, key TEXT, "
                "value TEXT, version INTEGER, expires REAL, origin TEXT, PRIMARY KEY(principal,key))")
            self.db.execute("CREATE TABLE IF NOT EXISTS preference_generations "
                "(principal TEXT, key TEXT, version INTEGER, PRIMARY KEY(principal,key))")
            self.db.execute("INSERT OR IGNORE INTO preference_generations SELECT principal,key,version FROM review_preferences")
            self.db.execute("CREATE TABLE IF NOT EXISTS preference_views "
                "(principal TEXT, key TEXT, version INTEGER, record TEXT, PRIMARY KEY(principal,key))")

    @contextmanager
    def _transaction(self):
        if self.db.in_transaction:
            raise ValueError('Preference decisions require their own transaction')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def generation(self, principal, key):
        row = self.db.execute('SELECT version FROM preference_generations WHERE principal=? AND key=?',
                              (principal,key)).fetchone()
        return 0 if row is None else row[0]

    def set(self, principal, key, value, *, origin, expires, now, expected_version=None):
        # principal and origin are trusted control-plane inputs, never model fields.
        if (origin != "authenticated_user" or not isinstance(key,str) or not isinstance(value,str)
                or key not in self.ALLOWED or value not in self.ALLOWED[key]):
            raise PermissionError("Only explicit supported user preferences may become active")
        if (type(now) not in (int,float) or type(expires) not in (int,float)
                or not math.isfinite(now) or not math.isfinite(expires) or expires <= now):
            raise ValueError("Finite current time and future expiry required")
        if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
            raise ValueError('Nonnegative observed generation required')
        with self._transaction():
            version = self.generation(principal,key)
            if expected_version is not None and expected_version != version:
                raise ValueError('Preference changed since the decision was prepared')
            version += 1
            self.db.execute('INSERT INTO preference_generations VALUES (?,?,?) ON CONFLICT(principal,key) '
                            'DO UPDATE SET version=excluded.version',(principal,key,version))
            self.db.execute("INSERT INTO review_preferences VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(principal,key) DO UPDATE SET value=excluded.value,version=excluded.version, "
                "expires=excluded.expires,origin=excluded.origin",
                (principal,key,json.dumps(value),version,expires,origin))
        return self.get(principal,key,now=now)

    def get(self, principal, key, *, now):
        row = self.db.execute("SELECT value,version,expires,origin FROM review_preferences "
                              "WHERE principal=? AND key=? AND expires>?",(principal,key,now)).fetchone()
        return None if row is None else {"value":json.loads(row[0]),"version":row[1],
                                        "expires":row[2],"origin":row[3]}

    def for_task(self, state, *, now):
        return {key:found for key in self.ALLOWED
                if (found := self.get(state.task['principal'],key,now=now)) is not None}

    def forget(self, principal, key, *, expected_version=None):
        if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
            raise ValueError('Nonnegative observed generation required')
        with self._transaction():
            if expected_version is not None and expected_version != self.generation(principal,key):
                raise ValueError('Preference changed since deletion was prepared')
            present = self.db.execute('SELECT 1 FROM review_preferences WHERE principal=? AND key=?',
                                     (principal,key)).fetchone()
            if present:
                version = self.generation(principal,key) + 1
                self.db.execute('UPDATE preference_generations SET version=? WHERE principal=? AND key=?',
                                (version,principal,key))
            self.db.execute('DELETE FROM review_preferences WHERE principal=? AND key=?',(principal,key))
            self.db.execute('DELETE FROM preference_views WHERE principal=? AND key=?',(principal,key))
        return {"deleted":"active_sqlite_record","derived_view":"deleted",
                "retained":"generation_metadata","backups_or_exports":"not_covered"}


class PreferenceView:
    """An actual persisted derived view; stale snapshots never become authority."""
    def __init__(self, store):
        self.preferences = Preferences(store)
        self.db = store.connection

    def refresh(self, state, key, *, now):
        principal = state.task['principal']
        with self.preferences._transaction():
            active = self.preferences.get(principal,key,now=now)
            if active is None:
                self.db.execute('DELETE FROM preference_views WHERE principal=? AND key=?',(principal,key))
            else:
                self.db.execute('INSERT INTO preference_views VALUES (?,?,?,?) ON CONFLICT(principal,key) '
                    'DO UPDATE SET version=excluded.version,record=excluded.record',
                    (principal,key,active['version'],json.dumps(active,sort_keys=True)))
        return self.read(state,key,now=now)

    def read(self, state, key, *, now):
        principal = state.task['principal']
        with self.preferences._transaction():
            row = self.db.execute('SELECT version,record FROM preference_views WHERE principal=? AND key=?',
                                  (principal,key)).fetchone()
            active = self.preferences.get(principal,key,now=now)
            if active is None or row is None:
                return {"status":"absent"}
            if row[0] != active['version'] or json.loads(row[1]) != active:
                return {"status":"stale"}
            return {"status":"current","preference":active}
