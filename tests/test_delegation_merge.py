import copy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import unittest

from anton_actions.model import ProcessCrash
from review_assistant import Sources
from review_assistant.delegation_merge import DelegationMerge
from review_assistant.durable_delegation import DurableReadWorkers
from review_assistant.tool_contracts import project_fixture
from review_assistant.workspace import open_project


def setup(project, *, duplicate=False):
    sources = Sources()
    sources.notes['primary']['text'] = 'Discuss rollback.'
    sources.notes['backup']['text'] = 'Discuss retries.'
    workers = DurableReadWorkers(project.store,sources,'review-1',principal='reader',units=3)
    workers.prepare('a','primary'); workers.run('a')
    workers.prepare('b','primary' if duplicate else 'backup'); workers.run('b')
    merge = DelegationMerge(workers,project.documents)
    submissions = [dict(child_id='a',claim=dict(event_id='event-1',field='review_focus',value='rollback'),
                        editor_note='Discuss rollback.'),
                   dict(child_id='b',claim=dict(event_id='event-1',field='review_focus',
                        value='rollback' if duplicate else 'retries'),
                        editor_note='Discuss rollback.' if duplicate else 'Discuss retries.')]
    preview = merge.prepare('merge-1',submissions)
    return sources,workers,merge,submissions,preview


def approve(merge, preview, **changes):
    arguments = dict(expected_digest=preview['digest'],selected_claims={'review_focus':'a'}
                     if preview['conflicts'] else {},selected_proposal='a',rationale='Host chooses rollback focus.')
    arguments.update(changes)
    return merge.approve('merge-1',**arguments)


