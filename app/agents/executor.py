"""Constrained, review-first task executor for NOVA's allowlisted skills."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import re
from typing import Any, Callable


MAX_AGENT_GOAL_LENGTH = 1000
MAX_AGENT_STEPS = 6

RISK_LABELS = {
    "read": "READ",
    "write": "WRITE - CONFIRM",
    "pc": "PC - CONFIRM",
}


@dataclass(frozen=True)
class ActionSpec:
    """Definition of one allowlisted action the agent may propose."""

    name: str
    skill: str
    risk: str
    description: str
    validate: Callable[[dict[str, Any]], dict[str, Any]]
    run: Callable[[Any, dict[str, Any]], str]


def _require_empty_args(args: dict[str, Any]) -> dict[str, Any]:
    if args:
        raise ValueError("This action does not accept arguments.")
    return {}


def _require_non_empty_str(args: dict[str, Any], key: str, max_length: int = 500) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Argument '{key}' must be a non-empty string.")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ValueError(f"Argument '{key}' must be {max_length} characters or fewer.")
    return cleaned


def _require_positive_int(args: dict[str, Any], key: str = "id") -> int:
    value = args.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        if isinstance(value, str) and value.strip().isdigit() and int(value.strip()) > 0:
            return int(value.strip())
        raise ValueError(f"Argument '{key}' must be a positive integer.")
    return value


def _validate_optional_query(args: dict[str, Any]) -> dict[str, Any]:
    query = args.get("query", "")
    if query is None:
        query = ""
    if not isinstance(query, str):
        raise ValueError("Argument 'query' must be a string.")
    return {"query": query.strip()}


def _validate_file_query(args: dict[str, Any]) -> dict[str, Any]:
    query = _require_non_empty_str(args, "query", max_length=80)
    if len(query) < 2 or "\x00" in query:
        raise ValueError("File query must be between 2 and 80 characters.")
    return {"query": query}


def _validate_note_create(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": _require_non_empty_str(args, "title", max_length=200),
        "content": _require_non_empty_str(args, "content", max_length=4000),
    }


def _validate_reminder_create(args: dict[str, Any]) -> dict[str, Any]:
    task = _require_non_empty_str(args, "task", max_length=300)
    due_at = _require_non_empty_str(args, "due_at", max_length=32)
    datetime.strptime(due_at, "%Y-%m-%d %H:%M")
    return {"task": task, "due_at": due_at}


def _validate_folder_target(args: dict[str, Any]) -> dict[str, Any]:
    target = _require_non_empty_str(args, "target", max_length=64).lower()
    if target != "project":
        raise ValueError("Only the 'project' folder target is allowlisted.")
    return {"target": "project"}


def _build_action_specs() -> dict[str, ActionSpec]:
    specs = [
        ActionSpec(
            name="time.now",
            skill="time",
            risk="read",
            description="Get the current local time. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("time")),
        ),
        ActionSpec(
            name="date.today",
            skill="date",
            risk="read",
            description="Get today's local date. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("date")),
        ),
        ActionSpec(
            name="calculator.eval",
            skill="calculator",
            risk="read",
            description='Evaluate a math expression. args: {"expression": "18 * (4 + 2)"}',
            validate=lambda a: {"expression": _require_non_empty_str(a, "expression", 200)},
            run=lambda sm, a: str(sm.execute_skill("calculator", a["expression"])),
        ),
        ActionSpec(
            name="system_info.get",
            skill="system_info",
            risk="read",
            description="Read local PC hardware and OS specs. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_info")),
        ),
        ActionSpec(
            name="memory.search",
            skill="memory",
            risk="read",
            description='Search saved local memories. args: {"query": "topic or empty string"}',
            validate=_validate_optional_query,
            run=lambda sm, a: str(sm.execute_skill("memory", "search", a["query"])),
        ),
        ActionSpec(
            name="memory.save",
            skill="memory",
            risk="write",
            description='Save an explicit fact to local memory. args: {"fact": "..."}',
            validate=lambda a: {"fact": _require_non_empty_str(a, "fact", 500)},
            run=lambda sm, a: str(sm.execute_skill("memory", "remember", a["fact"])),
        ),
        ActionSpec(
            name="notes.list",
            skill="notes",
            risk="read",
            description="List saved local notes. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("notes", "list", "")),
        ),
        ActionSpec(
            name="notes.search",
            skill="notes",
            risk="read",
            description='Search saved local notes. args: {"query": "..."}',
            validate=lambda a: {"query": _require_non_empty_str(a, "query", 200)},
            run=lambda sm, a: str(sm.execute_skill("notes", "search", a["query"])),
        ),
        ActionSpec(
            name="notes.read",
            skill="notes",
            risk="read",
            description='Read a saved note by ID. args: {"id": 1}',
            validate=lambda a: {"id": _require_positive_int(a)},
            run=lambda sm, a: str(sm.execute_skill("notes", "read", a["id"])),
        ),
        ActionSpec(
            name="notes.create",
            skill="notes",
            risk="write",
            description='Create a local note. args: {"title": "...", "content": "..."}',
            validate=_validate_note_create,
            run=lambda sm, a: str(sm.execute_skill("notes", "create", (a["title"], a["content"]))),
        ),
        ActionSpec(
            name="reminders.list",
            skill="reminders",
            risk="read",
            description="List pending local reminders. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("reminders", "list", None)),
        ),
        ActionSpec(
            name="reminders.due",
            skill="reminders",
            risk="read",
            description="Check due local reminders. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("reminders", "due", None)),
        ),
        ActionSpec(
            name="reminders.create",
            skill="reminders",
            risk="write",
            description='Create a local reminder. args: {"task": "...", "due_at": "YYYY-MM-DD HH:MM"}',
            validate=_validate_reminder_create,
            run=lambda sm, a: str(sm.execute_skill("reminders", "create", (a["task"], a["due_at"]))),
        ),
        ActionSpec(
            name="reminders.complete",
            skill="reminders",
            risk="write",
            description='Mark a local reminder done by ID. args: {"id": 1}',
            validate=lambda a: {"id": _require_positive_int(a)},
            run=lambda sm, a: str(sm.execute_skill("reminders", "complete", a["id"])),
        ),
        ActionSpec(
            name="file_search.find",
            skill="file_search",
            risk="read",
            description='Search approved folders by filename. args: {"query": "roadmap"}',
            validate=_validate_file_query,
            run=lambda sm, a: str(sm.execute_skill("file_search", a["query"])),
        ),
        ActionSpec(
            name="file_search.read",
            skill="file_search",
            risk="read",
            description='Read a unique .txt/.md/.csv file by name. args: {"query": "notes.md"}',
            validate=_validate_file_query,
            run=lambda sm, a: str(sm.execute_skill("file_search", a["query"], "read")),
        ),
        ActionSpec(
            name="computer.open_app",
            skill="computer",
            risk="pc",
            description='Open an allowlisted app (calculator, notepad, file explorer, vscode). args: {"target": "calculator"}',
            validate=lambda a: {"target": _require_non_empty_str(a, "target", 64).lower()},
            run=lambda sm, a: str(sm.execute_skill("computer", "open_app", a["target"])),
        ),
        ActionSpec(
            name="computer.open_folder",
            skill="computer",
            risk="pc",
            description='Open the NOVA project folder. args: {"target": "project"}',
            validate=_validate_folder_target,
            run=lambda sm, a: str(sm.execute_skill("computer", "open_folder", a["target"])),
        ),
        ActionSpec(
            name="computer.open_project_in_vscode",
            skill="computer",
            risk="pc",
            description="Open the NOVA project in VS Code. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("computer", "open_project_in_vscode", "project")),
        ),
        ActionSpec(
            name="computer.open_website",
            skill="computer",
            risk="pc",
            description='Open a website in the browser. args: {"url": "https://example.com"}',
            validate=lambda a: {"url": _require_non_empty_str(a, "url", 300)},
            run=lambda sm, a: str(sm.execute_skill("computer", "open_website", a["url"])),
        ),
        ActionSpec(
            name="clipboard.read",
            skill="clipboard",
            risk="read",
            description="Read plain text currently on the local clipboard. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("clipboard", "read")),
        ),
        ActionSpec(
            name="clipboard.write",
            skill="clipboard",
            risk="pc",
            description='Copy plain text to the local clipboard. args: {"text": "..."}',
            validate=lambda a: {"text": _require_non_empty_str(a, "text", 4000)},
            run=lambda sm, a: str(sm.execute_skill("clipboard", "write", a["text"])),
        ),
        ActionSpec(
            name="weather.get",
            skill="weather",
            risk="read",
            description='Fetch current weather for a city. args: {"location": "Mumbai"}',
            validate=lambda a: {"location": _require_non_empty_str(a, "location", 120)},
            run=lambda sm, a: str(sm.execute_skill("weather", a["location"])),
        ),
        ActionSpec(
            name="knowledge.search",
            skill="knowledge",
            risk="read",
            description='Search locally indexed knowledge documents. args: {"query": "..."}',
            validate=lambda a: {"query": _require_non_empty_str(a, "query", 200)},
            run=lambda sm, a: str(sm.execute_skill("knowledge", "search", a["query"])),
        ),
        ActionSpec(
            name="file_share.share",
            skill="file_share",
            risk="pc",
            description='Share an approved local file to the phone download queue. args: {"query": "roadmap.pdf"}',
            validate=lambda a: {"query": _require_non_empty_str(a, "query", 300)},
            run=lambda sm, a: str(sm.execute_skill("file_share", "share", a["query"])),
        ),
        ActionSpec(
            name="file_share.list",
            skill="file_share",
            risk="read",
            description="List files currently shared to the phone. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("file_share", "list")),
        ),
        ActionSpec(
            name="projects.list",
            skill="projects",
            risk="read",
            description="List saved and detected projects on the desktop. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("projects", "list")),
        ),
        ActionSpec(
            name="projects.start",
            skill="projects",
            risk="pc",
            description='Open a project in VS Code on the desktop. args: {"name": "Project_Nova_V"}',
            validate=lambda a: {"name": _require_non_empty_str(a, "name", 200)},
            run=lambda sm, a: str(sm.execute_skill("projects", "start", a["name"])),
        ),
        ActionSpec(
            name="file_edit.create",
            skill="file_editor",
            risk="write",
            description='Create a new text/code file in an approved folder. args: {"path": "notes.md", "content": "..."}',
            validate=lambda a: {
                "path": _require_non_empty_str(a, "path", 300),
                "content": _require_non_empty_str(a, "content", 200_000),
            },
            run=lambda sm, a: str(sm.execute_skill("file_editor", "direct_create", (a["path"], a["content"]))),
        ),
        ActionSpec(
            name="file_edit.append",
            skill="file_editor",
            risk="write",
            description='Append text to an existing approved file (saves .bak backup). args: {"path": "notes.md", "content": "..."}',
            validate=lambda a: {
                "path": _require_non_empty_str(a, "path", 300),
                "content": _require_non_empty_str(a, "content", 200_000),
            },
            run=lambda sm, a: str(sm.execute_skill("file_editor", "direct_append", (a["path"], a["content"]))),
        ),
        ActionSpec(
            name="file_edit.replace",
            skill="file_editor",
            risk="write",
            description='Replace one exact snippet in an approved file (saves .bak backup). args: {"path": "notes.md", "old": "...", "new": "..."}',
            validate=lambda a: {
                "path": _require_non_empty_str(a, "path", 300),
                "old": _require_non_empty_str(a, "old", 50_000),
                "new": str(a.get("new", "")) if isinstance(a.get("new"), str) else _require_non_empty_str(a, "new", 50_000),
            },
            run=lambda sm, a: str(
                sm.execute_skill("file_editor", "direct_replace", (a["path"], a["old"], a["new"]))
            ),
        ),
        ActionSpec(
            name="system_control.volume_up",
            skill="system_control",
            risk="pc",
            description="Turn the PC volume up. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_control", "volume_up")),
        ),
        ActionSpec(
            name="system_control.volume_down",
            skill="system_control",
            risk="pc",
            description="Turn the PC volume down. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_control", "volume_down")),
        ),
        ActionSpec(
            name="system_control.volume_mute",
            skill="system_control",
            risk="pc",
            description="Mute or unmute the PC audio. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_control", "volume_mute")),
        ),
        ActionSpec(
            name="system_control.media_play_pause",
            skill="system_control",
            risk="pc",
            description="Play or pause active media on the PC. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_control", "media_play_pause")),
        ),
        ActionSpec(
            name="system_control.screenshot",
            skill="system_control",
            risk="pc",
            description="Capture a screenshot of the PC screen. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_control", "screenshot")),
        ),
        ActionSpec(
            name="system_control.screenshot_share",
            skill="system_control",
            risk="pc",
            description="Capture a screenshot and share it to the phone download queue. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_control", "screenshot_share")),
        ),
        ActionSpec(
            name="vision.analyze",
            skill="vision",
            risk="read",
            description='Analyze an approved image file. args: {"path": "Downloads/NOVA_Screenshots/shot.png", "prompt": "What error is shown?"}',
            validate=lambda a: {
                "path": _require_non_empty_str(a, "path", 300),
                "prompt": _require_non_empty_str(a, "prompt", 400),
            },
            run=lambda sm, a: str(sm.execute_skill("vision", "analyze_path", (a["path"], a["prompt"]))),
        ),
        ActionSpec(
            name="coding.inspect",
            skill="coding",
            risk="read",
            description='Inspect a workspace project structure and git status. args: {"project": ""}',
            validate=lambda a: {"project": str(a.get("project", "")).strip()[:120]},
            run=lambda sm, a: str(sm.execute_skill("coding", "inspect", a["project"])),
        ),
        ActionSpec(
            name="coding.test",
            skill="coding",
            risk="pc",
            description='Run the detected test suite for a workspace project. args: {"project": ""}',
            validate=lambda a: {"project": str(a.get("project", "")).strip()[:120]},
            run=lambda sm, a: str(sm.execute_skill("coding", "test", a["project"])),
        ),
        ActionSpec(
            name="coding.diagnose",
            skill="coding",
            risk="read",
            description='Run tests and inspect failing file excerpts in a project. args: {"project": ""}',
            validate=lambda a: {"project": str(a.get("project", "")).strip()[:120]},
            run=lambda sm, a: str(sm.execute_skill("coding", "diagnose", a["project"])),
        ),
        ActionSpec(
            name="web.read",
            skill="web_reader",
            risk="read",
            description='Fetch readable text from a public https:// or http:// webpage. args: {"url": "https://example.com"}',
            validate=lambda a: {"url": _require_non_empty_str(a, "url", 2048)},
            run=lambda sm, a: str(sm.execute_skill("web_reader", "read", a["url"])),
        ),
        ActionSpec(
            name="web.verify",
            skill="web_reader",
            risk="read",
            description='Read and compare 1 to 3 public URLs to verify facts. args: {"urls": "https://a.example https://b.example"}',
            validate=lambda a: {"urls": _require_non_empty_str(a, "urls", 4096)},
            run=lambda sm, a: str(sm.execute_skill("web_reader", "verify", a["urls"])),
        ),
        ActionSpec(
            name="email.inbox",
            skill="email",
            risk="read",
            description='Read recent or unread emails from Gmail. args: {"mode": "unread"|"inbox", "query": ""}',
            validate=lambda a: {
                "mode": str(a.get("mode", "unread")).strip().lower() or "unread",
                "query": str(a.get("query", "")).strip()[:200],
            },
            run=lambda sm, a: str(
                sm.execute_skill(
                    "email",
                    "search" if a["query"] else ("inbox" if a["mode"] == "inbox" else "unread"),
                    a["query"] or None,
                )
            ),
        ),
        ActionSpec(
            name="email.send",
            skill="email",
            risk="pc",
            description='Send an email via Gmail (confirmation required). args: {"to": "user@example.com", "subject": "...", "body": "..."}',
            validate=lambda a: {
                "to": _require_non_empty_str(a, "to", 254),
                "subject": _require_non_empty_str(a, "subject", 240),
                "body": _require_non_empty_str(a, "body", 4000),
            },
            run=lambda sm, a: str(
                sm.execute_skill(
                    "email",
                    "send_approved",
                    (a["to"], a["subject"], a["body"]),
                )
            ),
        ),
        ActionSpec(
            name="calendar.today",
            skill="calendar",
            risk="read",
            description='Check today\'s or upcoming calendar schedule. args: {"mode": "today"|"upcoming"|"free"}',
            validate=lambda a: {
                "mode": str(a.get("mode", "today")).strip().lower()
                if str(a.get("mode", "today")).strip().lower() in {"today", "upcoming", "free"}
                else "today"
            },
            run=lambda sm, a: str(sm.execute_skill("calendar", a["mode"], None)),
        ),
        ActionSpec(
            name="calendar.create",
            skill="calendar",
            risk="write",
            description='Create a local calendar event. args: {"spec": "Team Sync | 2026-12-05 15:00 | 30m"}',
            validate=lambda a: {"spec": _require_non_empty_str(a, "spec", 300)},
            run=lambda sm, a: str(sm.execute_skill("calendar", "create", a["spec"])),
        ),
        ActionSpec(
            name="briefing.daily",
            skill="briefing",
            risk="read",
            description="Generate NOVA's daily Jarvis morning briefing (weather, schedule, inbox, reminders). args: {}",
            validate=lambda a: {},
            run=lambda sm, a: str(sm.execute_skill("briefing", "daily", None)),
        ),
        ActionSpec(
            name="system_info.battery",
            skill="system_info",
            risk="read",
            description="Check PC battery level and charging status. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_info", "battery")),
        ),
        ActionSpec(
            name="system_info.windows",
            skill="system_info",
            risk="read",
            description="Inspect active and open Windows applications. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_info", "windows")),
        ),
        ActionSpec(
            name="system_info.network",
            skill="system_info",
            risk="read",
            description="Check current Wi-Fi network connection status. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_info", "network")),
        ),
        ActionSpec(
            name="system_control.brightness",
            skill="system_control",
            risk="pc",
            description='Set screen brightness (5-100). args: {"level": 70}',
            validate=lambda a: {"level": max(5, min(int(a.get("level", 70)), 100))},
            run=lambda sm, a: str(sm.execute_skill("system_control", "brightness_set", a["level"])),
        ),
        ActionSpec(
            name="system_control.focus_window",
            skill="system_control",
            risk="pc",
            description='Focus an open desktop window by title substring. args: {"title": "Visual Studio Code"}',
            validate=lambda a: {"title": _require_non_empty_str(a, "title", 120)},
            run=lambda sm, a: str(sm.execute_skill("system_control", "focus_window", a["title"])),
        ),
        ActionSpec(
            name="system_control.minimize_all",
            skill="system_control",
            risk="pc",
            description="Minimize all open desktop windows to show the desktop. args: {}",
            validate=_require_empty_args,
            run=lambda sm, _a: str(sm.execute_skill("system_control", "minimize_all")),
        ),
        ActionSpec(
            name="system_control.settings",
            skill="system_control",
            risk="pc",
            description='Open a Windows Settings page (wifi, bluetooth, display, sound, power). args: {"page": "wifi"}',
            validate=lambda a: {"page": _require_non_empty_str(a, "page", 32).lower()},
            run=lambda sm, a: str(sm.execute_skill("system_control", "open_settings", a["page"])),
        ),
    ]
    return {spec.name: spec for spec in specs}


ACTION_SPECS: dict[str, ActionSpec] = _build_action_specs()


def _build_executor_prompt() -> str:
    catalog = "\n".join(
        f"- {spec.name} [{RISK_LABELS[spec.risk]}]: {spec.description}"
        for spec in ACTION_SPECS.values()
    )
    return (
        "You are NOVA's constrained task planner. Convert the user's goal into a JSON object "
        f"with 1 to {MAX_AGENT_STEPS} safe steps using ONLY the allowlisted actions below.\n"
        "Return ONLY valid JSON with no markdown or extra commentary in this exact schema:\n"
        '{"steps": [{"action": "<action_name>", "args": {<args>}, "reason": "<short reason>"}]}\n'
        "Rules:\n"
        "- Use ONLY actions from the list below; never invent actions or shell commands.\n"
        "- Never propose deleting notes, reminders, memories, or files.\n"
        "- Do not claim any step has been executed.\n"
        f"- Current local time reference: {datetime.now().strftime('%Y-%m-%d %H:%M')}.\n\n"
        "Allowlisted actions:\n"
        f"{catalog}"
    )


@dataclass
class AgentStep:
    """One proposed, validated action inside an AgentPlan."""

    index: int
    action: str
    args: dict[str, Any]
    reason: str
    risk: str
    status: str = "pending"  # pending | done | skipped | failed
    output: str = ""


@dataclass
class AgentPlan:
    """A staged multi-step plan waiting for user review and confirmation."""

    goal: str
    steps: list[AgentStep] = field(default_factory=list)

    def next_pending(self) -> AgentStep | None:
        for step in self.steps:
            if step.status == "pending":
                return step
        return None

    def is_finished(self) -> bool:
        return self.next_pending() is None


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Planner response must be a JSON object.")
    return parsed


class TaskExecutor:
    """Stage, review, confirm, and execute bounded skill plans."""

    def __init__(self):
        self.active_plan: AgentPlan | None = None

    def propose(self, goal: str, generate: Callable[[list[dict[str, str]], str], str], skill_manager) -> str:
        """Ask the local model for an allowlisted action plan and stage it for review."""
        if not isinstance(goal, str) or not goal.strip():
            return (
                "Add a goal, for example: `/agent check due reminders and list my notes`.\n"
                "Use `/agent status`, `/approve`, `/approve step`, `/skip`, or `/cancel` to manage an active plan."
            )
        goal = goal.strip()
        if len(goal) > MAX_AGENT_GOAL_LENGTH:
            return f"Keep the agent goal under {MAX_AGENT_GOAL_LENGTH} characters."

        if self.active_plan is not None and not self.active_plan.is_finished():
            return (
                f"You already have a staged plan for: {self.active_plan.goal}\n"
                "Use `/agent status`, `/approve`, `/approve step`, `/skip`, or `/cancel` first."
            )

        raw_reply = generate(
            [{"role": "user", "content": f"Create a constrained action plan for:\n{goal}"}],
            _build_executor_prompt(),
        )
        if raw_reply.startswith(("AI provider failed.", "Both AI providers failed.")):
            return raw_reply

        try:
            payload = _extract_json_object(raw_reply)
            steps = self._parse_steps(payload, skill_manager)
        except (json.JSONDecodeError, ValueError) as error:
            return (
                f"I couldn't stage an executable plan for that goal ({error}). "
                "Try rephrasing with supported skills, or use `/plan <goal>` for a freeform review plan."
            )

        self.active_plan = AgentPlan(goal=goal, steps=steps)
        return self._format_plan_review(self.active_plan)

    @staticmethod
    def _parse_steps(payload: dict[str, Any], skill_manager) -> list[AgentStep]:
        raw_steps = payload.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise ValueError("no steps were returned")
        if len(raw_steps) > MAX_AGENT_STEPS:
            raise ValueError(f"plans are capped at {MAX_AGENT_STEPS} steps")

        registered = set(skill_manager.list_skills())
        parsed_steps: list[AgentStep] = []
        for idx, entry in enumerate(raw_steps, start=1):
            if not isinstance(entry, dict):
                raise ValueError(f"step {idx} is malformed")
            action_name = entry.get("action")
            if not isinstance(action_name, str) or action_name not in ACTION_SPECS:
                raise ValueError(f"action '{action_name}' is not allowlisted")
            spec = ACTION_SPECS[action_name]
            if spec.skill not in registered:
                raise ValueError(f"required skill '{spec.skill}' is not registered")

            raw_args = entry.get("args") or {}
            if not isinstance(raw_args, dict):
                raise ValueError(f"step {idx} args must be an object")
            validated_args = spec.validate(raw_args)

            reason = entry.get("reason")
            reason_text = (
                reason.strip()
                if isinstance(reason, str) and reason.strip()
                else spec.description.split(".", 1)[0]
            )
            parsed_steps.append(
                AgentStep(
                    index=idx,
                    action=spec.name,
                    args=validated_args,
                    reason=reason_text,
                    risk=spec.risk,
                )
            )
        return parsed_steps

    def status(self) -> str:
        """Describe the currently staged or most recent plan."""
        if self.active_plan is None:
            return "No agent plan is active. Use `/agent <goal>` to propose one."
        return self._format_plan_status(self.active_plan)

    def cancel(self) -> str:
        """Discard the active plan without executing any further steps."""
        if self.active_plan is None:
            return "There is no active agent plan to cancel."
        goal = self.active_plan.goal
        self.active_plan = None
        return f"Cancelled the agent plan for: {goal}"

    def skip_next(self) -> str:
        """Skip the next pending step in the active plan."""
        if self.active_plan is None:
            return "No agent plan is active. Use `/agent <goal>` to propose one."
        step = self.active_plan.next_pending()
        if step is None:
            return "All steps in the active plan are already finished. Start a new one with `/agent <goal>`."
        step.status = "skipped"
        step.output = "Skipped by user."
        lines = [f"Skipped step {step.index}: {step.reason} ({step.action})."]
        nxt = self.active_plan.next_pending()
        if nxt is not None:
            lines.append(f"Next pending step {nxt.index}: {nxt.reason} ({nxt.action}).")
            lines.append("Use `/approve`, `/approve step`, `/skip`, or `/cancel`.")
        else:
            lines.append("Plan finished.")
        return "\n".join(lines)

    def approve_next(self, skill_manager) -> str:
        """Execute only the next pending step in the active plan."""
        if self.active_plan is None:
            return "No agent plan is active. Use `/agent <goal>` to propose one."
        step = self.active_plan.next_pending()
        if step is None:
            return "All steps in the active plan are already finished. Start a new one with `/agent <goal>`."

        ok = self._execute_step(step, skill_manager)
        lines = [self._format_step_outcome(step)]
        nxt = self.active_plan.next_pending()
        if not ok:
            lines.append("Stopped because this step failed. Use `/skip`, `/approve step`, or `/cancel`.")
        elif nxt is not None:
            lines.append(f"Next pending step {nxt.index}: [{RISK_LABELS[nxt.risk]}] {nxt.reason}")
            lines.append("Reply with `/approve` (run remaining), `/approve step`, `/skip`, or `/cancel`.")
        else:
            lines.append("All plan steps complete.")
        return "\n".join(lines)

    def approve_all(self, skill_manager) -> str:
        """Execute all remaining pending steps in order, halting on first failure."""
        if self.active_plan is None:
            return "No agent plan is active. Use `/agent <goal>` to propose one."
        if self.active_plan.is_finished():
            return "All steps in the active plan are already finished. Start a new one with `/agent <goal>`."

        executed: list[str] = []
        failed = False
        while (step := self.active_plan.next_pending()) is not None:
            ok = self._execute_step(step, skill_manager)
            executed.append(self._format_step_outcome(step))
            if not ok:
                failed = True
                break

        if failed:
            executed.append("Execution paused after a failed step. Use `/agent status`, `/skip`, or `/cancel`.")
        else:
            executed.append("Plan execution complete.")
        return "\n\n".join(executed)

    @staticmethod
    def _execute_step(step: AgentStep, skill_manager) -> bool:
        spec = ACTION_SPECS[step.action]
        try:
            result = spec.run(skill_manager, step.args)
        except (TypeError, ValueError, KeyError, OSError, RuntimeError) as error:
            step.status = "failed"
            step.output = str(error)
            return False
        step.status = "done"
        step.output = result
        return True

    @staticmethod
    def _format_args(args: dict[str, Any]) -> str:
        if not args:
            return ""
        return " " + json.dumps(args, ensure_ascii=False)

    def _format_plan_review(self, plan: AgentPlan) -> str:
        lines = [
            f"Staged plan (nothing executed yet) for: {plan.goal}",
            "",
        ]
        for step in plan.steps:
            badge = RISK_LABELS[step.risk]
            args_text = self._format_args(step.args)
            lines.append(f"{step.index}. [{badge}] {step.reason} -> `{step.action}{args_text}`")
        lines.extend(
            [
                "",
                "Review carefully before running:",
                "- `/approve` to run all steps",
                "- `/approve step` (or `/step`) to run one step at a time",
                "- `/skip` to skip the next step",
                "- `/cancel` to discard this plan",
            ]
        )
        return "\n".join(lines)

    def _format_plan_status(self, plan: AgentPlan) -> str:
        lines = [f"Agent plan for: {plan.goal}"]
        for step in plan.steps:
            args_text = self._format_args(step.args)
            lines.append(
                f"{step.index}. [{step.status.upper()}] [{RISK_LABELS[step.risk]}] "
                f"{step.reason} -> `{step.action}{args_text}`"
            )
        if plan.is_finished():
            lines.append("Status: finished. Use `/agent <goal>` to start a new plan.")
        else:
            lines.append("Use `/approve`, `/approve step`, `/skip`, or `/cancel`.")
        return "\n".join(lines)

    @staticmethod
    def _format_step_outcome(step: AgentStep) -> str:
        header = f"Step {step.index} [{step.status.upper()}] ({step.action}):"
        return f"{header}\n{step.output}"
