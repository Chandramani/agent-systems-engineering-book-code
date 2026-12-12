"""Offline merge continuation over the same task, reader pool and local draft."""
from .delegation_merge import DelegationMerge
from .durable_delegation import DurableReadWorkers
from .retained_delegation import PRIMARY
from .workspace import open_project

STAGES = ('merge-fixture','merge-prepare','merge-inspect','merge-approve','merge-apply','merge-replay')
BACKUP = 'review-1/backup-focus-reader'
MERGE = 'review-1/focus-merge'
NOTE = 'Prioritize recovery design; retain retry policy as a disputed alternative.'


def continue_merge(directory,stage):
    from .tutorial import load_sources,save_sources
    sources = load_sources(directory)
    with open_project(directory) as project:
        historical = project.store.load('review-1').record()
        workers = DurableReadWorkers(project.store,sources,'review-1',principal='reader')
        merge = DelegationMerge(workers,project.documents)
        if stage=='merge-fixture':
            # Trusted fixture control, not a worker's permission or write tool.
            sources.denied.discard('backup')
            suffix = ' Review focus: retry policy.'
            if not sources.notes['backup']['text'].endswith(suffix):
                sources.notes['backup']['text']+=suffix
                sources.notes['backup']['revision']+=1
            save_sources(directory,sources)
            result = {'status':'fixture_changed','backup_access_restored':True,
                      'remaining_units':workers.remaining}
        elif stage=='merge-prepare':
            workers.prepare(BACKUP,'backup',max_attempts=1)
            workers.run(BACKUP)
            result = merge.prepare(MERGE,[
                {'child_id':PRIMARY,'claim':{'event_id':'event-1','field':'review_focus',
                 'value':'recovery design'},'editor_note':NOTE},
                {'child_id':BACKUP,'claim':{'event_id':'event-1','field':'review_focus',
                 'value':'retry policy'},'editor_note':'Prioritize retry policy.'}])
            result['status'] = result['state']
        elif stage=='merge-inspect':
            result = {'status':'unresolved',**merge.inspect(MERGE),'apply':merge.apply(MERGE)}
        elif stage=='merge-approve':
            preview = merge.inspect(MERGE)
            result = merge.approve(MERGE,expected_digest=preview['digest'],
                selected_claims={'review_focus':PRIMARY},selected_proposal=PRIMARY,
                rationale='Offline host decision: focus on recovery; retain the alternative visibly.')
            result['status'] = result['state']
        elif stage in {'merge-apply','merge-replay'}:
            before = project.sink.replacements
            result = merge.apply(MERGE)
            result['local_edits_this_run'] = project.sink.replacements-before
        else:
            raise ValueError('Unknown merge stage')
        result['remaining_units'] = workers.remaining
        return {'stage':stage,'task_id':'review-1','result':result,
                'historical_task_unchanged':project.store.load('review-1').record()==historical,
                'document':project.documents.describe('reader',project.current['document_id'])}
