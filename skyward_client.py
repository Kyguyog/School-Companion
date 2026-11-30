#!/usr/bin/env python3
import getpass
import json
import logging
import os
import re
import sys

import requests

from html import escape
from html.parser import HTMLParser

log = logging.getLogger("skyward")

SIGNIN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Vanilla", "Signin-page")
BASE_URL = "https://skyq.alpinedistrict.org"
SCHEDULE_URL = BASE_URL + "/Student/Scheduling/StudentScheduleDisplay/StudentAccess"
GRADEBOOK_URL = BASE_URL + "/Student/Grading/StudentSection/GetBrowse"

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"

HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "accept-language": "en-US,en;q=0.9",
    "cache-control": "max-age=0",
    "dnt": "1",
    "origin": BASE_URL,
    "priority": "u=0, i",
    "sec-ch-ua": '"Not;A=Brand";v="8", "Chromium";v="150", "Google Chrome";v="150"',
    "sec-ch-ua-arch": '"x86"',
    "sec-ch-ua-bitness": '"64"',
    "sec-ch-ua-full-version": "150.0.7871.214",
    "sec-ch-ua-full-version-list": '"Not;A=Brand";v="8.0.0.0", "Chromium";v="150.0.7871.214", "Google Chrome";v="150.0.7871.214"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-model": '""',
    "sec-ch-ua-platform": '"Linux"',
    "sec-ch-ua-platform-version": '""',
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "same-origin",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
    "user-agent": UA,
}


def extract_token_from_html(html):
    m = re.search(r'name="__RequestVerificationToken"\s+type="hidden"\s+value="([^"]+)"', html)
    if not m:
        m = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', html)
    return m.group(1) if m else None


def extract_token(path=SIGNIN_FILE):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        html = f.read()
    m = re.search(r'name="__RequestVerificationToken"\s+type="hidden"\s+value="([^"]+)"', html)
    if not m:
        m = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', html)
    if not m:
        sys.exit("Could not find __RequestVerificationToken in " + path)
    return m.group(1)


def build_js_user_agent():
    return {
        "architecture": "x86",
        "bitness": "64",
        "brands": [
            {"brand": "Not;A=Brand", "version": "8"},
            {"brand": "Chromium", "version": "150"},
            {"brand": "Google+Chrome", "version": "150"},
        ],
        "fullVersionList": [
            {"brand": "Not;A=Brand", "version": "8.0.0.0"},
            {"brand": "Chromium", "version": "150.0.7871.214"},
            {"brand": "Google+Chrome", "version": "150.0.7871.214"},
        ],
        "mobile": False,
        "model": "",
        "platform": "Linux",
        "platformVersion": "",
        "uaFullVersion": "150.0.7871.214",
    }


