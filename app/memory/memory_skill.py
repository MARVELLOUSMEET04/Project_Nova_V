from app.memory.long_term import LongTermMemory


class MemorySkill:
    """Handle explicit save, search, and forget requests for local memories."""

    def __init__(self, memory: LongTermMemory | None = None):
        self.memory = memory

    def _get_memory(self) -> LongTermMemory:
        if self.memory is None:
            self.memory = LongTermMemory()
        return self.memory

    def execute(self, action: str, value: str | int | None = None) -> str:
        memory = self._get_memory()
        if action == "remember":
            memory_id = memory.remember(str(value or ""))
            return f"I'll remember that. (Memory {memory_id})"

        if action == "search":
            query_text = str(value or "").strip()
            results = memory.search(query_text)
            if not results and query_text:
                results = memory.recall_relevant(query_text, limit=8)
            if not results:
                return "I don't have any matching saved memories."
            lines = ["Saved memories:"]
            lines.extend(f"[{item['id']}] {item['content']}" for item in results)
            return "\n".join(lines)

        if action == "forget":
            try:
                memory_id = int(value)
            except (TypeError, ValueError):
                return "Use 'forget memory <id>' with an ID from the saved memories list."
            if memory.forget(memory_id):
                return f"I forgot memory {memory_id}."
            return f"I couldn't find memory {memory_id}."

        return "Memory action not recognized."
