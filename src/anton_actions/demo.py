"""Run without credentials: python -m anton_actions.demo."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .executor import Executor, naive_create
from .ledger import Ledger
from .model import sample_event
from .provider import FakeCalendar


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional JSON transcript")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        naive = FakeCalendar(root / "naive.sqlite")
        naive.faults = ["after"]
        naive_create(naive, sample_event(), "review")
        provider = FakeCalendar(root / "calendar.sqlite")
        provider.faults = ["after"]
        ledger = Ledger(root / "anton.sqlite")
        ledger.accept("personal", "action-1", "request-1/calendar", sample_event(), "approval-1", 1000)
        executor = Executor(ledger, provider)
        first = executor.execute("personal", "action-1")
        recovered = executor.reconcile("personal", "action-1", now=1)
        transcript = {
            "scenario": "Calendar creates the event, then loses the response",
            "naive": naive.effects(),
            "durable": {"first_status": first["state"], "recovered_status": recovered["state"],
                        **provider.effects(), "result": json.loads(recovered["result"])},
            "real_calendar_calls": 0,
        }
        print(json.dumps(transcript, indent=2))
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(transcript, indent=2) + "\n")


if __name__ == "__main__":
    main()
