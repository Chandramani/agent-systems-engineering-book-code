"""Attributed source observations, deliberately separate from active preferences."""
from .document_tools import digest
from .evidence import read_evidence


class SourceJournal:
    def __init__(self, store):
        self.db = store.connection
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS source_journal (id TEXT PRIMARY KEY, principal TEXT, "
                "task_id TEXT, source_id TEXT, revision INTEGER, content_digest TEXT, excerpt TEXT)")

    def capture(self, state, sources, note_id):
        record = read_evidence(state.task,sources,note_id)
        if record is None:
            return {"status":"denied"}
        if type(record['revision']) is not int or record['revision'] < 1 or not isinstance(record['text'],str):
            raise ValueError('Versioned source text required')
        content_digest = digest(record['text'])
        identity = digest([state.task['principal'],state.task['task_id'],record['id'],record['revision'],content_digest])
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO source_journal VALUES (?,?,?,?,?,?,?)",(
                identity,state.task['principal'],state.task['task_id'],record['id'],record['revision'],
                content_digest,record['text'][:2000]))
        return {"status":"recorded","record_id":identity,"origin":"external_source",
                "category":"source_claim","source_id":record['id'],"revision":record['revision']}

    def read(self, state, sources, record_id):
        row = self.db.execute("SELECT source_id,revision,content_digest,excerpt FROM source_journal "
            "WHERE id=? AND principal=? AND task_id=?",(
                record_id,state.task['principal'],state.task['task_id'])).fetchone()
        if row is None:
            return {"status":"denied"}
        current = read_evidence(state.task,sources,row[0])
        if current is None:
            return {"status":"denied"}
        if current['revision'] != row[1] or digest(current['text']) != row[2]:
            return {"status":"stale","record_id":record_id}  # Old text is not returned as current evidence.
        return {"status":"available","record_id":record_id,"origin":"external_source",
                "category":"source_claim","source_id":row[0],"revision":row[1],"excerpt":row[3]}

    def forget(self, state, record_id):
        with self.db:
            deleted = self.db.execute('DELETE FROM source_journal WHERE id=? AND principal=? AND task_id=?',
                (record_id,state.task['principal'],state.task['task_id'])).rowcount
        return {'deleted_observation':bool(deleted),'backups_or_exports':'not_covered'}
