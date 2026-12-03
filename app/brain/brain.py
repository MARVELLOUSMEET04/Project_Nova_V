from collections.abc import Iterator
import os
import queue
import threading
from typing import Any

from ollama import RequestError, ResponseError, chat
import re

from app.brain.prompts import SYSTEM_PROMPT
from app.brain.tool_router import (
    MAX_TOOL_ROUNDS,
    OLLAMA_TOOL_DEFS,
    TOOL_PROMPT_INSTRUCTIONS,
    execute_tool_call,
    extract_tool_calls,
    should_enable_tools,
)
from app.agents.executor import TaskExecutor
from app.agents.planner import PlannerAgent
from app.api.file_share import FileShareManager
from app.brain.providers import GeminiProvider, GeminiProviderError
from app.controllers.pc_controller import PcController
from app.skills.briefing_skill import BriefingSkill
from app.skills.calendar_skill import CalendarSkill
from app.skills.clipboard_skill import ClipboardSkill
from app.skills.coding_skill import CodingSkill
from app.skills.computer_skill import ComputerSkill
from app.skills.calculator_skill import CalculatorSkill
from app.skills.date_skill import DateSkill
from app.skills.email_skill import EmailSkill
from app.skills.file_editor_skill import FileEditorSkill
from app.skills.file_search_skill import FileSearchSkill
from app.skills.file_share_skill import FileShareSkill
from app.skills.google_workspace import GoogleWorkspaceAuth
from app.skills.project_skill import ProjectSkill
from app.skills.skill_manager import SkillManager
from app.skills.system_control_skill import SystemControlSkill
from app.skills.system_info_skill import SystemInfoSkill
from app.skills.time_skill import TimeSkill
from app.skills.vision_skill import VisionSkill
from app.skills.weather_skill import WeatherSkill
from app.skills.web_reader_skill import WebReaderSkill, extract_urls_from_text
from app.memory.conversation_store import ConversationStore
from app.memory.knowledge_base import KnowledgeBase
from app.memory.knowledge_skill import KnowledgeSkill
from app.memory.long_term import LongTermMemory
from app.memory.memory_skill import MemorySkill
from app.notes.notes_skill import NotesSkill
from app.notes.reminders_skill import RemindersSkill
from app.utils.config import OLLAMA_TRANSPORT_ERRORS, load_local_environment


RAG_PROMPT = """You are NOVA answering a question from the user's locally indexed documents.
Use ONLY the retrieved excerpts provided below. Cite supporting excerpts inline as [1], [2], etc.,
and mention the source path or name. If the excerpts do not contain the answer, say so clearly
without guessing or inventing facts."""

WEB_READER_PROMPT = """You are NOVA summarizing or answering questions from a fetched public webpage.
Use ONLY the webpage content provided below, mention the page title/URL, and state clearly if something is missing."""

WEB_VERIFY_PROMPT = """You are NOVA verifying information across multiple fetched public webpages.
Compare ONLY the source excerpts provided below, cite sources inline as [1], [2], [3],
and note any agreement, contradiction, or gaps clearly without guessing."""


