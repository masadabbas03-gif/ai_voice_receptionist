"""Tiny JSON-file store. No database server, no cost, easy to inspect.

Data file: data/calls.json (override with VOICE_CONSOLE_DATA env var,
which the tests use so they never touch real demo data).
Seeded with labelled SAMPLE calls the first time it is created.
Delete data/calls.json to reset back to the samples.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .seed import seed_calls

_LOCK = threading.Lock()
ROOT = Path(__file__).resolve().parent.parent


def data_path() -> Path:
    override = os.environ.get("VOICE_CONSOLE_DATA")
    return Path(override) if override else ROOT / "data" / "calls.json"


def load_calls() -> list[dict]:
    path = data_path()
    with _LOCK:
        if not path.exists():
            calls = seed_calls()
            _save(path, calls)
            return calls
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return seed_calls()


def save_calls(calls: list[dict]) -> None:
    with _LOCK:
        _save(data_path(), calls)


def _save(path: Path, calls: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(calls, indent=2), encoding="utf-8")
    tmp.replace(path)
