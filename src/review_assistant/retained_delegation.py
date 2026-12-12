"""Retained read-only delegation; CLI faults stop real processes at two boundaries."""
from anton_actions.model import ProcessCrash
from .durable_delegation import DurableReadWorkers
from .workspace import open_project

STAGES = ('delegate-prepare','delegate-crash','delegate-status','delegate-recover',
          'delegate-crash-saved','delegate-reuse','delegate-revoke','delegate-accept')
PRIMARY = 'review-1/primary-reader'
BACKUP = 'review-1/backup-reader'


def continue_delegation(directory, stage):
    from .tutorial import load_sources,save_sources
    sources = load_sources(directory)
    with open_project(directory) as project:
        historical = project.store.load('review-1').record()
        workers = DurableReadWorkers(project.store,sources,'review-1',principal='reader',
                                     units=4 if stage=='delegate-prepare' else None)
        if stage=='delegate-prepare':
            primary = workers.prepare(PRIMARY,'primary',max_attempts=2)
            backup = workers.prepare(BACKUP,'backup',max_attempts=1)
            result = {'status':'prepared','children':[primary,backup],'remaining_units':workers.remaining}
        elif stage=='delegate-crash':
            def crash():
                raise ProcessCrash('Read returned before receipt commit')
            outcome = workers.run(PRIMARY,after_read=crash)
            result = {'status':outcome['status'],'remaining_units':workers.remaining}
        elif stage=='delegate-status':
            current = workers.inspect(PRIMARY)
            result = {'status':current['state'],**current}
        elif stage=='delegate-recover':
            # Host has observed the previous CLI process stop. No timeout guesses or automatic retries.
            current = workers.inspect(PRIMARY)
            if current['state']=='running':
                workers.interrupt(PRIMARY,expected_attempt=1,old_worker_stopped=True)
            current = workers.inspect(PRIMARY)
            outcome = (workers.retry(PRIMARY,expected_attempt=1) if current['state']=='interrupted'
                       else workers.run(PRIMARY))
            result = {'status':outcome['status'],'attempts':workers.inspect(PRIMARY)['attempts'],
                      'decision':workers.accept(PRIMARY),'remaining_units':workers.remaining}
        elif stage=='delegate-crash-saved':
            def crash():
                raise ProcessCrash('Receipt committed before coordinator received it')
            outcome = workers.run(BACKUP,after_persist=crash)
            result = {'status':outcome['status'],'remaining_units':workers.remaining}
        elif stage=='delegate-reuse':
            before = len(sources.calls)
            outcome = workers.run(BACKUP)
            worker_reads = len(sources.calls)-before
            decision = workers.accept(BACKUP)
            result = {'status':outcome['status'],'reused':outcome.get('reused',False),
                      'worker_reads':worker_reads,'decision':decision,
                      'attempts':workers.inspect(BACKUP)['attempts'],'remaining_units':workers.remaining}
        elif stage=='delegate-revoke':
            sources.denied.add('backup')
            save_sources(directory,sources)
            result = {'status':'fixture_permission_revoked','remaining_units':workers.remaining}
        elif stage=='delegate-accept':
            decision = workers.accept(BACKUP)
            cached = workers.run(BACKUP)
            result = {'status':'accepted' if decision['accepted'] else 'rejected','decision':decision,
                      'cached_status':cached['status'],'cached_body_withheld':'receipt' not in cached,
                      'job_state':workers.inspect(BACKUP)['state'],'remaining_units':workers.remaining}
        else:
            raise ValueError('Unknown delegation stage')
        return {'stage':stage,'task_id':'review-1','result':result,
                'historical_task_unchanged':project.store.load('review-1').record()==historical,
                'document':project.documents.describe('reader',project.current['document_id'])}