def save_session_cookies(session, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    from storage import encrypt_text
    raw = json.dumps(requests.utils.dict_from_cookiejar(session.cookies))
    with open(path, "w", encoding="utf-8") as f:
        f.write(encrypt_text(raw))


def load_session_cookies(path):
    from storage import decrypt_text
    with open(path, "r", encoding="utf-8") as f:
        cookies = json.loads(decrypt_text(f.read().strip()))
    session = requests.Session()
    session.headers.update({"user-agent": UA})
    session.cookies.update(cookies)
    return session


def fetch_signin_page():
    s = requests.Session()
    s.headers.update({"user-agent": UA})

    headers = dict(HEADERS)
    headers["referer"] = BASE_URL + "/StudentSTS"

    r = s.get(
        BASE_URL + "/StudentSTS/Session/Signin?area=Home&controller=Home&action=Index&logoutreason=SignedOut",
        headers=headers,
        allow_redirects=True,
    )
    log.info("Signin page GET status: %s", r.status_code)
    log.info("Signin page URL: %s", r.url)
    return s, r


def login(s, username, password, token):
    data = {
        "UserName": username,
        "Password": password,
        "Area": "Home",
        "Controller": "Home",
        "Action": "Index",
        "Tab": "",
        "Id": "",
        "AllowLimitedAccessAccountCreation": "False",
        "JSUserAgent": json.dumps(build_js_user_agent()),
        "ScreenWidth": 1482,
        "ScreenHeight": 901,
        "LoginCode": "",
        "Button": "Sign In",
        "__RequestVerificationToken": token,
    }

    headers = dict(HEADERS)
    headers["content-type"] = "application/x-www-form-urlencoded"
    headers["referer"] = BASE_URL + "/StudentSTS/Session/Signin?area=Home&controller=Home&action=Index&logoutreason=SignedOut"

    r = s.post(BASE_URL + "/StudentSTS", data=data, headers=headers, allow_redirects=True)
    return s, r


class ScheduleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.day = None
        self.period = None
        self.cell = None
        self.cell_depth = 0
        self.cur_span = None
        self.span_buf = []
        self._in_day_legend = False
        self._day_legend_buf = []
        self._in_period_code = False
        self._in_code_span = False
        self._code_buf = []
        self.rows = {"A": [], "B": []}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "h2" and "legendHeader" in a.get("class", ""):
            self._in_day_legend = True
            self._day_legend_buf = []
            self.day = None
        if tag == "div" and a.get("id", "").endswith("_code"):
            self._in_period_code = True
        if self._in_period_code and tag == "span" and "visualLabel" in a.get("class", ""):
            self._in_code_span = True
            self._code_buf = []
        if tag == "div" and "dataMatrixCell" in a.get("class", "") and self.cell is None:
            self.cell = {"spans": []}
            self.cell_depth = 1
            return
        if self.cell is not None:
            if tag == "div":
                self.cell_depth += 1
            if tag == "span" and "visualLabel" in a.get("class", "") and self.cur_span is None:
                self.cur_span = ""
                self.span_buf = []

    def handle_endtag(self, tag):
        if self._in_day_legend and tag == "h2":
            self._in_day_legend = False
            t = "".join(self._day_legend_buf).strip()
            if t.startswith("Day:"):
                self.day = t.split(":")[-1].strip()
        if self._in_code_span and tag == "span":
            self._in_code_span = False
            self._in_period_code = False
            self.period = "".join(self._code_buf).strip()
        if self.cell is not None:
            if tag == "span" and self.cur_span is not None:
                self.cur_span = " ".join("".join(self.span_buf).split())
                self.cell["spans"].append(self.cur_span)
                self.cur_span = None
            if tag == "div":
                self.cell_depth -= 1
                if self.cell_depth == 0:
                    self.rows.setdefault(self.day, []).append((self.period, self.cell))
                    self.cell = None

    def handle_data(self, data):
        if self._in_day_legend:
            self._day_legend_buf.append(data)
        if self._in_code_span:
            self._code_buf.append(data)
        if self.cur_span is not None:
            self.span_buf.append(data)


def parse_schedule(html_text):
    p = ScheduleParser()
    p.feed(html_text)

    name = re.findall(r'<p class="utilitiesButtonMain__text--username">([^<]+)</p>', html_text)
    student = " ".join(name).strip()

    school_m = re.search(r'aria-label="([^"-]+ - [0-9]{4}-[0-9]{4})"', html_text)
    school = school_m.group(1) if school_m else ""

    rows = {}
    for day in ("A", "B"):
        seen = set()
        day_rows = []
        for period, cell in p.rows.get(day, []):
            spans = cell["spans"]
            spans += [""] * (5 - len(spans))
            course, code_sec = spans[0], spans[1]
            teacher, room, sem = spans[2], spans[3], spans[4]
            key = (period, course, code_sec, teacher, room)
            if key in seen:
                continue
            seen.add(key)
            day_rows.append({
                "period": period,
                "course": course,
                "code": code_sec,
                "teacher": teacher,
                "room": room,
                "semester": "Semester 1" if sem == "S1" else ("Semester 2" if sem == "S2" else sem),
            })
        rows[day] = day_rows
    return student, school, rows


def _sem_slug(semester):
    if semester == "Semester 1":
        return "sem1"
    if semester == "Semester 2":
        return "sem2"
    return "all"


def _course_code(code):
    return (code or "").split("/", 1)[0].strip()


def _section_from_code(code):
    parts = [p.strip() for p in (code or "").split("/", 1)]
    return parts[1] if len(parts) > 1 else ""


def build_schedule_html(student, school, rows, out_path, vis="all"):
    days_html = ""
    for day in ("A", "B"):
        body = "".join(
            f"<tr data-sem='{_sem_slug(r['semester'])}' "
            f"data-course='{escape(r['course'], quote=True)}' "
            f"data-course-code='{escape(_course_code(r['code']), quote=True)}' "
            f"data-section='{escape(_section_from_code(r['code']), quote=True)}' "
            f"data-period='{escape(r['period'], quote=True)}'>"
            f"<td class='per'>{escape(r['period'])}</td>"
            f"<td class='course'>{escape(r['course'])}</td>"
            f"<td class='code'>{escape(r['code'])}</td>"
            f"<td>{escape(r['teacher'])}</td>"
            f"<td>{escape(r['room'])}</td>"
            f"<td class='sem'>{escape(r['semester'])}</td>"
            "</tr>"
            for r in rows.get(day, [])
        )
        days_html += (
            f"<h2>Day {day}</h2>"
            f"<div class='tablewrap' data-day='{day}'><table>"
            "<thead><tr>"
            "<th>Period</th><th>Course</th><th>Course / Section</th>"
            "<th>Teacher</th><th>Room</th><th>Semester</th>"
            "</tr></thead><tbody>" + body + "</tbody></table></div>"
        )

    title = f"{escape(student)} — Class Schedule" if student else "Class Schedule"
    sub = escape(school) if school else ""
    dir_user = escape(os.path.basename(os.path.dirname(out_path)), quote=True)

    html = f"""<!DOCTYPE html>
<html lang="en" data-user="{dir_user}" data-vis="{vis}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{
    --bg: #f4f6f9; --fg: #1f2937; --header-bg: #1e3a8a; --header-fg: #fff;
    --heading: #1e3a8a; --border-soft: #dbe2ee; --card-bg: #fff;
    --thead-bg: #eef2f9; --thead-fg: #334155; --row-hover: #f8fafc;
    --cell-border: #e7ecf3; --code-fg: #64748b;
    --btn-bg: #fff; --btn-fg: #334155; --btn-border: #cbd5e1;
    --btn-active-bg: #1e3a8a; --btn-active-fg: #fff;
    --dialog-backdrop: rgba(15, 23, 42, .46); --muted: #64748b;
  }}
  [data-theme="dark"] {{
    --bg: #0f172a; --fg: #e2e8f0; --header-bg: #0b1d4d; --header-fg: #fff;
    --heading: #93c5fd; --border-soft: #1e293b; --card-bg: #1e293b;
    --thead-bg: #273449; --thead-fg: #cbd5e1; --row-hover: #273449;
    --cell-border: #334155; --code-fg: #94a3b8;
    --btn-bg: #1e293b; --btn-fg: #cbd5e1; --btn-border: #475569;
    --btn-active-bg: #93c5fd; --btn-active-fg: #0f172a;
    --dialog-backdrop: rgba(0, 0, 0, .62); --muted: #94a3b8;
  }}
  body {{ font-family: -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; margin: 0; background: var(--bg); color: var(--fg); }}
  header {{ background: var(--header-bg); color: var(--header-fg); padding: 28px 32px; }}
  header h1 {{ margin: 0; font-size: 26px; }}
  header p {{ margin: 6px 0 0; opacity: .85; }}
  main {{ max-width: 980px; margin: 28px auto; padding: 0 20px; }}
  h2 {{ color: var(--heading); margin: 36px 0 12px; font-size: 20px; border-bottom: 2px solid var(--border-soft); padding-bottom: 8px; }}
  .filters {{ display: flex; gap: 10px; margin: 0 0 4px; }}
  .filters button {{ font: inherit; padding: 8px 18px; border-radius: 8px; border: 1px solid var(--btn-border); background: var(--btn-bg); color: var(--btn-fg); cursor: pointer; }}
  .filters button.active {{ background: var(--btn-active-bg); border-color: var(--btn-active-bg); color: var(--btn-active-fg); }}
  .tablewrap {{ overflow-x: auto; background: var(--card-bg); border-radius: 10px; box-shadow: 0 1px 4px rgba(0,0,0,.08); }}
  table {{ border-collapse: collapse; width: 100%; font-size: 15px; }}
  th {{ text-align: left; background: var(--thead-bg); padding: 10px 14px; color: var(--thead-fg); font-size: 13px; letter-spacing: .03em; text-transform: uppercase; }}
  td {{ padding: 12px 14px; border-top: 1px solid var(--cell-border); }}
  td.per {{ font-weight: 700; color: var(--heading); white-space: nowrap; }}
  td.course {{ font-weight: 600; }}
  td.code {{ color: var(--code-fg); font-family: ui-monospace, 'SF Mono', Menlo, Consolas, monospace; font-size: 13px; }}
  td.sem {{ white-space: nowrap; }}
  tr[data-course-code] {{ cursor: pointer; }}
  tr:hover td {{ background: var(--row-hover); }}
  .grade-backdrop {{ position: fixed; inset: 0; z-index: 120; display: none; align-items: center; justify-content: center; padding: 18px; background: var(--dialog-backdrop); }}
  .grade-backdrop.open {{ display: flex; }}
  .grade-dialog {{ width: min(380px, 100%); background: var(--card-bg); color: var(--fg); border-radius: 10px; box-shadow: 0 22px 55px rgba(0,0,0,.24); overflow: hidden; }}
  .grade-dialog header {{ background: var(--header-bg); color: var(--header-fg); padding: 16px 18px; display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }}
  .grade-dialog h3 {{ margin: 0; font-size: 18px; line-height: 1.25; }}
  .grade-close {{ flex: 0 0 auto; width: 32px; height: 32px; border: 0; border-radius: 8px; background: rgba(255,255,255,.16); color: #fff; font: inherit; font-size: 22px; line-height: 1; cursor: pointer; }}
  .grade-close:hover {{ background: rgba(255,255,255,.3); }}
  .grade-body {{ padding: 18px; }}
  .grade-status {{ color: var(--muted); margin: 0; }}
  .grade-list {{ margin: 0; padding: 0; list-style: none; }}
  .grade-list li {{ display: flex; align-items: baseline; justify-content: space-between; gap: 18px; padding: 10px 0; border-top: 1px solid var(--cell-border); }}
  .grade-list li:first-child {{ border-top: 0; padding-top: 0; }}
  .grade-term {{ color: var(--muted); }}
  .grade-mark {{ font-weight: 800; font-size: 28px; color: var(--heading); }}
  .theme-toggle {{ font: inherit; cursor: pointer; }}
  @media (max-width: 600px) {{
    header {{ padding: 22px 20px; }}
    header h1 {{ font-size: 21px; }}
    main {{ margin: 16px auto; padding: 0 12px; }}
    h2 {{ margin: 26px 0 10px; font-size: 18px; }}
    .filters {{ flex-wrap: wrap; }}
    .filters button {{ flex: 1; min-width: 130px; padding: 10px 8px; }}
    th, td {{ padding: 10px; }}
    table {{ font-size: 14px; }}
    th:nth-child(3), td:nth-child(3) {{ display: none; }}
    th:nth-child(6), td:nth-child(6) {{ display: none; }}
  }}
</style>
<script>
(function () {{
  var theme = document.documentElement.getAttribute('data-theme') ||
              (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  var setLabel = function (t) {{
    document.querySelectorAll('.theme-toggle').forEach(function (b) {{ b.textContent = t === 'dark' ? 'Light' : 'Dark'; }});
  }};
  document.documentElement.setAttribute('data-theme', theme);
  setLabel(theme);
  if (document.readyState === 'loading') {{
    document.addEventListener('DOMContentLoaded', function () {{ setLabel(theme); }});
  }}
  window.SKY_SET_THEME = function (t) {{
    document.documentElement.setAttribute('data-theme', t);
    setLabel(t);
  }};
  window.SKY_TOGGLE_THEME = function (btn) {{
    var t = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    SKY_SET_THEME(t);
    if (btn && btn.dataset.user) {{ fetch('/theme/' + btn.dataset.user + '/' + t); }}
  }};
}})();
</script>
</head>
<body>
<header>
  <h1>{title}</h1>
  {f'<p>{sub}</p>' if sub else ''}
</header>
<main>
<div class="filters">
  <button class="active" data-filter="sem1">Semester 1</button>
  <button data-filter="sem2">Semester 2</button>
</div>
{days_html}
</main>
<div id="gradeBackdrop" class="grade-backdrop" role="presentation">
  <section class="grade-dialog" role="dialog" aria-modal="true" aria-labelledby="gradeTitle">
    <header>
      <h3 id="gradeTitle">Grade</h3>
      <button id="gradeClose" class="grade-close" type="button" aria-label="Close">&times;</button>
    </header>
    <div class="grade-body" id="gradeBody"><p class="grade-status">Loading...</p></div>
  </section>
</div>
<script>
const buttons = document.querySelectorAll('.filters button');
const applyFilter = f => document.querySelectorAll('tr[data-sem]').forEach(tr => {{
  tr.style.display = (tr.dataset.sem === f) ? '' : 'none';
}});
buttons.forEach(btn => btn.addEventListener('click', () => {{
  buttons.forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  applyFilter(btn.dataset.filter);
}}));
applyFilter(document.querySelector('.filters button.active').dataset.filter);

const gradeBackdrop = document.getElementById('gradeBackdrop');
const gradeTitle = document.getElementById('gradeTitle');
const gradeBody = document.getElementById('gradeBody');
const closeGrade = () => gradeBackdrop.classList.remove('open');
document.getElementById('gradeClose').addEventListener('click', closeGrade);
gradeBackdrop.addEventListener('click', event => {{ if (event.target === gradeBackdrop) closeGrade(); }});
document.addEventListener('keydown', event => {{ if (event.key === 'Escape') closeGrade(); }});

const GRADE_TTL = 5 * 60 * 1000;
const _pageLoadId = Date.now().toString();
function gradeCacheKey(code, period, sem) {{ return 'grade:' + _pageLoadId + ':' + code + ':' + period + ':' + sem; }}
function allGradesKey() {{ return 'grades_all:' + _pageLoadId; }}

let _allGradesPromise = null;
function ensureAllGrades() {{
  if (_allGradesPromise) return _allGradesPromise;
  _allGradesPromise = (async () => {{
    const cached = sessionStorage.getItem(allGradesKey());
    if (cached) {{
      const entry = JSON.parse(cached);
      if (Date.now() - entry.ts < GRADE_TTL) return entry.data;
    }}
    const owner = document.documentElement.dataset.user || '';
    const url = owner ? '/grades/all?user=' + encodeURIComponent(owner) : '/grades/all';
    const resp = await fetch(url, {{ headers: {{ 'accept': 'application/json' }}, credentials: 'same-origin' }});
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || 'Could not load grades.');
    sessionStorage.setItem(allGradesKey(), JSON.stringify({{ ts: Date.now(), data: data }}));
    for (const [key, grades] of Object.entries(data)) {{
      const parts = key.split(':');
      if (parts.length === 3) {{
        sessionStorage.setItem(gradeCacheKey(parts[0], parts[1], parts[2]),
          JSON.stringify({{ ts: Date.now(), data: {{ grades: grades }} }}));
      }}
    }}
    return data;
  }})();
  return _allGradesPromise;
}}

document.querySelectorAll('tr[data-course-code]').forEach(tr => {{
  tr.addEventListener('click', async () => {{
    gradeTitle.textContent = tr.dataset.course || 'Grade';
    gradeBackdrop.classList.add('open');

    const code = tr.dataset.courseCode || '';
    const period = tr.dataset.period || '';
    const sem = tr.dataset.sem || '';
    const cacheKey = gradeCacheKey(code, period, sem);
    const cached = sessionStorage.getItem(cacheKey);
    if (cached) {{
      const entry = JSON.parse(cached);
      if (Date.now() - entry.ts < GRADE_TTL) {{
        renderGrades(entry.data);
        return;
      }}
    }}

    gradeBody.innerHTML = '<p class="grade-status">Loading...</p>';
    try {{
      const allData = await ensureAllGrades();
      const lookup = code + ':' + period + ':' + sem;
      const grades = allData[lookup] || [];
      renderGrades({{ grades: grades }});
    }} catch (err) {{
      gradeBody.innerHTML = '<p class="grade-status">' + escapeHtml(err.message || 'Could not load grade.') + '</p>';
    }}
  }});
}});

function renderGrades(data) {{
  if (!data.grades || !data.grades.length) {{
    gradeBody.innerHTML = '<p class="grade-status">No letter grade found for this class.</p>';
    return;
  }}
  gradeBody.innerHTML = '<ul class="grade-list">' + data.grades.map(g =>
    '<li><span class="grade-term">' + escapeHtml(g.term || 'Grade') + '</span><span class="grade-mark">' + escapeHtml(g.grade) + '</span></li>'
  ).join('') + '</ul>';
}}

function escapeHtml(value) {{
  return String(value).replace(/[&<>"']/g, ch => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[ch]));
}}
</script>
</body>
</html>"""

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return out_path


def fetch_schedule(username, password):
    """Log in to Skyward and fetch the raw schedule page. Returns (response, error)."""
    session, signin_resp = fetch_signin_page()
    live_token = extract_token_from_html(signin_resp.text)
    if not live_token:
        return None, "Login failed — check your username and password."

    session, resp = login(session, username, password, live_token)
    if '<form action="/StudentSTS"' in resp.text and 'name="UserName"' in resp.text:
        return None, "Login failed — check your username and password."

    sched_headers = dict(HEADERS)
    sched_headers["referer"] = BASE_URL + "/StudentSTS"

    landing = session.get(SCHEDULE_URL, headers=sched_headers, allow_redirects=True)
    landing.skyward_session = session
    return landing, None


class GradebookParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_unlocked_header = False
        self.header_depth = 0
        self.in_header_text = False
        self.header_buf = []
        self.headers = []
        self.in_unlocked_body = False
        self.body_depth = 0
        self.in_row = False
        self.in_cell = False
        self.cell_depth = 0
        self.in_text_span = False
        self.text_buf = []
        self.current_row = None
        self.current_cell = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = a.get("class", "")
        element_id = a.get("id", "")

        if tag == "div" and element_id.endswith("_unlockedHeader"):
            self.in_unlocked_header = True
            self.header_depth = 1
            return
        if self.in_unlocked_header:
            if tag == "div":
                self.header_depth += 1
            if tag == "div" and "headerTextDiv" in classes:
                self.in_header_text = True
                self.header_buf = []

        if tag == "div" and element_id.endswith("_unlockedBody"):
            self.in_unlocked_body = True
            self.body_depth = 1
            return
        if self.in_unlocked_body:
            if tag == "div":
                self.body_depth += 1
            if tag == "tr" and "_unlockedRow" in element_id:
                self.in_row = True
                self.current_row = {"course": "", "course_code": "", "period": "", "semester": "", "cells": []}
                return

        if self.in_row and tag == "td":
            self.in_cell = True
            self.cell_depth = 1
            self.current_cell = {"text": "", "classes": classes}
            return

        if self.in_cell:
            if tag == "td":
                self.cell_depth += 1
            if tag == "a" and "studentGradesClassCell" in classes and self.current_row is not None:
                self.current_row["course"] = a.get("data-coursedescription", "")
                self.current_row["course_code"] = a.get("data-coursecode", "")
            if tag == "span" and ("anchorText" in classes or "visualLabel" in classes):
                self.in_text_span = True
                self.text_buf = []

    def handle_endtag(self, tag):
        if self.in_header_text and tag == "div":
            self.in_header_text = False
            text = " ".join("".join(self.header_buf).split())
            if text:
                self.headers.append(text)
        if self.in_unlocked_header and tag == "div":
            self.header_depth -= 1
            if self.header_depth == 0:
                self.in_unlocked_header = False

        if self.in_text_span and tag == "span":
            self.in_text_span = False
            text = " ".join("".join(self.text_buf).split())
            if text and self.current_cell is not None:
                if self.current_cell["text"]:
                    self.current_cell["text"] += " "
                self.current_cell["text"] += text
                match = re.search(r"Period\s+([0-9A-Z]+)\s+-\s+SEMESTER\s+(\d)", text, re.I)
                if match and self.current_row is not None:
                    self.current_row["period"] = match.group(1).upper()
                    self.current_row["semester"] = "sem" + match.group(2)

        if self.in_cell and tag == "td":
            self.cell_depth -= 1
            if self.cell_depth == 0:
                self.in_cell = False
                if self.current_row is not None and self.current_cell is not None:
                    self.current_row["cells"].append(self.current_cell)
                self.current_cell = None

        if self.in_row and tag == "tr":
            self.in_row = False
            if self.current_row is not None:
                self.rows.append(self.current_row)
            self.current_row = None

        if self.in_unlocked_body and tag == "div":
            self.body_depth -= 1
            if self.body_depth == 0:
                self.in_unlocked_body = False

    def handle_data(self, data):
        if self.in_header_text:
            self.header_buf.append(data)
        if self.in_text_span:
            self.text_buf.append(data)


def parse_gradebook_response(text):
    try:
        payload = json.loads(text)
        html_text = payload.get("html", "")
    except ValueError:
        html_text = text

    parser = GradebookParser()
    parser.feed(html_text)
    grade_headers = [h for h in parser.headers if re.fullmatch(r"(?:Q|CT|S|T)\d+", h)]
    grades_by_class = {}

    for row in parser.rows:
        grades = []
        grade_cells = row["cells"][2:]
        for index, cell in enumerate(grade_cells):
            text = re.sub(r"\bOpens Details Panel\b", "", cell["text"]).strip()
            text = " ".join(text.split())
            if not re.fullmatch(r"[A-F][+-]?|P|NP|I|NG", text):
                continue
            term = grade_headers[index] if index < len(grade_headers) else "Grade"
            grades.append({"term": term, "grade": text})
        if grades:
            key = (row["course_code"].upper(), row["period"].upper(), row["semester"])
            grades_by_class[key] = grades

    return grades_by_class


GRADEBOOK_PAGE_URL = BASE_URL + "/Student/Grading/StudentSection/StudentAccess"


def _extract_session_guid_hash(html):
    m = re.search(r"sessionGuidHash='([^']+)'", html)
    if not m:
        m = re.search(r'sessionGuidHash="([^"]+)"', html)
    return m.group(1) if m else None


def _extract_window_tokens(html):
    wg = re.search(r"windowGuid='([a-f0-9]+)'", html)
    ps = re.search(r"pageStateGuid='([a-f0-9]+)'", html)
    return (wg.group(1) if wg else None, ps.group(1) if ps else None)


def _extract_browse_config(html):
    m = re.search(r'registerBrowse\((\{.*?\})\)', html)
    if not m:
        m = re.search(r'registerBrowse\((\{.*?\})\)', html, re.DOTALL)
    if m:
        raw = m.group(1)
        raw = raw.replace("&quot;", '"').replace("&amp;", "&")
        try:
            config = json.loads(raw)
        except ValueError:
            try:
                last_brace = raw.rfind('}')
                config = json.loads(raw[:last_brace+1])
            except ValueError:
                config = None
        if config:
            for key in ("queryParameterData", "postData", "filter"):
                if key in config and isinstance(config[key], dict):
                    config[key] = json.dumps(config[key])
            return config

    # Try browseList format: skyward.browse.browseList['...'] = {...};
    m = re.search(r"browseList\['([^']+)'\]\s*=\s*\{", html)
    if not m:
        return None
    browse_id = m.group(1)
    start = m.start()
    # Find the matching closing brace
    brace_count = 0
    i = m.end() - 1
    while i < len(html):
        if html[i] == '{':
            brace_count += 1
        elif html[i] == '}':
            brace_count -= 1
            if brace_count == 0:
                break
        i += 1
    raw = html[m.end():i+1]

    def extract_js_val(key_pattern, raw_text):
        m2 = re.search(key_pattern + r"\s*:\s*", raw_text)
        if not m2:
            return None
        rest = raw_text[m2.end():]
        # String with double quotes
        if rest.startswith('"'):
            end = rest.find('"', 1)
            while end > 0 and rest[end-1] == '\\':
                end = rest.find('"', end+1)
            return rest[1:end] if end > 0 else rest[1:]
        # String with single quotes
        if rest.startswith("'"):
            end = rest.find("'", 1)
            while end > 0 and rest[end-1] == '\\':
                end = rest.find("'", end+1)
            return rest[1:end] if end > 0 else rest[1:]
        # Number
        m3 = re.match(r'(-?\d+)', rest)
        if m3:
            return m3.group(1)
        # Boolean / undefined
        if rest.startswith('undefined'):
            return None
        if rest.startswith('true'):
            return 'true'
        if rest.startswith('false'):
            return 'false'
        # Nested object (JSON)
        if rest.startswith('{'):
            brace_count2 = 0
            j = 0
            while j < len(rest):
                if rest[j] == '{':
                    brace_count2 += 1
                elif rest[j] == '}':
                    brace_count2 -= 1
                    if brace_count2 == 0:
                        break
                j += 1
            obj_str = rest[:j+1]
            try:
                return json.loads(obj_str)
            except ValueError:
                return obj_str
        return None

    config = {"id": browse_id}

    field_map = {
        "pageModule": r"pageModule",
        "pageObject": r"pageObject",
        "pageScreen": r"pageScreen",
        "pageTab": r"pageTab",
        "routeModule": r"routeModule",
        "routeObject": r"routeObject",
        "dataModule": r"dataModule",
        "dataObject": r"dataObject",
        "browseName": r"browseName",
        "browseId": r"browseId",
        "displayName": r"displayName",
        "browseType": r"browseType",
        "headerNumber": r"headerNumber",
        "requestDataHash": r"requestDataHash",
        "queryParameterDataHash": r"queryParameterDataHash",
        "routeHash": r"routeHash",
    }

    for key, pattern in field_map.items():
        val = extract_js_val(pattern, raw)
        if val is not None:
            config[key] = val

    for key in ("data", "queryParameterData"):
        val = extract_js_val(key, raw)
        if val is not None:
            if isinstance(val, dict):
                config[key] = json.dumps(val)
            else:
                config[key] = val

    # data field becomes postData
    if "data" in config:
        config["postData"] = config.pop("data")

    return config


def fetch_gradebook(session, schedule_html=None):
    csrf_token = None
    window_guid = None
    page_state_guid = None
    if schedule_html:
        csrf_token = _extract_session_guid_hash(schedule_html)
        window_guid, page_state_guid = _extract_window_tokens(schedule_html)

    browse_url = GRADEBOOK_PAGE_URL
    if window_guid and page_state_guid:
        browse_url += "?w=" + window_guid + "&p=" + page_state_guid

    page_headers = dict(HEADERS)
    page_headers["referer"] = BASE_URL + "/Student/Home/StudentAccess/Home"
    if window_guid and page_state_guid:
        page_headers["referer"] += "?w=" + window_guid + "&p=" + page_state_guid

    page_resp = session.get(browse_url, headers=page_headers, allow_redirects=True)

    if page_resp.status_code >= 400:
        return page_resp

    config = _extract_browse_config(page_resp.text)
    if not config:
        return page_resp

    # Extract fresh tokens from the browse page response (schedule tokens may be stale)
    new_csrf = _extract_session_guid_hash(page_resp.text)
    new_wg, new_ps = _extract_window_tokens(page_resp.text)
    if new_csrf:
        csrf_token = new_csrf
    if new_wg and new_ps:
        window_guid, page_state_guid = new_wg, new_ps

    browse_data = {
        "pageModule": config.get("pageModule", "Grading"),
        "pageObject": config.get("pageObject", "StudentSection"),
        "pageScreen": config.get("pageScreen", "StudentAccess"),
        "pageTab": config.get("pageTab", ""),
        "routeModule": config.get("routeModule", "Grading"),
        "routeObject": config.get("routeObject", "StudentSection"),
        "dataModule": config.get("dataModule", "Scheduling"),
        "dataObject": config.get("dataObject", "StudentSection"),
        "browseName": config.get("browseName", ""),
        "browseId": config.get("id", ""),
        "browseFilterId": config.get("browseFilterId", ""),
        "browseFilterIdHash": config.get("browseFilterIdHash", ""),
        "browseRequestName": config.get("browseRequestName", ""),
        "browseViewId": config.get("browseViewId", ""),
        "timestamp": config.get("timestamp", 0),
        "performSearch": "true",
        "browseSearchCondition": config.get("browseSearchCondition", ""),
        "browseSortCondition": config.get("browseSortCondition", ""),
        "hidePrimaryBrowseButton": "true",
        "renderSearchBox": "true",
        "hideIfEmpty": "false",
        "selectMode": "false",
        "isCodeEel": "false",
        "displayName": config.get("displayName", ""),
        "dynamicHeight": "true",
        "readNoLock": "false",
        "hideBrowseControl": "true",
        "hideSelectListTotals": "false",
        "rowsPerPageCap": "",
        "hasCollapseExpandButton": "false",
        "disableRowHighlighting": "true",
        "preventColumnResize": "true",
        "preventColumnSort": "true",
        "renderLeftControls": "true",
        "renderViewButton": "false",
        "renderFilterButton": "false",
        "renderLiveTileAddButton": "true",
        "renderChartTileAddButton": "true",
        "renderRowsPerPageOption": "false",
        "hideReportsFromRelatedScreen": "false",
        "renderDesignReportButton": "true",
        "hideMoreMenuArea": "true",
        "renderSortableHeader": "false",
        "renderHeaderSettings": "false",
        "detailsPanelType": "Cell",
        "identifyingFieldsAndValues": "",
        "identityFieldValuesOfTopRecord": "",
        "seekText": "",
        "renderQuickFilter": "false",
        "headerNumber": config.get("headerNumber", 3),
        "forceSingleThread": "false",
        "isRelatedBrowse": "false",
        "dynamicFilterValues": "{}",
        "dynamicFilterHashes": "{}",
        "browseType": "Default",
        "returnSearchCondition": "false",
        "hidePreviewDetailsButton": "true",
    }

    if config.get("queryParameterData"):
        browse_data["queryParameterData"] = config["queryParameterData"]
    if config.get("queryParameterDataHash"):
        browse_data["queryParameterDataHash"] = config["queryParameterDataHash"]
    if config.get("requestDataHash"):
        browse_data["requestDataHash"] = config["requestDataHash"]
    if config.get("postData"):
        browse_data["postData"] = config["postData"]

    browse_url = GRADEBOOK_URL
    if window_guid and page_state_guid:
        browse_url += "?w=" + window_guid + "&p=" + page_state_guid

    headers = dict(HEADERS)
    headers["accept"] = "application/json, text/javascript, */*; q=0.01"
    headers["origin"] = BASE_URL
    headers["referer"] = GRADEBOOK_PAGE_URL
    if window_guid and page_state_guid:
        headers["referer"] += "?w=" + window_guid + "&p=" + page_state_guid
    headers["x-requested-with"] = "XMLHttpRequest"
    headers["content-type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    if csrf_token:
        headers["x-csrf-token"] = csrf_token
    resp = session.post(browse_url, headers=headers, data=browse_data, allow_redirects=True)
    return resp


def main():
    session, signin_resp = fetch_signin_page()

    live_token = extract_token_from_html(signin_resp.text)
    if live_token:
        token = live_token
        log.info("RequestVerificationToken (live): %s...", token[:24])
    else:
        path = sys.argv[1] if len(sys.argv) > 1 else SIGNIN_FILE
        token = extract_token(path)
        log.info("RequestVerificationToken (from file): %s...", token[:24])

    username = input("Username: ").strip()
    password = getpass.getpass("Password: ")

    session, resp = login(session, username, password, token)
    log.info("Login POST status: %s", resp.status_code)
    log.info("Final URL: %s", resp.url)
    log.info("Cookies: %s", {k: (v[:16] + "...") for k, v in session.cookies.get_dict().items()})

    sched_headers = dict(HEADERS)
    sched_headers["referer"] = BASE_URL + "/StudentSTS"

    landing = session.get(SCHEDULE_URL, headers=sched_headers, allow_redirects=True)
    log.info("Schedule GET status: %s", landing.status_code)
    log.info("Schedule final URL: %s", landing.url)

    sched = landing

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(sched.text)
    log.info("Saved schedule to %s", out)

    student, school, rows = parse_schedule(sched.text)
    n = sum(len(v) for v in rows.values())
    log.info("Parsed %d classes for %s (%s)", n, student or "student", school or "unknown school")

    pretty = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule_clean.html")
    build_schedule_html(student, school, rows, pretty)
    log.info("Saved readable schedule to %s", pretty)


if __name__ == "__main__":
    main()
