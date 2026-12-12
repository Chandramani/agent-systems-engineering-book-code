"""Serializable control state. Authority stays outside the proposal policy."""
from dataclasses import asdict, dataclass, field
import math


@dataclass
class Task:
    task_id: str = "review-1"
    principal: str = "reader"
    event_id: str = "event-1"
    allowed_notes: list[str] = field(default_factory=lambda: ["primary", "backup"])
    max_steps: int = 10
    max_units: int = 36
    completion_mode: str = "explicit"
    require_review: bool = False
    deadline: float | None = None
    max_errors: int | None = None
    output_mode: str = "local_draft"

    def __post_init__(self):
        if any(type(v) is not int or v < 1 for v in (self.max_steps, self.max_units)):
            raise ValueError("Positive integer budgets required")
        if not isinstance(self.allowed_notes, list) or not self.allowed_notes:
            raise ValueError("Document scope must be a nonempty list")
        if not all(isinstance(v, str) and v for v in
                   [self.task_id, self.principal, self.event_id, *self.allowed_notes]):
            raise ValueError("Task scope requires nonempty string identities")
        if (not isinstance(self.completion_mode, str)
                or self.completion_mode not in {"explicit", "structured", "goal", "terminal_tool"}):
            raise ValueError("Unknown completion mode")
        if type(self.require_review) is not bool:
            raise ValueError("Review requirement must be boolean")
        if self.deadline is not None and (type(self.deadline) not in {float, int}
                or not math.isfinite(self.deadline) or self.deadline < 0):
            raise ValueError("Deadline must be a finite absolute timestamp")
        if self.max_errors is not None and (type(self.max_errors) is not int or self.max_errors < 1):
            raise ValueError("Positive consecutive-error limit required")
        if self.output_mode not in ("answer", "local_draft"):
            raise ValueError("Unknown output mode")
        if self.output_mode == "answer" and (self.completion_mode != "explicit" or self.require_review):
            raise ValueError("Read-only foundation stage uses explicit answer completion")


@dataclass
class State:
    task: dict
    approach: str
    status: str = "ready"
    reason: str = ""
    revision: int = 0
    steps: int = 0
    spent_units: int = 0
    cancel_requested: bool = False
    pending: dict | None = None
    event: dict | None = None
    notes: dict | None = None
    candidates: list = field(default_factory=list)
    verified: bool = False
    milestones: list = field(default_factory=list)
    fingerprints: list = field(default_factory=list)
    observations: list = field(default_factory=list)
    trace: list = field(default_factory=list)
    artifact: dict | None = None
    error_streak: int = 0
    review_request: dict | None = None
    review_decision: dict | None = None
    brief: dict | None = None

    def record(self):
        return asdict(self)

    def mark(self, milestone):
        if milestone not in self.milestones:
            self.milestones.append(milestone)


class ConcurrentUpdate(RuntimeError):
    pass


class SimulatedCrash(RuntimeError):
    """Injected abrupt worker exit; the benchmark subsequently opens a new runtime."""
