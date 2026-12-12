"""Run the continuing meeting review assistant without accounts, network or model charges."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import time

from .benchmark import APPROACHES, SCENARIOS, render_summary, run_benchmark, trial
from .contracts import Task
from .runtime import Runtime
from .store import Store
from .tools import DraftSink, Sources
from .operations_gate import OperationsPaused


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    lesson = sub.add_parser("tutorial", help="Continue the book tutorial in one retained offline workspace")
    lesson.add_argument("--workspace", type=Path, required=True)
    from .tutorial import STAGES
    lesson.add_argument("--stage", choices=STAGES, required=True)
    offline = sub.add_parser("offline-eval", help="Run eight isolated offline cases, or inspect saved evidence")
    offline_mode = offline.add_mutually_exclusive_group(required=True)
    offline_mode.add_argument("--output", type=Path, help="Create a new run directory; never overwrite")
    offline_mode.add_argument("--inspect", type=Path, help="Read and rescore an existing run; no task execution")
    curriculum = sub.add_parser("curriculum", help="Run the continuing project stages without model or cloud calls")
    curriculum.add_argument("--output", type=Path, default=Path("evaluations/continuing-project/results.json"))
    foundations = sub.add_parser("foundation-demo")
    foundations.add_argument("--output", type=Path, default=Path("evaluations/foundations/shared-project.json"))
    contracts = sub.add_parser("contracts-benchmark")
    contracts.add_argument("--output", type=Path, default=Path("evaluations/tool-contracts/results.json"))
    documents = sub.add_parser("documents", help="Describe/register completed drafts in the same workspace")
    documents.add_argument("--workspace", type=Path, default=Path("workspace/review-assistant"))
    documents.add_argument("--principal", default="reader")
    documents.add_argument("--register-task")
    documents.add_argument("--title", default="Review brief")
    revise = sub.add_parser("revise", help="Replace one scoped editor note in a completed local draft")
    revise.add_argument("--workspace", type=Path, default=Path("workspace/review-assistant"))
    revise.add_argument("--principal", default="reader")
    revise.add_argument("--source-task", default="review-1")
    revise.add_argument("--document-id", required=True)
    revise.add_argument("--expected-revision", required=True)
    revise.add_argument("--contract-digest", required=True)
    revise.add_argument("--editor-note", required=True)
    benchmark = sub.add_parser("benchmark")
    benchmark.add_argument("--output", type=Path, default=Path("evaluations/loops/results.json"))
    completion = sub.add_parser("completion-demo")
    completion.add_argument("--output", type=Path,
                            default=Path("evaluations/loops/completion-strategies.json"))
    demo = sub.add_parser("demo")
    demo.add_argument("--scenario", choices=SCENARIOS, default="crash_after_draft_replace")
    demo.add_argument("--approach", choices=APPROACHES, default="state_aware")
    run = sub.add_parser("run", help="Retain a normal fixture's checkpoint and local draft")
    run.add_argument("--workspace", type=Path, default=Path("workspace/review-assistant"))
    run.add_argument("--task-id", default="review-1")
    run.add_argument("--approach", choices=APPROACHES)
    run.add_argument("--max-steps", type=int)
    run.add_argument("--max-units", type=int)
    run.add_argument("--stop-after", type=int, help="Return after this many dispatches; safe to resume")
    run.add_argument("--recover", action="store_true", help="Only after the old worker has stopped")
    run.add_argument("--completion-mode", choices=("explicit", "structured", "goal", "terminal_tool"))
    run.add_argument("--require-review", action="store_true", default=None)
    run.add_argument("--timeout-seconds", type=float, help="Set an absolute deadline when creating a task")
    run.add_argument("--max-errors", type=int)
    cancel = sub.add_parser("cancel")
    cancel.add_argument("--workspace", type=Path, default=Path("workspace/review-assistant"))
    cancel.add_argument("--task-id", default="review-1")
    review = sub.add_parser("review", help="Record final-artifact review through the trusted local CLI")
    review.add_argument("--workspace", type=Path, default=Path("workspace/review-assistant"))
    review.add_argument("--task-id", default="review-1")
    review.add_argument("--principal", required=True)
    review.add_argument("--draft-sha256", required=True)
    decision = review.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true")
    decision.add_argument("--reject", action="store_true")
    args = parser.parse_args()
    if args.command == "offline-eval":
        from .offline_evaluation import run_offline, inspect_run
        try:
            report = inspect_run(args.inspect) if args.inspect is not None else run_offline(args.output)
        except (ValueError, KeyError, OSError) as exc:
            print(json.dumps({"status": "invalid_run", "reason": str(exc)}))
            raise SystemExit(2)
        print(json.dumps({key: report[key] for key in ("protocol", "counts", "expected_cases",
            "attempted_cases", "scorable_cases", "comparison_eligible", "promote",
            "learning_candidate", "development_findings", "resources")}, indent=2))
        if report["counts"]["pass"] != report["expected_cases"]:
            raise SystemExit(1)
        return
    if args.command == "tutorial":
        from .tutorial import tutorial
        from anton_actions.model import ProcessCrash
        try:
            print(json.dumps(tutorial(args.workspace,args.stage),indent=2))
        except ProcessCrash:
            # Deliberate tutorial fault only: stop the actual process without a final outcome write.
            exit_code = {'action-crash':73,'delegate-crash':74,'delegate-crash-saved':75}.get(args.stage)
            if exit_code is None:
                raise
            import os
            os._exit(exit_code)
        except (ValueError, PermissionError, KeyError, OSError) as exc:
            print(json.dumps({"status":"unresolved","reason":str(exc)}))
            raise SystemExit(2)
        return
    if args.command == "curriculum":
        from .curriculum import run_curriculum, render_summary
        report = run_curriculum()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        args.output.with_name("summary.qmd").write_text(render_summary(report))
        print(render_summary(report))
        return
    if args.command == "foundation-demo":
        from .foundations import run_foundations
        report = run_foundations()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))
        return
    if args.command == "contracts-benchmark":
        from .tool_contracts import render_summary, run_benchmark
        report = run_benchmark()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        args.output.with_name("summary.qmd").write_text(render_summary(report))
        print(render_summary(report))
        return
    if args.command in {"documents", "revise"}:
        from .document_tools import DocumentTools, outcome
        store = Store(args.workspace / "checkpoints.sqlite")
        try:
            tools = DocumentTools(store, DraftSink(args.workspace / "drafts"))
            if args.command == "documents":
                if args.register_task:
                    state = store.load(args.register_task)
                    if state.task["principal"] != args.principal:
                        raise PermissionError("Task outside principal scope")
                    tools.register(args.register_task, args.title)
                print(json.dumps({"contract": tools.discover(), "documents": tools.list_documents(args.principal)}, indent=2))
            else:
                scope = tools.bind(args.principal, args.source_task, args.editor_note)
                # Preserve the revision and contract the caller actually reviewed;
                # binding must not silently refresh either precondition.
                scope = replace(scope, expected_revision=args.expected_revision, contract_digest=args.contract_digest)
                result = tools.replace_note(scope, {"document_id": args.document_id,
                    "expected_revision": args.expected_revision, "editor_note": args.editor_note})
                print(json.dumps(result, indent=2))
                if result["status"] != "confirmed":
                    raise SystemExit(2)  # Inspect status: unknown does not mean no effect.
        except (PermissionError, ValueError, KeyError):
            print(json.dumps(outcome("denied", "clarify_identity", "Task or document unavailable in scope")))
            raise SystemExit(2)
        finally:
            store.close()
        return
    if args.command == "completion-demo":
        from .completion_examples import run_examples
        report = run_examples()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(f"{report['passed']}/{report['total']} completion boundary examples passed")
        if report["passed"] != report["total"]:
            raise SystemExit(1)
        return
    if args.command == "demo":
        print(json.dumps(trial(args.scenario, args.approach), indent=2))
        return
    if args.command in {"run", "cancel", "review"}:
        if args.command == "run" and args.stop_after is not None and args.stop_after < 1:
            parser.error("--stop-after must be positive")
        args.workspace.mkdir(parents=True, exist_ok=True)
        path = args.workspace / "checkpoints.sqlite"
        store = Store(path)
        try:
            if args.command == "cancel":
                state = store.cancel(args.task_id)
            elif args.command == "review":
                state = store.review(args.task_id, principal=args.principal,
                                     draft_sha256=args.draft_sha256, approved=args.approve)
            else:
                try:
                    state = store.load(args.task_id)
                    if args.timeout_seconds is not None:
                        parser.error("A resumed task cannot reset its deadline")
                except KeyError:
                    if args.timeout_seconds is not None and args.timeout_seconds <= 0:
                        parser.error("--timeout-seconds must be positive")
                    state = store.create(Task(task_id=args.task_id,
                        max_steps=10 if args.max_steps is None else args.max_steps,
                        max_units=36 if args.max_units is None else args.max_units,
                        completion_mode=args.completion_mode or "explicit",
                        require_review=bool(args.require_review), max_errors=args.max_errors,
                        deadline=None if args.timeout_seconds is None else time.time() + args.timeout_seconds),
                        args.approach or "state_aware")
                for field, supplied in (("max_steps", args.max_steps), ("max_units", args.max_units)):
                    if supplied is not None and supplied != state.task[field]:
                        parser.error("A resumed task cannot reset its budgets; use a new task ID")
                if args.approach is not None and state.approach != args.approach:
                    parser.error("A resumed task cannot change its controller")
                for field in ("completion_mode", "require_review", "max_errors"):
                    supplied = getattr(args, field)
                    if supplied is not None and supplied != state.task.get(field):
                        parser.error("A resumed task cannot change its completion or stop contract")
                from .tutorial import load_sources
                state = Runtime(store, load_sources(args.workspace), DraftSink(args.workspace / "drafts")).run(
                    args.task_id, recover=args.recover, dispatch_limit=args.stop_after)
            print(json.dumps({"status": state.status, "reason": state.reason,
                              "steps": state.steps, "synthetic_units": state.spent_units,
                              "checkpoint": str(path), "artifact": state.artifact,
                              "review_request": state.review_request,
                              "cancel_requested": state.cancel_requested}, indent=2))
        except OperationsPaused:
            print(json.dumps({"status":"paused","reason":"Workspace paused; inspect existing work"}))
            raise SystemExit(2)
        finally:
            store.close()
        return
    report = run_benchmark()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    args.output.with_name("summary.qmd").write_text(render_summary(report))
    print(render_summary(report))


if __name__ == "__main__":
    main()
