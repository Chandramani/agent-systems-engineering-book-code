"""Validate and freeze the effect the user approved."""

import hashlib
import json
from datetime import datetime


class Conflict(ValueError):
    """An existing logical action was submitted with different intent."""


class DefinitiveNoEffect(Exception):
    """The provider confirms that this attempt had no effect."""


class ProcessCrash(BaseException):
    """Fault injection that bypasses normal exception handling."""


def canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def normalize(payload):
    required = {"calendar_id", "title", "start", "end", "attendees", "send_updates"}
    if set(payload) != required:
        raise ValueError("Supply exactly the six supported event fields")
    for key in ("calendar_id", "title", "start", "end"):
        if not isinstance(payload[key], str) or not payload[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    start, end = (datetime.fromisoformat(payload[k]) for k in ("start", "end"))
    if start.utcoffset() is None or end.utcoffset() is None or end <= start:
        raise ValueError("Use timezone-aware timestamps with end after start")
    if not isinstance(payload["attendees"], list) or any(
        not isinstance(a, str) or "@" not in a for a in payload["attendees"]
    ):
        raise ValueError("attendees must be a list of email addresses")
    if payload["send_updates"] not in ("all", "none"):
        raise ValueError("send_updates must explicitly be all or none")
    return {
        "calendar_id": payload["calendar_id"].strip(),
        "title": payload["title"].strip(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "attendees": sorted(set(a.strip().lower() for a in payload["attendees"])),
        "send_updates": payload["send_updates"],
    }


def sample_event():
    return {
        "calendar_id": "personal@example.test",
        "title": "Review the agent book chapter",
        "start": "2027-01-12T10:00:00+05:30",
        "end": "2027-01-12T10:30:00+05:30",
        "attendees": ["reviewer@example.test"],
        "send_updates": "all",
    }
