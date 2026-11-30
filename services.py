import re
import time
from datetime import datetime

import skyward_client
import storage
from rti_client import RTIClient, RTIError


GRADE_ORDER = {
    "F": 0,
    "NP": 0,
    "D-": 1,
    "D": 2,
    "D+": 3,
    "C-": 4,
    "C": 5,
    "C+": 6,
    "B-": 7,
    "B": 8,
    "B+": 9,
    "A-": 10,
    "A": 11,
    "A+": 12,
    "P": 12,
}
GRADE_CHOICES = ["F", "D-", "D", "D+", "C-", "C", "C+", "B-", "B", "B+", "A-", "A", "A+"]
SKYWARD_CACHE_TTL = 10 * 60


def current_semester(now=None):
    """Return the semester that contains the local calendar date."""
    now = now or datetime.now()
    return "sem1" if now.month >= 7 else "sem2"


def selected_semester(value=None):
    return value if value in ("sem1", "sem2") else current_semester()


def current_term(now=None):
    """Return the current quarter using typical local school-term boundaries."""
    now = now or datetime.now()
    month_day = (now.month, now.day)
    if (7, 1) <= month_day <= (10, 15):
        return "Q1"
    if month_day >= (10, 16):
        return "Q2"
    if month_day <= (3, 15):
        return "Q3"
    return "Q4"


def selected_term(value=None, grades=None):
    value = (value or "").upper()
    if value in ("Q1", "Q2", "Q3", "Q4"):
        return value
    return current_term()


def term_semester(term):
    return "sem1" if term in ("Q1", "Q2") else "sem2"


def course_code(value):
    return (value or "").split("/", 1)[0].strip().upper()


def semester_slug(value):
    value = (value or "").strip().lower().replace(" ", "")
    if value in ("semester1", "sem1", "s1"):
        return "sem1"
    if value in ("semester2", "sem2", "s2"):
        return "sem2"
    return value or "all"


def class_key(row):
    return f"{course_code(row.get('code'))}:{str(row.get('period', '')).upper()}:{semester_slug(row.get('semester'))}"


def saved_schedule(username):
    raw = storage.load_raw_schedule(username)
    if not raw:
        return {"student": "", "school": "", "days": {"A": [], "B": []}, "classes": []}
    student, school, days = skyward_client.parse_schedule(raw)
    classes = []
    seen = set()
    for day_name in ("A", "B"):
        for row in days.get(day_name, []):
            item = dict(row)
            item["day"] = day_name
            item["key"] = class_key(item)
            if item["key"] not in seen:
                classes.append(item)
                seen.add(item["key"])
    return {"student": student, "school": school, "days": days, "classes": classes}


def _response_needs_login(response):
    text = response.text or ""
    return (
        response.status_code >= 400
        or ('<form action="/StudentSTS"' in text and 'name="UserName"' in text)
        or "You do not have access" in text
    )


def refresh_skyward(username, password=None, include_grades=False):
    password = password or storage.get_skyward_password(username)
    if not password:
        raise ValueError("No saved Skyward password.")
    landing, error = skyward_client.fetch_schedule(username, password)
    if error or landing is None:
        raise ValueError(error or "Skyward sign-in failed.")
    storage.save_raw_schedule(username, landing.text)
    sky_session = getattr(landing, "skyward_session", None)
    if sky_session is not None:
        skyward_client.save_session_cookies(sky_session, storage.user_path(username, "skyward_cookies.json"))

    result = saved_schedule(username)
    if not include_grades:
        return result
    if sky_session is None:
        raise ValueError("Skyward did not return a usable session.")
    response = skyward_client.fetch_gradebook(sky_session, schedule_html=landing.text)
    if _response_needs_login(response):
        raise ValueError("Skyward did not return current grades.")
    parsed = skyward_client.parse_gradebook_response(response.text)
    grades = {f"{code}:{period}:{sem}": values for (code, period, sem), values in parsed.items()}
    storage.save_grade_cache(username, grades)
    result["grades"] = grades
    return result


def skyward_cache_is_fresh(username):
    return (
        storage.cache_is_fresh(username, "schedule.html", SKYWARD_CACHE_TTL)
        and storage.cache_is_fresh(username, "grades.json", SKYWARD_CACHE_TTL)
    )


