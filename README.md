# School Companion

A unified local Flask app for Skyward schedules/grades and RTI Scheduler.

## What is combined

- One Skyward-backed sign-in and navigation shell
- Skyward class schedule and current grade lookup
- RTI schedule viewing and enrollment
- RTI-native locked sessions shown as greyed out and non-selectable
- RTI auto-selection at local midnight and noon
- Manual normal and forceful checks; forceful checks may replace existing RTI selections
- Grade-aware RTI priorities evaluated before the normal priority list
- Per-class enable switch, grade threshold (default `F`), and RTI teacher keyword
- Term 1–4 selector on Classes that defaults to the current quarter
- Semester 1 / Semester 2 selector for grade-priority settings
- Configurable public ICS district calendar with reusable A/B-style day definitions
- Full month calendar, site-wide events, and current/next school-day indicators
- Dark mode enabled by default, with a persistent light-mode toggle

The grade-aware feature and every per-class switch are off by default. A class
becomes an RTI priority when its latest available letter grade is at or below
its configured threshold.

## Run locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Open <http://127.0.0.1:8080>.

Runtime user data is stored under `data/` and intentionally ignored by Git.
The one-time `migrate_existing.py` utility can import a copied RTI Syncer
configuration and pair profiles by Skyward username / RTI email local-part.
