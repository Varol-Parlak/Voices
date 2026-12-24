"""Read and update the user's local project registry."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from project_paths import APP_DATA, private_app_path, resolve_path

GOALS_FILE = APP_DATA / "goals.json"
PROJECTS_FILE = APP_DATA / "projects.json"


def _read_object(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
    except (UnicodeError, ValueError) as exc:
        raise ValueError(f"{path.name} has invalid project settings. Repair it before adding projects.") from exc
    return data


def _unique_id(goals, base):
    candidate, suffix = base, 2
    while candidate in goals:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def load_goals():
    try:
        goals = _read_object(GOALS_FILE)
    except FileNotFoundError:
        try:
            legacy = _read_object(PROJECTS_FILE)
        except FileNotFoundError:
            return {}
        goals = {}
        for keyword, paths in legacy.items():
            if not isinstance(paths, dict):
                raise ValueError("projects.json has invalid project settings. Repair it before adding projects.")
            goal = _unique_id(goals, keyword.replace(" ", "_"))
            goals[goal] = {"keywords": [keyword], "folders": list(paths.values()), "profile": ""}

    for entry in goals.values():
        folders = entry.get("folders", []) if isinstance(entry, dict) else None
        if not isinstance(folders, list) or not all(isinstance(folder, str) for folder in folders):
            raise ValueError("The local project registry has invalid folder settings.")
    return goals


def get_goal_profile(goal_id):
    profile = load_goals().get(goal_id, {}).get("profile")
    if isinstance(profile, str) and profile:
        path = (APP_DATA / profile).resolve()
        if path.is_relative_to(APP_DATA / "knowledge") and path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return ""


def _canonical_folder(folder, include_missing=False):
    try:
        path = Path(folder).expanduser().resolve(strict=not include_missing)
        if include_missing or path.is_dir():
            return path
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _canonical_folders(goals, include_missing=False):
    folders = {}
    for goal, settings in goals.items():
        for folder in settings.get("folders", []):
            path = _canonical_folder(folder, include_missing)
            if path is not None:
                folders[path] = goal
    return folders


def configured_folders(*, include_missing=False):
    return {str(path): goal for path, goal in _canonical_folders(load_goals(), include_missing).items()}


def _save_goals(goals):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=GOALS_FILE.parent,
                                         prefix="goals.json.", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(goals, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, GOALS_FILE)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def register_project(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("Enter the absolute path to an existing project folder.")
    try:
        requested = Path(value).expanduser()
        if not requested.is_absolute():
            raise ValueError("Enter the absolute path to an existing project folder.")
        path = requested.resolve(strict=True)
        if not path.is_dir():
            raise ValueError("Select an existing directory.")
        if path == Path(path.anchor) or private_app_path(requested):
            raise ValueError("Select a project folder outside filesystem roots and private Voices data.")
        resolve_path(path, ".")
    except (OSError, RuntimeError) as exc:
        raise ValueError("The project directory could not be opened.") from exc

    # Keep the lock separate from the JSON file so replacement also works on Windows.
    with closing(sqlite3.connect(GOALS_FILE.with_suffix(".json.lock"), timeout=10)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        goals = load_goals()
        folders = _canonical_folders(goals)
        if path in folders:
            actual = next(existing for existing in folders if existing == path)
            return str(actual), folders[actual], False
        goal = _unique_id(goals, "_".join(path.name.lower().split()) or "project")
        goals[goal] = {"keywords": [path.name], "folders": [str(path)], "profile": ""}
        _save_goals(goals)
    return str(path), goal, True


def unregister_project(path):
    root = Path(path)
    with closing(sqlite3.connect(GOALS_FILE.with_suffix(".json.lock"), timeout=10)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        goals = load_goals()
        changed = False
        for settings in goals.values():
            folders = settings.get("folders", [])
            remaining = [folder for folder in folders if _canonical_folder(folder, include_missing=True) != root]
            if remaining != folders:
                settings["folders"] = remaining
                changed = True
        if changed:
            _save_goals(goals)
        return changed
