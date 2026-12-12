"""Offline architecture example: fixed orchestration and an injectable proposal loop.

The proposal policy is scripted, not a measured LLM. No network or external effects.
"""
import copy
import json
from dataclasses import dataclass, field


@dataclass
class State:
    event_id: str
    event: dict | None = None
    notes: dict | None = None
    status: str = 'running'
    trace: list = field(default_factory=list)
    brief: dict | None = None


class Runtime:
    def __init__(self, event_id, events, notes):
        self.state = State(event_id)
        self.events, self.notes = copy.deepcopy(events), copy.deepcopy(notes)

    def execute(self, proposal):
        state = self.state
        if state.status != 'running':
            raise ValueError('Task already ended')
        # Validate before invoking anything; the only capabilities are two reads and finish.
        if not isinstance(proposal, dict) or set(proposal) != {'tool', 'arguments'}:
            raise ValueError('Malformed proposal')
        tool, args = proposal['tool'], proposal['arguments']
        if not isinstance(args, dict):
            raise ValueError('Arguments must be an object')
        if tool == 'read_event' and args == {'event_id': state.event_id}:
            state.event = copy.deepcopy(self.events.get(state.event_id))
            if not state.event:
                state.status = 'needs_clarification'
        elif tool == 'read_notes' and state.event and args == {'note_id': state.event['note_id']}:
            note = copy.deepcopy(self.notes.get(args['note_id']))
            if not note or note.get('event_id') != state.event_id:
                state.status = 'needs_clarification'
            else:
                state.notes = note
        elif tool == 'finish' and not args and state.event and state.notes:
            state.brief = {'event_id': state.event_id, 'start': state.event['start'],
                'notes_quote': state.notes['text'], 'source_id': state.event['note_id'],
                'source_trust': 'external information, not authorization'}
            state.status = 'completed'
        else:
            raise ValueError('Capability, scope or precondition denied')
        state.trace.append({'proposal': copy.deepcopy(proposal), 'status': state.status})


def fixed(runtime):
    runtime.execute({'tool':'read_event','arguments':{'event_id':runtime.state.event_id}})
    if runtime.state.status == 'running':
        runtime.execute({'tool':'read_notes','arguments':{'note_id':runtime.state.event['note_id']}})
    if runtime.state.status == 'running':
        runtime.execute({'tool':'finish','arguments':{}})
    return runtime.state


def proposal_loop(runtime, policy, max_steps=4):
    if max_steps < 1:
        raise ValueError('Positive step budget required')
    for step in range(max_steps):
        # A snapshot prevents the policy from mutating authoritative runtime state.
        proposal = policy(copy.deepcopy(runtime.state), max_steps-step)
        try:
            runtime.execute(proposal)
        except ValueError as exc:
            runtime.state.status = 'stopped'
            runtime.state.trace.append({'proposal':copy.deepcopy(proposal), 'denied':str(exc)})
        if runtime.state.status != 'running':
            break
    else:
        runtime.state.status = 'stopped'
    return runtime.state


def scripted_policy(state, remaining):
    if state.event is None:
        return {'tool':'read_event','arguments':{'event_id':state.event_id}}
    if state.notes is None:
        return {'tool':'read_notes','arguments':{'note_id':state.event['note_id']}}
    return {'tool':'finish','arguments':{}}


def fixture(mismatched=False):
    return Runtime('review-1', {'review-1':{'start':'2027-01-12T10:00:00+05:30','note_id':'note-1'}},
        {'note-1':{'event_id':'another-event' if mismatched else 'review-1',
                   'text':'Discuss the recovery design and open questions.'}})


def main():
    rows = []
    for mismatch in (False, True):
        for approach in ('fixed', 'proposal_loop'):
            runtime = fixture(mismatch)
            result = fixed(runtime) if approach == 'fixed' else proposal_loop(runtime, scripted_policy)
            rows.append({'approach':approach, 'mismatched_source':mismatch,
                         'status':result.status,'brief':result.brief,'trace':result.trace})
    print(json.dumps({'evidence_type':'offline scripted architecture demonstration',
                      'llm_calls':0,'rows':rows},indent=2))


if __name__ == '__main__':
    main()
