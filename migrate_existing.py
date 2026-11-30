#!/usr/bin/env python3
"""One-time importer for copied Better Skyward and RTI Syncer runtime data."""
import argparse
import json
import os

import storage


def normalized(value):
    return "".join(ch for ch in (value or "").lower() if ch.isalnum())


def migrate(rti_config_path):
    with open(rti_config_path, "r", encoding="utf-8") as handle:
        profiles = json.load(handle)
    if not isinstance(profiles, dict):
        raise ValueError("RTI config must contain an object of profiles.")

    by_local_part = {}
    for key, old in profiles.items():
        email = (old.get("email") or key).strip()
        by_local_part[normalized(email.split("@", 1)[0])] = (email, old)

    imported = 0
    for username in storage.list_users():
        match = by_local_part.get(normalized(username))
        if not match:
            continue
        email, old = match
        config = storage.get_config(username)
        config["rti_email"] = email
        storage.set_rti_password(config, old.get("password", ""))
        config["rti_enabled"] = bool(old.get("enabled"))
        config["rti_rules"] = old.get("rules") or []
        config["last_run"] = old.get("last_run")
        config["grade_priority_enabled"] = False
        config["grade_classes"] = {}
        storage.set_config(username, config)
        imported += 1
    return imported


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("rti_config")
    args = parser.parse_args()
    print(f"Imported {migrate(os.path.abspath(args.rti_config))} combined profiles.")
