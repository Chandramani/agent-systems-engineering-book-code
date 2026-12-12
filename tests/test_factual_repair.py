from dataclasses import replace
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from review_assistant import Store
from review_assistant.context import assemble
from review_assistant.document_tools import digest
from review_assistant.factual_tools import ScheduleTools, protected_digest
from review_assistant.factual_repair import repair_schedule, load_schedule_scope
from review_assistant.tool_contracts import project_fixture
from review_assistant.tools import Sources
from review_assistant.tutorial import tutorial, load_sources, save_sources
from review_assistant.verification import repair
from review_assistant.workspace import open_project


def moved():
    sources = Sources()
    sources.event.update(start='2027-01-12T09:00:00+05:30',revision=2)
    return sources


class FactualRepairTests(unittest.TestCase):
    def test_current_event_corrects_actual_draft_without_rewriting_history(self):
        with project_fixture() as p:
            old=p.store.load('review-1').record()
            note=p.documents.bind('reader','review-1','Keep this accepted warning')
            p.documents.replace_note(note,{'document_id':note.document_id,
                'expected_revision':note.expected_revision,'editor_note':note.desired_note})
            tools=ScheduleTools(p.store,p.sink); sources=moved()
            scope=tools.bind_schedule('reader','review-1',sources)
            result=repair_schedule(p,sources,scope,tools=tools)
            body=p.documents.read('reader',scope.document_id)['brief']
            self.assertEqual(result['status'],'accepted')
            self.assertEqual(result['repairs'],1)
            self.assertEqual(body['meeting_start'],sources.event['start'])
            self.assertEqual(body['event_revision'],2)
            self.assertEqual(body['schedule_resolution'],'calendar_rechecked')
            self.assertEqual(protected_digest(body),scope.preserved_digest)
            self.assertEqual(p.store.load('review-1').record(),old)

    def test_correct_brief_is_not_rewritten(self):
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=Sources()
            scope=tools.bind_schedule('reader','review-1',sources)
            before=p.sink.replacements
            result=repair_schedule(p,sources,scope,tools=tools)
            self.assertEqual(result['status'],'accepted')
            self.assertEqual(result['repairs'],0)
            self.assertEqual(p.sink.replacements,before)
            self.assertEqual(tools.refresh_schedule(scope,tools.arguments(scope),sources)['status'],'unchanged')

    def test_whole_document_or_wrong_fact_proposals_never_reach_write(self):
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=moved()
            scope=tools.bind_schedule('reader','review-1',sources)
            arguments=tools.arguments(scope);before=p.sink.replacements
            for bad in ({**arguments,'notes_quote':''}, {**arguments,'editor_note':'Drop warning'},
                        {**arguments,'meeting_start':'2027-01-12T08:00:00+05:30'},
                        {**arguments,'event_revision':True}, {**arguments,'event_revision':[]},
                        {**arguments,'document_id':p.foreign['document_id']},
                        {**arguments,'evidence_digest':'unverified'}):
                with self.subTest(arguments=bad):
                    self.assertNotEqual(tools.refresh_schedule(scope,bad,sources)['status'],'confirmed')
                    self.assertEqual(p.sink.replacements,before)

    def test_pinned_contract_and_source_snapshot_are_rechecked(self):
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=moved()
            scope=tools.bind_schedule('reader','review-1',sources)
            before=p.sink.replacements
            sources.event.update(revision=3,start='2027-01-12T08:00:00+05:30')
            self.assertEqual(tools.refresh_schedule(scope,tools.arguments(scope),sources)['status'],'evidence_changed')
            tools.schedule_contract['effect']+=' changed'
            self.assertEqual(tools.refresh_schedule(scope,tools.arguments(scope),sources)['status'],'contract_changed')
            self.assertEqual(p.sink.replacements,before)

    def test_stale_document_and_revoked_access_cannot_be_rebased(self):
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=moved()
            scope=tools.bind_schedule('reader','review-1',sources)
            note=p.documents.bind('reader','review-1','A concurrent approved edit')
            p.documents.replace_note(note,{'document_id':note.document_id,
                'expected_revision':note.expected_revision,'editor_note':note.desired_note})
            self.assertEqual(tools.refresh_schedule(scope,tools.arguments(scope),sources)['status'],'scope_changed')
            new=tools.bind_schedule('reader','review-1',sources)
            sources.denied.add('primary')
            self.assertEqual(tools.refresh_schedule(new,tools.arguments(new),sources)['status'],'denied')
            sources.denied.clear();p.documents.revoke('reader',scope.document_id)
            self.assertEqual(tools.refresh_schedule(new,tools.arguments(new),sources)['status'],'denied')

    def test_source_regression_or_changed_note_requires_separate_work(self):
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=moved()
            scope=tools.bind_schedule('reader','review-1',sources)
            sources.notes['primary']['text']='Another note version'
            self.assertEqual(repair_schedule(p,sources,scope,tools=tools)['status'],'unresolved')
            with self.assertRaises(ValueError):
                tools.bind_schedule('reader','review-1',sources)
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=Sources()
            sources.event['revision']=0
            with self.assertRaises(ValueError):
                tools.bind_schedule('reader','review-1',sources)

    def test_wrong_principal_or_inconsistent_bound_target_is_rejected(self):
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=moved()
            with self.assertRaises(PermissionError):
                tools.bind_schedule('other','review-1',sources)
            scope=tools.bind_schedule('reader','review-1',sources)
            for altered in (replace(scope,principal='other'),
                            replace(scope,meeting_start='2027-01-12T08:00:00+05:30')):
                self.assertNotEqual(tools.refresh_schedule(altered,tools.arguments(altered),sources)['status'],'confirmed')

    def test_sources_can_change_after_dispatch_and_prevent_acceptance(self):
        with project_fixture() as p:
            sources=moved()
            def update_source(_):
                sources.event.update(revision=3,start='2027-01-12T08:00:00+05:30')
            tools=ScheduleTools(p.store,p.sink,after_replace=update_source)
            scope=tools.bind_schedule('reader','review-1',sources)
            result=repair_schedule(p,sources,scope,tools=tools)
            self.assertEqual(result['status'],'unresolved')
            self.assertEqual(result['reason'],'evidence_changed')
            self.assertEqual(result['repairs'],1)

    def test_recheck_catches_a_repair_that_introduces_a_new_defect(self):
        with project_fixture() as p:
            sources=moved();state=p.store.load('review-1')
            def collateral(_):
                path=p.sink.path(state.task)
                body=json.loads(path.read_text())
                body['notes_quote']='An injected wrong quotation'
                path.write_bytes(p.sink.encode(body))  # Test-only faulty/out-of-band writer.
            tools=ScheduleTools(p.store,p.sink,after_replace=collateral)
            scope=tools.bind_schedule('reader','review-1',sources)
            result=repair_schedule(p,sources,scope,tools=tools)
            self.assertEqual(result['status'],'unresolved')
            self.assertEqual(result['reason'],'unresolved')
            self.assertFalse(result['ledger'][-1]['accepted'])

    def test_corrected_facts_do_not_excuse_dropping_an_accepted_requirement(self):
        with project_fixture() as p:
            note=p.documents.bind('reader','review-1','Keep this warning')
            p.documents.replace_note(note,{'document_id':note.document_id,
                'expected_revision':note.expected_revision,'editor_note':note.desired_note})
            sources=moved();path=p.sink.path(p.store.load('review-1').task)
            def lose_warning(_):
                body=json.loads(path.read_text());body.pop('editor_note')
                path.write_bytes(p.sink.encode(body))
            tools=ScheduleTools(p.store,p.sink,after_replace=lose_warning)
            scope=tools.bind_schedule('reader','review-1',sources)
            result=repair_schedule(p,sources,scope,tools=tools)
            self.assertEqual(result['status'],'unresolved')
            self.assertEqual(result['reason'],'scope_changed')
            body=json.loads(path.read_text())
            self.assertEqual(body['meeting_start'],sources.event['start'])
            self.assertEqual(body['notes_quote'],sources.notes['primary']['text'])

    def test_unknown_and_crash_reservations_survive_reopening_without_retry(self):
        for crash in (False,True):
            with self.subTest(crash=crash), project_fixture() as p:
                sources=moved();base=ScheduleTools(p.store,p.sink)
                scope=base.bind_schedule('reader','review-1',sources)
                def lost(_):
                    if crash:
                        raise KeyboardInterrupt('simulated abrupt exit')
                    raise RuntimeError('simulated lost response')
                tools=ScheduleTools(p.store,p.sink,after_replace=lost)
                if crash:
                    with self.assertRaises(KeyboardInterrupt):
                        repair_schedule(p,sources,scope,tools=tools,review_id='factual-review')
                else:
                    self.assertEqual(repair_schedule(p,sources,scope,tools=tools,
                                                    review_id='factual-review')['status'],'unknown')
                path=p.store.connection.execute('PRAGMA database_list').fetchone()[2]
                with open_project(Path(path).parent) as reopened:
                    restored=load_schedule_scope(reopened.store,'factual-review')
                    self.assertEqual(restored,scope)
                    result=repair_schedule(reopened,sources,restored,review_id='factual-review')
                    self.assertEqual(result['status'],'unknown')
                    self.assertEqual(reopened.sink.replacements,0)

    def test_budget_and_scope_cannot_be_reset_on_resume(self):
        with project_fixture() as p:
            tools=ScheduleTools(p.store,p.sink);sources=moved()
            scope=tools.bind_schedule('reader','review-1',sources)
            result=repair_schedule(p,sources,scope,max_repairs=0,review_id='fixed')
            self.assertEqual(result['reason'],'budget')
            with self.assertRaises(ValueError):
                repair_schedule(p,sources,scope,max_repairs=5,review_id='fixed')
            changed=replace(scope,preserved_digest=digest('new obligation'))
            with self.assertRaises(ValueError):
                repair_schedule(p,sources,changed,max_repairs=0,review_id='fixed')


