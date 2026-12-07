"""Shared control files for a single supervised WebUI installation."""
from pathlib import Path

from flask import current_app

from api.updates import read_json


def control_dir():
    return Path(current_app.config["PROJECT_ROOT"]) / ".web-update"


def managed():
    return current_app.config["MANAGED_UPDATES"]


def maintenance():
    return managed() and (control_dir() / "pending.json").is_file()


def last_update():
    return read_json(control_dir() / "result.json") if managed() else {}
