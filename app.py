#!/usr/bin/env python3
import os
import secrets
import time
from datetime import datetime

from flask import Flask, flash, jsonify, redirect, render_template, request, session, url_for

import scheduler
import services
import storage
import district_calendar
from rti_client import RTIClient, RTIError


app = Flask(__name__)
app.secret_key = storage.flask_secret()

CATEGORIES = [
    ("session", "Session name"),
    ("teacher", "Teacher name"),
    ("room", "Room / number"),
]
RTI_CACHE_TTL = 10 * 60


def current_user():
    username = storage.sanitize_username(session.get("user", ""))
    return username or None


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def protect_post_requests():
    if request.method == "POST":
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        if not sent or not secrets.compare_digest(sent, session.get("csrf_token", "")):
            return "Invalid CSRF token.", 403


@app.after_request
def security_headers(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@app.context_processor
def shared_template_values():
    username = current_user()
    values = {"current_user": username, "site_calendar_events": []}
    if username:
        try:
            config = storage.get_config(username)
            calendar_data = district_calendar.load(username, config)
            rules = district_calendar.configured_rules(config)
            today = district_calendar.day_info(
                calendar_data, rules, datetime.now(district_calendar.LOCAL_TIMEZONE).date()
            )
            values["site_calendar_events"] = [
                event for event in today["events"]
                if not district_calendar.classify_event(event, rules)
            ]
        except Exception:
            pass
    return values


def login_required(view):
    def wrapped(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login_page"))
        return view(*args, **kwargs)
    wrapped.__name__ = view.__name__
    return wrapped


def fmt_timestamp(value):
    if not value:
        return "Never"
    try:
        dt = datetime.fromtimestamp(float(value))
        return f"{dt.strftime('%b')} {dt.day}, {dt.year} at {dt.strftime('%I:%M %p').lstrip('0')}"
    except (TypeError, ValueError, OSError, OverflowError):
        return "Unknown"


def get_rti_client(username):
    config = storage.get_config(username)
    email = config.get("rti_email", "")
    password = storage.get_rti_password(config)
    if not email or not password:
        raise RTIError("Connect your RTI account in Settings first.")
    return RTIClient(email, password)


def get_rti_schedule(username, force_refresh=False):
    if not force_refresh:
        cached = storage.load_rti_schedule_cache(username, RTI_CACHE_TTL)
        if cached is not None:
            return cached, True
    client = get_rti_client(username)
    client.login()
    schedule = client.get_schedule()
    storage.save_rti_schedule_cache(username, schedule)
    return schedule, False


@app.route("/")
def index():
    return redirect(url_for("dashboard" if current_user() else "login_page"))


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "GET":
        return render_template("login.html")
    username = storage.sanitize_username(request.form.get("username", ""))
    password = request.form.get("password", "")
    if not username:
        flash("Enter your Skyward username.", "error")
        return render_template("login.html"), 400
    if password:
        try:
            services.refresh_skyward(username, password=password)
        except Exception as exc:
            flash(str(exc), "error")
            return render_template("login.html"), 502
        if request.form.get("save_password") == "1":
            storage.set_skyward_password(username, password)
        else:
            storage.delete_skyward_password(username)
    elif not storage.load_raw_schedule(username):
        flash("Enter your password the first time you sign in.", "error")
        return render_template("login.html"), 400
    session.clear()
    session["user"] = username
    csrf_token()
    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_page"))


@app.route("/dashboard")
@login_required
def dashboard():
    username = current_user()
    schedule_data = services.saved_schedule(username)
    grades = storage.load_grade_cache(username)
    current_term = services.current_term()
    current_semester = services.term_semester(current_term)
    current_classes = [
        row for row in schedule_data.get("classes", [])
        if services.semester_slug(row.get("semester")) == current_semester
    ]
    schedule_data = {**schedule_data, "classes": current_classes}
    grade_overview = []
    for row in current_classes:
        term_grade = next(
            (
                item.get("grade", "")
                for item in grades.get(row["key"], [])
                if str(item.get("term", "")).upper() == current_term
            ),
            "",
        )
        grade_overview.append({**row, "grade": term_grade or "—"})
    config = storage.get_config(username)
    calendar_data = district_calendar.load(username, config)
    calendar_status = district_calendar.status(calendar_data, config)
    displayed_school_day = (
        calendar_status["today"] if calendar_status["today"]["label"] else calendar_status["next"]
    )
    home_schedule = []
    if displayed_school_day:
        schedule_day = displayed_school_day["label"].upper().removesuffix(" DAY")
        home_schedule = [
            row for row in schedule_data.get("days", {}).get(schedule_day, [])
            if services.semester_slug(row.get("semester")) == current_semester
        ]
    low_classes = services.grade_priority_rules(config, schedule_data, grades)
    return render_template(
        "dashboard.html",
        schedule=schedule_data,
        config=config,
        grades=grades,
        grade_overview=grade_overview,
        current_term=current_term,
        calendar=calendar_data,
        calendar_status=calendar_status,
        home_schedule=home_schedule,
        home_schedule_day=displayed_school_day,
        home_schedule_is_next=bool(
            displayed_school_day and displayed_school_day["date"] != calendar_status["today"]["date"]
        ),
        low_classes=low_classes,
        last_run=fmt_timestamp(config.get("last_run")),
        next_run=scheduler.next_scheduled_run().strftime("%b %-d at %-I:%M %p"),
    )

@app.route("/skyward")
@login_required
def skyward_schedule():
    username = current_user()
    config = storage.get_config(username)
    if storage.get_skyward_password(username) and not services.skyward_cache_is_fresh(username):
        try:
            services.refresh_skyward(username, include_grades=True)
        except Exception as exc:
            flash(f"Could not refresh Skyward; showing saved data. {exc}", "error")
    cached_grades = storage.load_grade_cache(username)
    term = services.selected_term(request.args.get("term"), cached_grades)
    semester = services.term_semester(term)
    schedule_data = services.saved_schedule(username)
    visible_days = {
        day: [row for row in rows if services.semester_slug(row.get("semester")) == semester]
        for day, rows in schedule_data.get("days", {}).items()
    }
    schedule_data = {**schedule_data, "days": visible_days}
    calendar_data = district_calendar.load(username, config)
    calendar_status = district_calendar.status(calendar_data, config)
    current_schedule_day = calendar_status["today"]["label"].strip().upper().removesuffix(" DAY")
    return render_template(
        "skyward.html",
        schedule=schedule_data,
        cached_grades=cached_grades,
        can_refresh=bool(storage.get_skyward_password(username)),
        current_schedule_day=current_schedule_day,
        calendar_configured=calendar_data["configured"],
        term=term,
    )


@app.route("/skyward/refresh", methods=["POST"])
@login_required
def refresh_skyward():
    try:
        services.refresh_skyward(current_user(), include_grades=True)
        flash("Skyward schedule and grades refreshed.", "success")
    except Exception as exc:
        flash(str(exc), "error")
    return redirect(url_for("skyward_schedule"))


@app.route("/api/grades")
@login_required
def grades_api():
    username = current_user()
    try:
        data = services.refresh_skyward(username, include_grades=True)
        return jsonify({"grades": data.get("grades", {})})
    except Exception as exc:
        cached = storage.load_grade_cache(username)
        if cached:
            return jsonify({"grades": cached, "warning": str(exc), "cached": True})
        return jsonify({"error": str(exc)}), 502


@app.route("/rti")
@login_required
def rti_schedule():
    username = current_user()
    config = storage.get_config(username)
    calendar_data = district_calendar.load(username, config)
    calendar_rules = district_calendar.configured_rules(config)
    if not config.get("rti_email") or not storage.get_rti_password(config):
        return render_template("rti.html", schedule=None, connected=False, calendar_configured=calendar_data["configured"])
    try:
        rti_data, rti_from_cache = get_rti_schedule(username)
        for day in rti_data.get("days", []):
            try:
                target_date = datetime.strptime(day.get("start", ""), "%Y-%m-%d").date()
                day["calendar_day_label"] = district_calendar.day_info(
                    calendar_data, calendar_rules, target_date
                )["label"]
            except (TypeError, ValueError):
                day["calendar_day_label"] = ""
        return render_template(
            "rti.html", schedule=rti_data, connected=True,
            calendar_configured=calendar_data["configured"], rti_from_cache=rti_from_cache,
        )
    except Exception as exc:
        return render_template(
            "rti.html", schedule=None, connected=True, error=str(exc),
            calendar_configured=calendar_data["configured"],
        ), 502


@app.route("/rti/refresh", methods=["POST"])
@login_required
def refresh_rti():
    username = current_user()
    try:
        get_rti_schedule(username, force_refresh=True)
        flash("RTI schedule refreshed.", "success")
    except Exception as exc:
        flash(f"Could not refresh RTI: {exc}", "error")
    return redirect(url_for("rti_schedule"))


@app.route("/rti/choose/<int:day_id>")
@login_required
def rti_choose(day_id):
    username = current_user()
    try:
        client = get_rti_client(username)
        client.login()
        info = client.list_open_sessions(day_id, choosing_another=request.args.get("changing") == "1")
        return render_template("choose.html", day_id=day_id, day_name=request.args.get("name", "RTI session"), info=info)
    except Exception as exc:
        flash(str(exc), "error")
        return redirect(url_for("rti_schedule"))


@app.route("/rti/enroll/<int:day_id>", methods=["POST"])
@login_required
def rti_enroll(day_id):
    session_id = request.form.get("session_id", "")
    if not session_id:
        flash("Choose a session first.", "error")
        return redirect(url_for("rti_schedule"))
    try:
        client = get_rti_client(current_user())
        client.login()
        client.enroll(day_id, session_id)
        storage.clear_rti_schedule_cache(current_user())
        flash("RTI session updated.", "success")
    except Exception as exc:
        flash(str(exc), "error")
    return redirect(url_for("rti_schedule"))


def class_settings(username, config, semester):
    schedule_data = services.saved_schedule(username)
    saved = config.get("grade_classes") or {}
    grades = storage.load_grade_cache(username)
    rows = []
    for row in schedule_data.get("classes", []):
        if services.semester_slug(row.get("semester")) != semester:
            continue
        setting = saved.get(row["key"], {})
        rows.append({
            **row,
            "enabled": bool(setting.get("enabled")),
            "threshold": setting.get("threshold") or "F",
            "match_keyword": setting.get("match_keyword") or row.get("teacher", ""),
            "current_grade": services.latest_grade(grades.get(row["key"], [])) or "—",
        })
    return rows


@app.route("/calendar")
@login_required
def calendar_page():
    username = current_user()
    config = storage.get_config(username)
    calendar_data = district_calendar.load(username, config)
    requested_month = request.args.get("month", "")
    try:
        selected = datetime.strptime(requested_month, "%Y-%m")
        if not 2000 <= selected.year <= 2100:
            raise ValueError
    except ValueError:
        selected = datetime.now(district_calendar.LOCAL_TIMEZONE)
    month = district_calendar.month_view(calendar_data, config, selected.year, selected.month)
    return render_template(
        "calendar.html", calendar=calendar_data, month=month,
        calendar_rules=district_calendar.configured_rules(config),
    )


@app.route("/calendar/refresh", methods=["POST"])
@login_required
def refresh_calendar():
    username = current_user()
    config = storage.get_config(username)
    if not config.get("calendar_url"):
        flash("Add a calendar URL in Settings first.", "error")
        return redirect(url_for("settings"))
    calendar_data = district_calendar.load(username, config, force=True)
    if calendar_data.get("error"):
        flash(calendar_data["error"], "error")
    else:
        flash(f"Calendar refreshed with {len(calendar_data['events'])} events.", "success")
    return redirect(url_for("calendar_page"))


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    username = current_user()
    config = storage.get_config(username)
    semester = services.selected_semester(request.values.get("semester"))
    if request.method == "POST":
        previous_calendar_url = str(config.get("calendar_url", "")).strip()
        config["rti_enabled"] = request.form.get("rti_enabled") == "1"
        config["grade_priority_enabled"] = request.form.get("grade_priority_enabled") == "1"
        config["calendar_url"] = request.form.get("calendar_url", "").strip()
        calendar_labels = request.form.getlist("calendar_rule_label[]")
        calendar_keywords = request.form.getlist("calendar_rule_keyword[]")
        config["calendar_day_rules"] = [
            {"label": label.strip(), "keyword": keyword.strip()}
            for label, keyword in zip(calendar_labels, calendar_keywords)
            if label.strip() in {"A", "B"} and keyword.strip()
        ][:20]

        categories = request.form.getlist("category[]")
        keywords = request.form.getlist("keyword[]")
        config["rti_rules"] = [
            {"category": category, "keyword": keyword.strip()}
            for category, keyword in zip(categories, keywords)
            if category in {item[0] for item in CATEGORIES} and keyword.strip()
        ]

        enabled_keys = set(request.form.getlist("class_enabled[]"))
        keys = request.form.getlist("class_key[]")
        thresholds = request.form.getlist("threshold[]")
        match_keywords = request.form.getlist("match_keyword[]")
        grade_classes = dict(config.get("grade_classes") or {})
        for key, threshold, match_keyword in zip(keys, thresholds, match_keywords):
            grade_classes[key] = {
                "enabled": key in enabled_keys,
                "threshold": threshold if threshold in services.GRADE_CHOICES else "F",
                "match_keyword": match_keyword.strip(),
            }
        config["grade_classes"] = grade_classes

        rti_email = request.form.get("rti_email", "").strip()
        rti_password = request.form.get("rti_password", "")
        if rti_email:
            config["rti_email"] = rti_email
        if rti_password:
            try:
                check = RTIClient(config.get("rti_email", ""), rti_password)
                check.login()
                storage.set_rti_password(config, rti_password)
            except Exception as exc:
                flash(f"Settings not saved: RTI sign-in failed: {exc}", "error")
                return render_template(
                    "settings.html", config=config, classes=class_settings(username, config, semester),
                    categories=CATEGORIES, grade_choices=services.GRADE_CHOICES,
                    calendar_rules=district_calendar.configured_rules(config),
                    last_run=fmt_timestamp(config.get("last_run")), semester=semester,
                ), 400
        storage.set_config(username, config)
        if config["calendar_url"] and config["calendar_url"] != previous_calendar_url:
            calendar_data = district_calendar.load(username, config, force=True)
            if calendar_data.get("error"):
                flash(f"Settings saved, but the calendar could not be loaded: {calendar_data['error']}", "error")
            else:
                flash(f"Settings saved. Loaded {len(calendar_data['events'])} calendar events.", "success")
        else:
            flash("Settings saved.", "success")
        return redirect(url_for("settings", semester=semester))

    return render_template(
        "settings.html",
        config=config,
        classes=class_settings(username, config, semester),
        categories=CATEGORIES,
        grade_choices=services.GRADE_CHOICES,
        calendar_rules=district_calendar.configured_rules(config),
        last_run=fmt_timestamp(config.get("last_run")),
        semester=semester,
    )


@app.route("/automation/run", methods=["POST"])
@login_required
def run_automation():
    username = current_user()
    report = services.run_auto_choice(username)
    config = storage.get_config(username)
    config["last_run"] = time.time()
    storage.set_config(username, config)
    if report["enrolled"]:
        flash("; ".join(report["enrolled"]), "success")
    elif not report["errors"]:
        flash("Automation checked the schedule; no changes were needed.", "success")
    for error in report["errors"]:
        flash(error, "error")
    return redirect(url_for("settings"))


@app.route("/automation/run-forceful", methods=["POST"])
@login_required
def run_forceful_automation():
    username = current_user()
    report = services.run_auto_choice(username, force_existing=True)
    config = storage.get_config(username)
    config["last_run"] = time.time()
    storage.set_config(username, config)
    if report["enrolled"]:
        flash("Forceful check: " + "; ".join(report["enrolled"]), "success")
    elif not report["errors"]:
        flash("Forceful check completed; existing sessions already matched the highest available priorities.", "success")
    for error in report["errors"]:
        flash(error, "error")
    return redirect(url_for("settings"))


@app.route("/health")
def health():
    return jsonify({"status": "ok", "app": "School Companion"})


if __name__ == "__main__":
    scheduler.start_scheduler()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8080")), debug=False)
