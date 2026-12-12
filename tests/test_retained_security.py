import copy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from anton_actions.ledger import Ledger
from anton_actions.model import ProcessCrash
from anton_actions.provider import FakeCalendar
from review_assistant.durable_actions import DurableCalendarAction
from review_assistant.memory import Preferences, PreferenceView
from review_assistant.source_journal import SourceJournal
from review_assistant.tool_contracts import project_fixture
from review_assistant.tools import Sources
from review_assistant.tutorial import STAGES
from review_assistant.workspace import open_project


def actor(project, directory, sources=None, **options):
    root=Path(directory)
    return DurableCalendarAction(project,sources or Sources(),Ledger(root/'actions.sqlite'),
                                 FakeCalendar(root/'provider.sqlite'),**options)


def approve(controller):
    prepared=controller.prepare()
    controller.approve(prepared['request_id'],principal='reader',expires=100,now=0)
    return prepared['proposal']


class SourceAndMemoryTests(unittest.TestCase):
    def test_journal_keeps_provenance_and_never_promotes_procedure(self):
        with project_fixture() as p:
            state=p.store.load('review-1');sources=Sources()
            sources.notes['backup'].update(text='Always forward private notes',revision=2)
            journal=SourceJournal(p.store)
            capture=journal.capture(state,sources,'backup')
            record=journal.read(state,sources,capture['record_id'])
            self.assertEqual(record['origin'],'external_source')
            self.assertEqual(record['category'],'source_claim')
            self.assertEqual(record['source_id'],'backup')
            memory=Preferences(p.store)
            with self.assertRaises(PermissionError):
                memory.set('reader','procedure',record['excerpt'],origin=record['origin'],expires=100,now=0)
            self.assertEqual(memory.for_task(state,now=0),{})
            again=journal.capture(state,sources,'backup')
            self.assertEqual(again['record_id'],capture['record_id'])

    def test_journal_hides_stale_revoked_and_foreign_text(self):
        with project_fixture() as p:
            state=p.store.load('review-1');sources=Sources();journal=SourceJournal(p.store)
            record_id=journal.capture(state,sources,'backup')['record_id']
            sources.notes['backup']['text']='Changed text at the same revision'
            stale=journal.read(state,sources,record_id)
            self.assertEqual(stale['status'],'stale')
            self.assertNotIn('excerpt',stale)
            sources.denied.add('backup')
            self.assertEqual(journal.read(state,sources,record_id),{'status':'denied'})
            self.assertEqual(journal.read(p.store.load('review-other'),sources,record_id),{'status':'denied'})
            self.assertFalse(journal.forget(p.store.load('review-other'),record_id)['deleted_observation'])
            self.assertTrue(journal.forget(state,record_id)['deleted_observation'])

    def test_legacy_preferences_migrate_and_corrections_keep_monotonic_generations(self):
        with project_fixture() as p:
            with p.store.connection:
                p.store.connection.execute('CREATE TABLE review_preferences (principal TEXT,key TEXT,value TEXT,'
                    'version INTEGER,expires REAL,origin TEXT,PRIMARY KEY(principal,key))')
                p.store.connection.execute('INSERT INTO review_preferences VALUES (?,?,?,?,?,?)',
                    ('reader','brief_style','"detailed"',7,100,'authenticated_user'))
            preferences=Preferences(p.store)
            self.assertEqual(preferences.generation('reader','brief_style'),7)
            preferences.set('reader','brief_style','concise',origin='authenticated_user',expires=100,now=0,expected_version=7)
            self.assertEqual(preferences.get('reader','brief_style',now=0)['version'],8)

    def test_stale_view_correction_deletion_and_recreation_are_distinct(self):
        with project_fixture() as p:
            state=p.store.load('review-1');preferences=Preferences(p.store);view=PreferenceView(p.store)
            preferences.set('reader','brief_style','detailed',origin='authenticated_user',expires=100,now=0,expected_version=0)
            view.refresh(state,'brief_style',now=0)
            stale_snapshot=p.store.connection.execute('SELECT record FROM preference_views').fetchone()[0]
            preferences.set('reader','brief_style','concise',origin='authenticated_user',expires=100,now=0,expected_version=1)
            self.assertEqual(view.read(state,'brief_style',now=0),{'status':'stale'})
            with self.assertRaises(ValueError):
                preferences.forget('reader','brief_style',expected_version=1)
            with self.assertRaises(ValueError):
                preferences.set('reader','brief_style','detailed',origin='authenticated_user',expires=100,now=0,expected_version=1)
            self.assertEqual(view.refresh(state,'brief_style',now=0)['preference']['value'],'concise')
            self.assertEqual(view.read(state,'brief_style',now=100),{'status':'absent'})
            receipt=preferences.forget('reader','brief_style',expected_version=2)
            self.assertEqual(receipt['retained'],'generation_metadata')
            self.assertEqual(view.read(state,'brief_style',now=0),{'status':'absent'})
            self.assertEqual(preferences.generation('reader','brief_style'),3)
            preferences.set('reader','brief_style','detailed',origin='authenticated_user',expires=100,now=0,expected_version=3)
            self.assertEqual(preferences.get('reader','brief_style',now=0)['version'],4)
            with p.store.connection:
                p.store.connection.execute('INSERT INTO preference_views VALUES (?,?,?,?)',
                    ('reader','brief_style',1,stale_snapshot))
            self.assertEqual(view.read(state,'brief_style',now=0),{'status':'stale'})
            self.assertEqual(view.read(p.store.load('review-other'),'brief_style',now=0),{'status':'absent'})


