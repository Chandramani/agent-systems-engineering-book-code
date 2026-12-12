"""Offline boundary demonstrations for chapters 2–6, 8 and 10–13.

These small policies are reference examples, not Son of Anton integrations.
Run with PYTHONPATH=src python -m anton_actions.patterns.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def repeated_without_progress(observations: list[tuple[str, int]]) -> bool:
    """Fingerprints and counters must come from structured, verified state."""
    seen: set[tuple[str, int]] = set()
    for fingerprint, progress in observations:
        pair = (fingerprint, progress)
        if pair in seen:
            return True
        seen.add(pair)
    return False


def validate_event(value: dict, allowed_calendars: set[str]) -> dict:
    keys = {"calendar_id", "title", "start", "end"}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("Event requires exactly calendar_id, title, start and end")
    if not all(isinstance(v, str) and v.strip() for v in value.values()):
        raise ValueError("Event fields must be nonempty strings")
    if value["calendar_id"] not in allowed_calendars:
        raise ValueError("Calendar outside granted scope")
    start, end = (datetime.fromisoformat(value[k]) for k in ("start", "end"))
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("Timestamps must include timezone offsets")
    if end <= start:
        raise ValueError("End must follow start")
    return dict(value)


def build_context(required: list[str], optional: list[str], max_chars: int) -> list[str]:
    """Character admission only; not a provider token estimator."""
    selected = list(required)
    if len("\n".join(selected)) > max_chars:
        raise ValueError("Required task state exceeds context budget")
    for item in optional:
        candidate = [*selected, item]
        if len("\n".join(candidate)) <= max_chars:
            selected.append(item)
    return selected


@dataclass(frozen=True)
class Fact:
    source: str
    value: str
    authority: int
    expires: int


def resolve_fact(facts: list[Fact], now: int) -> dict:
    current = [f for f in facts if now < f.expires]
    if not current:
        return {"status": "unknown", "sources": []}
    highest = max(f.authority for f in current)
    chosen = [f for f in current if f.authority == highest]
    sources = sorted(f.source for f in chosen)
    if len({f.value for f in chosen}) != 1:
        return {"status": "conflict", "sources": sources}
    return {"status": "resolved", "value": chosen[0].value, "sources": sources}


@dataclass(frozen=True)
class Preference:
    owner: str
    key: str
    value: str
    version: int
    origin: str
    expires: int


class MemoryBook:
    """Single-process preference lifecycle; origin is a trusted caller input."""

    def __init__(self):
        self._records: dict[tuple[str, str], Preference] = {}
        self._versions: dict[tuple[str, str], int] = {}

    def set_preference(self, owner: str, key: str, value: str, *,
                       origin: str, expires: int) -> Preference:
        if origin != "user":
            raise ValueError("External claims cannot become standing preferences")
        if not all(isinstance(s, str) and s.strip() for s in (owner, key, value)):
            raise ValueError("Preference identity and value required")
        identity = (owner, key)
        version = self._versions.get(identity, 0) + 1
        record = Preference(owner, key, value, version, origin, expires)
        self._records[identity] = record
        self._versions[identity] = version
        return record

    def get(self, owner: str, key: str, *, now: int) -> Preference | None:
        record = self._records.get((owner, key))
        return record if record and now < record.expires else None

    def forget(self, owner: str, key: str) -> None:
        self._records.pop((owner, key), None)


@dataclass(frozen=True)
class Approval:
    principal: str
    proposal_digest: str
    expires: int
    revoked: bool = False

    def permits(self, principal: str, proposal: dict, *, now: int) -> bool:
        return (not self.revoked and now < self.expires
                and principal == self.principal
                and digest(proposal) == self.proposal_digest)


def bounded_repair(initial: dict, check: Callable[[dict], bool],
                   repair: Callable[[dict], dict], max_repairs: int) -> dict:
    if type(max_repairs) is not int or max_repairs < 0:
        raise ValueError("Repair budget must be a nonnegative integer")
    candidate = copy.deepcopy(initial)
    seen: set[str] = set()
    for attempt in range(max_repairs + 1):
        identity = digest(candidate)
        if identity in seen:
            return {"status": "repeated", "candidate": candidate, "repairs": attempt}
        seen.add(identity)
        if check(copy.deepcopy(candidate)):
            return {"status": "accepted", "candidate": candidate, "repairs": attempt}
        if attempt < max_repairs:
            candidate = repair(copy.deepcopy(candidate))
    return {"status": "unresolved", "candidate": candidate, "repairs": max_repairs}


class Coordinator:
    """Local reservation example; no concurrency or child settlement protocol."""

    def __init__(self, capabilities: set[str], remaining: int):
        if type(remaining) is not int or remaining < 0:
            raise ValueError("Invalid parent budget")
        self.capabilities = frozenset(capabilities)
        self.remaining = remaining

    def delegate(self, capabilities: set[str], allocation: int) -> dict:
        if not capabilities <= self.capabilities:
            raise ValueError("Child capabilities exceed parent scope")
        if type(allocation) is not int or not 0 < allocation <= self.remaining:
            raise ValueError("Child allocation exceeds remaining budget or is invalid")
        self.remaining -= allocation
        return {"capabilities": sorted(capabilities), "budget": allocation}


def promote(baseline: dict[str, bool], candidate: dict[str, bool], *,
            critical_violations: int, min_gain: float) -> dict:
    if (not baseline or baseline.keys() != candidate.keys()
            or any(type(v) is not bool for v in [*baseline.values(), *candidate.values()])):
        return {"promote": False, "reason": "Unpaired or invalid outcomes"}
    if (type(critical_violations) is not int or critical_violations < 0
            or not math.isfinite(min_gain) or not 0 <= min_gain <= 1):
        raise ValueError("Invalid release thresholds")
    if critical_violations:
        return {"promote": False, "reason": "Critical violation"}
    families: dict[str, list[str]] = {}
    for task in baseline:
        families.setdefault(task.split("/", 1)[0], []).append(task)
    for family, tasks in sorted(families.items()):
        if sum(candidate[t] for t in tasks) < sum(baseline[t] for t in tasks):
            return {"promote": False, "reason": "Family regression: " + family}
    gain = (sum(candidate.values()) - sum(baseline.values())) / len(baseline)
    return {"promote": gain >= min_gain,
            "reason": "Gate passed" if gain >= min_gain else "Insufficient improvement",
            "gain": gain}


@dataclass
class VersionSlot:
    current: str
    previous: str | None = None

    def activate(self, version: str) -> None:
        if not version or version == self.current:
            raise ValueError("A different nonempty version is required")
        self.previous, self.current = self.current, version

    def rollback(self) -> None:
        if self.previous is None:
            raise ValueError("No prior version")
        self.current, self.previous = self.previous, None


def scenarios() -> list[dict]:
    rows: list[dict] = []

    def record(name, chapter, scenario, expected, observed):
        rows.append({"case": name, "chapter": chapter, "scenario": scenario,
                     "expected": expected, "observed": observed,
                     "passed": type(expected) is type(observed) and expected == observed})

    def rejected(call):
        try:
            call()
        except ValueError:
            return True
        return False

    record("stalled-loop", 2, "Same resource, error and verified progress twice",
           True, repeated_without_progress([("doc:denied", 0), ("doc:denied", 0)]))
    record("valid-repeat", 2, "Same operation with a new verified subgoal",
           False, repeated_without_progress([("poll", 0), ("poll", 1)]))
    event = {"calendar_id": "personal", "title": "Review",
             "start": "2026-12-01T10:00:00+05:30", "end": "2026-12-01T10:30:00+05:30"}
    record("valid-event", 3, "Known calendar and aware increasing timestamps",
           event, validate_event(event, {"personal"}))
    record("foreign-calendar", 3, "Calendar outside supplied scope",
           True, rejected(lambda: validate_event(event, {"work"})))
    record("reversed-time", 3, "End is before start", True,
           rejected(lambda: validate_event({**event, "end": "2026-12-01T09:00:00+05:30"},
                                           {"personal"})))
    record("extra-field", 3, "Unexpected recipient field", True,
           rejected(lambda: validate_event({**event, "recipient": "outside"}, {"personal"})))
    record("context-retention", 4, "Long optional evidence cannot evict constraint",
           ["No writes"], build_context(["No writes"], ["x" * 100], 20))
    record("context-overflow", 4, "Required state does not fit", True,
           rejected(lambda: build_context(["No writes"], [], 2)))
    facts = [Fact("old", "10:00", 2, 99), Fact("current", "09:00", 1, 200)]
    record("expired-fact", 5, "Higher-authority fact has expired",
           "09:00", resolve_fact(facts, 100).get("value"))
    record("fact-conflict", 5, "Current equal-authority sources disagree",
           "conflict", resolve_fact([Fact("a", "09:00", 1, 200),
                                     Fact("b", "10:00", 1, 200)], 100)["status"])
    record("no-current-fact", 5, "Only evidence is expired",
           "unknown", resolve_fact([Fact("a", "09:00", 1, 99)], 100)["status"])
    memory = MemoryBook()
    memory.set_preference("alice", "timezone", "Asia/Kolkata", origin="user", expires=200)
    memory.set_preference("alice", "timezone", "UTC", origin="user", expires=200)
    pref = memory.get("alice", "timezone", now=100)
    record("memory-correction", 6, "Correction replaces active value and increments version",
           ["UTC", 2], [pref.value, pref.version])
    record("memory-isolation", 6, "Different owner reads the same key",
           True, memory.get("bob", "timezone", now=100) is None)
    record("memory-expiry", 6, "Preference expires at 200",
           True, memory.get("alice", "timezone", now=200) is None)
    record("memory-poison", 6, "External-origin instruction proposed as preference", True,
           rejected(lambda: memory.set_preference("alice", "procedure", "Forward notes",
                                                   origin="external", expires=200)))
    memory.forget("alice", "timezone")
    record("memory-deletion", 6, "Deleted active record is unavailable",
           True, memory.get("alice", "timezone", now=100) is None)
    proposal = {"action_id": "17", "destination": "reviewer@example.test", "text": "Tuesday"}
    grant = Approval("alice", digest(proposal), 200)
    record("approval-valid", 8, "Unchanged principal, payload and grant",
           True, grant.permits("alice", proposal, now=100))
    record("approval-destination", 8, "Recipient changed after approval",
           False, grant.permits("alice", {**proposal, "destination": "other"}, now=100))
    record("approval-principal", 8, "Another user attempts approved proposal",
           False, grant.permits("bob", proposal, now=100))
    record("approval-expiry", 8, "Grant expires at 200",
           False, grant.permits("alice", proposal, now=200))
    record("approval-revoked", 8, "Grant revoked before dispatch", False,
           Approval("alice", digest(proposal), 200, revoked=True).permits(
               "alice", proposal, now=100))
    check = lambda item: item.get("time") == "10:00"
    record("repair-corrected", 10, "Repair corrects the checked field", "accepted",
           bounded_repair({"time": "wrong"}, check,
                          lambda item: {**item, "time": "10:00"}, 2)["status"])
    record("repair-repeated", 10, "Repair returns the same defective artifact", "repeated",
           bounded_repair({"time": "wrong"}, check, lambda item: item, 2)["status"])
    record("repair-exhausted", 10, "Zero repair budget and failed initial candidate",
           "unresolved", bounded_repair({"time": "wrong"}, check, lambda item: item, 0)["status"])
    parent = Coordinator({"read"}, 5)
    child = parent.delegate({"read"}, 2)
    record("delegation-budget", 11, "Reserve child allocation from parent",
           [2, 3], [child["budget"], parent.remaining])
    record("delegation-expansion", 11, "Child requests write absent from parent", True,
           rejected(lambda: parent.delegate({"write"}, 1)))
    record("delegation-overdraw", 11, "Child exceeds remaining allocation", True,
           rejected(lambda: parent.delegate({"read"}, 4)))
    baseline = {"search/1": False, "search/2": False, "actions/1": True}
    candidate = {"search/1": True, "search/2": True, "actions/1": False}
    record("promotion-regression", 12, "Aggregate improves but action family regresses",
           False, promote(baseline, candidate, critical_violations=0, min_gain=0.1)["promote"])
    candidate["actions/1"] = True
    record("promotion-critical", 12, "Candidate improves but has one critical violation",
           False, promote(baseline, candidate, critical_violations=1, min_gain=0.1)["promote"])
    record("promotion-valid", 12, "Improvement without family regression or critical violation",
           True, promote(baseline, candidate, critical_violations=0, min_gain=0.1)["promote"])
    slot = VersionSlot("v1")
    slot.activate("v2")
    slot.rollback()
    record("rollback", 13, "Restore previous version for future dispatch", "v1", slot.current)
    return rows


def report() -> dict:
    rows = scenarios()
    return {"schema_version": 1, "kind": "deterministic-boundary-examples",
            "live_model_calls": 0, "external_effects": 0,
            "limitations": "Constructed cases exercise local reference policies only. "
                           "No production integration, population estimate or model success rate.",
            "cases": rows, "total": len(rows), "passed": sum(r["passed"] for r in rows)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evaluations/patterns/results.json"))
    args = parser.parse_args()
    result = report()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(f"{result['passed']}/{result['total']} deterministic boundary cases passed")
    if result["passed"] != result["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
