import threading
import time
from datetime import datetime, timedelta

import services
import storage


def next_scheduled_run(now=None):
    now = now or datetime.now()
    if now.hour < 12:
        return now.replace(hour=12, minute=0, second=0, microsecond=0)
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def seconds_until_next_run(now=None):
    now = now or datetime.now()
    return max(0, next_scheduled_run(now).timestamp() - now.timestamp())


def background_loop(stop_event):
    while not stop_event.is_set():
        if stop_event.wait(seconds_until_next_run()):
            break
        for username in storage.list_users():
            config = storage.get_config(username)
            if not config.get("rti_enabled"):
                continue
            try:
                services.run_auto_choice(username, config)
            except Exception:
                # One account failure must not stop future scheduled checks.
                pass
            finally:
                latest = storage.get_config(username)
                latest["last_run"] = time.time()
                storage.set_config(username, latest)


_thread = None
_stop_event = None


def start_scheduler():
    global _thread, _stop_event
    if _thread and _thread.is_alive():
        return
    _stop_event = threading.Event()
    _thread = threading.Thread(target=background_loop, args=(_stop_event,), daemon=True, name="school-companion-scheduler")
    _thread.start()
