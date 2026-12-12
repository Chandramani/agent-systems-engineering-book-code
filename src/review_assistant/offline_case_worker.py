"""Private subprocess entry point for evaluator-owned local crash fixtures."""
import argparse
import json
import os
from pathlib import Path

from anton_actions.ledger import Ledger
from anton_actions.model import ProcessCrash
from anton_actions.provider import FakeCalendar
from .durable_actions import DurableCalendarAction
from .durable_delegation import DurableReadWorkers
from .tutorial import load_sources
from .workspace import open_project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('fault', choices=('read', 'receipt', 'action'))
    args = parser.parse_args()
    sources = load_sources(args.directory)
    code = 0
    provider_calls = 0
    with open_project(args.directory) as project:
        try:
            if args.fault == 'action':
                provider = FakeCalendar(args.directory / 'provider.sqlite')
                actor = DurableCalendarAction(project, sources, Ledger(args.directory / 'actions.sqlite'), provider)
                try:
                    actor.dispatch(actor.load_proposal('review-1:follow-up'), now=0, crash_after=True)
                finally:
                    provider_calls = provider.calls
            else:
                def stop():
                    raise ProcessCrash('Evaluator-owned interruption')
                workers = DurableReadWorkers(project.store, sources, 'review-1', principal='reader')
                child = 'review-1/primary-reader' if args.fault == 'read' else 'review-1/backup-reader'
                workers.run(child, **({'after_read': stop} if args.fault == 'read' else {'after_persist': stop}))
        except ProcessCrash:
            code = {'read': 74, 'receipt': 75, 'action': 73}[args.fault]
        finally:
            # A private instrumentation sidecar, not a task answer or success receipt.
            (args.directory / 'child-observation.json').write_text(json.dumps({
                'source_calls': len(sources.calls), 'provider_creates': provider_calls,
                'draft_replacements': project.sink.replacements, 'exit_code': code}) + '\n')
        if code:
            os._exit(code)  # SQLite/file effects are already committed at the named boundary.
    raise SystemExit('Expected crash boundary was not reached')


if __name__ == '__main__':
    main()
