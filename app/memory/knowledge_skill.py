"""Explicit knowledge-base indexing and retrieval skill for NOVA."""

from __future__ import annotations

from app.memory.knowledge_base import KnowledgeBase


class KnowledgeSkill:
    """Expose local document indexing, source listing, search, and clear commands."""

    def __init__(self, knowledge_base: KnowledgeBase | None = None):
        self.knowledge_base = knowledge_base

    def _get_kb(self) -> KnowledgeBase:
        if self.knowledge_base is None:
            self.knowledge_base = KnowledgeBase()
        return self.knowledge_base

    def execute(self, action: str, value: str | None = None) -> str:
        kb = self._get_kb()
        if action == "index":
            files_count, chunks_count = kb.index_path(str(value or ""))
            if files_count == 0:
                return "No indexable documents were found at that location."
            return f"Indexed {files_count} file(s) into {chunks_count} searchable chunk(s)."

        if action == "list":
            sources = kb.list_sources()
            if not sources:
                return "Your local knowledge base is empty. Index files with `/kb index project` or `/kb index <path>`."
            lines = [f"Indexed knowledge sources ({len(sources)}):"]
            lines.extend(
                f"- {item['source']} ({item['chunk_count']} chunk(s))"
                for item in sources
            )
            return "\n".join(lines)

        if action == "search":
            query = str(value or "").strip()
            if not query:
                raise ValueError("Provide a search query, for example: `/kb search reminders`.")
            hits = kb.search(query)
            if not hits:
                return f"I couldn't find any indexed excerpts matching '{query}'."
            lines = [f"Top knowledge matches for '{query}':"]
            for idx, hit in enumerate(hits, start=1):
                excerpt = " ".join(str(hit["content"]).split())
                if len(excerpt) > 220:
                    excerpt = excerpt[:217] + "..."
                lines.append(f"[{idx}] {hit['source']} — {excerpt}")
            return "\n".join(lines)

        if action == "retrieve":
            query = str(value or "").strip()
            if not query:
                raise ValueError("Provide a question after `/ask`.")
            hits = kb.search(query, limit=4)
            if not hits:
                return ""
            blocks = []
            for idx, hit in enumerate(hits, start=1):
                blocks.append(f"[{idx}] Source: {hit['source']}\n{hit['content']}")
            return "\n\n".join(blocks)

        if action == "clear":
            removed = kb.clear()
            return f"Cleared {removed} chunk(s) from the local knowledge base."

        raise ValueError("Knowledge action not recognized.")
