"""Completion claims, acceptance evidence and call deadlines are distinct inputs."""
import asyncio
import copy
from dataclasses import dataclass
import json
import math


@dataclass(frozen=True)
class Acceptance:
    accepted: bool
    reason: str

    def __post_init__(self):
        if type(self.accepted) is not bool or not isinstance(self.reason, str) or not self.reason:
            raise ValueError("Acceptance requires a boolean and nonempty evidence reason")


def submission_proposal(response):
    """Adapt bounded JSON final output to the structured-completion entry point.

    Malformed, duplicate-key or oversized JSON becomes an invalid submission;
    the runtime returns schema feedback and charges a step rather than accepting it.
    """
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError("Nonfinite JSON constant")

    value = None
    if isinstance(response, str) and len(response) <= 8192:
        try:
            value = json.loads(response, object_pairs_hook=unique_object,
                               parse_constant=reject_constant)
        except (ValueError, RecursionError):
            pass
    return {"tool": "submit_brief", "arguments": value}


def validate_submission(value, expected):
    """Schema first, then exact identity checks against runtime-owned evidence."""
    fields = {"event_id", "notes_id", "draft_sha256"}
    if not isinstance(value, dict) or set(value) != fields:
        return Acceptance(False, "Supply exactly event_id, notes_id and draft_sha256")
    if any(not isinstance(v, str) or not v for v in value.values()):
        return Acceptance(False, "Submission fields must be nonempty strings")
    if value != expected:
        return Acceptance(False, "Submission does not match the verified task artifact")
    return Acceptance(True, "Submission matches runtime-owned evidence")


def accept_candidate(candidate, verifier, *, self_check=None):
    """A yes from self-review cannot override contrary verification evidence.

    Both callbacks here are local scripted checks. Real model calls would need
    their own budget reservations, deadlines, validation and evaluation.
    """
    evidence = verifier(copy.deepcopy(candidate))
    if not isinstance(evidence, Acceptance):
        raise ValueError("Verifier must return a typed acceptance decision")
    if not evidence.accepted:
        return evidence
    if self_check is not None and self_check(copy.deepcopy(candidate)) is not True:
        return Acceptance(False, "Self-check requests further work; success not established")
    return evidence


async def bounded_call(call, seconds):
    """Await a cooperative coroutine; timeout does not establish rollback.

    wait_for waits for cancellation cleanup and cannot forcibly stop a coroutine
    that ignores cancellation, a blocking function, or a remote provider.
    """
    if type(seconds) not in {float, int} or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Positive finite timeout required")
    try:
        return {"status": "returned", "value": await asyncio.wait_for(call(), seconds)}
    except asyncio.TimeoutError:
        return {"status": "timed_out", "outcome": "unknown"}
