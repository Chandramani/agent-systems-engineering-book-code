"""Deterministic current-step context over existing task and evidence records."""
import json
from .document_tools import digest


def assemble(state, candidates, *, budget, required_ids=(), summary="", current_document=None):
    # Authority is rendered from trusted task/checkpoint data, never from summary.
    capsule = {k: state.task[k] for k in ("task_id", "principal", "event_id", "allowed_notes", "max_units")}
    capsule["allowed_effects"] = ["local_draft"] if state.task.get("output_mode") == "local_draft" else []
    capsule["remaining_units"] = state.task["max_units"] - state.spent_units
    capsule["pending"] = state.pending is not None
    capsule["historical_artifact"] = state.artifact
    capsule["event_observation"] = None if state.event is None else {
        key: state.event[key] for key in ("id", "revision", "start")}
    if current_document is not None:
        if (current_document["source_task_id"] != state.task["task_id"]
                or current_document["event_id"] != state.task["event_id"]):
            raise ValueError("Current document must belong to the same task and event")
        capsule["current_document"] = {key: current_document[key] for key in
            ("document_id", "source_task_id", "revision")}
    required = json.dumps(capsule, sort_keys=True)
    if type(budget) is not int or budget < len(required):
        raise ValueError("Required state cannot fit; no context request admitted")
    chosen, used = [], len(required)
    # Candidate contents must already have passed scoped materialization checks.
    by_id = {x["id"]: x for x in candidates}
    missing = set(required_ids) - by_id.keys()
    if missing:
        return {"status": "missing_evidence", "missing_ids": sorted(missing), "capsule": capsule}
    ordered = [by_id[k] for k in required_ids] + [x for x in candidates if x["id"] not in required_ids]
    for item in ordered:
        size = len(json.dumps(item, sort_keys=True))
        if used + size <= budget:
            chosen.append(item)
            used += size
        elif item["id"] in required_ids:
            return {"status": "missing_evidence", "missing_ids": [item["id"]], "capsule": capsule}
    # Summary remains a labeled, optional observation. It never updates capsule.
    historical_summary = summary if used + len(summary) <= budget else ""
    return {"status": "ready", "capsule": capsule, "evidence": chosen,
            "summary": {"origin": "untrusted_compaction", "text": historical_summary},
            "selected_ids": [x["id"] for x in chosen], "chars": used + len(historical_summary),
            "capsule_digest": digest(capsule)}