def latest_grade(grades):
    for item in reversed(grades or []):
        mark = str(item.get("grade", "")).upper().strip()
        if mark in GRADE_ORDER:
            return mark
    return ""


def grade_is_at_or_below(mark, threshold):
    mark = (mark or "").upper().strip()
    threshold = (threshold or "F").upper().strip()
    return mark in GRADE_ORDER and threshold in GRADE_ORDER and GRADE_ORDER[mark] <= GRADE_ORDER[threshold]


def grade_priority_rules(config, schedule_data, grades):
    if not config.get("grade_priority_enabled"):
        return []
    class_settings = config.get("grade_classes") or {}
    rules = []
    for row in schedule_data.get("classes", []):
        setting = class_settings.get(row["key"], {})
        if not setting.get("enabled"):
            continue
        mark = latest_grade(grades.get(row["key"], []))
        threshold = setting.get("threshold") or "F"
        keyword = (setting.get("match_keyword") or row.get("teacher") or "").strip()
        if keyword and grade_is_at_or_below(mark, threshold):
            rules.append({
                "category": "teacher",
                "keyword": keyword,
                "source": "grade",
                "class_name": row.get("course", "Class"),
                "grade": mark,
                "threshold": threshold,
            })
    return rules


def target_text(session_info, category):
    category = (category or "session").lower()
    if category == "teacher":
        return session_info.get("instructor") or ""
    if category == "room":
        return session_info.get("room") or ""
    return session_info.get("name") or ""


def rule_matches(rule, session_info):
    keyword = str(rule.get("keyword", "")).strip().lower()
    return bool(keyword and keyword in target_text(session_info, rule.get("category")).lower())


def choose_for_day(open_sessions, rules):
    for rule in rules or []:
        for session_info in open_sessions or []:
            if rule_matches(rule, session_info):
                return session_info, rule
    return None, None


def effective_rules(username, config, refresh_grades=True):
    grade_rules = []
    grade_error = ""
    if config.get("grade_priority_enabled"):
        try:
            if refresh_grades:
                schedule_data = refresh_skyward(username, include_grades=True)
                grades = schedule_data.get("grades", {})
            else:
                schedule_data = saved_schedule(username)
                grades = storage.load_grade_cache(username)
            grade_rules = grade_priority_rules(config, schedule_data, grades)
        except Exception as exc:
            grade_error = str(exc)
    return grade_rules + (config.get("rti_rules") or []), grade_rules, grade_error


def run_auto_choice(username, config=None, force_existing=False):
    config = config or storage.get_config(username)
    report = {"enrolled": [], "log": [], "errors": [], "skipped": [], "grade_priorities": []}
    email = config.get("rti_email", "")
    password = storage.get_rti_password(config)
    if not email or not password:
        report["errors"].append("RTI credentials are not connected.")
        return report

    rules, grade_rules, grade_error = effective_rules(username, config, refresh_grades=True)
    report["grade_priorities"] = grade_rules
    if grade_error:
        report["errors"].append(f"Grade priorities unavailable: {grade_error}")

    client = RTIClient(email, password)
    try:
        client.login()
        schedule = client.get_schedule()
    except Exception as exc:
        report["errors"].append(f"RTI sign-in failed: {exc}")
        return report

    for day in schedule.get("days", []):
        has_selection = bool(day.get("sessions"))
        if not day.get("selectable") or day.get("past") or (has_selection and not force_existing):
            continue
        schedule_id = day.get("schedule_id")
        if not schedule_id:
            continue
        try:
            info = client.list_open_sessions(schedule_id, choosing_another=has_selection)
            pick, matched_rule = choose_for_day(info.get("sessions", []), rules)
            if not pick:
                report["log"].append(f"{day['name']}: no priority matched.")
                continue
            if str(info.get("current")) == str(pick.get("id")):
                report["log"].append(f"{day['name']}: current session is already the best match.")
                continue
            client.enroll(schedule_id, pick["id"])
            source = "grade priority" if matched_rule.get("source") == "grade" else "priority list"
            report["enrolled"].append(f"{day['name']}: {pick['name']} ({source})")
        except Exception as exc:
            day_name = day.get("name", "Day")
            report["skipped"].append(f"{day_name}: {exc}")
            report["log"].append(f"{day_name}: skipped because its session cannot be changed.")
            continue
    if report["enrolled"]:
        storage.clear_rti_schedule_cache(username)
    return report
