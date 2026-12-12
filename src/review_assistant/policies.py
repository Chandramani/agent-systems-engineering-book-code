"""Scripted proposal policies. Capped/state-aware use the identical adaptive policy."""


def proposal(tool, **arguments):
    return {"tool": tool, "arguments": arguments}


def choose(state, remaining):
    if state["event"] is None:
        failed = any(o["proposal"]["tool"] == "read_event"
                     and o["result"]["status"] in {"denied", "invalid_scope"}
                     for o in state["observations"])
        if failed:
            return proposal("wait", reason="Requested event unavailable within the accepted scope")
        return proposal("read_event", event_id=state["task"]["event_id"])
    primary = state["event"]["note_id"]
    reads = [o for o in state["observations"] if o["proposal"]["tool"] == "read_notes"]
    if state["notes"] is None:
        if not reads or reads[-1]["result"]["status"] == "transient":
            return proposal("read_notes", note_id=primary if not reads else
                            reads[-1]["proposal"]["arguments"]["note_id"])
        if state["approach"] == "fixed":
            return proposal("wait", reason="Linked notes unavailable or unrelated; choose a source")
        tried = {o["proposal"]["arguments"]["note_id"] for o in reads}
        candidates = [c for c in state["candidates"] if c["id"] not in tried]
        if candidates:
            return proposal("read_notes", note_id=candidates[0]["id"])
        searches = sum(o["proposal"]["tool"] == "search_notes" for o in state["observations"])
        # Different strings intentionally return identical evidence in the stalled fixture.
        return proposal("search_notes", query=("current review notes" if searches % 2 == 0
                                                else "review notes current"))
    if state["notes"]["start"] != state["event"]["start"] and not state["verified"]:
        if state["approach"] == "fixed":
            return proposal("wait", reason="Schedule conflict requires verification")
        return proposal("verify_event", event_id=state["task"]["event_id"])
    if state["task"].get("output_mode") == "answer":
        return proposal("prepare_brief") if state["brief"] is None else proposal("finish")
    if state["artifact"] is None:
        return proposal("draft_brief")
    if state["task"].get("completion_mode", "explicit") == "structured":
        return proposal("submit_brief", event_id=state["task"]["event_id"],
                        notes_id=state["notes"]["id"],
                        draft_sha256=state["artifact"]["sha256"])
    return proposal("finish")
