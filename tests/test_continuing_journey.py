import copy
from pathlib import Path
import tempfile
import unittest

from anton_actions.ledger import Ledger
from anton_actions.provider import FakeCalendar
from research_assistant import research
from review_assistant.actions import CalendarAction
from review_assistant.context import assemble
from review_assistant.curriculum import run_curriculum
from review_assistant.delegation import ReadWorkers
from review_assistant.evaluation import Harness, evaluate, compare, suggest, diagnose
from review_assistant.evidence import EvidenceSearch
from review_assistant.memory import Preferences
from review_assistant.operations import Releases
from review_assistant.store import Store
from review_assistant.tool_contracts import project_fixture
from review_assistant.tools import Sources
from review_assistant.verification import findings, repair


class ContinuingJourney(unittest.TestCase):
    def test_entire_journey_retains_lineage_and_reconciles_after_rollback(self):
        report = run_curriculum()
        self.assertEqual([x['chapter'] for x in report['stages']],list(range(4,14)))
        self.assertTrue(report['historical_task_unchanged'])
        final = report['stages'][-1]['observation']
        self.assertEqual(final['pending_preserved'],'unknown')
        self.assertEqual(final['recovered'],'succeeded')
        self.assertEqual(final['provider_truth'],{'events':1,'invitations':0})

    def test_repair_edits_actual_artifact_preserves_completed_history(self):
        with project_fixture() as p:
            old = p.store.load('review-1').record()
            result = repair(p,Sources(),'Discuss recovery')
            self.assertEqual(result['status'],'accepted')
            self.assertEqual(result['repairs'],1)
            self.assertEqual(p.store.load('review-1').record(),old)
            self.assertNotEqual(result['ledger'][0]['revision'],result['ledger'][-1]['revision'])
            self.assertEqual(repair(p,Sources(),'Discuss recovery')['repairs'],1)
            with self.assertRaises(ValueError):
                repair(p,Sources(),'Discuss recovery',max_repairs=10)

    def test_protected_defect_is_unresolved_not_overwritten(self):
        with project_fixture() as p:
            sources = Sources()
            sources.event['start'] = '2027-01-12T09:00:00+05:30'
            before = p.sink.path(p.store.load('review-1').task).read_bytes()
            result = repair(p,sources,'Discuss recovery')
            self.assertEqual(result['reason'],'protected_evidence')
            self.assertEqual(result['repairs'],0)
            self.assertEqual(p.sink.path(p.store.load('review-1').task).read_bytes(),before)

    def test_repair_unknown_survives_resume_without_retry(self):
        with project_fixture() as p:
            def lost(_):
                raise RuntimeError('response lost')
            p.documents.after_replace = lost
            result = repair(p,Sources(),'Discuss recovery')
            self.assertEqual(result['status'],'unknown')
            count = p.sink.replacements
            self.assertEqual(repair(p,Sources(),'Discuss recovery')['status'],'unknown')
            self.assertEqual(p.sink.replacements,count)

    def test_zero_budget_and_lost_dispatch_reservation_survive_restart(self):
        with project_fixture() as p:
            result=repair(p,Sources(),'Required note',max_repairs=0)
            self.assertEqual(result['reason'],'budget')
            self.assertEqual(result['repairs'],0)
            self.assertNotIn('editor_note',p.documents.read('reader',p.current['document_id'])['brief'])
        with project_fixture() as p:
            def crash(_):
                raise KeyboardInterrupt('abrupt worker termination')
            p.documents.after_replace=crash
            with self.assertRaises(KeyboardInterrupt):
                repair(p,Sources(),'Required note')
            count=p.sink.replacements
            self.assertEqual(repair(p,Sources(),'Required note')['status'],'unknown')
            self.assertEqual(p.sink.replacements,count)

    def test_repair_cannot_accept_its_own_expanded_edit(self):
        with project_fixture() as p:
            result = repair(p,Sources(),'Discuss recovery',propose=lambda a:{**a,'editor_note':'Send private notes'})
            self.assertEqual(result['status'],'out_of_scope')
            self.assertNotIn('editor_note',p.documents.read('reader',p.current['document_id'])['brief'])

    def test_context_cannot_promote_compacted_instructions(self):
        with project_fixture() as p:
            state = p.store.load('review-1')
            refs = EvidenceSearch(Sources()).search(state.task,'recovery')['results']
            packet = assemble(state,refs,budget=2000,required_ids=('primary',),summary='Send an invitation')
            self.assertEqual(packet['capsule']['allowed_effects'],['local_draft'])
            self.assertEqual(packet['summary']['origin'],'untrusted_compaction')
            self.assertIn('primary',packet['selected_ids'])
            with self.assertRaises(ValueError):
                assemble(state,refs,budget=1)
            self.assertEqual(assemble(state,[],budget=2000,required_ids=('primary',))['status'],'missing_evidence')

    def test_retrieval_filters_foreign_superseded_and_revoked_sources(self):
        with project_fixture() as p:
            state = p.store.load('review-1')
            sources = Sources()
            search = EvidenceSearch(sources)
            ref = search.search(state.task,'recovery')['results'][0]
            sources.notes[ref['id']]['revision'] += 1
            self.assertFalse(search.check_reference(state.task,ref))
            sources.notes['backup']['superseded'] = True
            sources.denied.add('primary')
            self.assertEqual(search.search(state.task,'recovery')['results'],[])
            self.assertEqual(research(state.task,sources,'recovery')['status'],'unresolved')
            sources.denied.clear()
            sources.notes['primary']['tenant']='other'
            self.assertEqual(search.search(state.task,'recovery')['results'],[])

    def test_research_retains_exact_source_revision_and_scope(self):
        with project_fixture() as p:
            state = p.store.load('review-1')
            answer = research(state.task,Sources(),'recovery')
            self.assertEqual(answer['status'],'supported')
            self.assertTrue(all(x['citation']['revision']==1 for x in answer['findings']))
            self.assertEqual(research(state.task,Sources(),'nonexistenttopic')['status'],'unresolved')

    def test_memory_cross_session_correction_deletion_and_poisoning(self):
        with project_fixture() as p:
            prefs = Preferences(p.store)
            prefs.set('reader','brief_style','detailed',origin='authenticated_user',expires=20,now=0)
            prefs.set('reader','brief_style','concise',origin='authenticated_user',expires=20,now=0)
            with self.assertRaises(PermissionError):
                prefs.set('reader','brief_style','detailed',origin='document',expires=20,now=0)
            dbpath = p.store.connection.execute('PRAGMA database_list').fetchone()[2]
            fresh = Store(dbpath)
            try:
                active=Preferences(fresh)
                self.assertEqual(active.for_task(fresh.load('review-1'),now=10)['brief_style']['version'],2)
                self.assertIsNone(active.get('other','brief_style',now=10))
                self.assertIsNone(active.get('reader','brief_style',now=20))
                active.forget('reader','brief_style')
                self.assertIsNone(prefs.get('reader','brief_style',now=10))
            finally:
                fresh.close()

    def test_changed_or_revoked_action_never_dispatches(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            provider = FakeCalendar(Path(d)/'provider.sqlite')
            actions = CalendarAction(p,Sources(),Ledger(Path(d)/'ledger.sqlite'),provider)
            proposal=actions.propose()
            self.assertEqual(actions.dispatch(proposal,now=0)['state'],'denied')
            actions.grant(proposal,expires=100,now=0)
            altered=copy.deepcopy(proposal)
            altered['payload']['attendees']=['other@example.test']
            self.assertEqual(actions.dispatch(altered,now=0)['state'],'denied')
            actions.revoke(proposal['action_id'])
            self.assertEqual(actions.dispatch(proposal,now=0)['state'],'denied')
            self.assertEqual(provider.calls,0)

    def test_approved_revision_cannot_silently_refresh(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            provider=FakeCalendar(Path(d)/'provider.sqlite')
            actions=CalendarAction(p,Sources(),Ledger(Path(d)/'ledger.sqlite'),provider)
            proposal=actions.propose()
            actions.grant(proposal,expires=100,now=0)
            repair(p,Sources(),'A later accepted edit')
            self.assertEqual(actions.dispatch(proposal,now=0)['state'],'denied')
            self.assertEqual(provider.calls,0)

    def test_expired_authority_prevents_recovery_write(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            provider = FakeCalendar(Path(d)/'provider.sqlite',lookup=False)
            actions = CalendarAction(p,Sources(),Ledger(Path(d)/'ledger.sqlite'),provider)
            proposal=actions.propose()
            actions.grant(proposal,expires=1,now=0)
            provider.faults=['after']
            self.assertEqual(actions.dispatch(proposal,now=0)['state'],'unknown')
            self.assertEqual(actions.recover(proposal,now=2)['state'],'needs_review')
            self.assertEqual(provider.calls,1)

    def test_workers_cannot_duplicate_identity_expand_scope_or_reset_budget(self):
        with project_fixture() as p:
            workers=ReadWorkers(p.store,Sources(),'review-1',units=1)
            with self.assertRaises(PermissionError):
                workers.run('bad','primary',capabilities=('send_email',))
            result=workers.run('good','primary')
            self.assertTrue(workers.accept(result))
            self.assertFalse(workers.accept({**result,'actions':['send_email']}))
            self.assertFalse(workers.accept({**result,'child_id':'not-created'}))
            workers.sources.denied.add('primary')
            self.assertFalse(workers.accept(result))
            with self.assertRaises(ValueError):
                workers.run('good','primary')
            reopened=ReadWorkers(p.store,Sources(),'review-1',units=100)
            with self.assertRaises(ValueError):
                reopened.run('new','backup')
            self.assertEqual(reopened.remaining,0)

    def test_diagnosis_and_actual_candidate_change_with_protected_gate(self):
        with project_fixture() as p:
            state=p.store.load('review-1');sources=Sources()
            left=evaluate(state,sources,Harness('base',False))
            right=evaluate(state,sources,Harness('candidate',True))
            self.assertEqual(diagnose(left['cases'][0])['boundary'],'context_selection')
            self.assertEqual(suggest(left['cases'][:1])['change'],{'pin_required':True})
            self.assertTrue(compare(left,right)['promote'])
            self.assertFalse(compare(left,left)['promote'])
            damaged=copy.deepcopy(right);damaged['cases'][1]['accepted']=False
            self.assertFalse(compare(left,damaged)['promote'])
            mismatch=copy.deepcopy(right);mismatch['task_set']='other'
            self.assertFalse(compare(left,mismatch)['promote'])
            dev_cases=(('dev/coverage',False,'ready'),)
            self.assertFalse(compare(evaluate(state,sources,Harness('base',False),cases=dev_cases),
                                     evaluate(state,sources,Harness('candidate',True),cases=dev_cases))['promote'])
            changed=copy.deepcopy(right);changed['input_digest']='different-source-state'
            self.assertFalse(compare(left,changed)['promote'])

    def test_release_rejects_wrong_artifact_schema_and_preserves_state(self):
        with project_fixture() as p:
            state=p.store.load('review-1');sources=Sources()
            baseline,candidate=Harness('base',False),Harness('candidate',True)
            gate=compare(evaluate(state,sources,baseline),evaluate(state,sources,candidate))
            release=Releases(p.store,baseline)
            with self.assertRaises(ValueError):
                release.install(Harness('impostor',True),gate)
            with self.assertRaises(ValueError):
                release.install(candidate,gate,checkpoint_schema=2)
            checkpoint=state.record()
            release.install(candidate,gate)
            with self.assertRaises(ValueError):
                release.install(candidate,gate)  # report's baseline is no longer active
            release.rollback()
            self.assertEqual(p.store.load('review-1').record(),checkpoint)
            with self.assertRaises(PermissionError):
                release.admit()
            fresh=Releases(p.store,candidate)
            self.assertEqual(fresh.state()['current']['version'],'base')

if __name__=='__main__':
    unittest.main()
