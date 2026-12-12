"""Local admission and compatibility boundary. No worker termination or remote fence."""
from contextlib import contextmanager
import json


class OperationsPaused(PermissionError):
    pass


class IncompatibleWorkspace(ValueError):
    pass


def exists(db, table):
    return bool(db.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?',(table,)).fetchone())


# Exact columns for the state families used by the retained operational controller.
COLUMNS = {
    'tasks':{'id','revision','state'},
    'draft_catalog':{'document_id','task_id','principal','title','source_revision'},
    'workspace_operations':{'principal','schema_version','generation','paused','reason'},
    'operations_events':{'id','principal','generation','decision','reason'},
    'durable_reader_pools':{'parent','principal','task_digest','initial_units','remaining'},
    'durable_read_jobs':{'parent','child','request','request_digest','state','attempts','token','receipt_digest'},
    'durable_read_attempts':{'parent','child','attempt','token','state','receipt','receipt_digest'},
    'delegation_merges':{'parent','id','body','digest','decision','state','result'},
    'review_release':{'slot','current','previous','paused'},
    'learning_candidates':{'principal','id','body','artifact','decision'},
    'learning_snapshots':{'principal','id','body','artifact'},
    'learning_handoff_baselines':{'principal','body','artifact'},
    'review_eval_plans':{'principal','id','body'},
    'review_eval_bundles':{'principal','id','plan_id','body'},
}
VERSIONS = {'durable_read_jobs':'request','durable_read_attempts':'receipt','delegation_merges':'body',
            'learning_candidates':'body','learning_snapshots':'body','learning_handoff_baselines':'body',
            'review_eval_plans':'body','review_eval_bundles':'body'}


def compatibility(db):
    errors = []
    if db.execute('PRAGMA user_version').fetchone()[0]!=0:errors.append('unsupported_sqlite_user_version')
    for table,columns in COLUMNS.items():
        if exists(db,table):
            observed = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
            if observed!=columns:errors.append('unsupported_columns:'+table)
    if not errors and exists(db,'tasks'):
        from .contracts import State, Task
        try:
            for (raw,) in db.execute('SELECT state FROM tasks'):
                record = json.loads(raw)
                if (not isinstance(record,dict) or set(record)!=set(State.__dataclass_fields__)
                        or not isinstance(record.get('task'),dict)
                        or set(record['task'])!=set(Task.__dataclass_fields__)):
                    errors.append('unsupported_task_state_shape');break
                Task(**record['task'])
                if record['status'] not in {'ready','running','completed','cancelled','stopped','needs_input','awaiting_review'}:
                    errors.append('unsupported_task_state');break
                if record['pending'] is not None and (not isinstance(record['pending'],dict)
                        or record['pending'].get('phase') not in {'policy','tool'}):
                    errors.append('unsupported_pending_phase');break
        except (ValueError,TypeError):errors.append('malformed_task_state')
    if not errors:
        for table,column in VERSIONS.items():
            if not exists(db,table):continue
            try:
                for (raw,) in db.execute(f'SELECT {column} FROM {table} WHERE {column} IS NOT NULL'):
                    value = json.loads(raw)
                    if (not isinstance(value,dict) or type(value.get('schema_version')) is not int
                            or value['schema_version']!=1):
                        errors.append('unsupported_record_version:'+table);break
            except (ValueError,TypeError):errors.append('malformed_record:'+table)
        if exists(db,'workspace_operations'):
            for version,generation,paused in db.execute('SELECT schema_version,generation,paused FROM workspace_operations'):
                if type(version) is not int or version!=1 or type(generation) is not int or generation<0 or paused not in (0,1):
                    errors.append('unsupported_operations_control');break
    return {'compatible':not errors,'supported_record_version':1,'sqlite_user_version':0,
            'errors':sorted(set(errors)),'migration':'not_attempted',
            'scope':'known columns and version tags; not a proof of data correctness'}


def require_compatible(db):
    result = compatibility(db)
    if not result['compatible']:raise IncompatibleWorkspace(', '.join(result['errors']))
    return result


def is_paused(db,principal):
    if not exists(db,'workspace_operations'):return False
    require_compatible(db)
    row = db.execute('SELECT paused FROM workspace_operations WHERE principal=?',(principal,)).fetchone()
    if row and row[0]:return True
    if principal=='reader' and exists(db,'review_release'):
        release = db.execute('SELECT paused FROM review_release WHERE slot=1').fetchone()
        return bool(release and release[0])
    return False


def admit(db,principal):
    if is_paused(db,principal):raise OperationsPaused('Workspace paused; inspect or reconcile existing work')


@contextmanager
def admission_lock(db,principal):
    """Hold the checkpoint lock through a local or ledger admission, not a remote call."""
    own = not db.in_transaction
    if own:db.execute('BEGIN IMMEDIATE')
    try:
        admit(db,principal)
        yield
        if own:db.commit()
    except BaseException:
        if own:db.rollback()
        raise
