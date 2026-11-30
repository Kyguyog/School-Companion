import ipaddress
import json
import os
import socket
import time
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import requests

import storage


CACHE_TTL = 6 * 60 * 60
MAX_ICS_BYTES = 5 * 1024 * 1024
LOCAL_TIMEZONE = ZoneInfo("America/Denver")
ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DAY_RULES = [
    {"label": "A", "keyword": "A Day"},
    {"label": "B", "keyword": "B Day"},
]


class CalendarError(ValueError):
    pass


def configured_rules(config):
    rules = config.get("calendar_day_rules")
    if not isinstance(rules, list):
        return [dict(rule) for rule in DEFAULT_DAY_RULES]
    return [
        {"label": str(rule.get("label", "")).strip(), "keyword": str(rule.get("keyword", "")).strip()}
        for rule in rules
        if str(rule.get("label", "")).strip() and str(rule.get("keyword", "")).strip()
    ]


def _safe_url(value):
    parsed = urlparse((value or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise CalendarError("Enter a valid public HTTP or HTTPS calendar URL.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, port)}
    except OSError as exc:
        raise CalendarError("The calendar host could not be found.") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise CalendarError("The calendar URL must use a public internet host.")
    return parsed.geturl()


def _unfold(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    unfolded = []
    for line in lines:
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return unfolded


def _text(value):
    return (
        (value or "")
        .replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _event_date(value, params=""):
    value = (value or "").strip()
    if not value:
        return None
    if "VALUE=DATE" in params.upper() or (len(value) == 8 and "T" not in value):
        return datetime.strptime(value[:8], "%Y%m%d").date()
    try:
        if value.endswith("Z"):
            parsed = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            return parsed.astimezone(LOCAL_TIMEZONE).date()
        parsed = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
        return parsed.date()
    except ValueError:
        return None


def parse_ics(text):
    calendar_name = "District calendar"
    events = []
    current = None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT":
            if current:
                start = current.get("start")
                end = current.get("end") or (start + timedelta(days=1) if start else None)
                if start and end and end <= start:
                    end = start + timedelta(days=1)
                if start and current.get("summary"):
                    events.append({
                        "summary": current["summary"],
                        "description": current.get("description", ""),
                        "location": current.get("location", ""),
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                    })
            current = None
            continue
        if ":" not in line:
            continue
        left, value = line.split(":", 1)
        name, _, params = left.partition(";")
        name = name.upper()
        if current is None:
            if name == "X-WR-CALNAME":
                calendar_name = _text(value) or calendar_name
            continue
        if name == "SUMMARY":
            current["summary"] = _text(value)
        elif name == "DESCRIPTION":
            current["description"] = _text(value)
        elif name == "LOCATION":
            current["location"] = _text(value)
        elif name == "DTSTART":
            current["start"] = _event_date(value, params)
        elif name == "DTEND":
            current["end"] = _event_date(value, params)
    events.sort(key=lambda event: (event["start"], event["summary"].lower()))
    return {"name": calendar_name, "events": events}


def _cache_path(username):
    return storage.user_path(username, "calendar_cache.json")


def _read_cache(username):
    try:
        with open(_cache_path(username), "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(username, data):
    storage.ensure_user(username)
    path = _cache_path(username)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, separators=(",", ":"))
    os.replace(temporary, path)


def refresh(username, url):
    url = _safe_url(url)
    try:
        response = None
        current_url = url
        for _ in range(6):
            current_url = _safe_url(current_url)
            response = requests.get(
                current_url, timeout=20, stream=True, allow_redirects=False,
                headers={"User-Agent": "School-Companion/1.0"},
            )
            if response.status_code not in (301, 302, 303, 307, 308):
                break
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise CalendarError("The calendar returned an invalid redirect.")
            current_url = urljoin(current_url, location)
        else:
            raise CalendarError("The calendar redirected too many times.")
        response.raise_for_status()
        chunks = []
        size = 0
        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)
            if size > MAX_ICS_BYTES:
                raise CalendarError("The calendar is larger than 5 MB.")
            chunks.append(chunk)
    except requests.RequestException as exc:
        raise CalendarError(f"Could not download the calendar: {exc}") from exc
    text = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")
    if "BEGIN:VCALENDAR" not in text:
        raise CalendarError("The URL did not return an ICS calendar.")
    parsed = parse_ics(text)
    if not parsed["events"]:
        raise CalendarError("No dated events were found in the calendar.")
    cache = {**parsed, "url": url, "fetched_at": time.time()}
    _write_cache(username, cache)
    return cache


def load(username, config, force=False):
    url = str(config.get("calendar_url", "")).strip()
    if not url:
        return {"name": "District calendar", "events": [], "configured": False, "error": ""}
    preview_path = os.environ.get("SCHOOL_COMPANION_TEST_CALENDAR", "")
    if preview_path:
        if not os.path.isabs(preview_path):
            preview_path = os.path.join(ROOT, preview_path)
        try:
            with open(preview_path, "r", encoding="utf-8") as handle:
                preview = parse_ics(handle.read())
            return {**preview, "url": url, "configured": True, "error": ""}
        except (OSError, CalendarError) as exc:
            return {
                "name": "Local calendar preview", "events": [], "configured": True,
                "error": f"Could not load the local calendar preview: {exc}",
            }
    cache = _read_cache(username)
    fresh = time.time() - float(cache.get("fetched_at", 0)) < CACHE_TTL
    if not force and cache.get("url") == url and cache.get("events") and fresh:
        return {**cache, "configured": True, "error": ""}
    try:
        return {**refresh(username, url), "configured": True, "error": ""}
    except CalendarError as exc:
        if cache.get("url") == url and cache.get("events"):
            return {**cache, "configured": True, "error": str(exc)}
        return {"name": "District calendar", "events": [], "configured": True, "error": str(exc)}


def classify_event(event, rules):
    summary = str(event.get("summary", "")).casefold()
    for rule in rules:
        if rule["keyword"].casefold() in summary:
            return rule["label"]
    return ""


def events_on(calendar_data, target_date):
    iso = target_date.isoformat()
    return [event for event in calendar_data.get("events", []) if event["start"] <= iso < event["end"]]


def day_info(calendar_data, rules, target_date):
    events = events_on(calendar_data, target_date)
    label = next((classify_event(event, rules) for event in events if classify_event(event, rules)), "")
    return {"date": target_date, "label": label, "events": events}


def status(calendar_data, config, today=None):
    today = today or datetime.now(LOCAL_TIMEZONE).date()
    rules = configured_rules(config)
    current = day_info(calendar_data, rules, today)
    upcoming = None
    for offset in range(1, 370):
        candidate = day_info(calendar_data, rules, today + timedelta(days=offset))
        if candidate["label"]:
            upcoming = candidate
            break
    return {"today": current, "next": upcoming, "rules": rules}


def month_view(calendar_data, config, year, month):
    first = date(year, month, 1)
    last = date(year, month, monthrange(year, month)[1])
    grid_start = first - timedelta(days=first.weekday())
    grid_end = last + timedelta(days=6 - last.weekday())
    rules = configured_rules(config)
    weeks = []
    cursor = grid_start
    while cursor <= grid_end:
        week = []
        for _ in range(7):
            info = day_info(calendar_data, rules, cursor)
            info["in_month"] = cursor.month == month
            info["today"] = cursor == datetime.now(LOCAL_TIMEZONE).date()
            week.append(info)
            cursor += timedelta(days=1)
        weeks.append(week)
    previous = first - timedelta(days=1)
    following = last + timedelta(days=1)
    return {
        "year": year,
        "month": month,
        "title": first.strftime("%B %Y"),
        "weeks": weeks,
        "previous": previous.strftime("%Y-%m"),
        "next": following.strftime("%Y-%m"),
    }
