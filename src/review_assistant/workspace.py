"""Open an existing completed task's current draft; never create a substitute artifact."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from .document_tools import DocumentTools
from .store import Store
from .tools import DraftSink


@dataclass
class ReviewProject:
    store: Store
    sink: DraftSink
    documents: DocumentTools
    current: dict


@contextmanager
def open_project(directory, *, task_id="review-1", principal="reader"):
    directory = Path(directory)
    if not (directory / "checkpoints.sqlite").is_file():
        raise ValueError("No retained task; complete the draft stage first")
    store = Store(directory / "checkpoints.sqlite")
    try:
        state = store.load(task_id)
        if state.task["principal"] != principal or state.status != "completed" or not state.artifact:
            raise PermissionError("A completed local draft in the principal's scope is required")
        sink = DraftSink(directory / "drafts")
        documents = DocumentTools(store, sink)
        row = store.connection.execute("SELECT document_id FROM draft_catalog WHERE task_id=?",(task_id,)).fetchone()
        current = documents.describe(principal, row[0]) if row else documents.register(task_id)
        yield ReviewProject(store, sink, documents, current)
    finally:
        store.close()
