"""Proactive Jarvis-style daily briefing combining time, weather, calendar, reminders, and inbox."""

from __future__ import annotations

from datetime import datetime
import os

from app.skills.calendar_skill import CalendarSkill
from app.skills.email_skill import EmailSkill
from app.skills.weather_skill import WeatherSkill


class BriefingSkill:
    """Assemble a concise, high-signal morning/daily summary from live NOVA skills."""

    def __init__(
        self,
        calendar_skill: CalendarSkill | None = None,
        email_skill: EmailSkill | None = None,
        weather_skill: WeatherSkill | None = None,
        reminders_skill=None,
    ):
        self.calendar_skill = calendar_skill or CalendarSkill()
        self.email_skill = email_skill or EmailSkill()
        self.weather_skill = weather_skill or WeatherSkill()
        self.reminders_skill = reminders_skill

    @staticmethod
    def _greeting(hour: int) -> str:
        if hour < 12:
            return "Good morning"
        if hour < 17:
            return "Good afternoon"
        return "Good evening"

    def execute(self, action: str = "daily", value: str | None = None) -> str:
        now = datetime.now()
        sections = [f"{self._greeting(now.hour)} — Briefing for {now.strftime('%A, %B %d, %Y (%I:%M %p)')}:"]

        city = (str(value or "").strip() or os.getenv("NOVA_DEFAULT_CITY", "").strip())
        if city:
            try:
                weather_line = self.weather_skill.execute(city)
                sections.append(f"Weather ({city}):\n{weather_line}")
            except Exception:
                pass

        try:
            agenda = self.calendar_skill.execute("today")
            sections.append(f"Schedule:\n{agenda}")
        except Exception:
            pass

        if self.reminders_skill is not None:
            try:
                due_text = self.reminders_skill.execute("due")
                sections.append(f"Reminders:\n{due_text}")
            except Exception:
                pass

        if self.email_skill.is_configured():
            try:
                inbox_summary = self.email_skill.execute("unread")
                sections.append(f"Inbox:\n{inbox_summary}")
            except Exception as error:
                sections.append(f"Inbox: {error}")

        return "\n\n".join(sections)