class DelegationMergeTests(unittest.TestCase):
    def test_conflicts_remain_pending_and_approval_changes_only_existing_note(self):
        with project_fixture() as p:
            _,workers,merge,_,preview = setup(p)
            historical = p.store.load('review-1').record()
            before = p.documents.read('reader',p.current['document_id'])['brief']
            self.assertEqual(preview['conflicts'],{'review_focus':['a','b']})
            self.assertTrue(preview['patch_conflict'])
            self.assertEqual(merge.apply('merge-1')['status'],'unresolved')
            self.assertEqual(p.documents.read('reader',p.current['document_id'])['brief'],before)
            approve(merge,preview)
            reopened = DelegationMerge(workers,p.documents)
            self.assertEqual(reopened.apply('merge-1')['status'],'confirmed')
            after = p.documents.read('reader',p.current['document_id'])['brief']
            self.assertEqual(after,{**before,'editor_note':'Discuss rollback.'})
            self.assertEqual(p.store.load('review-1').record(),historical)
            count = p.sink.replacements
            self.assertEqual(reopened.apply('merge-1')['status'],'confirmed')
            self.assertEqual(p.sink.replacements,count)
            self.assertEqual(workers.remaining,1)

    def test_deduplicates_source_without_counting_workers_as_independent_evidence(self):
        with project_fixture() as p:
            _,_,merge,submissions,preview = setup(p,duplicate=True)
            self.assertEqual(preview['evidence_count'],1)
            self.assertEqual(preview['contributor_count'],2)
            self.assertEqual(preview['conflicts'],{})
            self.assertFalse(preview['patch_conflict'])
            self.assertEqual(merge.prepare('merge-1',submissions)['digest'],preview['digest'])
            self.assertEqual(merge.apply('merge-1')['status'],'unresolved')

    def test_exact_approval_requires_resolution_consistent_patch_and_rationale(self):
        with project_fixture() as p:
            _,_,merge,_,preview = setup(p)
            for changes in ({'selected_claims':{}},{'selected_claims':{'review_focus':'unknown'}},
                            {'selected_proposal':'b'},{'expected_digest':'wrong'},{'rationale':''}):
                with self.assertRaises(ValueError):approve(merge,preview,**changes)
            approve(merge,preview)
            with self.assertRaises(ValueError):approve(merge,preview,rationale='Different decision')

    def test_rejects_unquoted_claim_extra_fields_and_nonexistent_child(self):
        with project_fixture() as p:
            _,_,merge,submissions,_ = setup(p)
            for change in ('quote','field','action','child'):
                bad = copy.deepcopy(submissions)
                if change=='quote':bad[0]['claim']['value']='unsupported'
                if change=='field':bad[0]['claim']['field']='meeting_start'
                if change=='action':bad[0]['send_email']=True
                if change=='child':bad[0]['child_id']='nonexistent'
                with self.assertRaises((ValueError,KeyError)):merge.prepare('bad',bad)

    def test_inputs_immutable_and_document_revision_bound(self):
        with project_fixture() as p:
            _,_,merge,submissions,preview = setup(p)
            bad = copy.deepcopy(submissions);bad[0]['editor_note']='Changed'
            with self.assertRaises(ValueError):merge.prepare('merge-1',bad)
            scope = p.documents.bind('reader','review-1','Another editor')
            p.documents.replace_note(scope,dict(document_id=scope.document_id,
                expected_revision=scope.expected_revision,editor_note=scope.desired_note))
            with self.assertRaises(ValueError):approve(merge,preview)

    def test_changed_draft_after_approval_is_rejected_without_overwrite(self):
        with project_fixture() as p:
            _,_,merge,_,preview = setup(p)
            approve(merge,preview)
            scope = p.documents.bind('reader','review-1','Another editor')
            p.documents.replace_note(scope,dict(document_id=scope.document_id,
                expected_revision=scope.expected_revision,editor_note=scope.desired_note))
            self.assertEqual(merge.apply('merge-1')['status'],'revision_conflict')
            self.assertEqual(p.documents.read('reader',scope.document_id)['brief']['editor_note'],'Another editor')

    def test_current_sources_rechecked_even_for_rejected_alternative(self):
        for mode in ('revoke','revision','text','cancel'):
            with self.subTest(mode=mode),project_fixture() as p:
                sources,workers,merge,_,preview = setup(p)
                approve(merge,preview)
                before = p.sink.replacements
                if mode=='revoke':sources.denied.add('backup')
                if mode=='revision':sources.notes['backup']['revision']+=1
                if mode=='text':sources.notes['backup']['text']='Changed same revision'
                if mode=='cancel':workers.cancel('b')
                with self.assertRaises(PermissionError):merge.apply('merge-1')
                self.assertEqual(p.sink.replacements,before)

    def test_post_write_crash_never_redispatches_and_reconciles_exact_bytes(self):
        with project_fixture() as p:
            _,workers,merge,_,preview = setup(p)
            approve(merge,preview)
            def crash():raise ProcessCrash('After local edit before merge receipt')
            with self.assertRaises(ProcessCrash):merge.apply('merge-1',after_apply=crash)
            count = p.sink.replacements
            reopened = DelegationMerge(workers,p.documents)
            self.assertEqual(reopened.apply('merge-1')['status'],'unknown')
            self.assertEqual(p.sink.replacements,count)
            result = reopened.reconcile('merge-1')
            self.assertEqual(result['status'],'confirmed')
            self.assertEqual(result['execution_attribution'],'unproven')

    def test_predispatch_crash_cannot_be_retried_by_reconcile(self):
        with project_fixture() as p:
            _,_,merge,_,preview = setup(p)
            approve(merge,preview)
            # State can commit before file dispatch; simulate that crash boundary.
            with p.store.connection:
                p.store.connection.execute("UPDATE delegation_merges SET state='dispatching'")
            count = p.sink.replacements
            self.assertEqual(merge.reconcile('merge-1')['status'],'unknown')
            self.assertEqual(merge.apply('merge-1')['status'],'unknown')
            self.assertEqual(p.sink.replacements,count)

    def test_patch_conflict_without_claim_conflict_still_requires_selection(self):
        with project_fixture() as p:
            _,_,merge,submissions,_ = setup(p,duplicate=True)
            submissions[1]['editor_note']='Another wording about rollback.'
            preview = merge.prepare('merge-2',submissions)
            self.assertTrue(preview['patch_conflict'])
            self.assertEqual(preview['conflicts'],{})
            self.assertEqual(merge.apply('merge-2')['status'],'unresolved')

    def test_changed_contract_blocks_dispatch(self):
        with project_fixture() as p:
            _,_,merge,_,preview = setup(p)
            approve(merge,preview)
            count = p.sink.replacements
            p.documents.contract['version'] = 2
            with self.assertRaises(ValueError):merge.apply('merge-1')
            self.assertEqual(p.sink.replacements,count)

    def test_reconciliation_rejects_same_note_with_other_changed_fields(self):
        with project_fixture() as p:
            _,_,merge,_,preview = setup(p)
            approve(merge,preview)
            def crash():raise ProcessCrash('After edit')
            with self.assertRaises(ProcessCrash):merge.apply('merge-1',after_apply=crash)
            current = p.documents.read('reader',p.current['document_id'])
            changed = {**current['brief'],'meeting_start':'unexpected edit'}
            with p.documents._locked():
                p.sink.replace(p.store.load('review-1').task,current['document']['revision'],changed)
            self.assertEqual(merge.reconcile('merge-1')['status'],'unknown')

    def test_competing_apply_calls_dispatch_once_across_connections(self):
        with project_fixture() as p:
            sources,_,merge,_,preview = setup(p)
            approve(merge,preview)
            root = Path(p.store.connection.execute('PRAGMA database_list').fetchone()[2]).parent
            barrier = threading.Barrier(2)
            previous = p.store.connection.execute('SELECT COUNT(*) FROM draft_changes').fetchone()[0]
            def apply():
                with open_project(root) as project:
                    workers = DurableReadWorkers(project.store,copy.deepcopy(sources),'review-1',principal='reader')
                    coordinator = DelegationMerge(workers,project.documents)
                    barrier.wait(timeout=5)
                    result = coordinator.apply('merge-1')
                    return result['status'],project.sink.replacements
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _:apply(),range(2)))
            self.assertEqual(sum(edits for _,edits in results),1)
            self.assertTrue(all(status in {'confirmed','unknown'} for status,_ in results))
            current = p.store.connection.execute('SELECT COUNT(*) FROM draft_changes').fetchone()[0]
            self.assertEqual(current-previous,1)

    def test_corrupt_merge_body_rejected(self):
        with project_fixture() as p:
            _,_,merge,_,_ = setup(p)
            with p.store.connection:
                p.store.connection.execute("UPDATE delegation_merges SET body='{}'")
            with self.assertRaises(ValueError):merge.inspect('merge-1')

    def test_local_cancel_between_source_validation_and_admission_blocks_edit(self):
        with project_fixture() as p:
            _,workers,merge,_,preview = setup(p)
            approve(merge,preview)
            check = merge._current
            def cancel_after_validation(body):
                check(body)
                workers.cancel('b')
            merge._current = cancel_after_validation
            count = p.sink.replacements
            with self.assertRaises(PermissionError):merge.apply('merge-1')
            self.assertEqual(p.sink.replacements,count)
