"""Extractive research baseline using the meeting review assistant's scoped evidence adapter."""
from review_assistant.evidence import EvidenceSearch


def research(task, sources, question):
    """Return cited extracts, not an LLM synthesis or an autonomous search loop."""
    search = EvidenceSearch(sources)
    result = search.search(task, question)
    findings = [{"claim": x["text"], "citation": {"id": x["id"], "revision": x["revision"]}}
                for x in result["results"] if search.check_reference(task, x)]
    return {"status": "supported" if findings else "unresolved", "question": question,
            "source_task_id": task["task_id"], "findings": findings}
