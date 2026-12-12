"""Trusted local instrumentation: metadata only, never source text or instructions."""
import json
from .document_tools import digest


def record_revision_conflict(store, scope, current_revision):
    # Called inside DocumentTools' admission transaction, after scope checks.
    record = {'document_id':scope.document_id,'expected_revision':scope.expected_revision,
              'observed_revision':current_revision}
    identity = digest({'parent':scope.source_task_id,'principal':scope.principal,**record})
    store.connection.execute('CREATE TABLE IF NOT EXISTS learning_revision_events ('
        'id TEXT PRIMARY KEY, parent TEXT, principal TEXT, body TEXT)')
    store.connection.execute('INSERT OR IGNORE INTO learning_revision_events VALUES (?,?,?,?)',
        (identity,scope.source_task_id,scope.principal,json.dumps(record,sort_keys=True)))
