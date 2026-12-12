import unittest

from anton_actions.foundations import fixed, fixture, proposal_loop, scripted_policy


class FoundationTests(unittest.TestCase):
    def test_baseline_and_loop_have_same_supported_outcome(self):
        self.assertEqual(fixed(fixture()).brief, proposal_loop(fixture(),scripted_policy).brief)

    def test_mismatched_source_requires_clarification(self):
        for function in (fixed, lambda r: proposal_loop(r,scripted_policy)):
            result = function(fixture(True))
            self.assertEqual(result.status,'needs_clarification')
            self.assertIsNone(result.brief)

    def test_policy_cannot_invent_write_capability(self):
        result = proposal_loop(fixture(),lambda state,budget:{'tool':'send_note','arguments':{}})
        self.assertEqual(result.status,'stopped')
        self.assertIn('denied',result.trace[-1])

    def test_loop_has_an_enforced_step_budget(self):
        result = proposal_loop(fixture(),lambda state,budget:{'tool':'read_event','arguments':{'event_id':state.event_id}},max_steps=2)
        self.assertEqual(result.status,'stopped')
        self.assertEqual(len(result.trace),2)
        self.assertIsNone(result.brief)

    def test_snapshot_cannot_mutate_authoritative_state(self):
        def policy(state,budget):
            state.event_id='different'
            return {'tool':'read_event','arguments':{'event_id':state.event_id}}
        runtime=fixture()
        result=proposal_loop(runtime,policy)
        self.assertEqual(result.event_id,'review-1')
        self.assertEqual(result.status,'stopped')

    def test_notes_cannot_be_read_before_event_scope_is_known(self):
        runtime=fixture()
        with self.assertRaises(ValueError):
            runtime.execute({'tool':'read_notes','arguments':{'note_id':'note-1'}})

    def test_finished_task_cannot_continue(self):
        runtime=fixture()
        fixed(runtime)
        with self.assertRaises(ValueError):
            runtime.execute({'tool':'read_event','arguments':{'event_id':'review-1'}})