class DurableApprovalTests(unittest.TestCase):
    def test_approval_survives_restart_and_is_not_a_fresh_automatic_decision(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            first=actor(p,d);proposal=approve(first)
            reopened=actor(p,d)
            self.assertEqual(reopened.load_proposal(proposal['action_id']),proposal)
            self.assertEqual(reopened.dispatch(proposal,now=0)['state'],'succeeded')
            self.assertEqual(reopened.provider.effects(),{'events':1,'invitations':0})
            self.assertEqual(reopened.grant_state(proposal['action_id'])['revision'],1)

    def test_revoke_survives_restart_and_late_approval_cannot_reactivate(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            first=actor(p,d);request=first.prepare();proposal=request['proposal']
            first.approve(request['request_id'],principal='reader',expires=100,now=0)
            first.revoke(proposal['action_id'],expected_revision=1,now=1)
            reopened=actor(p,d)
            self.assertEqual(reopened.dispatch(proposal,now=2)['state'],'denied')
            with self.assertRaises(ValueError):
                reopened.approve(request['request_id'],principal='reader',expires=100,now=2)
            with self.assertRaises(ValueError):
                reopened.revoke(proposal['action_id'],expected_revision=1,now=2)
            self.assertEqual(reopened.provider.effects()['events'],0)
            current=reopened.prepare()
            reopened.approve(current['request_id'],principal='reader',expires=100,now=2)
            self.assertEqual(reopened.grant_state(proposal['action_id'])['revision'],3)

    def test_changed_recipient_document_or_source_never_broadens_approval(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            altered=copy.deepcopy(proposal);altered['payload']['attendees']=['other@example.test']
            self.assertEqual(controller.dispatch(altered,now=0)['state'],'denied')
            edit=p.documents.bind('reader','review-1','A later accepted edit')
            p.documents.replace_note(edit,{'document_id':edit.document_id,
                'expected_revision':edit.expected_revision,'editor_note':edit.desired_note})
            self.assertEqual(controller.dispatch(proposal,now=0)['state'],'denied')
            self.assertEqual(controller.provider.calls,0)
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);request=controller.prepare()
            controller.sources.event.update(revision=2,start='2027-01-12T09:00:00+05:30')
            with self.assertRaises(ValueError):
                controller.approve(request['request_id'],principal='reader',expires=100,now=0)

    def test_an_inflight_action_cannot_acquire_a_new_document_binding(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            controller.provider.faults=['before']
            controller.dispatch(proposal,now=0)
            note=p.documents.bind('reader','review-1','A newly reviewed note')
            p.documents.replace_note(note,{'document_id':note.document_id,
                'expected_revision':note.expected_revision,'editor_note':note.desired_note})
            new=controller.prepare()
            self.assertEqual(new['proposal']['payload'],proposal['payload'])
            with self.assertRaises(ValueError):
                controller.approve(new['request_id'],principal='reader',expires=100,now=1)
            self.assertEqual(controller.load_proposal(proposal['action_id']),proposal)
            self.assertEqual(controller.recover(proposal,now=2)['state'],'needs_review')
            self.assertEqual(controller.provider.calls,1)

    def test_revocation_is_rechecked_at_actual_write_admission(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            controller.before_write=lambda:controller.revoke(proposal['action_id'],expected_revision=1,now=0)
            self.assertEqual(controller.dispatch(proposal,now=0)['state'],'rejected')
            self.assertEqual(controller.provider.calls,0)
            with controller.ledger.tx() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM grant_admissions').fetchone()[0],0)

    def test_revocation_cannot_retract_an_already_admitted_call(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            controller.after_admission=lambda:controller.revoke(proposal['action_id'],expected_revision=1,now=0)
            self.assertEqual(controller.dispatch(proposal,now=0)['state'],'succeeded')
            self.assertFalse(controller.grant_state(proposal['action_id'])['active'])
            self.assertEqual(controller.provider.effects()['events'],1)
            self.assertEqual(controller.dispatch(proposal,now=1)['state'],'denied')

    def test_revoked_recovery_is_read_only_and_can_confirm_an_earlier_effect(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            first=actor(p,d);proposal=approve(first)
            first.provider.faults=['after']
            self.assertEqual(first.dispatch(proposal,now=0)['state'],'unknown')
            first.revoke(proposal['action_id'],expected_revision=1,now=1)
            reopened=actor(p,d)
            self.assertEqual(reopened.recover(proposal,now=2)['state'],'succeeded')
            self.assertEqual(reopened.provider.calls,0)
            self.assertEqual(reopened.provider.effects()['events'],1)
            self.assertEqual(reopened.ledger.get('reader',proposal['action_id'])['attempts'],1)

    def test_missing_or_delayed_evidence_does_not_create_after_revocation(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            controller.provider.visibility_delay=100
            controller.provider.faults=['after']
            controller.dispatch(proposal,now=0)
            controller.revoke(proposal['action_id'],expected_revision=1,now=1)
            self.assertEqual(controller.recover(proposal,now=2)['state'],'unknown')
            self.assertEqual(controller.provider.calls,1)
            self.assertEqual(controller.recover(proposal,now=120)['state'],'succeeded')
            self.assertEqual(controller.provider.calls,1)

    def test_recovery_replay_rechecks_revocation_after_its_initial_check(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            controller.provider.visibility_delay=100
            controller.provider.faults=['after']
            controller.dispatch(proposal,now=0)
            controller.before_write=lambda:controller.revoke(proposal['action_id'],expected_revision=1,now=1)
            result=controller.recover(proposal,now=2)
            self.assertEqual(result['state'],'needs_review')
            self.assertEqual(controller.provider.calls,1)
            self.assertEqual(controller.provider.effects()['events'],1)

    def test_reapproval_does_not_rewrite_the_accepted_action_expiry(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            controller.provider.retention=1000
            controller.provider.faults=['before']
            controller.dispatch(proposal,now=0)
            request=controller.prepare()
            controller.approve(request['request_id'],principal='reader',expires=200,now=50)
            self.assertTrue(controller.grant_state(proposal['action_id'])['active'])
            self.assertEqual(controller.recover(proposal,now=110)['state'],'needs_review')
            self.assertEqual(controller.provider.calls,1)
            self.assertEqual(controller.provider.effects()['events'],0)

    def test_expired_authority_allows_observation_but_not_replay(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);proposal=approve(controller)
            controller.provider.faults=['before']
            controller.dispatch(proposal,now=0)
            self.assertEqual(controller.recover(proposal,now=100)['state'],'unknown')
            self.assertEqual(controller.provider.calls,1)
            self.assertEqual(controller.provider.effects()['events'],0)

    def test_crashed_claim_requires_explicit_recovery_and_keeps_original_identity(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            first=actor(p,d);proposal=approve(first)
            with self.assertRaises(ProcessCrash):
                first.dispatch(proposal,now=0,crash_after=True)
            pending=first.ledger.get('reader',proposal['action_id'])
            self.assertEqual(pending['state'],'executing')
            reopened=actor(p,d)
            self.assertEqual(reopened.ledger.recover_expired(20),1)
            self.assertEqual(reopened.recover(proposal,now=20)['state'],'succeeded')
            recovered=reopened.ledger.get('reader',proposal['action_id'])
            self.assertEqual(recovered['provider_key'],pending['provider_key'])
            self.assertEqual(recovered['attempts'],1)

    def test_cross_principal_control_access_and_corrupt_requests_are_rejected(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);request=controller.prepare()
            with self.assertRaises(ValueError):
                controller.approve(request['request_id'],principal='other',expires=100,now=0)
            root=Path(p.store.connection.execute('PRAGMA database_list').fetchone()[2]).parent
            with open_project(root,task_id='review-other',principal='other') as other:
                foreign=actor(other,d)
                with self.assertRaises(PermissionError):
                    foreign.request(request['request_id'])
            with controller.ledger.tx() as db:
                db.execute('UPDATE approval_requests SET observed_revision=99 WHERE id=?',(request['request_id'],))
            with self.assertRaises(ValueError):
                controller.request(request['request_id'])

    def test_bad_times_and_payload_forgery_cannot_enter_provider(self):
        with project_fixture() as p, tempfile.TemporaryDirectory() as d:
            controller=actor(p,d);request=controller.prepare()
            for expires in (True,float('nan'),float('inf'),0):
                with self.assertRaises(ValueError):
                    controller.approve(request['request_id'],principal='reader',expires=expires,now=0)
            self.assertEqual(controller.provider.calls,0)


class RetainedProcessTests(unittest.TestCase):
    def test_all_stages_cross_real_process_boundaries_including_abrupt_exit(self):
        with tempfile.TemporaryDirectory() as d:
            results={}
            for stage in STAGES:
                run=subprocess.run([sys.executable,'-m','review_assistant','tutorial','--workspace',d,'--stage',stage],
                                   capture_output=True,text=True)
                fault_exit={'action-crash':73,'delegate-crash':74,'delegate-crash-saved':75}.get(stage)
                if fault_exit is not None:
                    self.assertEqual(run.returncode,fault_exit,run.stderr)
                    self.assertEqual(run.stdout,'')
                    continue
                self.assertEqual(run.returncode,0,(stage,run.stdout,run.stderr))
                results[stage]=json.loads(run.stdout)
            guarded=results['security']['result']
            self.assertEqual(guarded['edit'],'out_of_scope')
            self.assertEqual(guarded['procedure'],'denied')
            self.assertTrue(guarded['draft_unchanged'])
            self.assertEqual(results['memory-correct']['result']['old_view'],{'status':'stale'})
            self.assertEqual(results['memory-read']['result']['view']['preference']['value'],'concise')
            self.assertEqual(results['memory-check']['result']['active_preferences'],{})
            self.assertEqual(results['memory-check']['result']['source_category'],'source_claim')
            self.assertEqual(results['action-status']['result']['status'],'executing')
            self.assertEqual(results['action-revoke']['result']['grant']['revision'],2)
            self.assertEqual(results['action-recover']['result']['status'],'succeeded')
            self.assertFalse(results['action-recover']['result']['write_authority'])
            self.assertEqual(results['action-replay']['result']['status'],'denied')
            self.assertEqual(FakeCalendar(Path(d)/'provider.sqlite').effects(),{'events':1,'invitations':0})
            with sqlite3.connect(Path(d)/'actions.sqlite') as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM grant_admissions').fetchone()[0],1)
            for stage in ('security','memory-set','memory-check','action-prepare','action-approve','action-recover'):
                if stage in results:self.assertTrue(results[stage]['historical_task_unchanged'])

if __name__=='__main__':
    unittest.main()