class RetainedTutorialTests(unittest.TestCase):
    def test_separate_cli_sessions_continue_one_workspace_and_preserve_readonly_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            results=[]
            for stage in ('foundations','draft','tools','reschedule','verification','context','retrieval'):
                run=subprocess.run([sys.executable,'-m','review_assistant','tutorial','--workspace',directory,
                                    '--stage',stage],capture_output=True,text=True,check=True)
                results.append(json.loads(run.stdout))
                if stage=='draft':
                    artifact=results[-1]['artifact']
                    body=json.loads((Path(directory)/'drafts'/artifact['filename']).read_text())
                    self.assertEqual(body,results[0]['brief'])
            self.assertEqual(results[0]['artifact_writes_this_run'],0)
            self.assertIsNone(results[0]['artifact'])
            self.assertEqual(results[1]['artifact_writes_this_run'],1)
            repaired=results[4]['result']
            self.assertEqual(repaired['status'],'accepted')
            self.assertEqual(repaired['factual']['repairs'],1)
            self.assertTrue(all(x['historical_artifact_unchanged'] for x in results[2:]))
            packet=results[5]['result']
            self.assertEqual(packet['capsule']['event_observation']['revision'],2)
            self.assertEqual(packet['capsule']['current_document']['revision'],results[4]['document']['revision'])
            self.assertEqual(results[6]['result']['status'],'supported')
            store=Store(Path(directory)/'checkpoints.sqlite')
            try:
                self.assertEqual(store.load('review-1/answer').task['output_mode'],'answer')
                self.assertEqual(store.load('review-1').task['output_mode'],'local_draft')
                original=store.load('review-1').artifact.copy()
            finally:
                store.close()
            rerun=tutorial(directory,'draft')
            self.assertEqual(rerun['artifact'],original)
            self.assertEqual(rerun['artifact_writes_this_run'],0)
            again=tutorial(directory,'verification')
            self.assertEqual(again['result']['factual']['repairs'],0)
            self.assertEqual(again['document']['revision'],results[4]['document']['revision'])

    def test_literal_reviews_bind_to_the_retained_task_not_a_global_default(self):
        with project_fixture() as p:
            repair(p,Sources(),'Review note',review_id='shared-review')
            path=p.store.connection.execute('PRAGMA database_list').fetchone()[2]
            with open_project(Path(path).parent,task_id='review-previous') as previous:
                sources=Sources();state=previous.store.load('review-previous')
                sources.event.update(state.event)
                for note in sources.notes.values():
                    note.update(event_id=state.task['event_id'],start=state.event['start'])
                with self.assertRaises(ValueError):
                    repair(previous,sources,'Review note',review_id='shared-review')
                result=repair(previous,sources,'Review note')
                self.assertEqual(result['status'],'accepted')
                self.assertEqual(result['ledger'][-1]['source_task_id'],'review-previous')

    def test_later_stages_do_not_create_replacement_tasks(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                tutorial(d,'verification')
            tutorial(d,'foundations')
            with self.assertRaises((KeyError,PermissionError)):
                tutorial(d,'context')
            self.assertEqual(list((Path(d)/'drafts').glob('*.json')),[])

    def test_foreign_scope_and_wrong_context_artifact_are_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            tutorial(d,'draft')
            with self.assertRaises(PermissionError):
                with open_project(d,principal='other'):
                    pass
            with open_project(d) as p:
                state=p.store.load('review-1')
                with self.assertRaises(ValueError):
                    assemble(state,[],budget=3000,current_document={**p.current,'source_task_id':'another'})

if __name__=='__main__':
    unittest.main()
