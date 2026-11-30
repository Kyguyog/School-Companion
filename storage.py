import json
import os
import re
import secrets
import threading
import time

from cryptography.fernet import Fernet, InvalidToken


ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
USERS_DIR = os.path.join(DATA_DIR, "users")
KEY_PATH = os.path.join(DATA_DIR, "secret.key")
FLASK_KEY_PATH = os.path.join(DATA_DIR, "flask_secret.key")
_LOCK = threading.RLock()


def _ensure_data_dir():
    os.makedirs(USERS_DIR, exist_ok=True)


def _load_or_create(path, factory, binary=False):
    _ensure_data_dir()
    if os.path.exists(path):
        mode = "rb" if binary else "r"
        kwargs = {} if binary else {"encoding": "utf-8"}
        with open(path, mode, **kwargs) as handle:
            return handle.read().strip()
    value = factory()
    mode = "wb" if binary else "w"
    kwargs = {} if binary else {"encoding": "utf-8"}
    with open(path, mode, **kwargs) as handle:
        handle.write(value)
    os.chmod(path, 0o600)
    return value


_FERNET = Fernet(_load_or_create(KEY_PATH, Fernet.generate_key, binary=True))


def flask_secret():
    return _load_or_create(FLASK_KEY_PATH, lambda: secrets.token_hex(32))


def encrypt_text(value):
    return _FERNET.encrypt((value or "").encode()).decode()


def decrypt_text(token):
    if not token:
        return ""
    try:
        return _FERNET.decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ""


def sanitize_username(value):
    return re.sub(r"[^A-Za-z0-9_.-]", "", (value or "").strip())


def user_dir(username):
    return os.path.join(USERS_DIR, sanitize_username(username))


def user_path(username, filename):
    return os.path.join(user_dir(username), filename)


def ensure_user(username):
    os.makedirs(user_dir(username), exist_ok=True)


def list_users():
    _ensure_data_dir()
    return sorted(
        name for name in os.listdir(USERS_DIR)
        if sanitize_username(name) == name and os.path.isdir(os.path.join(USERS_DIR, name))
    )


def default_config(username):
    return {
        "skyward_username": sanitize_username(username),
        "rti_email": "",
        "rti_password": "",
        "rti_enabled": False,
        "rti_rules": [],
        "grade_priority_enabled": False,
        "grade_classes": {},
        "calendar_url": "",
        "calendar_day_rules": None,
        "last_run": None,
    }


def get_config(username):
    username = sanitize_username(username)
    cfg = default_config(username)
    try:
        with open(user_path(username, "config.json"), "r", encoding="utf-8") as handle:
            saved = json.load(handle)
        if isinstance(saved, dict):
            cfg.update(saved)
    except (OSError, ValueError):
        pass
    return cfg


def set_config(username, config):
    username = sanitize_username(username)
    ensure_user(username)
    path = user_path(username, "config.json")
    tmp = path + ".tmp"
    with _LOCK:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2, sort_keys=True)
        os.replace(tmp, path)


def set_skyward_password(username, password):
    ensure_user(username)
    with open(user_path(username, "creds.dat"), "w", encoding="utf-8") as handle:
        handle.write(encrypt_text(password))


def get_skyward_password(username):
    try:
        with open(user_path(username, "creds.dat"), "r", encoding="utf-8") as handle:
            return decrypt_text(handle.read().strip())
    except OSError:
        return ""


def delete_skyward_password(username):
    for filename in ("creds.dat", "skyward_cookies.json"):
        try:
            os.remove(user_path(username, filename))
        except OSError:
            pass


def set_rti_password(config, password):
    config["rti_password"] = encrypt_text(password)


def get_rti_password(config):
    return decrypt_text(config.get("rti_password", ""))


def save_raw_schedule(username, html):
    ensure_user(username)
    with open(user_path(username, "schedule.html"), "w", encoding="utf-8") as handle:
        handle.write(html)


def load_raw_schedule(username):
    try:
        with open(user_path(username, "schedule.html"), "r", encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def save_grade_cache(username, grades):
    ensure_user(username)
    path = user_path(username, "grades.json")
    tmp = path + ".tmp"
    with _LOCK:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(grades, handle, indent=2, sort_keys=True)
        os.replace(tmp, path)


def load_grade_cache(username):
    try:
        with open(user_path(username, "grades.json"), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def cache_is_fresh(username, filename, max_age_seconds):
    try:
        return time.time() - os.path.getmtime(user_path(username, filename)) < max_age_seconds
    except OSError:
        return False


def save_rti_schedule_cache(username, schedule):
    ensure_user(username)
    path = user_path(username, "rti_schedule_cache.json")
    temporary = path + ".tmp"
    with _LOCK:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({"cached_at": time.time(), "schedule": schedule}, handle, separators=(",", ":"))
        os.replace(temporary, path)


def load_rti_schedule_cache(username, max_age_seconds):
    try:
        with open(user_path(username, "rti_schedule_cache.json"), "r", encoding="utf-8") as handle:
            cached = json.load(handle)
        if time.time() - float(cached.get("cached_at", 0)) >= max_age_seconds:
            return None
        schedule = cached.get("schedule")
        return schedule if isinstance(schedule, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def clear_rti_schedule_cache(username):
    try:
        os.remove(user_path(username, "rti_schedule_cache.json"))
    except OSError:
        pass
