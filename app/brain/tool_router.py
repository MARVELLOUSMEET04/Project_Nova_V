"""Structured multi-tool routing engine for NOVA (Ollama native tools + Gemini JSON fallback)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable


MAX_TOOL_ROUNDS = 2
MAX_TOOL_CALLS_PER_ROUND = 4

READ_ONLY_TOOLS = {
    "get_time",
    "get_date",
    "get_weather",
    "get_system_info",
    "list_notes",
    "list_reminders",
    "get_calendar",
    "search_emails",
    "get_morning_briefing",
    "read_clipboard",
    "search_knowledge",
    "find_files",
}

_TOOL_TRIGGER_RE = re.compile(
    r"\b(?:battery|charging|power|wi-?fi|network|brightness|dim|window|windows|desktop|"
    r"calendar|schedule|meeting|meetings|event|events|email|emails|inbox|gmail|"
    r"briefing|weather|temperature|reminder|reminders|note|notes|clipboard|"
    r"file|files|folder|docs|knowledge|time|date|screenshot|volume|bluetooth)\b",
    re.IGNORECASE,
)

OLLAMA_TOOL_DEFS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_time",
            "description": "Get the current local time.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_date",
            "description": "Get today's local calendar date.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Fetch current weather conditions for a city.",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "description": "City name, e.g. Mumbai"}},
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_system_info",
            "description": "Read local Windows PC telemetry: summary (CPU/RAM/disk/battery), battery, windows (open apps), or network (Wi-Fi).",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["summary", "battery", "windows", "network"],
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_notes",
            "description": "List saved local notes.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_reminders",
            "description": "Check pending or due local reminders.",
            "parameters": {
                "type": "object",
                "properties": {"scope": {"type": "string", "enum": ["list", "due"]}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_calendar",
            "description": "Check today's schedule, next 7 days upcoming events, or free windows today.",
            "parameters": {
                "type": "object",
                "properties": {"mode": {"type": "string", "enum": ["today", "upcoming", "free"]}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_emails",
            "description": "Read unread emails, recent inbox messages, or search Gmail messages.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["unread", "inbox", "search"]},
                    "query": {"type": "string", "description": "Optional search term when mode is search"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_morning_briefing",
            "description": "Assemble NOVA's full daily Jarvis briefing (weather, schedule, reminders, inbox).",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "description": "Optional city for weather"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_clipboard",
            "description": "Read plain text currently in the Windows clipboard.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search indexed local documents and knowledge base excerpts.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_files",
            "description": "Search approved desktop/documents/downloads folders for files by keyword.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stage_action",
            "description": (
                "Stage any state-changing action (creating notes/reminders/calendar events, sending emails, "
                "opening apps, changing brightness/volume, locking screen) for explicit user /approve confirmation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "Allowlisted TaskExecutor action name, e.g. notes.create or email.send"},
                    "args": {"type": "object"},
                    "reason": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
]


TOOL_PROMPT_INSTRUCTIONS = """You may invoke NOVA's local tools when helpful to gather real data before answering.
Read-only tools execute immediately:
- get_time(), get_date(), get_weather(city), get_system_info(scope="summary"|"battery"|"windows"|"network")
- list_notes(), list_reminders(scope="list"|"due"), get_calendar(mode="today"|"upcoming"|"free")
- search_emails(mode="unread"|"inbox"|"search", query=""), get_morning_briefing(city="")
- read_clipboard(), search_knowledge(query), find_files(query)
For any side effect or mutation (e.g. notes.create({"title","content"}), reminders.create({"task","due_at"}), calendar.create({"spec"}), email.send({"to","subject","body"}), system_control.brightness({"level"}), computer.open_app({"target"})), NEVER claim you already executed it—call stage_action(action, args, reason) so NOVA stages it for user confirmation (/approve).
If calling tools via JSON text instead of native function calls, respond ONLY with JSON:
{"tool_calls": [{"name": "<tool_name>", "arguments": {<args>}}]}
Otherwise respond normally with the clear, concise final answer using only verified tool outputs."""


@dataclass
class ToolCallSpec:
    name: str
    arguments: dict[str, Any]
    call_id: str = ""


def should_enable_tools(message: str) -> bool:
    """Only engage tool calling for prompts that touch local workspace, OS telemetry, or tools."""
    text = (message or "").strip()
    if not text:
        return False
    lowered = text.lower()
    if lowered.startswith("/tools "):
        return True
    matches = _TOOL_TRIGGER_RE.findall(text)
    if not matches:
        return False
    # Single factual programming questions like "how does python datetime.date work" stay on fast path
    # unless multiple tool signals or first-person OS/workspace wording appears.
    personal_or_action = bool(
        re.search(
            r"\b(?:my|today|check|show|list|what(?:'s| is)|read|find|open|set|turn|dim|focus|switch|"
            r"save|create|send|schedule|am i|do i|are there|how much)\b",
            lowered,
        )
    )
    return personal_or_action or len(matches) >= 2


def extract_tool_calls(response: Any) -> tuple[list[ToolCallSpec], str]:
    """Extract tool calls from either Ollama native message.tool_calls or JSON text fallback."""
    calls: list[ToolCallSpec] = []
    text = ""
    raw_calls: list[Any] = []
    if isinstance(response, str):
        text = response
    elif isinstance(response, dict):
        msg = response.get("message") or {}
        if isinstance(msg, dict):
            text = str(msg.get("content") or "")
            raw_calls = msg.get("tool_calls") or []
        else:
            text = str(getattr(msg, "content", "") or "")
            raw_calls = getattr(msg, "tool_calls", None) or []
    else:
        msg = getattr(response, "message", None)
        text = str(getattr(msg, "content", "") or "") if msg is not None else str(response or "")
        raw_calls = getattr(msg, "tool_calls", None) or [] if msg is not None else []

    for item in raw_calls[:MAX_TOOL_CALLS_PER_ROUND]:
        fn = item.get("function") if isinstance(item, dict) else getattr(item, "function", None)
        if fn is None:
            continue
        name = fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", "")
        args = fn.get("arguments") if isinstance(fn, dict) else getattr(fn, "arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if name:
            calls.append(ToolCallSpec(name=str(name), arguments=args if isinstance(args, dict) else {}))

    if calls:
        return calls, text

    cleaned = text.strip()
    if cleaned:
        fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL | re.IGNORECASE)
        candidate = fenced.group(1).strip() if fenced else cleaned
        if candidate.startswith("{") and "tool_calls" in candidate:
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict) and isinstance(parsed.get("tool_calls"), list):
                    for entry in parsed["tool_calls"][:MAX_TOOL_CALLS_PER_ROUND]:
                        if isinstance(entry, dict) and entry.get("name"):
                            args = entry.get("arguments") or {}
                            calls.append(
                                ToolCallSpec(
                                    name=str(entry["name"]),
                                    arguments=args if isinstance(args, dict) else {},
                                )
                            )
            except ValueError:
                pass
    return calls, text


def execute_tool_call(
    call: ToolCallSpec,
    skill_manager,
    executor=None,
) -> str:
    """Run one validated read-only tool or stage an allowlisted write action safely."""
    name = call.name.strip()
    args = call.arguments or {}

    try:
        if name == "get_time":
            return str(skill_manager.execute_skill("time"))
        if name == "get_date":
            return str(skill_manager.execute_skill("date"))
        if name == "get_weather":
            city = str(args.get("city") or "").strip()
            if not city:
                return "Specify a city name to check the weather."
            return str(skill_manager.execute_skill("weather", city))
        if name == "get_system_info":
            scope = str(args.get("scope") or "summary").strip().lower()
            if scope not in {"summary", "battery", "windows", "network"}:
                scope = "summary"
            return str(skill_manager.execute_skill("system_info", scope))
        if name == "list_notes":
            return str(skill_manager.execute_skill("notes", "list"))
        if name == "list_reminders":
            scope = "due" if str(args.get("scope") or "").strip().lower() == "due" else "list"
            return str(skill_manager.execute_skill("reminders", scope))
        if name == "get_calendar":
            mode = str(args.get("mode") or "today").strip().lower()
            if mode not in {"today", "upcoming", "free"}:
                mode = "today"
            return str(skill_manager.execute_skill("calendar", mode))
        if name == "search_emails":
            mode = str(args.get("mode") or "unread").strip().lower()
            query = str(args.get("query") or "").strip()
            if query:
                return str(skill_manager.execute_skill("email", "search", query))
            return str(skill_manager.execute_skill("email", "inbox" if mode == "inbox" else "unread"))
        if name == "get_morning_briefing":
            city = str(args.get("city") or "").strip() or None
            return str(skill_manager.execute_skill("briefing", "daily", city))
        if name == "read_clipboard":
            return str(skill_manager.execute_skill("clipboard", "read"))
        if name == "search_knowledge":
            query = str(args.get("query") or "").strip()
            if not query:
                return "Provide a knowledge base query."
            return str(skill_manager.execute_skill("knowledge", "search", query))
        if name == "find_files":
            query = str(args.get("query") or "").strip()
            if not query:
                return "Provide a file search query."
            return str(skill_manager.execute_skill("file_search", query))
        if name == "stage_action":
            if executor is None:
                return "TaskExecutor is unavailable; ask user to run explicit command."
            from app.agents.executor import AgentPlan

            action_name = str(args.get("action") or "").strip()
            action_args = args.get("args") if isinstance(args.get("args"), dict) else {}
            reason = str(args.get("reason") or f"Proposed by assistant: {action_name}").strip()
            payload = {"steps": [{"action": action_name, "args": action_args, "reason": reason}]}
            steps = executor._parse_steps(payload, skill_manager)
            executor.active_plan = AgentPlan(goal=reason, steps=steps)
            return "Staged for confirmation:\n" + executor._format_plan_review(executor.active_plan)
    except Exception as error:
        return f"Tool '{name}' reported: {error}"

    return f"Unknown or disallowed tool '{name}'."
