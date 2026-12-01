"""Google Calendar API + iCal feed + local SQLite event scheduler skill for NOVA."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterator
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.skills.google_workspace import GoogleAuthError, GoogleWorkspaceAuth
from app.utils.paths import get_app_root


def _parse_iso_datetime(raw: str) -> datetime:
    cleaned = str(raw or "").strip()
    if not cleaned:
        raise ValueError("Provide a date/time like `2026-12-02 14:00` or `2026-12-02T14:00`.")
    normalized = cleaned.replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.astimezone() if dt.tzinfo is None else dt
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(normalized)
        return dt.astimezone() if dt.tzinfo is None else dt
    except ValueError as error:
        raise ValueError("Use date/time format `YYYY-MM-DD HH:MM` (e.g. `2026-12-02 15:00`).") from error


def _parse_ics_datetime(raw_value: str) -> datetime | None:
    text = raw_value.strip()
    is_utc = text.endswith("Z")
    core = text.rstrip("Z")
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M", "%Y%m%d"):
        try:
            dt = datetime.strptime(core, fmt)
            if is_utc:
                return dt.replace(tzinfo=timezone.utc).astimezone()
            return dt.astimezone()
        except ValueError:
            continue
    return None


def parse_ics_events(ics_text: str) -> list[dict[str, str]]:
    """Parse VEVENT items from a standard iCalendar feed safely using stdlib."""
    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text or "")
    events: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw_line in unfolded.splitlines():
        line = raw_line.strip()
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT":
            if current and current.get("summary") and current.get("start"):
                events.append(current)
            current = None
        elif current is not None and ":" in line:
            key_part, val = line.split(":", 1)
            key = key_part.split(";", 1)[0].upper()
            if key == "SUMMARY":
                current["summary"] = val.replace("\\n", " ").replace("\\,", ",").strip()[:180]
            elif key == "DTSTART":
                dt = _parse_ics_datetime(val)
                if dt is not None:
                    current["start"] = dt.isoformat(timespec="minutes")
            elif key == "DTEND":
                dt = _parse_ics_datetime(val)
                if dt is not None:
                    current["end"] = dt.isoformat(timespec="minutes")
            elif key == "LOCATION":
                current["location"] = val.replace("\\,", ",").strip()[:120]
    return events


class CalendarSkill:
    """Manage Google Calendar (OAuth REST API or .ics) plus offline SQLite events."""

    def __init__(
        self,
        database_path: str | Path | None = None,
        auth: GoogleWorkspaceAuth | None = None,
        fetch_ics_fn=None,
    ):
        db_p = Path(database_path) if database_path is not None else (get_app_root() / "data" / "nova_calendar.sqlite3")
        self.database_path = db_p
        self.auth = auth or GoogleWorkspaceAuth(data_dir=self.database_path.parent)
        self._fetch_ics_fn = fetch_ics_fn
        self._schema_ready = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.database_path)
        try:
            if not self._schema_ready:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS calendar_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title TEXT NOT NULL,
                        start_iso TEXT NOT NULL,
                        end_iso TEXT NOT NULL,
                        location TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT 'local',
                        created_at TEXT NOT NULL
                    )
                    """
                )
                self._schema_ready = True
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _list_local_events(self, start_window: datetime, end_window: datetime) -> list[dict[str, str]]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, title, start_iso, end_iso, location, source FROM calendar_events ORDER BY start_iso"
            ).fetchall()
        out: list[dict[str, str]] = []
        for row in rows:
            try:
                ev_start = _parse_iso_datetime(str(row["start_iso"]))
            except ValueError:
                continue
            if start_window <= ev_start <= end_window:
                out.append(
                    {
                        "title": str(row["title"]),
                        "start": ev_start.isoformat(timespec="minutes"),
                        "end": str(row["end_iso"]),
                        "location": str(row["location"] or ""),
                        "source": str(row["source"] or "local"),
                    }
                )
        return out

    def _list_google_api_events(self, start_window: datetime, end_window: datetime) -> list[dict[str, str]]:
        if not self.auth.status().get("google_connected"):
            return []
        url = (
            "https://www.googleapis.com/calendar/v3/calendars/primary/events"
            f"?timeMin={quote(start_window.isoformat(), safe='')}"
            f"&timeMax={quote(end_window.isoformat(), safe='')}"
            "&singleEvents=true&orderBy=startTime&maxResults=25"
        )
        data = self.auth.api_json("GET", url)
        out: list[dict[str, str]] = []
        for item in data.get("items") or []:
            start_obj = item.get("start") or {}
            end_obj = item.get("end") or {}
            raw_start = str(start_obj.get("dateTime") or start_obj.get("date") or "").strip()
            raw_end = str(end_obj.get("dateTime") or end_obj.get("date") or raw_start).strip()
            if not raw_start:
                continue
            out.append(
                {
                    "title": str(item.get("summary") or "(Untitled)")[:180],
                    "start": raw_start,
                    "end": raw_end,
                    "location": str(item.get("location") or "")[:120],
                    "source": "google",
                }
            )
        return out

    def _list_ics_events(self, start_window: datetime, end_window: datetime) -> list[dict[str, str]]:
        ics_url = os.getenv("NOVA_GOOGLE_CALENDAR_ICS_URL", "").strip()
        if not ics_url and self._fetch_ics_fn is None:
            return []
        try:
            if self._fetch_ics_fn is not None:
                raw_ics = str(self._fetch_ics_fn())
            else:
                if not ics_url.startswith("https://"):
                    return []
                req = Request(ics_url, headers={"User-Agent": "NOVA-Calendar/1.0"})
                with urlopen(req, timeout=8) as resp:
                    raw_ics = resp.read(512 * 1024).decode("utf-8", errors="replace")
        except (OSError, URLError, ValueError):
            return []

        out: list[dict[str, str]] = []
        for ev in parse_ics_events(raw_ics):
            try:
                ev_dt = _parse_iso_datetime(ev["start"])
            except ValueError:
                continue
            if start_window <= ev_dt <= end_window:
                out.append(
                    {
                        "title": ev["summary"],
                        "start": ev_dt.isoformat(timespec="minutes"),
                        "end": ev.get("end") or ev_dt.isoformat(timespec="minutes"),
                        "location": ev.get("location", ""),
                        "source": "ics",
                    }
                )
        return out

    def list_events(self, days: int = 1) -> tuple[list[dict[str, str]], list[str]]:
        now = datetime.now().astimezone()
        start_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_window = start_day + timedelta(days=max(1, min(int(days), 14))) - timedelta(seconds=1)
        warnings: list[str] = []
        merged: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()

        try:
            google_events = self._list_google_api_events(start_day, end_window)
        except GoogleAuthError as err:
            google_events = []
            warnings.append(str(err))

        for item in (*google_events, *self._list_ics_events(start_day, end_window), *self._list_local_events(start_day, end_window)):
            key = (item["title"].lower(), item["start"][:16])
            if key not in seen:
                seen.add(key)
                merged.append(item)

        merged.sort(key=lambda item: item["start"])
        return merged, warnings

    def create_event(
        self,
        title: str,
        start_raw: str,
        end_raw: str | None = None,
        location: str = "",
    ) -> str:
        clean_title = " ".join(str(title or "").split()).strip()[:180]
        if not clean_title:
            raise ValueError("Provide an event title, e.g. `/calendar add Team Sync | 2026-12-02 15:00`.")
        start_dt = _parse_iso_datetime(start_raw)
        end_dt = start_dt + timedelta(hours=1)
        if end_raw and str(end_raw).strip():
            end_token = str(end_raw).strip().lower()
            dur_match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)", end_token)
            if dur_match:
                amount = float(dur_match.group(1))
                unit = dur_match.group(2)
                delta = timedelta(hours=amount) if unit.startswith("h") else timedelta(minutes=amount)
                end_dt = start_dt + delta
            else:
                end_dt = _parse_iso_datetime(end_raw)
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(minutes=30)
        clean_loc = " ".join(str(location or "").split()).strip()[:120]

        synced_google = False
        if self.auth.status().get("google_connected"):
            try:
                self.auth.api_json(
                    "POST",
                    "https://www.googleapis.com/calendar/v3/calendars/primary/events",
                    payload={
                        "summary": clean_title,
                        "location": clean_loc,
                        "start": {"dateTime": start_dt.isoformat()},
                        "end": {"dateTime": end_dt.isoformat()},
                    },
                )
                synced_google = True
            except GoogleAuthError:
                pass

        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO calendar_events (title, start_iso, end_iso, location, source, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_title,
                    start_dt.isoformat(timespec="minutes"),
                    end_dt.isoformat(timespec="minutes"),
                    clean_loc,
                    "google+local" if synced_google else "local",
                    now_iso,
                ),
            )
        target = "Google Calendar & local schedule" if synced_google else "local calendar"
        return f"Scheduled '{clean_title}' on {start_dt.strftime('%Y-%m-%d %H:%M')} in your {target}."

    def find_free_slots_today(self) -> str:
        events, warnings = self.list_events(days=1)
        now = datetime.now().astimezone()
        day_start = max(now.replace(minute=0, second=0, microsecond=0), now.replace(hour=9, minute=0, second=0, microsecond=0))
        day_end = now.replace(hour=20, minute=0, second=0, microsecond=0)
        if day_start >= day_end:
            return "Daytime scheduling hours (09:00–20:00) have ended for today."

        busy: list[tuple[datetime, datetime]] = []
        for ev in events:
            try:
                st = _parse_iso_datetime(ev["start"])
                en = _parse_iso_datetime(ev.get("end") or ev["start"])
                if en <= st:
                    en = st + timedelta(hours=1)
                busy.append((st, en))
            except ValueError:
                continue
        busy.sort()

        slots: list[str] = []
        cursor = day_start
        for st, en in busy:
            if st > cursor + timedelta(minutes=25):
                slots.append(f"- {cursor.strftime('%H:%M')} to {min(st, day_end).strftime('%H:%M')}")
            if en > cursor:
                cursor = en
        if cursor + timedelta(minutes=25) <= day_end:
            slots.append(f"- {cursor.strftime('%H:%M')} to {day_end.strftime('%H:%M')}")

        note = f"\n(Note: {warnings[0]})" if warnings else ""
        if not slots:
            return f"Your calendar looks packed through 20:00 today.{note}"
        return "Open windows today:\n" + "\n".join(slots) + note

    def execute(self, action: str = "today", value: Any = None) -> str:
        act = str(action or "today").strip().lower()
        if act in {"today", "upcoming", "week", "list"}:
            days = 7 if act in {"upcoming", "week"} else 1
            events, warnings = self.list_events(days=days)
            label = "Upcoming events (next 7 days):" if days > 1 else "Today's schedule:"
            if not events:
                base = "Your schedule is clear today." if days == 1 else "No upcoming events in the next 7 days."
                return f"{base} ({warnings[0]})" if warnings else base
            lines = [label]
            for ev in events:
                try:
                    dt = _parse_iso_datetime(ev["start"])
                    when = dt.strftime("%a %b %d, %H:%M") if days > 1 else dt.strftime("%H:%M")
                except ValueError:
                    when = ev["start"]
                loc = f" @ {ev['location']}" if ev.get("location") else ""
                lines.append(f"- {when}: {ev['title']}{loc}")
            if warnings:
                lines.append(f"(Google sync note: {warnings[0]})")
            return "\n".join(lines)

        if act == "free":
            return self.find_free_slots_today()

        if act == "create":
            if isinstance(value, str) and "|" in value:
                value = [part.strip() for part in value.split("|")]
            if isinstance(value, (tuple, list)) and len(value) >= 2:
                title = str(value[0])
                start_raw = str(value[1])
                end_raw = str(value[2]) if len(value) >= 3 and value[2] else None
                location = str(value[3]) if len(value) >= 4 and value[3] else ""
                return self.create_event(title, start_raw, end_raw, location)
            raise ValueError("Use `/calendar add <title> | <YYYY-MM-DD HH:MM>`.")

        raise ValueError("Supported calendar actions: today, upcoming, free, create.")
