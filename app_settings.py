"""Editable local settings shared by the browser and desktop launchers."""

import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from threading import RLock

from dotenv import dotenv_values, set_key
from pricing import parse_prices

GEMINI_KEY = "GEMINI_API_KEY"
SETTINGS_SECTIONS = (
    ("Providers & Models", (
        ("VOICES_GEMINI_MODELS", "Gemini model IDs", "None by default. Enter comma-separated IDs."),
        ("VOICES_GEMINI_HELPER_MODEL", "Gemini helper model", "Optional configured model ID for summaries, explorers, writers and review."),
        ("VOICES_PRICES", "Token prices", "JSON mapping provider/model to USD per million input, output and optional cached tokens."),
        ("VOICES_GEMINI_EXPLICIT_CACHE", "Gemini explicit caching", "Off or minimum prefix tokens. Standard only, 15 minutes, storage fees apply."),
        ("VOICES_GEMINI_THINKING", "Gemini thinking", "Model default. Low, medium, high, or an integer budget."),
    )),
    ("Task Limits & Context", (
        ("VOICES_MAX_ROUNDS", "Maximum rounds", "100 rounds"),
        ("VOICES_MAX_SECONDS", "Maximum task time", "1800 seconds, excluding approval and Flex waits"),
        ("VOICES_MAX_OUTPUT_TOKENS", "Maximum output tokens", "Gemini 32768, capped by model. Ollama 4096."),
        ("VOICES_MAX_TOOL_CHARS", "Maximum characters per tool result", "30000 characters"),
        ("VOICES_CONTEXT_TOKENS", "Context tokens", "Gemini up to 200000. Ollama uses its context window."),
        ("VOICES_MAX_CONTEXT_CHARS", "Maximum context characters", "No character cap"),
        ("VOICES_MAX_TOTAL_TOKENS", "Total tokens per run", "4000000 tokens. Enter 0 to disable."),
        ("VOICES_OLLAMA_NUM_CTX", "Ollama context window", "16384 tokens"),
    )),
    ("Environment", (
        ("VOICES_ENV_PASSTHROUGH", "Extra command environment variables", "Built-in names only. Enter comma-separated names."),
    )),
)
EDITABLE = {name: label for _, fields in SETTINGS_SECTIONS for name, label, _ in fields}
NUMBER_FIELDS = {name for name in EDITABLE if name.startswith("VOICES_MAX_")} | {
    "VOICES_CONTEXT_TOKENS", "VOICES_OLLAMA_NUM_CTX",
}
_LOCK = RLock()


def read_settings(path):
    with _LOCK:
        saved = dotenv_values(path, interpolate=False, encoding="utf-8-sig")
        keys = {key for key in (saved.get(GEMINI_KEY), os.environ.get(GEMINI_KEY)) if key}
        values = {}
        for name in EDITABLE:
            value = (saved.get(name) or "") if name in saved else os.environ.get(name, "")
            values[name] = "" if any(key in value for key in keys) else value
        return {"values": values, "gemini_api_key_set": bool(keys)}


def validate_settings(data):
    if not isinstance(data, dict) or set(data) - (EDITABLE.keys() | {GEMINI_KEY}):
        raise ValueError("Send only the supported Voices settings.")
    updates = {}
    for name, raw in data.items():
        label = EDITABLE.get(name, "Gemini API key")
        if not isinstance(raw, str) or len(raw) > 4096 or any(ord(char) < 32 for char in raw):
            raise ValueError(f"{label} must be a single line of text.")
        value = raw.strip()
        if value and name in NUMBER_FIELDS:
            minimum = 0 if name == "VOICES_MAX_TOTAL_TOKENS" else 1
            if not re.fullmatch(r"[0-9]+", value) or int(value) < minimum:
                message = "a nonnegative integer" if minimum == 0 else "a positive integer"
                raise ValueError(f"{label} must be {message} or blank.")
        if value and name == "VOICES_PRICES":
            parse_prices(value)
        if value and name == "VOICES_GEMINI_EXPLICIT_CACHE":
            value = value.lower()
            if value != "off" and not re.fullmatch(r"[1-9][0-9]*", value):
                raise ValueError("Enter off or a positive token threshold.")
        if value and name == "VOICES_GEMINI_THINKING":
            value = value.lower()
            if value not in {"low", "medium", "high"} and not re.fullmatch(r"-1|[0-9]+", value):
                raise ValueError("Gemini thinking must be low, medium, high, an integer budget of at least -1, or blank.")
        if value and name == "VOICES_ENV_PASSTHROUGH" and not all(
                re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", item.strip()) for item in value.split(",") if item.strip()):
            raise ValueError("Enter comma-separated environment variable names.")
        updates[name] = value
    return updates


def save_settings(path, data):
    updates = validate_settings(data)
    if not updates:
        return read_settings(path)

    lock_path = path.parent / "memory" / "settings.lock.sqlite3"
    with _LOCK:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(lock_path, timeout=5)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".env.", delete=False) as stream:
                candidate = Path(stream.name)
            try:
                if path.exists():
                    candidate.write_bytes(path.read_bytes().removeprefix(b"\xef\xbb\xbf"))
                for name, value in updates.items():
                    set_key(candidate, name, value, encoding="utf-8")
                if path.exists():
                    shutil.copymode(path, candidate)
                os.replace(candidate, path)
            finally:
                candidate.unlink(missing_ok=True)
            for name, value in updates.items():
                if value:
                    os.environ[name] = value
                else:
                    os.environ.pop(name, None)
        return read_settings(path)
