"""Calendar from an iCalendar (.ics) source: a local file or an https URL.

Works offline with a local file. Most calendar apps can export or publish
an .ics feed (Google Calendar: Settings > "Secret address in iCal format").
Adding events is allowed only for a local file with settings.writable: true.

Limits, stated plainly: recurring events (RRULE) show only their first
occurrence, and time zones are resolved with the system's zoneinfo data.
"""
from __future__ import annotations

import re
import threading
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

from plugins.api import Plugin, PluginConfigError, PluginManifest, SkillError, SkillSpec, ok
from plugins.builtin._http import new_session, request

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _unescape(value: str) -> str:
    return (value.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",")
            .replace("\\;", ";").replace("\\\\", "\\"))


def _escape(value: str) -> str:
    return (value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\n", "\\n"))


def parse_ics_datetime(value: str, params: dict[str, str]) -> tuple[datetime, bool]:
    """Returns (aware datetime in local time, all_day)."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        d = datetime.strptime(value[:8], "%Y%m%d")
        return d.astimezone(), True
    utc = value.endswith("Z")
    dt = datetime.strptime(value.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    if utc:
        dt = dt.replace(tzinfo=timezone.utc)
    elif params.get("TZID") and ZoneInfo is not None:
        try:
            dt = dt.replace(tzinfo=ZoneInfo(params["TZID"]))
        except Exception:
            pass  # unknown zone name: treat as local time
    return dt.astimezone(), False


def parse_ics(text: str) -> list[dict]:
    events, current = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT":
            if current is not None and "start" in current:
                events.append(current)
            current = None
            continue
        if current is None or ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, *raw_params = head.split(";")
        params = dict(p.split("=", 1) for p in raw_params if "=" in p)
        name = name.upper()
        try:
            if name == "DTSTART":
                current["start"], current["all_day"] = parse_ics_datetime(value, params)
            elif name == "DTEND":
                current["end"], _ = parse_ics_datetime(value, params)
            elif name == "SUMMARY":
                current["title"] = _unescape(value)
            elif name == "LOCATION":
                current["location"] = _unescape(value)
            elif name == "RRULE":
                current["recurring"] = True
        except ValueError:
            continue  # one malformed property doesn't drop the whole calendar
    return events


class CalendarPlugin(Plugin):
    manifest = PluginManifest(
        name="calendar", version="1.0.0", api_version="1.0",
        description="Read upcoming events from an iCalendar source; optionally add events.",
        capabilities=frozenset({"calendar.read", "calendar.write", "network"}),
        config_defaults={"source": "", "writable": False},
    )

    def __init__(self, session=None, now=None):
        super().__init__()
        self.session = session or new_session()
        self.now = now or (lambda: datetime.now().astimezone())
        self._write_lock = threading.Lock()

    def configure(self, ctx):
        super().configure(ctx)
        self.source = str(ctx.setting("source") or "").strip()
        if not self.source:
            raise PluginConfigError("calendar: settings.source must name an .ics file or URL")
        self.is_url = self.source.startswith(("http://", "https://", "webcal://"))
        if self.is_url:
            self.source = self.source.replace("webcal://", "https://", 1)
        self.writable = bool(ctx.setting("writable")) and not self.is_url

    def active_capabilities(self):
        caps = {"calendar.read"}
        if self.is_url:
            caps.add("network")
        if self.writable:
            caps.add("calendar.write")
        return frozenset(caps)

    def skills(self):
        read_caps = frozenset({"calendar.read"} | ({"network"} if self.is_url else set()))
        specs = [SkillSpec(
            name="calendar_upcoming",
            description="List the user's calendar events from now until a number of days ahead.",
            parameters={"type": "object", "properties": {
                "days": {"type": "integer", "description": "How many days ahead (1-31), default 7"}}},
            handler=self.upcoming,
            markers=("calendar", "schedule", "meeting", "appointment", "agenda", "calendar mein",
                     "कैलेंडर"),
            capabilities=read_caps,
        )]
        if self.writable:
            specs.append(SkillSpec(
                name="calendar_add_event",
                description="Add an event to the user's local calendar file.",
                parameters={"type": "object", "properties": {
                    "title": {"type": "string"},
                    "start": {"type": "string", "description": "Local start time, ISO 8601: 2026-11-20T15:00"},
                    "duration_minutes": {"type": "integer", "description": "Default 60"}},
                    "required": ["title", "start"]},
                handler=self.add_event,
                requires_confirmation=True,
                describe=lambda a: f"add \"{a.get('title')}\" to your calendar at {a.get('start')}",
                markers=("add to calendar", "schedule a", "remind me on"),
                capabilities=frozenset({"calendar.write"}),
            ))
        return specs

    def _read(self) -> str:
        if self.is_url:
            r = request(self.session, "GET", self.source, service="the calendar feed")
            if r.status_code != 200:
                raise SkillError(f"calendar feed returned HTTP {r.status_code}")
            return r.text
        path = Path(self.source)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def upcoming(self, days: int | None = None) -> dict:
        days = max(1, min(31, int(days or 7)))
        now = self.now()
        until = now + timedelta(days=days)
        events = []
        for e in parse_ics(self._read()):
            end = e.get("end") or (e["start"] + (timedelta(days=1) if e["all_day"] else timedelta()))
            if end >= now and e["start"] <= until:
                events.append(e)
        events.sort(key=lambda e: e["start"])
        out = [{"title": e.get("title", "(untitled)"),
                "start": e["start"].date().isoformat() if e["all_day"]
                else e["start"].isoformat(timespec="minutes"),
                "all_day": e["all_day"], "location": e.get("location"),
                **({"recurring_first_only": True} if e.get("recurring") else {})}
               for e in events[:20]]
        return ok(days=days, events=out, count=len(events))

    def add_event(self, title: str, start: str, duration_minutes: int | None = None) -> dict:
        if not self.writable:
            raise SkillError("this calendar is read-only")
        try:
            begin = datetime.fromisoformat(start)
        except ValueError:
            raise SkillError(f"can't read the start time '{start}'; use 2026-11-20T15:00")
        if begin.tzinfo is None:
            begin = begin.astimezone()
        minutes = max(5, min(24 * 60, int(duration_minutes or 60)))
        end = begin + timedelta(minutes=minutes)
        fmt = lambda d: d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
        event = "\r\n".join([
            "BEGIN:VEVENT", f"UID:{uuid.uuid4()}@aegis", f"DTSTAMP:{fmt(self.now())}",
            f"DTSTART:{fmt(begin)}", f"DTEND:{fmt(end)}", f"SUMMARY:{_escape(title.strip())}",
            "END:VEVENT"])
        with self._write_lock:
            path = Path(self.source)
            text = path.read_text(encoding="utf-8") if path.exists() else ""
            if "END:VCALENDAR" not in text:
                text = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Aegis//EN\r\nEND:VCALENDAR\r\n"
            head, tail = text.rsplit("END:VCALENDAR", 1)
            new = head.rstrip("\r\n") + "\r\n" + event + "\r\nEND:VCALENDAR" + tail
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(new, encoding="utf-8", newline="")
            tmp.replace(path)
        return ok(added=title.strip(), start=begin.isoformat(timespec="minutes"),
                  end=end.isoformat(timespec="minutes"))


PLUGIN_CLASS = CalendarPlugin