class Brain:
    """
    NOVA's Brain.

    Responsible for communicating with the local AI model.
    """

    def __init__(
        self,
        model: str | None = None,
        skill_manager: SkillManager | None = None,
        memory_store: LongTermMemory | None = None,
        primary_provider: str | None = None,
        fallback_provider: str | None = None,
        gemini_provider=None,
        pc_controller: PcController | None = None,
        planner: PlannerAgent | None = None,
        executor: TaskExecutor | None = None,
        knowledge_base: KnowledgeBase | None = None,
        conversation_store: ConversationStore | None = None,
        file_share_manager: FileShareManager | None = None,
        project_store_path=None,
        calendar_db_path=None,
        google_data_dir=None,
    ):
        """
        Initialize the Brain with the AI model to use.
        """
        load_local_environment()
        self.model = model or os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
        self.primary_provider = (
            primary_provider or os.getenv("NOVA_PRIMARY_PROVIDER", "ollama")
        ).strip().lower()
        configured_fallback = (
            fallback_provider
            if fallback_provider is not None
            else os.getenv("NOVA_FALLBACK_PROVIDER")
        )
        self.fallback_provider = (
            configured_fallback.strip().lower()
            if configured_fallback
            else ("gemini" if self.primary_provider == "ollama" else "ollama")
        )
        if self.primary_provider not in {"ollama", "gemini"}:
            raise ValueError("NOVA_PRIMARY_PROVIDER must be 'ollama' or 'gemini'.")
        if self.fallback_provider not in {"ollama", "gemini", "none"}:
            raise ValueError("NOVA_FALLBACK_PROVIDER must be 'ollama', 'gemini', or 'none'.")
        if self.fallback_provider == self.primary_provider:
            raise ValueError("The fallback provider must differ from the primary provider.")
        if self.fallback_provider == "none":
            self.fallback_provider = None
        self.gemini_provider = gemini_provider or GeminiProvider()
        self.skill_manager = skill_manager or SkillManager()
        self.planner = planner or PlannerAgent()
        self.executor = executor or TaskExecutor()
        self._conversation_store = conversation_store
        self._sessions_disabled = False
        self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        self._think_lock = threading.RLock()
        self._stop_lock = threading.Lock()
        self._stop_seq = 0
        self._active_cancel_event: threading.Event | None = None
        self._active_stream_queue: queue.Queue[dict[str, object]] | None = None

        # Keep the built-in time skill available while allowing callers to
        # provide a manager with additional skills already registered.
        if "time" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("time", TimeSkill())
        if "date" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("date", DateSkill())
        if "calculator" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("calculator", CalculatorSkill())
        if "memory" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("memory", MemorySkill(memory_store))
        if "notes" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("notes", NotesSkill())
        if "reminders" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("reminders", RemindersSkill())
        shared_controller = pc_controller or PcController()
        if "computer" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("computer", ComputerSkill(shared_controller))
        if "file_search" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("file_search", FileSearchSkill())
        if "file_editor" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill(
                "file_editor",
                FileEditorSkill(project_root=shared_controller.project_root),
            )
        if "file_share" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("file_share", FileShareSkill(file_share_manager))
        if "projects" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill(
                "projects",
                ProjectSkill(shared_controller, database_path=project_store_path),
            )
        if "coding" not in self.skill_manager.list_skills():
            registered_proj = self.skill_manager.get_skill("projects")
            self.skill_manager.register_skill(
                "coding",
                CodingSkill(
                    controller=shared_controller,
                    project_skill=registered_proj if isinstance(registered_proj, ProjectSkill) else None,
                ),
            )
        if "vision" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill(
                "vision",
                VisionSkill(
                    gemini_provider=self.gemini_provider,
                    project_root=shared_controller.project_root,
                ),
            )
        if "system_control" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill(
                "system_control",
                SystemControlSkill(file_share_manager=file_share_manager),
            )
        if "system_info" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("system_info", SystemInfoSkill())
        if "clipboard" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("clipboard", ClipboardSkill())
        if "weather" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("weather", WeatherSkill())
        if "web_reader" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("web_reader", WebReaderSkill())
        if "knowledge" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("knowledge", KnowledgeSkill(knowledge_base))
        google_auth = GoogleWorkspaceAuth(data_dir=google_data_dir)
        if "email" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill("email", EmailSkill(auth=google_auth))
        if "calendar" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill(
                "calendar",
                CalendarSkill(database_path=calendar_db_path, auth=google_auth),
            )
        if "briefing" not in self.skill_manager.list_skills():
            self.skill_manager.register_skill(
                "briefing",
                BriefingSkill(
                    calendar_skill=self.skill_manager.get_skill("calendar"),
                    email_skill=self.skill_manager.get_skill("email"),
                    weather_skill=self.skill_manager.get_skill("weather"),
                    reminders_skill=self.skill_manager.get_skill("reminders"),
                ),
            )

    @staticmethod
    def _is_time_request(message: str) -> bool:
        """Return whether the message is an explicit request for the time."""
        normalized = message.lower().replace("’", "'")
        return re.search(
            r"\b(?:what(?:'s| is) the time|what time is it|current time|time now|tell me the time|check the time)\b",
            normalized,
        ) is not None

    @staticmethod
    def _is_date_request(message: str) -> bool:
        """Return whether the message is an explicit request for today's date."""
        normalized = message.lower().replace("’", "'")
        return re.search(
            r"\b(?:what(?:'s| is) the date|what date is it|today(?:'s|s)? date|current date|date today)\b",
            normalized,
        ) is not None

    @staticmethod
    def _get_calculation(message: str) -> str | None:
        """Extract a plain arithmetic expression from a simple math request."""
        expression = message.lower().strip()
        expression = re.sub(r"^(?:calculate|compute|what is|what's)\s+", "", expression)
        expression = expression.rstrip(" ?")

        if re.fullmatch(r"[0-9\s().+\-*/%]+", expression) and re.search(
            r"\d\s*(?:\*\*|[+\-*/%])\s*-?\d", expression
        ):
            return expression
        return None

    @staticmethod
    def _get_memory_action(message: str) -> tuple[str, str | int] | None:
        """Recognize explicit memory save, search, and single-item forget requests."""
        normalized = message.strip()

        match = re.fullmatch(r"(?:nova[, ]+)?remember(?: that)?\s+(.+)", normalized, re.IGNORECASE)
        if match:
            return "remember", match.group(1).strip()

        match = re.fullmatch(r"(?:recall|search memories for)(?:\s+(.+))?", normalized, re.IGNORECASE)
        if match:
            return "search", (match.group(1) or "").strip()

        if normalized.lower() in {"what do you remember", "list memories", "show memories"}:
            return "search", ""

        match = re.fullmatch(r"forget memory\s+(\d+)", normalized, re.IGNORECASE)
        if match:
            return "forget", int(match.group(1))

        return None

    @staticmethod
    def _get_note_action(message: str) -> tuple[str, object] | None:
        """Recognize explicit note create, list, search, read, and delete requests."""
        normalized = message.strip()
        if normalized.lower() in {"list notes", "show notes", "my notes"}:
            return "list", ""

        match = re.fullmatch(r"search notes for\s+(.+)", normalized, re.IGNORECASE)
        if match:
            return "search", match.group(1).strip()

        match = re.fullmatch(r"(?:show|read|open) note\s+(\d+)", normalized, re.IGNORECASE)
        if match:
            return "read", int(match.group(1))

        match = re.fullmatch(r"delete note\s+(\d+)", normalized, re.IGNORECASE)
        if match:
            return "delete", int(match.group(1))

        match = re.fullmatch(
            r"(?:please\s+)?(?:save|create|write|add) note\s+"
            r"(?:(?:titled|named)\s+)?([^:|\n]{1,200})[:|]\s*(.+)",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            return "create", (match.group(1).strip(), match.group(2).strip())
        return None

    @staticmethod
    def _get_reminder_action(message: str) -> tuple[str, object] | None:
        normalized = message.strip()
        if normalized.lower() in {"/reminders list", "list reminders", "show reminders"}:
            return "list", None
        if normalized.lower() in {"/reminders due", "check reminders", "show due reminders"}:
            return "due", None
        match = re.fullmatch(
            r"/(?:remind|reminders?)\s+add\s+(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s+(.+)",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            return "create", (match.group(3).strip(), f"{match.group(1)} {match.group(2)}")
        match = re.fullmatch(r"/(?:remind|reminders?)\s+(?:done|complete)\s+(\d+)", normalized, re.IGNORECASE)
        if match:
            return "complete", int(match.group(1))
        match = re.fullmatch(r"/(?:remind|reminders?)\s+delete\s+(\d+)", normalized, re.IGNORECASE)
        if match:
            return "delete", int(match.group(1))
        return None

    @staticmethod
    def _get_pc_action(message: str) -> tuple[str, str] | None:
        """Recognize requests to open desktop apps, browsers, folders, or websites."""
        normalized = " ".join(message.strip().split()).rstrip(" ?.!")
        normalized = re.sub(
            r"^(?:(?:can|could|would|will)\s+you\s+|please\s+|help\s+me\s+|kindly\s+)+",
            "",
            normalized,
            flags=re.IGNORECASE,
        ).strip()
        normalized = re.sub(
            r"\s+(?:please|for\s+me|right\s+now|now|on\s+(?:my|the|this)\s+(?:laptop|pc|computer|desktop))$",
            "",
            normalized,
            flags=re.IGNORECASE,
        ).strip()

        website_match = re.fullmatch(
            r"(?:open|visit|go to|launch)\s+(?:the\s+)?website\s+(.+)",
            normalized,
            re.IGNORECASE,
        )
        if website_match:
            return "open_website", website_match.group(1).strip()

        site_shortcuts = {
            "youtube": "https://www.youtube.com",
            "gmail": "https://mail.google.com",
            "google": "https://www.google.com",
            "github": "https://github.com",
            "google calendar": "https://calendar.google.com",
            "google drive": "https://drive.google.com",
            "chatgpt": "https://chatgpt.com",
            "whatsapp web": "https://web.whatsapp.com",
        }
        site_match = re.fullmatch(
            r"(?:open|launch|start|visit|go to)\s+(?:the\s+|my\s+)?"
            r"(youtube|gmail|google calendar|google drive|google|github|chatgpt|whatsapp web)",
            normalized,
            re.IGNORECASE,
        )
        if site_match:
            return "open_website", site_shortcuts[site_match.group(1).lower()]

        domain_match = re.fullmatch(
            r"(?:open|visit|go to)\s+((?:https?://)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s]*)?)",
            normalized,
            re.IGNORECASE,
        )
        if domain_match:
            return "open_website", domain_match.group(1).strip()

        if re.fullmatch(
            r"(?:open|launch|start)\s+(?:(?:my|the)\s+)?"
            r"(?:nova\s+project|project(?:\s+folder)?)\s+in\s+"
            r"(?:vs\s?code|visual studio code)",
            normalized,
            re.IGNORECASE,
        ) or re.fullmatch(
            r"(?:open|launch|start)\s+(?:(?:the|my)\s+)?"
            r"(?:vscode|vs\s?code|visual studio code)\s+project",
            normalized,
            re.IGNORECASE,
        ):
            return "open_project_in_vscode", "project"

        folder_match = re.fullmatch(
            r"(?:open|launch|show)\s+(?:(?:the|my)\s+)?"
            r"(desktop|downloads|documents|pictures|music|videos|home|user|[a-z]\s+drive)"
            r"(?:\s+(?:folder|directory))?",
            normalized,
            re.IGNORECASE,
        )
        if folder_match:
            return "open_folder", " ".join(folder_match.group(1).lower().split())

        open_dir_match = re.fullmatch(
            r"(?:open|show)\s+(?:folder|directory)?\s*([A-Za-z]:[\\/][^\r\n<>|?*\x00]*)",
            normalized.strip('"'),
            re.IGNORECASE,
        )
        if open_dir_match and os.path.isdir(open_dir_match.group(1).strip()):
            return "open_folder", open_dir_match.group(1).strip()

        match = re.fullmatch(
            r"(?:open|launch|start|run)\s+(?:(?:the|my|a|an)\s+)?"
            r"(browser|web browser|internet browser|chrome|google chrome|edge|microsoft edge|firefox|brave|"
            r"calculator|calc|notepad|file explorer|explorer|vscode|vs\s?code|visual studio code|"
            r"terminal|windows terminal|command prompt|cmd|powershell|task manager|paint|ms\s?paint|"
            r"settings|windows settings|camera|clock|project(?: folder)?|nova project)"
            r"(?:\s+(?:app|application|window))?",
            normalized,
            re.IGNORECASE,
        )
        if match:
            target = " ".join(match.group(1).lower().split())
            if target in {"project", "project folder", "nova project"}:
                return "open_folder", "project"
            aliases = {
                "web browser": "browser",
                "internet browser": "browser",
                "google chrome": "chrome",
                "microsoft edge": "edge",
                "calc": "calculator",
                "explorer": "file explorer",
                "vs code": "vscode",
                "vscode": "vscode",
                "visual studio code": "vscode",
                "windows terminal": "terminal",
                "ms paint": "paint",
                "mspaint": "paint",
                "windows settings": "settings",
            }
            return "open_app", aliases.get(target, target)

        explicit_app_match = re.fullmatch(
            r"(?:launch\s+(?:the\s+|my\s+)?|open\s+(?:the\s+|my\s+)?(?:app|application|program)\s+)"
            r"([A-Za-z0-9 ._+&-]{2,48})",
            normalized,
            re.IGNORECASE,
        )
        if explicit_app_match and Brain._get_project_action(normalized) is None:
            raw_app = explicit_app_match.group(1).strip()
            if PcController._is_safe_app_query(raw_app):
                return "open_app", raw_app
        return None

    @staticmethod
    def _normalize_spoken_file_phrase(message: str) -> str:
        """Clean speech-to-text fillers and spoken extensions like 'dot pdf'."""
        cleaned = " ".join(message.strip().replace("’", "'").split()).rstrip(" ?.!").strip()
        cleaned = re.sub(
            r"^(?:(?:can|could|would|will)\s+you\s+|please\s+|help\s+me\s+)+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        cleaned = re.sub(
            r"\s+dot\s+(pdf|docx?|xlsx?|pptx?|txt|csv|md|markdown|py|js|jsx|ts|tsx|html|css|json|yaml|yml|mp4|mkv|webm|mov|avi|png|jpe?g)\b",
            r".\1",
            cleaned,
            flags=re.IGNORECASE,
        )
        return cleaned

    @staticmethod
    def _strip_location_suffix(text: str) -> str:
        cleaned = text.strip().rstrip(" ?.!,").strip()
        while True:
            updated = re.sub(
                r"\s+(?:please|for\s+me|right\s+now|now)$",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
            updated = re.sub(
                r"\s+(?:on|in|from|stored\s+(?:on|in))\s+(?:(?:the|my|this)\s+)?"
                r"(?:laptop|pc|computer|system|machine|(?:downloads|documents|desktop)\s+folder|downloads|documents|desktop)$",
                "",
                updated,
                flags=re.IGNORECASE,
            )
            updated = updated.strip().rstrip(" ?.!,").strip()
            if updated == cleaned:
                break
            cleaned = updated
        return cleaned.strip().strip('"').strip("'")

    @staticmethod
    def _has_local_device_hint(message: str) -> bool:
        return re.search(
            r"\b(?:on|in|from)\s+(?:(?:the|my|this)\s+)?(?:laptop|pc|computer|system|machine|downloads|documents|desktop)\b",
            message,
            re.IGNORECASE,
        ) is not None

    @staticmethod
    def _get_file_selection_action(message: str) -> tuple[str, int] | None:
        normalized = " ".join(message.strip().lower().split()).rstrip(" ?.!").strip()
        ordinals = {
            "1": 1, "one": 1, "first": 1,
            "2": 2, "two": 2, "second": 2,
            "3": 3, "three": 3, "third": 3,
            "4": 4, "four": 4, "fourth": 4,
            "5": 5, "five": 5, "fifth": 5,
            "6": 6, "six": 6, "sixth": 6,
        }
        bare_num = ordinals.get(normalized)
        if bare_num is not None:
            return "last", bare_num
        match = re.fullmatch(
            r"(?:(?:can|could)\s+you\s+|please\s+)*(open|play|watch|read|show|view)\s+"
            r"(?:the\s+)?(?:(?:option|choice|match|number|file|video)\s+)?(1|2|3|4|5|6|one|two|three|four|five|six|first|second|third|fourth|fifth|sixth)(?:\s+(?:one|file|video|option|match))?",
            normalized,
            re.IGNORECASE,
        )
        if not match:
            return None
        verb = match.group(1).lower()
        idx = ordinals.get(match.group(2).lower())
        if idx is None:
            return None
        return ("read" if verb in {"read", "show", "view"} else "open"), idx

    @staticmethod
    def _get_file_search_query(message: str) -> str | None:
        """Recognize explicit filename searches without scanning on generic asks."""
        text = Brain._normalize_spoken_file_phrase(message)
        patterns = (
            r"(?:find|search for|look for)\s+(?:a\s+|an\s+|the\s+|my\s+)?"
            r"files?\s+(?:(?:named|called|containing|for)\s+)?(.+)",
            r"search files for\s+(.+)",
            r"(?:find|search for|look for)\s+(?:a\s+|an\s+|the\s+|my\s+)?(.+?)\s+(?:code\s+)?files?(?:\s+(?:on|in|from)\s+.+)?",
        )
        for pattern in patterns:
            match = re.fullmatch(pattern, text, re.IGNORECASE)
            if match:
                return Brain._strip_location_suffix(match.group(1))
        return None

    @staticmethod
    def _get_open_file_query(message: str) -> str | None:
        """Recognize explicit attempts to open a file or video by name."""
        text = Brain._normalize_spoken_file_phrase(message)
        patterns = (
            r"open\s+(?:(?:the|my|a|an)\s+)?(?:(?:pdf|word|text|code|source|markdown|csv|excel|spreadsheet|powerpoint|presentation|slides|document|doc|video|videos|movie|movies|clip|clips)\s+)?files?\s+(?:(?:named|called)\s+)?(.+)",
            r"open\s+(?:(?:the|my|a|an)\s+)?(?:document|doc|pdf|spreadsheet|presentation|video|movie|clip)\s+(?:(?:named|called)\s+)?(.+)",
            r"open\s+(?:(?:the|my|a|an)\s+)?(.+?)\s+(?:(?:code|source|text|document|video|movie|clip)\s+)?files?(?:\s+(?:on|in|from)\s+.+)?",
            r"open\s+(?:(?:the|my|a|an)\s+)?(.+?\s+(?:pdf|docx?|txt|csv|xlsx?|pptx?|md|markdown|json|yaml|yml|python|javascript|typescript|code|document|doc|spreadsheet|presentation|slides|videos?|movies?|clips?|mp4|mkv|webm|mov|avi|wmv|m4v))(?:\s+(?:on|in|from)\s+.+)?",
            r"open\s+(?:(?:the|my|a|an)\s+)?([A-Za-z0-9_.\-/\\]+\.[A-Za-z0-9]{1,8})(?:\s+(?:on|in|from)\s+.+)?",
        )
        for pattern in patterns:
            match = re.fullmatch(pattern, text, re.IGNORECASE)
            if match:
                candidate = Brain._strip_location_suffix(match.group(1))
                candidate = re.sub(r"^(?:named|called)\s+", "", candidate, flags=re.IGNORECASE).strip()
                lowered = candidate.lower()
                if not candidate or lowered in {"explorer"} or re.search(r"\.(?:com|org|net|io|ai|dev|app)$", lowered):
                    return None
                return candidate
        return None

    @staticmethod
    def _get_open_file_path(message: str) -> str | None:
        """Recognize a pasted local drive path as a file-selection response."""
        normalized = message.strip().strip('"')
        if re.fullmatch(r"[A-Za-z]:[\\/][^\r\n<>|?*\x00]+", normalized):
            return normalized
        return None

    @staticmethod
    def _get_read_file_query(message: str) -> str | None:
        text = Brain._normalize_spoken_file_phrase(message)
        if re.fullmatch(r"read\s+(?:the\s+|my\s+)?clipboard", text, re.IGNORECASE):
            return None
        patterns = (
            r"(?:read|show me|show|view|print|open and read)\s+(?:(?:the|my|a|an)\s+)?(?:(?:pdf|word|text|code|source|markdown|csv|document|doc)\s+)?files?\s+"
            r"(?:(?:named|called)\s+)?(.+)",
            r"(?:read|show me|show|view|print|open and read)\s+"
            r"(?:(?:the|my|a|an)\s+)?(.+?)\s+(?:(?:code|source|text|document)\s+)?files?(?:\s+(?:on|in|from)\s+.+)?",
            r"(?:read|show me|show|view|print|open and read)\s+"
            r"(?:(?:the|my|a|an)\s+)?(.+?\s+(?:pdf|docx?|txt|csv|md|markdown|json|yaml|yml|python|javascript|typescript|code|document|doc))(?:\s+(?:on|in|from)\s+.+)?",
            r"(?:read|show me|view|open and read)\s+(?:(?:the|my|a|an)\s+)?"
            r"([A-Za-z0-9_.\-/\\]+\.[A-Za-z0-9]{1,8})(?:\s+(?:on|in|from)\s+.+)?",
        )
        for pattern in patterns:
            match = re.fullmatch(pattern, text, re.IGNORECASE)
            if match:
                candidate = Brain._strip_location_suffix(match.group(1))
                candidate = re.sub(r"^(?:named|called)\s+", "", candidate, flags=re.IGNORECASE).strip()
                if candidate and candidate.lower() != "clipboard":
                    return candidate
        return None

    @staticmethod
    def _get_read_file_path(message: str) -> str | None:
        match = re.fullmatch(r"read\s+file\s+(.+)", message.strip(), re.IGNORECASE)
        return Brain._get_open_file_path(match.group(1)) if match else None

    @staticmethod
    def _get_bare_read_query(message: str) -> str | None:
        raw = message.strip()
        if "?" in raw or "\n" in raw or len(raw) > 90:
            return None
        text = Brain._normalize_spoken_file_phrase(raw)
        match = re.fullmatch(
            r"(?:read|open and read|show me|view|print)\s+(?:the\s+|my\s+)?(.+)",
            text,
            re.IGNORECASE,
        )
        if not match:
            return None
        candidate = Brain._strip_location_suffix(match.group(1))
        lowered = candidate.lower()
        if not candidate or len(candidate) < 2:
            return None
        if lowered in {"clipboard", "this", "that", "it", "aloud", "out loud"}:
            return None
        if lowered.startswith(("a ", "an ", "me ", "some ", "how ", "why ", "what ", "http://", "https://")):
            return None
        return candidate

    @staticmethod
    def _get_bare_open_query(message: str) -> str | None:
        raw = message.strip()
        if "?" in raw or "\n" in raw or len(raw) > 90:
            return None
        text = Brain._normalize_spoken_file_phrase(raw)
        match = re.fullmatch(
            r"open\s+(?:(?:the|my|a|an)\s+)?(.+)",
            text,
            re.IGNORECASE,
        )
        if not match:
            return None
        candidate = Brain._strip_location_suffix(match.group(1))
        candidate = re.sub(r"^(?:file|document)\s+(?:named|called)\s+", "", candidate, flags=re.IGNORECASE).strip()
        candidate = re.sub(r"^(?:named|called)\s+", "", candidate, flags=re.IGNORECASE).strip()
        lowered = candidate.lower()
        if not candidate or len(candidate) < 2:
            return None
        if lowered in {
            "up", "it", "this", "that", "settings", "chat", "new chat", "game", "games", "website",
        }:
            return None
        if lowered.startswith(("http://", "https://", "www.", "website ", "app ", "program ")):
            return None
        if re.search(r"\.(?:com|org|net|io|ai|dev|app)\b", lowered):
            return None
        return candidate

    @staticmethod
    def _get_video_play_action(message: str) -> tuple[str, str] | None:
        raw = message.strip()
        if "?" in raw or "\n" in raw or len(raw) > 120:
            return None
        text = Brain._normalize_spoken_file_phrase(raw)

        youtube_patterns = (
            r"(?:play|watch|open)\s+(?:a\s+|an\s+|the\s+|my\s+)?(?:youtube\s+(?:videos?|movies?|clips?)\s+(?:of|for|about)\s+)?(.+?)(?:\s+(?:video|movie|clip))?\s+on\s+youtube(?:\s+on\s+(?:the\s+|my\s+|this\s+)?(?:laptop|pc|computer))?",
            r"(?:play|watch)\s+youtube\s+(?:(?:videos?|movies?|clips?)\s+(?:of|for|about)\s+)?(.+?)(?:\s+on\s+(?:the\s+|my\s+|this\s+)?(?:laptop|pc|computer))?",
        )
        for pattern in youtube_patterns:
            match = re.fullmatch(pattern, text, re.IGNORECASE)
            if match:
                query = Brain._strip_location_suffix(match.group(1))
                query = re.sub(r"^(?:a|an|the)\s+", "", query, flags=re.IGNORECASE).strip()
                query = re.sub(
                    r"^(?:youtube\s+)?(?:videos?|movies?|clips?)\s+(?:of|for|about)\s+",
                    "",
                    query,
                    flags=re.IGNORECASE,
                ).strip()
                if len(query) >= 2:
                    return "youtube", query

        local_patterns = (
            r"(?:play|watch)\s+(?:the\s+|my\s+|a\s+)?local\s+(?:videos?|movies?|clips?)\s+(?:(?:named|called)\s+)?(.+)",
            r"(?:play|watch)\s+(?:the\s+|my\s+|a\s+)?(?:(?:video|movie|clip)\s+(?:files?\s+)?)?(?:(?:named|called)\s+)?(.+\.(?:mp4|mkv|webm|mov|avi|wmv|m4v|flv|mpeg|mpg|3gp|ts))(?:\s+(?:on|in|from)\s+.+)?",
        )
        for pattern in local_patterns:
            match = re.fullmatch(pattern, text, re.IGNORECASE)
            if match:
                query = Brain._strip_location_suffix(match.group(1))
                if len(query) >= 2:
                    return "local", query

        auto_patterns = (
            r"(?:play|watch)\s+(?:the\s+|my\s+|a\s+|an\s+)?(?:videos?|movies?|clips?|films?)\s+(?:(?:named|called|of|about|for)\s+)?(.+)",
            r"(?:play|watch)\s+(?:the\s+|my\s+|a\s+|an\s+)?(.+?)\s+(?:videos?|movies?|clips?|films?)(?:\s+(?:on|in|from)\s+.+)?",
            r"(?:play|watch)\s+(?:the\s+|my\s+|a\s+|an\s+)?(.+?)\s+on\s+(?:the\s+|my\s+|this\s+)?(?:laptop|pc|computer)",
            r"(?:play|watch)\s+(?:the\s+|my\s+|a\s+|an\s+)?(.+)",
        )
        for pattern in auto_patterns:
            match = re.fullmatch(pattern, text, re.IGNORECASE)
            if match:
                query = Brain._strip_location_suffix(match.group(1))
                lowered = query.lower()
                if len(query) < 2:
                    continue
                if lowered.startswith(("with ", "a game", "game ", "games", "chess", "music", "pause")):
                    return None
                if lowered in {"game", "games", "chess", "music", "pause", "next", "previous", "it", "this", "that"}:
                    return None
                query = re.sub(r"^(?:a|an|the|my)\s+", "", query, flags=re.IGNORECASE).strip()
                query = re.sub(r"\s+(?:videos?|movies?|clips?|films?)$", "", query, flags=re.IGNORECASE).strip()
                if len(query) >= 2:
                    return "auto", query
        return None

    @staticmethod
    def _get_web_search_query(message: str) -> str | None:
        """Recognize explicit online-search requests; never search implicitly."""
        match = re.fullmatch(
            r"(?:/web\s+search|(?:please\s+)?(?:search|look\s+up)\s+(?:the\s+)?"
            r"(?:web|online)(?:\s+for)?|(?:please\s+)?search\s+web\s+for)\s+(.+)",
            message.strip(),
            re.IGNORECASE,
        )
        return match.group(1).strip().rstrip(" ?") if match else None

    @staticmethod
    def _get_plan_goal(message: str) -> str | None:
        match = re.fullmatch(r"/plan(?:\s+(.+))?", message.strip(), re.IGNORECASE | re.DOTALL)
        return (match.group(1) or "").strip() if match else None

    def _handle_agent_command(self, message: str) -> str | None:
        """Route review-first agent commands without touching general chat."""
        normalized = message.strip()
        lowered = " ".join(normalized.lower().split())

        if lowered == "/agent":
            return self.executor.propose(
                "",
                lambda messages, prompt: self._generate_with_fallback(
                    messages, prompt, local_only=True
                ),
                self.skill_manager,
            )
        if lowered == "/agent status":
            return self.executor.status()

        match = re.fullmatch(r"/agent\s+(.+)", normalized, re.IGNORECASE | re.DOTALL)
        if match:
            return self.executor.propose(
                match.group(1).strip(),
                lambda messages, prompt: self._generate_with_fallback(
                    messages, prompt, local_only=True
                ),
                self.skill_manager,
            )

        if lowered in {"/approve", "/approve all"}:
            return self.executor.approve_all(self.skill_manager)
        if lowered in {"/approve step", "/step"}:
            return self.executor.approve_next(self.skill_manager)
        if lowered == "/skip":
            return self.executor.skip_next()
        if lowered in {"/cancel", "/reject"}:
            return self.executor.cancel()
        return None

    @staticmethod
    def _get_clipboard_action(message: str) -> tuple[str, str | None] | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().replace("’", "'").split()).rstrip(" ?.")
        if lowered in {"/clipboard", "/clipboard read"} or re.fullmatch(
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?(?:read|show|check|get|paste|print)"
            r"(?:\s+me)?\s+(?:my\s+|the\s+)?clipboard(?:\s+contents?)?",
            lowered,
        ) or re.fullmatch(
            r"what(?:'s| is)\s+(?:in|on)\s+(?:my\s+|the\s+)?clipboard",
            lowered,
        ):
            return "read", None

        if lowered == "/clipboard clear" or re.fullmatch(
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?clear\s+(?:my\s+|the\s+)?clipboard",
            lowered,
        ):
            return "clear", None

        match = re.fullmatch(
            r"/clipboard\s+(?:copy|write|set)\s+(.+)",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            return "write", match.group(1).strip()

        match = re.fullmatch(
            r"(?:please\s+)?(?:copy|set)\s+(?:to\s+)?(?:my\s+|the\s+)?clipboard(?:\s+to)?[: ]\s*(.+)",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            return "write", match.group(1).strip()

        match = re.fullmatch(
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?copy\s+(.+?)\s+to\s+(?:my\s+|the\s+)?clipboard",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            return "write", match.group(1).strip()
        return None

    @staticmethod
    def _get_weather_location(message: str) -> str | None:
        normalized = message.strip()
        patterns = (
            r"/weather(?:\s+(.+))?",
            r"(?:what(?:'s| is)\s+the\s+)?(?:current\s+)?weather\s+(?:in|for|at)\s+(.+)",
            r"(?:weather\s+)?forecast\s+(?:in|for|at)\s+(.+)",
        )
        for pattern in patterns:
            match = re.fullmatch(pattern, normalized.replace("’", "'"), re.IGNORECASE)
            if match:
                return (match.group(1) or "").strip().rstrip(" ?")
        return None

    @staticmethod
    def _get_file_share_action(message: str) -> tuple[str, str | None] | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().replace("’", "'").split()).rstrip(" ?.")
        if lowered in {"/shares", "/shares list", "list shared files", "show shared files"}:
            return "list", None
        if lowered in {"/shares clear", "clear shared files"}:
            return "clear", None

        slash_match = re.fullmatch(r"/share(?:\s+(.+))?", normalized, re.IGNORECASE)
        if slash_match:
            return "share", (slash_match.group(1) or "").strip()

        patterns = (
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?(?:share|send)\s+(?:the\s+)?(?:file\s+)?(.+?)\s+(?:to|with)\s+(?:my\s+|the\s+)?(?:phone|mobile)(?:\s+please)?",
            r"(?:please\s+)?(?:share|send)\s+file\s+(.+)",
        )
        for pattern in patterns:
            match = re.fullmatch(pattern, normalized.replace("’", "'"), re.IGNORECASE)
            if match:
                target = match.group(1).strip().rstrip(" ?.")
                if target.lower().startswith("file "):
                    target = target[5:].strip()
                return "share", target
        return None

    @staticmethod
    def _get_project_action(message: str) -> tuple[str, object] | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().replace("’", "'").split()).rstrip(" ?.")
        if lowered in {"/projects", "/project list", "list projects", "show projects", "show my projects"}:
            return "list", None

        save_match = re.fullmatch(
            r"(?:/project\s+add|save\s+project)\s+([A-Za-z0-9._ -]{1,80}?)\s+(?:at|in|path)\s+(.+)",
            normalized,
            re.IGNORECASE,
        )
        if save_match:
            return "register", (save_match.group(1).strip(), save_match.group(2).strip())

        remove_match = re.fullmatch(
            r"(?:/project\s+remove|remove\s+project)\s+(.+)",
            normalized,
            re.IGNORECASE,
        )
        if remove_match:
            return "remove", remove_match.group(1).strip()

        start_slash = re.fullmatch(r"/project\s+start(?:\s+(.+))?", normalized, re.IGNORECASE)
        if start_slash:
            return "start", (start_slash.group(1) or "").strip()

        desktop_match = re.fullmatch(
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?"
            r"(?:start\s+working\s+on|work\s+on)\s+(?:the\s+)?(?:project\s+)?(.+?)"
            r"(?:\s+in\s+(?:vs\s?code|visual studio code))?"
            r"\s+on\s+(?:my\s+|the\s+)?(?:desktop|pc|laptop|computer)",
            normalized.replace("’", "'"),
            re.IGNORECASE,
        )
        if desktop_match:
            return "start", desktop_match.group(1).strip().rstrip(" ?.")

        vscode_desktop_match = re.fullmatch(
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?"
            r"(?:open|launch)\s+(?:the\s+)?(?:project\s+)?(.+?)\s+in\s+(?:vs\s?code|visual studio code)"
            r"(?:\s+on\s+(?:my\s+|the\s+)?(?:desktop|pc|laptop|computer))?",
            normalized.replace("’", "'"),
            re.IGNORECASE,
        )
        if vscode_desktop_match:
            return "start", vscode_desktop_match.group(1).strip().rstrip(" ?.")

        project_desktop_match = re.fullmatch(
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?"
            r"(?:open|launch)\s+(?:the\s+)?project\s+(.+?)"
            r"\s+on\s+(?:my\s+|the\s+)?(?:desktop|pc|laptop|computer)",
            normalized.replace("’", "'"),
            re.IGNORECASE,
        )
        if project_desktop_match:
            target = project_desktop_match.group(1).strip().rstrip(" ?.")
            if not re.search(
                r"(?:\b(?:file|files|pdf|docx?|txt|csv|xlsx?|pptx?|md|code)\b|\.[A-Za-z0-9]{1,8}$)",
                target,
                re.IGNORECASE,
            ):
                return "start", target

        work_match = re.fullmatch(
            r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?start\s+working\s+on\s+(.+)",
            normalized.replace("’", "'"),
            re.IGNORECASE,
        )
        if work_match:
            return "start", work_match.group(1).strip().rstrip(" ?.")

        open_project_match = re.fullmatch(
            r"(?:please\s+)?open\s+project\s+(.+?)(?:\s+in\s+(?:vs\s?code|visual studio code))?",
            normalized,
            re.IGNORECASE,
        )
        if open_project_match:
            target = open_project_match.group(1).strip().rstrip(" ?.")
            if not re.search(
                r"(?:\b(?:file|files|pdf|docx?|txt|csv|xlsx?|pptx?|md|code)\b|\.[A-Za-z0-9]{1,8}$)",
                target,
                re.IGNORECASE,
            ):
                return "start", target

        return None

    def _get_conversation_store(self) -> ConversationStore:
        if self._conversation_store is None:
            self._conversation_store = ConversationStore()
        return self._conversation_store

    def _handle_knowledge_command(self, message: str) -> str | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().split())

        if lowered == "/kb":
            return "Use `/kb index project`, `/kb index <path>`, `/kb list`, `/kb search <query>`, `/kb clear`, or `/ask <question>`."
        if lowered == "/kb list":
            return self.skill_manager.execute_skill("knowledge", "list")
        if lowered == "/kb clear":
            return self.skill_manager.execute_skill("knowledge", "clear")
        if lowered == "/kb index":
            return "Specify a folder or file to index, for example: `/kb index project`."
        if lowered == "/kb search":
            return "Specify a search query, for example: `/kb search reminders`."
        if lowered == "/ask":
            return "Ask a question after `/ask`, for example: `/ask how do reminders work?`."

        index_match = re.fullmatch(r"/kb\s+index\s+(.+)", normalized, re.IGNORECASE)
        if index_match:
            try:
                return self.skill_manager.execute_skill("knowledge", "index", index_match.group(1).strip())
            except ValueError as error:
                return str(error)

        search_match = re.fullmatch(r"/kb\s+search\s+(.+)", normalized, re.IGNORECASE | re.DOTALL)
        if search_match:
            try:
                return self.skill_manager.execute_skill("knowledge", "search", search_match.group(1).strip())
            except ValueError as error:
                return str(error)

        ask_match = re.fullmatch(r"/ask\s+(.+)", normalized, re.IGNORECASE | re.DOTALL)
        if ask_match:
            question = ask_match.group(1).strip()
            try:
                context = self.skill_manager.execute_skill("knowledge", "retrieve", question)
            except ValueError as error:
                return str(error)
            if context == "That local NOVA feature is disabled in this shared presentation demo.":
                return context
            if not context:
                return (
                    "I couldn't find any indexed documents matching that question. "
                    "Index files first with `/kb index project` or `/kb index <path>`."
                )
            rag_message = {
                "role": "user",
                "content": f"Retrieved excerpts:\n\n{context}\n\nQuestion:\n{question}",
            }
            return self._generate_with_fallback([rag_message], system_prompt=RAG_PROMPT)

        return None

    def _handle_session_command(self, message: str) -> tuple[str, bool] | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().split())
        if lowered != "/session" and not lowered.startswith("/session "):
            return None
        if self._sessions_disabled:
            return "Saved conversation sessions are disabled in this shared presentation demo.", True

        if lowered == "/session":
            return (
                "Use `/session save <name>`, `/session list`, `/session load <name|id>`, "
                "`/session delete <name|id>`, or `/session new`.",
                True,
            )
        if lowered == "/session list":
            sessions = self._get_conversation_store().list()
            if not sessions:
                return "No saved conversations yet. Save this chat with `/session save <name>`.", True
            lines = ["Saved conversations:"]
            lines.extend(
                f"[{item['id']}] {item['name']} ({item['turn_count']} turn(s), updated {item['updated_at']})"
                for item in sessions
            )
            return "\n".join(lines), True
        if lowered == "/session new":
            self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            self.executor.active_plan = None
            return "Started a fresh conversation session.", False

        save_match = re.fullmatch(r"/session\s+save(?:\s+(.+))?", normalized, re.IGNORECASE)
        if save_match:
            name = (save_match.group(1) or "").strip()
            try:
                session_id = self._get_conversation_store().save(name, self.messages)
            except ValueError as error:
                return str(error), True
            return f"Saved conversation [{session_id}] '{name}'.", True

        load_match = re.fullmatch(r"/session\s+load(?:\s+(.+))?", normalized, re.IGNORECASE)
        if load_match:
            target = (load_match.group(1) or "").strip()
            if not target:
                return "Specify a session ID or name, for example: `/session load 1`.", True
            loaded = self._get_conversation_store().load(target)
            if loaded is None:
                return f"I couldn't find saved conversation '{target}'.", True
            self.messages = [{"role": "system", "content": SYSTEM_PROMPT}, *loaded["messages"]]
            return f"Loaded conversation [{loaded['id']}] '{loaded['name']}' ({len(loaded['messages'])} turn(s)).", False

        delete_match = re.fullmatch(r"/session\s+delete(?:\s+(.+))?", normalized, re.IGNORECASE)
        if delete_match:
            target = (delete_match.group(1) or "").strip()
            if not target:
                return "Specify a session ID or name to delete.", True
            if self._get_conversation_store().delete(target):
                return f"Deleted saved conversation '{target}'.", True
            return f"I couldn't find saved conversation '{target}'.", True

        return (
            "Use `/session save <name>`, `/session list`, `/session load <name|id>`, "
            "`/session delete <name|id>`, or `/session new`.",
            True,
        )

    @staticmethod
    def _get_file_editor_action(message: str) -> tuple[str, object] | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().replace("’", "'").split()).rstrip(" ?.")
        if lowered == "/file status":
            return "status", None
        if lowered == "/file apply":
            return "apply", None
        if lowered == "/file cancel":
            return "cancel", None
        if lowered == "/file":
            return None

        org_match = re.fullmatch(
            r"(?:/file\s+organize|(?:please\s+)?organize\s+(?:the\s+|my\s+)?(?:folder\s+)?)(downloads|desktop|documents|[A-Za-z]:[\\/][^\r\n]+)",
            normalized,
            re.IGNORECASE,
        )
        if org_match:
            return "stage_organize", org_match.group(1).strip()

        create_match = re.fullmatch(
            r"(?:/file\s+create|(?:please\s+)?create\s+file)\s+([^:|\n]{1,300})[:|]\s*(.+)",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if create_match:
            return "stage_create", (create_match.group(1).strip(), create_match.group(2))

        append_match = re.fullmatch(
            r"(?:/file\s+append|(?:please\s+)?append\s+to\s+file)\s+([^:|\n]{1,300})[:|]\s*(.+)",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if append_match:
            return "stage_append", (append_match.group(1).strip(), append_match.group(2))

        replace_match = re.fullmatch(
            r"/file\s+replace\s+([^|\n]{1,300})\|\s*(.+?)\s*=>\s*(.*)",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if replace_match:
            return (
                "stage_replace",
                (
                    replace_match.group(1).strip(),
                    replace_match.group(2),
                    replace_match.group(3),
                ),
            )
        return None

    @staticmethod
    def _get_system_control_action(message: str) -> tuple[str, object] | None:
        normalized = " ".join(message.strip().lower().replace("’", "'").split()).rstrip(" ?.")
        if normalized in {
            "take a screenshot and share to phone",
            "take screenshot and share to phone",
            "screenshot to phone",
            "share screenshot to phone",
            "send screenshot to phone",
            "/screenshot share",
        }:
            return "screenshot_share", None
        if normalized in {
            "/screenshot",
            "take a screenshot",
            "take screenshot",
            "capture screen",
            "capture screenshot",
        }:
            return "screenshot", None

        if normalized in {
            "volume up",
            "turn up volume",
            "turn up the volume",
            "increase volume",
            "louder",
        }:
            return "volume_up", 5
        if normalized in {
            "volume down",
            "turn down volume",
            "turn down the volume",
            "decrease volume",
            "quieter",
        }:
            return "volume_down", 5
        if normalized in {"mute", "unmute", "mute audio", "mute volume", "toggle mute"}:
            return "volume_mute", None
        if normalized in {
            "play pause",
            "play/pause",
            "pause music",
            "play music",
            "pause media",
            "resume media",
            "resume music",
        }:
            return "media_play_pause", None
        if normalized in {"next track", "next song", "skip song", "skip track"}:
            return "media_next", None
        if normalized in {"previous track", "previous song", "prev track", "last song"}:
            return "media_prev", None
        if normalized in {"lock pc", "lock my pc", "lock computer", "lock screen", "lock laptop"}:
            return "lock_pc", None
        if normalized in {"brightness up", "turn up brightness", "turn up the brightness", "increase brightness", "brighter"}:
            return "brightness_up", 15
        if normalized in {
            "brightness down",
            "turn down brightness",
            "turn down the brightness",
            "decrease brightness",
            "lower brightness",
            "dim screen",
            "dim the screen",
            "darker",
        }:
            return "brightness_down", 15
        bright_match = re.fullmatch(
            r"(?:set|change)?\s*(?:screen\s+)?brightness(?:\s+to)?\s+(\d{1,3})\s*%?",
            normalized,
        )
        if bright_match:
            return "brightness_set", int(bright_match.group(1))
        if normalized in {"minimize all", "minimize all windows", "minimize windows", "show desktop", "hide all windows"}:
            return "minimize_all", None
        settings_match = re.fullmatch(
            r"(?:open\s+)?(?:windows\s+)?(wifi|wi-fi|network|bluetooth|display|sound|audio|power|battery)\s+settings",
            normalized,
        )
        if settings_match:
            page = settings_match.group(1).replace("-", "")
            return "open_settings", page
        focus_match = re.fullmatch(
            r"(?:focus|switch to|bring up)\s+(?:window\s+)?(.+)",
            message.strip(),
            re.IGNORECASE,
        )
        if focus_match and " and " not in normalized:
            target = focus_match.group(1).strip().rstrip(" .?!")
            if target.lower() not in {"local", "ollama", "cloud", "gemini", "dark", "light", "dark mode", "light mode"}:
                return "focus_window", target

        close_cleaned = re.sub(
            r"^(?:(?:can|could|would|will)\s+you\s+|please\s+|help\s+me\s+)+",
            "",
            normalized,
            flags=re.IGNORECASE,
        ).strip()
        close_cleaned = re.sub(
            r"\s+(?:please|for\s+me|right\s+now|now)$",
            "",
            close_cleaned,
            flags=re.IGNORECASE,
        ).strip()
        if close_cleaned in {"close window", "close this window", "close current window", "close active window"}:
            return "close_window", None
        close_match = re.fullmatch(
            r"(?:close|quit|exit|kill|shut down|terminate)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:app|application|program|window))?",
            close_cleaned,
            re.IGNORECASE,
        )
        if close_match and " and " not in close_cleaned:
            target = close_match.group(1).strip().rstrip(" .?!")
            if target.lower() not in {"it", "this", "that", "chat", "nova", "orb", "up", "pc", "computer", "laptop"}:
                return "close_app", target
        return None

    def _handle_vision_command(self, message: str) -> str | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().replace("’", "'").split()).rstrip(" ?.")
        default_screen_prompt = "Describe what is on my screen and highlight anything important."

        screen_prompt: str | None = None
        if lowered in {
            "/see",
            "what's on my screen",
            "what is on my screen",
            "what's on the screen",
            "what is on the screen",
            "what's on screen",
            "what is on screen",
            "see my screen",
            "see the screen",
            "look at my screen",
            "look at the screen",
            "read my screen",
            "read the screen",
            "describe my screen",
            "describe the screen",
            "analyze screenshot",
            "analyze my screen",
            "analyze the screen",
        }:
            screen_prompt = default_screen_prompt
        else:
            see_match = re.fullmatch(r"/see\s+(.+)", normalized, re.IGNORECASE | re.DOTALL)
            if see_match:
                screen_prompt = see_match.group(1).strip()
            else:
                natural_screen = re.fullmatch(
                    r"(?:(?:can|could|would)\s+you\s+|please\s+|hey\s+nova[, ]+|tell\s+me\s+|show\s+me\s+)*"
                    r"(?:"
                    r"(?:what(?:'s|\s+is|\s+do\s+you\s+see|\s+can\s+you\s+see)\s+on\s+(?:the\s+|my\s+|this\s+)?(?:(?:laptop|pc|computer|desktop)\s+)?screen)"
                    r"|"
                    r"(?:(?:see|look\s+at|check|read|describe|analyze|inspect)\s+(?:what(?:'s|\s+is)\s+on\s+)?(?:the\s+|my\s+|this\s+)?(?:(?:laptop|pc|computer|desktop)\s+)?(?:screen|screenshot))"
                    r")"
                    r"(?:\s+right\s+now)?"
                    r"(?:\s+(?:and|to)\s+(.+))?",
                    lowered,
                    re.IGNORECASE,
                )
                if natural_screen:
                    trailing = (natural_screen.group(1) or "").strip()
                    screen_prompt = trailing or default_screen_prompt

        if screen_prompt is not None:
            try:
                shot_reply = self.skill_manager.execute_skill("system_control", "screenshot")
            except (OSError, RuntimeError, ValueError) as error:
                return f"Couldn't capture screen: {error}"
            if shot_reply == "That local NOVA feature is disabled in this shared presentation demo.":
                return shot_reply
            prefix = "Captured screenshot at "
            if not shot_reply.startswith(prefix):
                return shot_reply
            shot_path = shot_reply[len(prefix):].rstrip(".")
            prefer_local = self.primary_provider != "gemini"
            args = (shot_path, screen_prompt) if prefer_local else (shot_path, screen_prompt, False)
            try:
                return self.skill_manager.execute_skill(
                    "vision", "analyze_path", args
                )
            except (OSError, ValueError) as error:
                return str(error)

        if lowered == "/vision":
            return "Use `/vision <image_path> | <question>` or `/see <question>` to analyze your screen."

        vision_match = re.fullmatch(
            r"/vision\s+([^|\n]{1,300})(?:\|\s*(.+))?",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if vision_match:
            img_path = vision_match.group(1).strip()
            prompt = (vision_match.group(2) or "Describe what is in this image.").strip()
            prefer_local = self.primary_provider != "gemini"
            args = (img_path, prompt) if prefer_local else (img_path, prompt, False)
            try:
                return self.skill_manager.execute_skill("vision", "analyze_path", args)
            except (OSError, ValueError) as error:
                return str(error)

        natural_img = re.fullmatch(
            r"(?:please\s+)?(?:analyze|describe|read)\s+(?:the\s+)?image\s+(.+)",
            normalized,
            re.IGNORECASE,
        )
        if natural_img:
            try:
                return self.skill_manager.execute_skill(
                    "vision", "analyze_path", (natural_img.group(1).strip(), "Describe what is in this image.")
                )
            except (OSError, ValueError) as error:
                return str(error)

        return None

    def _handle_workspace_command(self, message: str) -> str | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().replace("’", "'").split())
        if not lowered:
            return None

        # Slash commands take strict priority.
        if lowered == "/briefing" or lowered.startswith("/briefing "):
            city = normalized[len("/briefing"):].strip() or None
            return str(self.skill_manager.execute_skill("briefing", "daily", city))

        if lowered == "/email" or lowered.startswith("/email "):
            rest = normalized[len("/email"):].strip()
            rest_lower = rest.lower()
            if not rest or rest_lower == "unread":
                return str(self.skill_manager.execute_skill("email", "unread"))
            if rest_lower == "inbox":
                return str(self.skill_manager.execute_skill("email", "inbox"))
            if rest_lower.startswith("search "):
                query = rest[7:].strip()
                try:
                    return str(self.skill_manager.execute_skill("email", "search", query))
                except ValueError as error:
                    return str(error)
            if rest_lower.startswith("draft "):
                payload = rest[6:].strip()
                parts = [part.strip() for part in payload.split("|")]
                if len(parts) < 3:
                    return "Use `/email draft <to> | <subject> | <body>`."
                try:
                    return str(
                        self.skill_manager.execute_skill(
                            "email",
                            "draft",
                            (parts[0], parts[1], " | ".join(parts[2:])),
                        )
                    )
                except ValueError as error:
                    return str(error)
            if rest_lower in {"send confirm", "confirm", "confirm send"}:
                return str(self.skill_manager.execute_skill("email", "confirm_send"))
            if rest_lower.startswith("send"):
                return (
                    "For safety, stage an email first with `/email draft <to> | <subject> | <body>`, "
                    "then confirm with `/email send confirm`."
                )
            if rest_lower == "cancel":
                return str(self.skill_manager.execute_skill("email", "cancel"))
            return "Supported email commands: `/email`, `/email inbox`, `/email search <query>`, `/email draft <to> | <subject> | <body>`, `/email send confirm`, `/email cancel`."

        if lowered == "/calendar" or lowered.startswith("/calendar "):
            rest = normalized[len("/calendar"):].strip()
            rest_lower = rest.lower()
            if not rest or rest_lower == "today":
                return str(self.skill_manager.execute_skill("calendar", "today"))
            if rest_lower in {"upcoming", "week", "list"}:
                return str(self.skill_manager.execute_skill("calendar", "upcoming"))
            if rest_lower in {"free", "open", "slots"}:
                return str(self.skill_manager.execute_skill("calendar", "free"))
            if rest_lower.startswith("add ") or rest_lower.startswith("create "):
                spec = rest.split(None, 1)[1].strip() if " " in rest else ""
                try:
                    return str(self.skill_manager.execute_skill("calendar", "create", spec))
                except ValueError as error:
                    return str(error)
            return "Supported calendar commands: `/calendar`, `/calendar upcoming`, `/calendar free`, `/calendar add <title> | <YYYY-MM-DD HH:MM> [| 30m]`."

        # Natural single-intent queries (yield compound 'and ...' requests to the LLM tool router).
        has_compound_joiner = " and " in lowered and not any(
            phrase in lowered for phrase in ("email and", "calendar and", "inbox and")
        )
        if has_compound_joiner:
            return None

        briefing_match = re.fullmatch(
            r"(?:give me |show |run |start )?(?:my |today'?s )?(?:morning |daily |jarvis )?briefing(?:\s+(?:for|in)\s+(.+))?[?!.]*",
            lowered,
        )
        if briefing_match:
            city = (briefing_match.group(1) or "").strip() or None
            return str(self.skill_manager.execute_skill("briefing", "daily", city))

        if re.fullmatch(
            r"(?:check |show |read |open )?(?:my )?(?:unread )?(?:emails?|inbox|gmail)[?!.]*|(?:any )?unread emails?[?!.]*|what(?:'s| is) in my (?:inbox|emails?)[?!.]*",
            lowered,
        ):
            mode = "inbox" if "inbox" in lowered and "unread" not in lowered else "unread"
            return str(self.skill_manager.execute_skill("email", mode))

        search_mail = re.fullmatch(
            r"search (?:my )?(?:emails?|inbox|gmail) for (.+)",
            normalized,
            re.IGNORECASE,
        )
        if search_mail:
            try:
                return str(self.skill_manager.execute_skill("email", "search", search_mail.group(1).strip()))
            except ValueError as error:
                return str(error)

        if re.fullmatch(
            r"(?:when am i|am i|what time am i) free(?: today)?[?!.]*|(?:my )?(?:free|open) (?:time )?slots?(?: today)?[?!.]*",
            lowered,
        ):
            return str(self.skill_manager.execute_skill("calendar", "free"))

        if re.fullmatch(
            r"(?:what(?:'s| is) on |check |show |list )?(?:my )?(?:today'?s |this week'?s |upcoming )?(?:calendar|schedule|meetings|events)(?: today| this week)?[?!.]*",
            lowered,
        ):
            mode = "upcoming" if any(word in lowered for word in ("upcoming", "week")) else "today"
            return str(self.skill_manager.execute_skill("calendar", mode))

        return None

    def _handle_web_reader_command(self, message: str) -> str | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().split())

        if lowered in {"/read", "/verify"}:
            return (
                "Provide a public https:// URL to read (`/read https://example.com`) "
                "or 2-3 URLs to verify (`/verify https://a.example https://b.example`)."
            )

        verify_match = re.fullmatch(r"/verify\s+(.+)", normalized, re.IGNORECASE | re.DOTALL)
        if not verify_match:
            verify_match = re.fullmatch(
                r"(?:please\s+)?verify\s+(?:this\s+|across\s+|sources?\s+)?(.+)",
                normalized,
                re.IGNORECASE | re.DOTALL,
            )
            if verify_match and not extract_urls_from_text(verify_match.group(1)):
                verify_match = None
        if verify_match:
            payload_text = verify_match.group(1).strip()
            urls = extract_urls_from_text(payload_text)
            sources_text = self.skill_manager.execute_skill("web_reader", "verify", urls or payload_text)
            if not urls or sources_text.startswith("Provide 1 to 3 public URLs"):
                return sources_text
            if "Title:" not in sources_text:
                return sources_text
            question_part = payload_text
            for u in urls:
                question_part = question_part.replace(u, " ")
            question_part = " ".join(question_part.split()).strip() or "Compare, summarize, and cross-verify these sources."
            prompt_msg = {
                "role": "user",
                "content": f"Fetched sources:\n\n{sources_text}\n\nRequest:\n{question_part}",
            }
            return self._generate_with_fallback([prompt_msg], system_prompt=WEB_VERIFY_PROMPT)

        read_match = re.fullmatch(r"/read\s+(.+)", normalized, re.IGNORECASE | re.DOTALL)
        if not read_match:
            read_match = re.fullmatch(
                r"(?:please\s+)?(?:read|summarize|fetch)\s+(?:the\s+)?(?:webpage|page|article|link|url)\s+(.+)",
                normalized,
                re.IGNORECASE | re.DOTALL,
            )
        if read_match:
            raw_arg = read_match.group(1).strip()
            extracted = self.skill_manager.execute_skill("web_reader", "read", raw_arg)
            if extracted.startswith(("Web reader couldn't", "I opened ", "Provide an https://")):
                return extracted
            urls = extract_urls_from_text(raw_arg)
            focus = raw_arg
            for u in urls:
                focus = focus.replace(u, " ")
            focus = " ".join(focus.split()).strip() or "Summarize the key points concisely."
            prompt_msg = {
                "role": "user",
                "content": f"{extracted}\n\nUser request: {focus}",
            }
            return self._generate_with_fallback([prompt_msg], system_prompt=WEB_READER_PROMPT)

        return None

    def _handle_coding_command(self, message: str) -> str | None:
        normalized = message.strip()
        lowered = " ".join(normalized.lower().split()).rstrip(" ?.")
        if lowered == "/code":
            return "Use `/code inspect [project]`, `/code test [project]`, `/code diagnose [project]`, `/code plan <goal>`, or `/code fix [goal]`."
        if lowered in {"/code inspect", "inspect project", "inspect this project"}:
            try:
                return self.skill_manager.execute_skill("coding", "inspect", "")
            except ValueError as error:
                return str(error)
        if lowered in {"/code test", "run tests", "run project tests"}:
            try:
                return self.skill_manager.execute_skill("coding", "test", "")
            except ValueError as error:
                return str(error)
        if lowered in {"/code diagnose", "diagnose project", "diagnose tests"}:
            try:
                return self.skill_manager.execute_skill("coding", "diagnose", "")
            except ValueError as error:
                return str(error)

        inspect_match = re.fullmatch(
            r"(?:/code\s+inspect|inspect\s+project)\s+(.+)",
            normalized,
            re.IGNORECASE,
        )
        if inspect_match:
            try:
                return self.skill_manager.execute_skill("coding", "inspect", inspect_match.group(1).strip())
            except ValueError as error:
                return str(error)

        test_match = re.fullmatch(
            r"(?:/code\s+test|run\s+(?:project\s+)?tests\s+(?:for|in))\s+(.+)",
            normalized,
            re.IGNORECASE,
        )
        if test_match:
            try:
                return self.skill_manager.execute_skill("coding", "test", test_match.group(1).strip())
            except ValueError as error:
                return str(error)

        diagnose_match = re.fullmatch(
            r"(?:/code\s+diagnose|diagnose\s+(?:project|tests)(?:\s+(?:for|in))?)\s+(.+)",
            normalized,
            re.IGNORECASE,
        )
        if diagnose_match:
            try:
                return self.skill_manager.execute_skill("coding", "diagnose", diagnose_match.group(1).strip())
            except ValueError as error:
                return str(error)

        fix_match = re.fullmatch(
            r"/code\s+(?:fix|repair)(?:\s+(.+))?",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if fix_match:
            goal = (fix_match.group(1) or "").strip()
            try:
                diagnostic = self.skill_manager.execute_skill("coding", "diagnose", "")
            except ValueError as error:
                return str(error)
            if not goal and ": PASSED" in diagnostic:
                return f"{diagnostic}\n\nAll tests passed cleanly. Provide a specific goal after `/code fix <goal>` if you want to plan an edit."
            repair_goal = (
                f"{goal or 'Fix the failing tests reported below'} using safe file_edit.replace or file_edit.create steps followed by coding.test.\n"
                f"Diagnostics context:\n{diagnostic[:1200]}"
            )
            return self.executor.propose(
                repair_goal[:950],
                lambda messages, prompt: self._generate_with_fallback(messages, prompt, local_only=True),
                self.skill_manager,
            )

        plan_match = re.fullmatch(
            r"/code\s+plan(?:\s+(.+))?",
            normalized,
            re.IGNORECASE | re.DOTALL,
        )
        if plan_match:
            goal = (plan_match.group(1) or "").strip()
            try:
                return self.skill_manager.execute_skill(
                    "coding",
                    "plan",
                    (goal, ""),
                    generate=lambda messages, prompt: self._generate_with_fallback(
                        messages, prompt, local_only=True
                    ),
                )
            except ValueError as error:
                return str(error)
        return None

    @staticmethod
    def _is_system_info_request(message: str) -> bool:
        """Recognize explicit requests for local computer specifications."""
        return re.fullmatch(
            r"(?:please\s+)?(?:show|check|get|tell me)\s+(?:my\s+)?"
            r"(?:pc|computer|system)\s+(?:info|information|specs|specifications|status)",
            message.strip(),
            re.IGNORECASE,
        ) is not None or message.strip().lower() in {
            "system info", "pc info", "computer specs", "my computer specs"
        }

    @classmethod
    def _get_system_info_action(cls, message: str) -> str | None:
        normalized = " ".join(message.strip().lower().replace("’", "'").split()).rstrip(" ?.")
        if not normalized or " and " in normalized:
            return None
        if cls._is_system_info_request(message):
            return "summary"
        if normalized in {
            "battery",
            "battery level",
            "battery status",
            "battery percentage",
            "check battery",
            "check my battery",
            "how much battery",
            "how much battery do i have",
            "am i charging",
            "power status",
        }:
            return "battery"
        if normalized in {
            "open windows",
            "list open windows",
            "what windows are open",
            "what apps are open",
            "active window",
            "current window",
            "what window is active",
        }:
            return "windows"
        if normalized in {
            "wifi status",
            "wi-fi status",
            "check wifi",
            "check my wifi",
            "network status",
            "what wifi am i connected to",
        }:
            return "network"
        return None

    def set_model(self, model: str) -> None:
        """Switch the model used for the active provider (or named provider family)."""
        model = model.strip()
        if not model or any(character.isspace() for character in model):
            raise ValueError("Model names must be a non-empty value without spaces.")
        if self.primary_provider == "gemini" or model.lower().startswith("gemini-"):
            self.gemini_provider.model = model
        else:
            self.model = model

    def set_provider(self, provider: str) -> None:
        """Set the primary provider and use the other provider as fallback."""
        provider = provider.strip().lower()
        if provider not in {"ollama", "gemini"}:
            raise ValueError("Provider must be 'ollama' or 'gemini'.")
        self.primary_provider = provider
        self.fallback_provider = "gemini" if provider == "ollama" else "ollama"

    def request_stop(self) -> None:
        """Signal an in-flight request to stop before fallback retries or saving history."""
        with self._stop_lock:
            self._stop_seq += 1
            if self._active_cancel_event is not None:
                self._active_cancel_event.set()

    def _is_stopped(self) -> bool:
        with self._stop_lock:
            return self._active_cancel_event is not None and self._active_cancel_event.is_set()

    def think(self, message: str) -> str:
        """Serialize requests so console and companion clients share history safely."""
        with self._think_lock:
            cancel_event = threading.Event()
            with self._stop_lock:
                self._active_cancel_event = cancel_event
            try:
                reply = self._think(message)
                if cancel_event.is_set():
                    return "Response stopped."
                return reply
            finally:
                with self._stop_lock:
                    if self._active_cancel_event is cancel_event:
                        self._active_cancel_event = None

    def think_stream(self, message: str) -> Iterator[dict[str, object]]:
        """Stream assistant response tokens live while supporting mid-stream Stop."""
        self._think_lock.acquire()
        cancel_event = threading.Event()
        stream_queue: queue.Queue[dict[str, object]] = queue.Queue()
        with self._stop_lock:
            self._active_cancel_event = cancel_event
            self._active_stream_queue = stream_queue

        def _worker() -> None:
            try:
                reply = self._think(message)
                stream_queue.put({"type": "_done", "reply": reply})
            except Exception as error:
                stream_queue.put({"type": "_done", "reply": f"AI provider failed. {error}"})

        worker = threading.Thread(target=_worker, name="nova-think-stream", daemon=True)
        worker.start()

        emitted_tokens: list[str] = []
        final_reply = ""
        completed = False
        try:
            while not completed:
                drained_any = False
                while not stream_queue.empty():
                    drained_any = True
                    event = stream_queue.get_nowait()
                    if event.get("type") == "token":
                        delta = str(event.get("text") or "")
                        if delta:
                            emitted_tokens.append(delta)
                            yield {"type": "token", "text": delta}
                    elif event.get("type") == "_done":
                        final_reply = str(event.get("reply") or "")
                        completed = True
                if completed or cancel_event.is_set():
                    break
                if drained_any:
                    continue
                try:
                    event = stream_queue.get(timeout=0.05)
                except queue.Empty:
                    if not worker.is_alive() and stream_queue.empty():
                        break
                    continue
                if event.get("type") == "token":
                    delta = str(event.get("text") or "")
                    if delta:
                        emitted_tokens.append(delta)
                        yield {"type": "token", "text": delta}
                elif event.get("type") == "_done":
                    final_reply = str(event.get("reply") or "")
                    completed = True

            while not stream_queue.empty():
                event = stream_queue.get_nowait()
                if event.get("type") == "token":
                    delta = str(event.get("text") or "")
                    if delta:
                        emitted_tokens.append(delta)
                        yield {"type": "token", "text": delta}
                elif event.get("type") == "_done" and not completed:
                    final_reply = str(event.get("reply") or "")
                    completed = True

            if cancel_event.is_set():
                partial = "".join(emitted_tokens).strip()
                reply_text = partial if partial else "Response stopped."
                yield {"type": "done", "reply": reply_text, "stopped": True, "model": self.model}
                return

            if not emitted_tokens and final_reply:
                yield {"type": "token", "text": final_reply}
            reply_text = final_reply if completed else "".join(emitted_tokens).strip() or "Response stopped."
            yield {"type": "done", "reply": reply_text, "stopped": False, "model": self.model}
        finally:
            cancel_event.set()
            worker.join(timeout=1.0)
            with self._stop_lock:
                if self._active_cancel_event is cancel_event:
                    self._active_cancel_event = None
                if self._active_stream_queue is stream_queue:
                    self._active_stream_queue = None
            self._think_lock.release()

    def _think(self, message: str) -> str:
        """
        Send the user's message to the AI model
        and return its response.
        """

        user_message = {"role": "user", "content": message}
        request_messages = [*self.messages, user_message]

        plan_goal = self._get_plan_goal(message)
        if plan_goal is not None:
            reply = self.planner.plan(
                plan_goal,
                lambda messages, prompt: self._generate_with_fallback(
                    messages, prompt, local_only=True
                ),
            )
            self._record_turn(user_message, reply)
            return reply

        agent_reply = self._handle_agent_command(message)
        if agent_reply is not None:
            self._record_turn(user_message, agent_reply)
            return agent_reply

        session_outcome = self._handle_session_command(message)
        if session_outcome is not None:
            reply, should_record = session_outcome
            if should_record:
                self._record_turn(user_message, reply)
            return reply

        kb_reply = self._handle_knowledge_command(message)
        if kb_reply is not None:
            self._record_turn(user_message, kb_reply)
            return kb_reply

        clipboard_action = self._get_clipboard_action(message)
        if clipboard_action is not None:
            action, value = clipboard_action
            try:
                reply = self.skill_manager.execute_skill("clipboard", action, value)
            except (RuntimeError, ValueError) as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        weather_location = self._get_weather_location(message)
        if weather_location is not None:
            try:
                reply = self.skill_manager.execute_skill("weather", weather_location)
            except ValueError as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        share_action = self._get_file_share_action(message)
        if share_action is not None:
            action, value = share_action
            try:
                reply = self.skill_manager.execute_skill("file_share", action, value)
            except ValueError as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        file_editor_action = self._get_file_editor_action(message)
        if file_editor_action is not None:
            action, value = file_editor_action
            try:
                reply = self.skill_manager.execute_skill("file_editor", action, value)
            except (OSError, ValueError) as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        system_ctrl_action = self._get_system_control_action(message)
        if system_ctrl_action is not None:
            action, value = system_ctrl_action
            try:
                reply = self.skill_manager.execute_skill("system_control", action, value)
            except (OSError, RuntimeError, ValueError) as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        vision_reply = self._handle_vision_command(message)
        if vision_reply is not None:
            self._record_turn(user_message, vision_reply)
            return vision_reply

        coding_reply = self._handle_coding_command(message)
        if coding_reply is not None:
            self._record_turn(user_message, coding_reply)
            return coding_reply

        if message.strip().lower() == "/web search":
            reply = "Add a search query, for example: `/web search latest Python release`."
            self._record_turn(user_message, reply)
            return reply

        workspace_reply = self._handle_workspace_command(message)
        if workspace_reply is not None:
            self._record_turn(user_message, workspace_reply)
            return workspace_reply

        sys_info_action = self._get_system_info_action(message)
        if sys_info_action is not None:
            reply = self.skill_manager.execute_skill("system_info", sys_info_action)
            self._record_turn(user_message, reply)
            return reply

        read_path = self._get_read_file_path(message)
        if read_path is not None:
            reply = self.skill_manager.execute_skill("file_search", read_path, "read_path")
            self._record_turn(user_message, reply)
            return reply

        read_query = self._get_read_file_query(message)
        if read_query is not None:
            try:
                reply = self.skill_manager.execute_skill("file_search", read_query, "read")
            except ValueError as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        file_path = self._get_open_file_path(message)
        if file_path is not None:
            reply = self.skill_manager.execute_skill("file_search", file_path, "open_path")
            self._record_turn(user_message, reply)
            return reply

        note_action = self._get_note_action(message)
        if note_action is not None:
            action, value = note_action
            try:
                reply = self.skill_manager.execute_skill("notes", action, value)
            except (TypeError, ValueError) as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        reminder_action = self._get_reminder_action(message)
        if reminder_action is not None:
            action, value = reminder_action
            try:
                reply = self.skill_manager.execute_skill("reminders", action, value)
            except (TypeError, ValueError) as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        memory_action = self._get_memory_action(message)
        if memory_action is not None:
            action, value = memory_action
            reply = self.skill_manager.execute_skill("memory", action, value)
            self._record_turn(user_message, reply)
            return reply

        expression = self._get_calculation(message)
        if expression is not None:
            try:
                reply = self.skill_manager.execute_skill("calculator", expression)
            except ValueError as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        if self._is_date_request(message):
            reply = self.skill_manager.execute_skill("date")
            self._record_turn(user_message, reply)
            return reply

        if self._is_time_request(message):
            reply = self.skill_manager.execute_skill("time")
            self._record_turn(user_message, reply)
            return reply

        pc_action = self._get_pc_action(message)
        if pc_action is not None:
            action, target = pc_action
            try:
                reply = self.skill_manager.execute_skill("computer", action, target)
            except (OSError, RuntimeError, ValueError) as error:
                reply = f"I couldn't complete that desktop action: {error}"
            self._record_turn(user_message, reply)
            return reply

        project_action = self._get_project_action(message)
        if project_action is not None:
            action, value = project_action
            try:
                reply = self.skill_manager.execute_skill("projects", action, value)
            except (OSError, ValueError) as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        video_action = self._get_video_play_action(message)
        if video_action is not None:
            source, video_query = video_action
            try:
                if source == "local":
                    reply = self.skill_manager.execute_skill("file_search", video_query, "play_local")
                elif source == "youtube":
                    reply = self.skill_manager.execute_skill("computer", "play_youtube", video_query)
                else:
                    local_reply = ""
                    if (
                        not getattr(self, "_sessions_disabled", False)
                        and hasattr(self.skill_manager.get_skill("file_search"), "_find_matches")
                    ):
                        local_reply = self.skill_manager.execute_skill(
                            "file_search", video_query, "play_if_found"
                        )
                    if isinstance(local_reply, str) and local_reply.strip():
                        reply = local_reply
                    else:
                        reply = self.skill_manager.execute_skill(
                            "computer", "play_youtube", video_query
                        )
            except (OSError, RuntimeError, ValueError) as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        file_skill = self.skill_manager.get_skill("file_search")
        pending_matches = getattr(file_skill, "_last_matches", None)
        if pending_matches and not getattr(self, "_sessions_disabled", False):
            sel = self._get_file_selection_action(message)
            if sel is not None:
                sel_mode, idx = sel
                if sel_mode == "last":
                    sel_mode = getattr(file_skill, "_last_action", "open")
                skill_action = "read_index" if sel_mode == "read" else "open_index"
                reply = self.skill_manager.execute_skill("file_search", str(idx), skill_action)
                self._record_turn(user_message, reply)
                return reply

        open_file_query = self._get_open_file_query(message)
        if open_file_query is not None:
            try:
                reply = self.skill_manager.execute_skill(
                    "file_search", open_file_query, "open"
                )
            except ValueError as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        file_query = self._get_file_search_query(message)
        if file_query is not None:
            try:
                reply = self.skill_manager.execute_skill("file_search", file_query)
            except ValueError as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        bare_read = self._get_bare_read_query(message)
        if (
            bare_read is not None
            and not getattr(self, "_sessions_disabled", False)
            and hasattr(self.skill_manager.get_skill("file_search"), "_find_matches")
        ):
            action = "read" if self._has_local_device_hint(message) else "read_if_found"
            try:
                reply = self.skill_manager.execute_skill("file_search", bare_read, action)
            except ValueError as error:
                reply = str(error)
            if isinstance(reply, str) and reply.strip():
                self._record_turn(user_message, reply)
                return reply

        bare_open = self._get_bare_open_query(message)
        if bare_open is not None and not getattr(self, "_sessions_disabled", False):
            if hasattr(self.skill_manager.get_skill("file_search"), "_find_matches"):
                action = "open" if self._has_local_device_hint(message) else "open_if_found"
                try:
                    reply = self.skill_manager.execute_skill("file_search", bare_open, action)
                except ValueError as error:
                    reply = str(error)
                if isinstance(reply, str) and reply.strip():
                    self._record_turn(user_message, reply)
                    return reply
            comp_skill = self.skill_manager.get_skill("computer")
            comp_ctrl = getattr(comp_skill, "controller", None)
            if comp_ctrl is not None and hasattr(comp_ctrl, "can_launch_app") and comp_ctrl.can_launch_app(bare_open):
                try:
                    reply = self.skill_manager.execute_skill("computer", "open_app", bare_open)
                except (OSError, RuntimeError, ValueError) as error:
                    reply = f"I couldn't open '{bare_open}': {error}"
                self._record_turn(user_message, reply)
                return reply

        web_reader_reply = self._handle_web_reader_command(message)
        if web_reader_reply is not None:
            self._record_turn(user_message, web_reader_reply)
            return web_reader_reply

        web_query = self._get_web_search_query(message)
        if web_query is not None:
            try:
                reply = self.gemini_provider.search_web(web_query, SYSTEM_PROMPT)
            except GeminiProviderError as error:
                reply = str(error)
            self._record_turn(user_message, reply)
            return reply

        if should_enable_tools(message):
            reply = self._generate_with_tools(request_messages, message)
        else:
            reply = self._generate_with_fallback(request_messages)

        self._record_turn(user_message, reply)
        return reply

    @staticmethod
    def _extract_stream_chunk_text(chunk: object) -> str:
        if isinstance(chunk, dict):
            msg = chunk.get("message")
            if isinstance(msg, dict):
                return str(msg.get("content") or "")
            return str(chunk.get("response") or "")
        msg_obj = getattr(chunk, "message", None)
        if msg_obj is not None:
            return str(getattr(msg_obj, "content", "") or "")
        return str(getattr(chunk, "response", "") or "")

    def _build_memory_context(self, query: str) -> str:
        if self._sessions_disabled or not isinstance(query, str) or not query.strip():
            return ""
        snippets: list[str] = []

        memory_skill = self.skill_manager.get_skill("memory")
        if isinstance(memory_skill, MemorySkill) and memory_skill.memory is not None:
            try:
                hits = memory_skill.memory.recall_relevant(query, limit=3)
            except Exception:
                hits = []
            for item in hits:
                content = " ".join(str(item.get("content", "")).split())
                if content:
                    snippets.append(f"- Memory: {content[:240]}")

        if self._conversation_store is not None and hasattr(self._conversation_store, "search_turns"):
            try:
                turn_hits = self._conversation_store.search_turns(query, limit=2)
            except Exception:
                turn_hits = []
            for item in turn_hits:
                text = " ".join(str(item.get("content", "")).split())
                session_name = str(item.get("session_name") or "Past chat")
                if text:
                    snippets.append(f"- Past session '{session_name}': {text[:220]}")

        if not snippets:
            return ""
        joined = "\n".join(snippets[:4])
        if len(joined) > 900:
            joined = joined[:897] + "..."
        return (
            "Relevant saved memories and prior conversation context "
            "(use only when helpful to the user's question):\n"
            + joined
        )

    def _generate_with_fallback(
        self,
        messages: list[dict[str, str]],
        system_prompt: str = SYSTEM_PROMPT,
        local_only: bool = False,
    ) -> str:
        effective_system_prompt = system_prompt
        if system_prompt == SYSTEM_PROMPT and messages:
            last_user = next(
                (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
                "",
            )
            memory_context = self._build_memory_context(last_user)
            if memory_context:
                effective_system_prompt = f"{system_prompt}\n\n{memory_context}"

        providers = ["ollama"] if local_only else [self.primary_provider]
        if not local_only and self.fallback_provider:
            providers.append(self.fallback_provider)

        stream_q = self._active_stream_queue
        failures = []
        for provider in providers:
            if self._is_stopped():
                return "Response stopped."
            try:
                if provider == "ollama":
                    provider_messages = list(messages)
                    if provider_messages and provider_messages[0].get("role") == "system":
                        provider_messages[0] = {
                            "role": "system", "content": effective_system_prompt
                        }
                    else:
                        provider_messages.insert(
                            0, {"role": "system", "content": effective_system_prompt}
                        )
                    if stream_q is not None:
                        stream = chat(
                            model=self.model,
                            messages=provider_messages,
                            stream=True,
                        )
                        collected: list[str] = []
                        try:
                            for chunk in stream:
                                if self._is_stopped():
                                    return "".join(collected).strip() or "Response stopped."
                                delta = self._extract_stream_chunk_text(chunk)
                                if delta:
                                    collected.append(delta)
                                    stream_q.put({"type": "token", "text": delta})
                        finally:
                            close_fn = getattr(stream, "close", None)
                            if callable(close_fn):
                                try:
                                    close_fn()
                                except Exception:
                                    pass
                        return "".join(collected)
                    response = chat(
                        model=self.model,
                        messages=provider_messages,
                    )
                    if self._is_stopped():
                        return "Response stopped."
                    return response.message.content
                reply = self.gemini_provider.generate(messages, effective_system_prompt)
                if self._is_stopped():
                    return "Response stopped."
                if stream_q is not None and reply:
                    stream_q.put({"type": "token", "text": reply})
                return reply
            except OLLAMA_TRANSPORT_ERRORS:
                failures.append(
                    "Ollama: I can't connect to the Ollama service. Start the Ollama app or service, then try again."
                )
            except ResponseError as error:
                if error.status_code == 404 or "not found" in error.error.lower():
                    failures.append(
                        f"Ollama: model '{self.model}' is missing; install it with "
                        f"`ollama pull {self.model}`."
                    )
                else:
                    failures.append(f"Ollama: request failed: {error.error}")
            except RequestError as error:
                failures.append(f"Ollama: Ollama rejected that request: {error.error}")
            except GeminiProviderError as error:
                failures.append(f"Gemini: {error}")

        if len(failures) == 1:
            return "AI provider failed. " + failures[0]
        return "Both AI providers failed. " + " ".join(failures)

    def _generate_with_tools(
        self,
        messages: list[dict[str, str]],
        user_text: str,
    ) -> str:
        """Run bounded native/JSON multi-tool calling before synthesizing the final response."""
        effective_system_prompt = f"{SYSTEM_PROMPT}\n\n{TOOL_PROMPT_INSTRUCTIONS}"
        memory_context = self._build_memory_context(user_text)
        if memory_context:
            effective_system_prompt = f"{effective_system_prompt}\n\n{memory_context}"

        providers = [self.primary_provider]
        if self.fallback_provider:
            providers.append(self.fallback_provider)

        stream_q = self._active_stream_queue
        failures: list[str] = []
        for provider in providers:
            if self._is_stopped():
                return "Response stopped."
            try:
                working_ollama: list[dict[str, Any]] = list(messages)
                if working_ollama and working_ollama[0].get("role") == "system":
                    working_ollama[0] = {"role": "system", "content": effective_system_prompt}
                else:
                    working_ollama.insert(0, {"role": "system", "content": effective_system_prompt})
                working_gemini: list[dict[str, str]] = [
                    dict(m) for m in messages if m.get("role") != "system"
                ]

                for _round in range(MAX_TOOL_ROUNDS):
                    if self._is_stopped():
                        return "Response stopped."
                    if provider == "ollama":
                        try:
                            response = chat(
                                model=self.model,
                                messages=working_ollama,
                                tools=OLLAMA_TOOL_DEFS,
                            )
                        except TypeError:
                            response = chat(
                                model=self.model,
                                messages=working_ollama,
                            )
                        except ResponseError as err:
                            if "tool" in str(getattr(err, "error", "")).lower():
                                response = chat(
                                    model=self.model,
                                    messages=working_ollama,
                                )
                            else:
                                raise
                    else:
                        response = self.gemini_provider.generate(
                            working_gemini,
                            effective_system_prompt,
                        )

                    calls, text = extract_tool_calls(response)
                    if not calls:
                        if self._is_stopped():
                            return "Response stopped."
                        if stream_q is not None and text:
                            stream_q.put({"type": "token", "text": text})
                        return text

                    raw_msg = getattr(response, "message", None)
                    native_calls = getattr(raw_msg, "tool_calls", None) if raw_msg is not None else None
                    assistant_entry: dict[str, Any] = {"role": "assistant", "content": text}
                    if native_calls:
                        assistant_entry["tool_calls"] = native_calls
                    working_ollama.append(assistant_entry)
                    working_gemini.append(
                        {
                            "role": "assistant",
                            "content": text or f"Calling tools: {', '.join(c.name for c in calls)}",
                        }
                    )

                    result_summaries: list[str] = []
                    for call in calls:
                        if self._is_stopped():
                            return "Response stopped."
                        result = execute_tool_call(call, self.skill_manager, self.executor)
                        working_ollama.append({"role": "tool", "name": call.name, "content": result})
                        result_summaries.append(f"[Tool Result - {call.name}]:\n{result}")
                    working_gemini.append({"role": "user", "content": "\n\n".join(result_summaries)})

                # Final synthesis turn after tool rounds.
                if provider == "ollama":
                    if stream_q is not None:
                        stream = chat(
                            model=self.model,
                            messages=working_ollama,
                            stream=True,
                        )
                        collected: list[str] = []
                        try:
                            for chunk in stream:
                                if self._is_stopped():
                                    return "".join(collected).strip() or "Response stopped."
                                delta = self._extract_stream_chunk_text(chunk)
                                if delta:
                                    collected.append(delta)
                                    stream_q.put({"type": "token", "text": delta})
                        finally:
                            close_fn = getattr(stream, "close", None)
                            if callable(close_fn):
                                try:
                                    close_fn()
                                except Exception:
                                    pass
                        return "".join(collected)
                    final_resp = chat(model=self.model, messages=working_ollama)
                    return str(getattr(final_resp.message, "content", "") or "")

                final_gemini = self.gemini_provider.generate(
                    working_gemini,
                    effective_system_prompt,
                )
                if stream_q is not None and final_gemini:
                    stream_q.put({"type": "token", "text": final_gemini})
                return final_gemini
            except OLLAMA_TRANSPORT_ERRORS:
                failures.append(
                    "Ollama: I can't connect to the Ollama service. Start the Ollama app or service, then try again."
                )
            except ResponseError as error:
                if error.status_code == 404 or "not found" in error.error.lower():
                    failures.append(
                        f"Ollama: model '{self.model}' is missing; install it with "
                        f"`ollama pull {self.model}`."
                    )
                else:
                    failures.append(f"Ollama: request failed: {error.error}")
            except RequestError as error:
                failures.append(f"Ollama: Ollama rejected that request: {error.error}")
            except GeminiProviderError as error:
                failures.append(f"Gemini: {error}")

        if len(failures) == 1:
            return "AI provider failed. " + failures[0]
        return "Both AI providers failed. " + " ".join(failures)

    def _record_turn(self, user_message: dict[str, str], reply: str) -> None:
        """Add a completed user and assistant exchange to this session."""
        if self._is_stopped():
            return
        self.messages.extend([user_message, {"role": "assistant", "content": reply}])
