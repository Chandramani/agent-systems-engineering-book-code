"""Offline learning continuation: retain evidence, prepare and review, never promote."""
from dataclasses import replace

from .learning import LearningLoop, render_handoff
from .workspace import open_project

STAGES = ('learning-stale-draft','learning-collect','learning-analyze','learning-prepare',
          'learning-preview','learning-review','learning-status')
SNAPSHOT = 'review-1/learning-window-1'
CANDIDATE = 'review-1/recovery-guidance'


def continue_learning(directory,stage):
    with open_project(directory) as project:
        historical = project.store.load('review-1').record()
        loop = LearningLoop(project.store,principal='reader')
        if stage=='learning-stale-draft':
            # Explicit offline negative case using this task's real historical revision.
            scope = project.documents.bind('reader','review-1','Re-read before proposing another revision.')
            old = historical['artifact']['sha256']
            if old==scope.expected_revision:
                raise ValueError('Continue through the earlier edits before this negative case')
            scope = replace(scope,expected_revision=old)
            result = project.documents.replace_note(scope,dict(document_id=scope.document_id,
                expected_revision=old,editor_note=scope.desired_note))
            if result['status']!='revision_conflict':
                raise ValueError('Outdated proposal must not dispatch')
        elif stage=='learning-collect':
            snapshot = loop.collect(SNAPSHOT,['review-1'])
            result = {'status':'collected','snapshot_artifact':snapshot['artifact'],
                      'observations':len(snapshot['observations'])}
        elif stage=='learning-analyze':
            result = {'status':'diagnosed',**loop.analyze(SNAPSHOT)}
            result['handoff'] = render_handoff(loop.snapshot(SNAPSHOT)['observations'],
                                               loop.active()['configuration'])
        elif stage=='learning-prepare':
            result = loop.prepare(CANDIDATE,SNAPSHOT,kind='first_read_completion')
        elif stage=='learning-preview':
            result = {'status':'previewed',**loop.preview(CANDIDATE)}
        elif stage=='learning-review':
            candidate = loop.candidate(CANDIDATE)
            result = loop.review(CANDIDATE,expected_artifact=candidate['artifact'],
                approve_for_evaluation=True,rationale='Offline host review: retain this narrow guidance '
                'candidate for later evaluation; a single task does not establish recurrence or benefit.')
        elif stage=='learning-status':
            result = loop.candidate(CANDIDATE)
        else:
            raise ValueError('Unknown learning stage')
        result['active_handoff'] = loop.active()
        return {'stage':stage,'task_id':'review-1','result':result,
                'historical_task_unchanged':project.store.load('review-1').record()==historical,
                'document':project.documents.describe('reader',project.current['document_id'])}
