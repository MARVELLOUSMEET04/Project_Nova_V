"""Explicit note actions for NOVA's local notes store."""

from app.notes.note_store import NoteStore


class NotesSkill:
    """Expose local note creation, listing, searching, reading, and deletion."""

    def __init__(self, store: NoteStore | None = None):
        self.store = store

    def _get_store(self) -> NoteStore:
        if self.store is None:
            self.store = NoteStore()
        return self.store

    def execute(self, action: str, value=None) -> str:
        store = self._get_store()
        if action == "create":
            title, content = value
            note_id = store.create(title, content)
            return f"Saved note {note_id}: {title.strip()}"

        if action in {"list", "search"}:
            query = str(value or "") if action == "search" else ""
            results = store.search(query)
            if not results:
                return "I couldn't find any matching notes."
            lines = ["Your notes:"]
            lines.extend(f"[{note['id']}] {note['title']}" for note in results)
            return "\n".join(lines)

        if action == "read":
            note = store.get(int(value))
            if note is None:
                return f"I couldn't find note {value}."
            return f"Note {note['id']}: {note['title']}\n\n{note['content']}"

        if action == "delete":
            note_id = int(value)
            if store.delete(note_id):
                return f"Deleted note {note_id}."
            return f"I couldn't find note {note_id}."

        return "Note action not recognized."
