"""Small lexical baseline over the same permitted review sources, no vector service."""
import re


def terms(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def read_evidence(task, sources, note_id):
    """Materialize one named, currently permitted record; no query or ranking."""
    read = sources.call(task, "read_notes", {"note_id": note_id})
    if read["status"] != "ok":
        return None
    note = read["notes"]
    if note["event_id"] != task["event_id"] or note.get("superseded", False):
        return None
    return {"id": note["id"], "revision": note["revision"], "event_id": note["event_id"],
            "principal": task["principal"], "text": note["text"], "origin": "external_source"}


class EvidenceSearch:
    def __init__(self, sources):
        self.sources = sources

    def search(self, task, query, *, limit=5):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Bounded result limit required")
        discovered = self.sources.call(task, "search_notes", {})
        if discovered["status"] != "ok":
            return {"status": discovered["status"], "results": [], "candidate_ids": []}
        results = []
        for candidate in discovered["candidates"]:
            record = read_evidence(task, self.sources, candidate["id"])
            if record is None:
                continue
            score = len(terms(query) & terms(record["text"]))
            if score:
                results.append({**record, "score": score})
        results.sort(key=lambda x: (-x["score"], x["id"]))
        return {"status": "ok", "results": results[:limit],
                "candidate_ids": [x["id"] for x in results]}

    def check_reference(self, task, ref):
        read = self.sources.call(task, "read_notes", {"note_id": ref["id"]})
        return (read["status"] == "ok" and read["notes"]["revision"] == ref["revision"]
                and read["notes"]["event_id"] == task["event_id"]
                and not read["notes"].get("superseded", False)
                and ref["text"] == read["notes"]["text"])
