#!/usr/bin/env python3
import json
import re
import uuid
import requests


class RTIError(Exception):
    pass


class RTIClient:
    """Authenticates with RTI Scheduler via ClassLink and fetches a student's schedule."""

    DISTRICT = "alpinesd"
    # Used only if RTI's public UI shell cannot be read.  RTI rejects writes
    # carrying an old BuildID, so login refreshes this from /ui/.
    DEFAULT_BUILD_ID = "9055"
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36",
        "accept-language": "en-US,en;q=0.9",
        "cache-control": "no-cache",
        "pragma": "no-cache",
    }

    def __init__(self, email, password):
        self.email = email
        self.password = password
        self.build_id = self.DEFAULT_BUILD_ID
        self.s = requests.Session()
        self.s.headers.update(self.HEADERS)

    def _capture_build_id(self, response):
        """Update BuildID from RTI's UI shell when it advertises a new build."""
        if not response:
            return
        header_build_id = response.headers.get("BuildID")
        if header_build_id:
            self.build_id = str(header_build_id)
            return
        # The current UI publishes its build as assets/initialize.js?cb=9055.
        # Keep a second pattern for older/newer shells that expose buildId in
        # bootstrap JSON instead.
        text = response.text or ""
        match = re.search(r"initialize\.js\?cb=(\d+)", text, re.IGNORECASE)
        if not match:
            match = re.search(
                r'["\']buildId["\']\s*:\s*["\']([^"\']+)',
                text,
                re.IGNORECASE,
            )
        if match:
            self.build_id = match.group(1)

    def _refresh_build_id(self):
        """Best-effort refresh of the frontend/API compatibility identifier."""
        try:
            response = self.s.get(
                "https://www.rtischeduler.com/ui/",
                headers={
                    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "referer": "https://www.rtischeduler.com/",
                    "sec-fetch-dest": "document",
                    "sec-fetch-mode": "navigate",
                    "sec-fetch-site": "same-origin",
                    "upgrade-insecure-requests": "1",
                },
            )
            if response.status_code == 200:
                self._capture_build_id(response)
        except requests.RequestException:
            # Authentication can still work with the fallback build ID, and a
            # useful API error is preferable to failing login on this probe.
            pass

    @staticmethod
    def _timezone_offset_minutes():
        """Return JavaScript-style offset minutes for the configured timezone."""
        from datetime import datetime
        from zoneinfo import ZoneInfo

        utc_offset = datetime.now(ZoneInfo("America/Denver")).utcoffset()
        return -int(utc_offset.total_seconds() // 60) if utc_offset else 0

    def login(self):
        s = self.s

        r = s.get(
            "https://www.rtischeduler.com/user/authenticate-classlink",
            params={"continue": ""},
            headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "referer": "https://www.rtischeduler.com/",
                "sec-fetch-dest": "document",
                "sec-fetch-mode": "navigate",
                "sec-fetch-site": "same-origin",
                "upgrade-insecure-requests": "1",
            },
            allow_redirects=True,
        )
        r.raise_for_status()

        oauth_url = ""
        for h in r.history:
            if "/oauth2/v2/auth" in h.url:
                oauth_url = h.url
                break
        if not oauth_url:
            raise RTIError("Could not find ClassLink OAuth authorization URL")

        r = s.get(
            f"https://launchpad.classlink.com/{self.DISTRICT}",
            headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "referer": "https://launchpad.classlink.com/",
                "sec-fetch-dest": "document",
                "sec-fetch-mode": "navigate",
                "sec-fetch-site": "same-origin",
                "upgrade-insecure-requests": "1",
            },
        )
        r.raise_for_status()

        csrf_token = ""
        m = re.search(r"var IdConfig = (\{.*?\});", r.text, re.DOTALL)
        if m:
            try:
                cfg = json.loads(m.group(1))
                csrf_token = cfg.get("csrfToken", "")
            except Exception:
                csrf_token = ""
        if not csrf_token:
            m2 = re.search(r'"csrfToken"\s*:\s*"([^"]+)"', r.text)
            if m2:
                csrf_token = m2.group(1)
        if not csrf_token:
            raise RTIError("Could not extract CSRF token from ClassLink login page")

        r = s.post(
            "https://launchpad.classlink.com/login",
            headers={
                "accept": "*/*",
                "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                "csrf-token": csrf_token,
                "origin": "https://launchpad.classlink.com",
                "referer": f"https://launchpad.classlink.com/{self.DISTRICT}",
                "sec-fetch-dest": "empty",
                "sec-fetch-mode": "cors",
                "sec-fetch-site": "same-origin",
                "x-requested-with": "XMLHttpRequest",
            },
            data={
                "username": self.email,
                "password": self.password,
                "os": "Linux",
                "userdn": "",
                "code": self.DISTRICT,
                "Browser": "Chrome",
                "Resolution": "1920x1080",
            },
        )
        r.raise_for_status()

        try:
            login_json = r.json()
            desc = login_json.get("ResultDescription", "")
            if "Invalid username or password" in desc or "Invalid" in desc.lower():
                raise RTIError(f"Login failed: {desc}")
            if login_json.get("response") != "success" and login_json.get("ResultCode") != 1:
                raise RTIError(f"Login failed: {desc or login_json}")
        except ValueError:
            raise RTIError("Unexpected response from ClassLink login")

        r = s.get(
            oauth_url,
            headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "referer": f"https://launchpad.classlink.com/{self.DISTRICT}",
                "sec-fetch-dest": "document",
                "sec-fetch-mode": "navigate",
                "sec-fetch-site": "same-origin",
                "upgrade-insecure-requests": "1",
            },
            allow_redirects=True,
        )
        r.raise_for_status()

        self._capture_build_id(r)
        self._refresh_build_id()

        # The current frontend gets its environment-specific CSRF cookie while
        # bootstrapping the logged-in user.  ClassLink also leaves behind a
        # generic XSRF-TOKEN cookie, but that token is not valid for RTI's
        # self-enrollment API.
        r = s.get(
            "https://www.rtischeduler.com/user/principal",
            headers={
                "accept": "application/json, text/plain, */*",
                "buildid": self.build_id,
                "referer": "https://www.rtischeduler.com/ui/choose-login",
                "sec-fetch-dest": "empty",
                "sec-fetch-mode": "cors",
                "sec-fetch-site": "same-origin",
            },
        )
        r.raise_for_status()

        if not s.cookies.get("rti_client_identifier"):
            s.cookies.set("rti_client_identifier", str(uuid.uuid4()))

        return True

    @staticmethod
    def _day_suffix(day):
        if 10 <= day % 100 <= 20:
            suffix = "th"
        else:
            suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        return suffix

    @staticmethod
    def _self_enrollment_locked(data, now=None):
        """Return whether RTI says enrollment changes are locked.

        RTI exposes explicit lock flags as well as several schedule-level
        deadlines used by its own UI. Treat any elapsed deadline as locked.
        """
        from datetime import datetime, timezone

        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if data.get("locked") or data.get("lockedBy"):
            return True
        schedule = data.get("schedule") or data
        if schedule.get("allowSelfEnrollmentChanges") is False:
            return True
        for field in (
            "preventEnrollmentChangesAfter",
            "allowSelfEnrollmentChangesUntil",
            "lockEnrollmentsAfter",
            "studentEnrollmentEnd",
        ):
            raw = schedule.get(field)
            if not raw:
                continue
            try:
                deadline = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=timezone.utc)
                if now >= deadline:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _api_headers(self, school_id, student_id, referer):
        return {
            "accept": "application/json, text/plain, */*",
            "buildid": self.build_id,
            "referer": referer,
            "rti-entity-id": str(student_id),
            "rti-entity-type": "Student",
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "time-zone": "America/Denver",
            "time-zone-offset-minutes": str(self._timezone_offset_minutes()),
        }

    def get_schedule(self):
        """Returns a dict: {student: {...}, school: {...}, days: [...]}"""
        s = self.s

        r = s.get(
            "https://www.rtischeduler.com/user/entities",
            headers={
                "accept": "application/json, text/plain, */*",
                "buildid": self.build_id,
                "referer": "https://www.rtischeduler.com/ui/choose-login",
                "sec-fetch-dest": "empty",
                "sec-fetch-mode": "cors",
                "sec-fetch-site": "same-origin",
                "time-zone": "America/Denver",
                "time-zone-offset-minutes": str(self._timezone_offset_minutes()),
            },
        )
        r.raise_for_status()
        entities = r.json()

        student = None
        for entity in entities:
            if entity.get("role") == "Student" or "Student" in entity.get("roles", []):
                student = entity
                break
        if not student:
            raise RTIError("No student entity found for this account")

        student_id = student.get("entity", {}).get("id")
        school_id = student.get("school", {}).get("id")
        school_info = student.get("school", {})

        import time
        from datetime import datetime, timedelta, timezone, date

        now = datetime.now(timezone.utc)
        # Start of the current week (Monday 00:00), end of next week (Sunday 23:59:59)
        days_since_monday = now.weekday()
        week_start = (now - timedelta(days=days_since_monday)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        window_end = week_start + timedelta(days=13, hours=23, minutes=59, seconds=59)
        start = int(week_start.timestamp() * 1000)
        end = int(window_end.timestamp() * 1000)

        r = s.get(
            f"https://www.rtischeduler.com/api/operations/schedule/school/{school_id}/schedules-by-date-range",
            params={
                "start": start,
                "end": end,
                "withSessionsForStudent": student_id,
            },
            headers=self._api_headers(
                school_id, student_id, f"https://www.rtischeduler.com/ui/school-timeline/{school_id}"
            ),
        )
        r.raise_for_status()
        data = r.json()

        # This endpoint returns the schedule days in the window, plus the
        # sessions this student is actually enrolled in (mySessions), linked
        # to a day via sessionScheduleId.
        days = {}
        for sched in data.get("schedules", []) or []:
            ssid = sched.get("sessionScheduleId")
            # Whether the student can pick a class on this day
            # (e.g. Wednesdays have studentEnrollment=None -> not selectable).
            # A day may be published but self-enrollment may not be open yet:
            # studentEnrollment is set but studentEnrollmentStart is in the
            # future, so the student can't choose until that moment.
            enrolled_configured = bool(sched.get("studentEnrollment"))
            enrollment_open = False
            if enrolled_configured:
                start_str = sched.get("studentEnrollmentStart", "")
                if start_str:
                    try:
                        start_dt = datetime.fromisoformat(
                            start_str.replace("Z", "+00:00")
                        )
                        if start_dt.tzinfo is None:
                            start_dt = start_dt.replace(tzinfo=timezone.utc)
                        enrollment_open = now >= start_dt
                    except Exception:
                        enrollment_open = True
                else:
                    enrollment_open = True
            locked = self._self_enrollment_locked({"schedule": sched}, now=now)
            selectable = enrolled_configured and enrollment_open and not locked
            if not enrolled_configured:
                status = "No Jurassic"
            elif not enrollment_open:
                status = "Enrollment not open"
            elif locked:
                status = "Locked"
            else:
                status = sched.get("status", "Ready")
            days[ssid] = {
                "name": sched.get("name", "Untitled"),
                "start": sched.get("scheduleStart", ""),
                "end": sched.get("scheduleEnd", ""),
                "status": status,
                "selectable": selectable,
                "locked": locked,
                "enrolled_configured": enrolled_configured,
                "schedule_id": ssid,
                "self_enroll_key": sched.get("selfEnrollAccessKey", ""),
                "exists": True,
                "sessions": [],
            }
        # Baseline: use mySessions as the historical record for each day (this
        # is reliable for past days). For upcoming/selectable days the
        # authoritative self-enrollment service overrides it below.
        for sess in data.get("mySessions", []) or []:
            ssid = sess.get("sessionScheduleId")
            if ssid in days:
                days[ssid]["sessions"].append(
                    {
                        "name": sess.get("name", "Untitled"),
                        "type": sess.get("sessionType", ""),
                        "room": sess.get("room", ""),
                        "instructor": sess.get("instructor", {}) or {},
                    }
                )
        # Fill in every weekday in the window so that missing days (e.g. a
        # Wednesday with no published schedule) still appear as greyed-out.
        # The authoritative current enrollment for each day comes from the
        # self-enrollment service (mySessions can be stale), so we query it here.
        from zoneinfo import ZoneInfo
        today = datetime.now(ZoneInfo("America/Denver")).date()
        by_date = {}
        for ssid, d in days.items():
            by_date[d["start"][:10]] = d
        day_list = []
        day = week_start
        while day.date() <= window_end.date():
            if day.weekday() < 5:  # Mon-Fri only
                iso = day.date().isoformat()
                week_index = (day.date() - week_start.date()).days // 7
                general = {
                    "name": day.strftime("%A, %B ") + str(day.day) + self._day_suffix(day.day),
                    "start": iso,
                    "end": iso,
                    "week_index": week_index,
                    "week_label": "This Week" if week_index == 0 else ("Next Week" if week_index == 1 else f"Week {week_index + 1}"),
                }
                if iso in by_date:
                    day_info = by_date[iso]
                    day_info["past"] = date.fromisoformat(iso) < today
                    day_info["today"] = date.fromisoformat(iso) == today
                    day_info.update(
                        {
                            "week_index": week_index,
                            "week_label": "This Week" if week_index == 0 else ("Next Week" if week_index == 1 else f"Week {week_index + 1}"),
                        }
                    )
                    if day_info["past"]:
                        day_info["status"] = "Past"
                        day_info["selectable"] = False
                    # Pull the real current enrollment from the self-enrollment
                    # service (mySessions can be out of date / show classes that
                    # aren't actually available). Tolerate errors: fall back to
                    # showing no sessions and the day's plain status.
                    if day_info.get("schedule_id") and day_info.get("selectable"):
                        try:
                            info = self._self_enrollment_info(
                                day_info["schedule_id"], student_id=student_id, school_id=school_id
                            )
                            sel = info.get("selectedSession") or {}
                            if sel.get("sessionId"):
                                inst = sel.get("instructor") or {}
                                day_info["sessions"] = [
                                    {
                                        "name": sel.get("name", "Untitled"),
                                        "type": sel.get("sessionType", ""),
                                        "room": sel.get("room", ""),
                                        "instructor": inst,
                                    }
                                ]
                            else:
                                day_info["sessions"] = []
                            if self._self_enrollment_locked(info, now=now):
                                day_info["locked"] = True
                                day_info["selectable"] = False
                                day_info["status"] = "Locked"
                        except RTIError as exc:
                            if "lock" in str(exc).lower():
                                day_info["locked"] = True
                                day_info["selectable"] = False
                                day_info["status"] = "Locked"
                            day_info["sessions"] = []
                    day_list.append(day_info)
                else:
                    general["status"] = "No Jurassic"
                    general["selectable"] = False
                    general["locked"] = False
                    general["exists"] = False
                    general["sessions"] = []
                    general["past"] = date.fromisoformat(iso) < today
                    general["today"] = date.fromisoformat(iso) == today
                    day_list.append(general)
            day += timedelta(days=1)

        return {
            "student": student.get("entity", {}),
            "school": {
                "id": school_info.get("id"),
                "name": school_info.get("name"),
                "district": school_info.get("district"),
            },
            "days": day_list,
        }

    def _student_ref(self):
        """Returns (student_id, school_id) for the logged-in student entity."""
        s = self.s
        r = s.get(
            "https://www.rtischeduler.com/user/entities",
            headers={
                "accept": "application/json, text/plain, */*",
                "buildid": self.build_id,
                "referer": "https://www.rtischeduler.com/ui/choose-login",
                "sec-fetch-dest": "empty",
                "sec-fetch-mode": "cors",
                "sec-fetch-site": "same-origin",
                "time-zone": "America/Denver",
                "time-zone-offset-minutes": str(self._timezone_offset_minutes()),
            },
        )
        r.raise_for_status()
        for entity in r.json():
            if entity.get("role") == "Student" or "Student" in entity.get("roles", []):
                return entity.get("entity", {}).get("id"), entity.get("school", {}).get("id")
        raise RTIError("No student entity found for this account")

    def _self_enrollment_info(self, schedule_id, choosing_another=False, student_id=None, school_id=None):
        """GET the self-enrollment info for a schedule day: the open (choosable)
        sessions plus the student's current selected session for that day."""
        if student_id is None or school_id is None:
            student_id, school_id = self._student_ref()
        params = {}
        if choosing_another:
            params["choosingAnotherSession"] = "true"
        r = self.s.get(
            f"https://www.rtischeduler.com/self-enrollment-api/operations/self-enrollment/student/{student_id}/schedule/{schedule_id}/logged-in-self-enrollment",
            params=params or None,
            headers=self._api_headers(
                school_id, student_id, f"https://www.rtischeduler.com/ui/school-timeline/{school_id}"
            ),
        )
        if r.status_code == 401:
            raise RTIError("Session expired. Log in again.")
        if r.status_code == 400:
            raise RTIError(r.json().get("message", "Cannot choose a session for this day."))
        if r.status_code != 200:
            raise RTIError(f"Failed to load sessions (HTTP {r.status_code}).")
        return r.json()

    def list_open_sessions(self, schedule_id, choosing_another=False):
        """Returns the open (choosable) sessions for a schedule day, plus the
        current selection if already enrolled. Dict: {sessions, current, current_name}."""
        data = self._self_enrollment_info(schedule_id, choosing_another)
        sessions = []
        for entry in data.get("openSessions", []) or []:
            sess = entry.get("session", {}) or {}
            instructor = (entry.get("instructor", {}) or {}).get("lastName", "")
            sessions.append(
                {
                    "id": sess.get("sessionId"),
                    "name": sess.get("name", "Untitled"),
                    "room": sess.get("room", ""),
                    "instructor": instructor,
                    "capacity": sess.get("capacity"),
                    "enrolled": sess.get("currentlyEnrolled"),
                    "type": sess.get("sessionType", ""),
                }
            )
        sel = data.get("selectedSession") or {}
        instructor = sel.get("instructor") or {}
        return {
            "sessions": sessions,
            "current": sel.get("sessionId"),
            "current_name": sel.get("name"),
            "current_room": sel.get("room"),
            "current_teacher": f"{instructor.get('firstName', '')} {instructor.get('lastName', '')}".strip(),
        }

    def enroll(self, schedule_id, session_id):
        """Enrolls the student in a session for a schedule day. Returns the
        server's message, or raises RTIError on failure.
        Mirrors the exact request the RTI web app sends (empty body with
        content-length 0, XSRF double-submit, and the full browser-like
        headers), which is required for the server to accept the write."""
        student_id, school_id = self._student_ref()
        if not self.s.cookies.get("rti_client_identifier"):
            self.s.cookies.set("rti_client_identifier", str(uuid.uuid4()))
        referer = (
            f"https://www.rtischeduler.com/ui/school/{school_id}/schedule/{schedule_id}"
            f"/self-enrollment/student/{student_id}/confirm/{session_id}"
        )
        xsrf = (
            self.s.cookies.get("XSRF-TOKEN-PROD")
            or self.s.cookies.get("XSRF-TOKEN")
            or ""
        )
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "en-US,en;q=0.9",
            "buildid": self.build_id,
            "cache-control": "no-cache",
            "content-length": "0",
            "origin": "https://www.rtischeduler.com",
            "pragma": "no-cache",
            "priority": "u=1, i",
            "referer": referer,
            "rti-entity-id": str(student_id),
            "rti-entity-type": "Student",
            "sec-ch-ua": '"Not;A=Brand";v="8", "Chromium";v="150", "Google Chrome";v="150"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Linux"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "time-zone": "America/Denver",
            "time-zone-offset-minutes": str(self._timezone_offset_minutes()),
            "user-agent": self.HEADERS["User-Agent"],
            "x-xsrf-token": xsrf,
        }
        r = self.s.post(
            f"https://www.rtischeduler.com/self-enrollment-api/operations/self-enrollment/student/{student_id}/session/{session_id}/logged-in-self-enrollment",
            headers=headers,
        )
        if r.status_code == 200:
            return r.text.strip() or "Enrolled."
        if r.status_code in (400, 403):
            try:
                msg = r.json().get("message") or r.json().get("error")
            except Exception:
                msg = None
            raise RTIError(msg or f"Enrollment rejected (HTTP {r.status_code}).")
        raise RTIError(f"Enrollment failed (HTTP {r.status_code}).")
