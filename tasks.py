"""SQLite task state and a worker that can continue from a saved tool boundary."""

import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from providers import request_turn, tool_messages, user_message
from task_tools import APPROVED, execute, restore_file, schemas, undo_path, validate

TERMINAL = {"cancelled", "interrupted", "completed", "failed"}
FILE_MUTATIONS = {"edit_file", "delete_file"}
MAX_ROUNDS = int(os.getenv("VOICES_MAX_ROUNDS", "12"))
MAX_SECONDS = int(os.getenv("VOICES_MAX_SECONDS", "600"))
MAX_OUTPUT = int(os.getenv("VOICES_MAX_OUTPUT_TOKENS", "4096"))
TOOL_OUTPUT = int(os.getenv("VOICES_MAX_TOOL_CHARS", "12000"))
CONTEXT_CHARS = int(os.getenv("VOICES_MAX_CONTEXT_CHARS", "48000"))
TRANSITIONS = {
    "queued": {"running", "cancelled", "interrupted"},
    "running": {"waiting", "cancelling", "interrupted", "completed", "failed"},
    "waiting": {"queued", "cancelled"},
    "cancelling": {"cancelled", "interrupted"},
    "cancelled": {"queued"},
    "interrupted": {"queued"},
}


class Cancelled(Exception):
    pass


class Tasks:
    def __init__(self, database):
        self.database = Path(database)
        self.file_lock = threading.Lock()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, conversation TEXT NOT NULL, status TEXT NOT NULL,
                    created REAL NOT NULL, updated REAL NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS tasks_conversation ON tasks(conversation, created);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, task TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_task ON events(task, id);
            """)
            for row in db.execute("SELECT id FROM tasks WHERE status IN ('queued','running','cancelling')"):
                self._status(db, row["id"], "interrupted")

    @contextmanager
    def transaction(self, write=True):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    @staticmethod
    def _row(db, task):
        row = db.execute("SELECT * FROM tasks WHERE id = ?", (task,)).fetchone()
        if row is None:
            raise KeyError(task)
        return row

    @staticmethod
    def _event(db, task, kind, payload):
        db.execute("INSERT INTO events(task, kind, data) VALUES (?, ?, ?)",
                   (task, kind, json.dumps(payload)))

    def _status(self, db, task, status):
        current = self._row(db, task)["status"]
        if status not in TRANSITIONS.get(current, ()):
            raise RuntimeError(f"Invalid task transition from {current} to {status}.")
        db.execute("UPDATE tasks SET status = ?, updated = ? WHERE id = ?",
                   (status, time.time(), task))
        self._event(db, task, "status", {"status": status})

    @staticmethod
    def _save(db, task, data):
        db.execute("UPDATE tasks SET data = ?, updated = ? WHERE id = ?",
                   (json.dumps(data), time.time(), task))

    def _persist(self, task, data, kind=None, payload=None):
        with self.transaction() as db:
            self._save(db, task, data)
            if kind:
                self._event(db, task, kind, payload)

    def emit(self, task, kind, payload):
        with self.transaction() as db:
            self._event(db, task, kind, payload)

    def events(self, task, after):
        with self.transaction(write=False) as db:
            self._row(db, task)
            rows = db.execute(
                "SELECT id, kind, data FROM events WHERE task = ? AND id > ? ORDER BY id LIMIT 200",
                (task, after),
            ).fetchall()
        return [{"id": row["id"], "kind": row["kind"], "data": json.loads(row["data"])} for row in rows]

    @staticmethod
    def _summary(row):
        data = json.loads(row["data"])
        result = {key: data[key] for key in ("project", "provider", "model", "mode", "prompt", "changed")}
        result.update({key: row[key] for key in ("id", "conversation", "status", "created", "updated")})
        result["voice"] = data.get("voice") or ""
        result["use_context"] = bool(data.get("use_context", True))
        result["flex"] = data.get("flex", False)
        if row["status"] == "waiting":
            result["approval"] = data["pending"][0]
        result["undo_available"] = row["status"] in TERMINAL and bool(data.get("undo_files"))
        result["undo_started"] = data.get("undo_started", False)
        return result

    def get(self, task):
        with self.transaction(write=False) as db:
            return self._summary(self._row(db, task))

    def list(self):
        with self.transaction(write=False) as db:
            return [self._summary(row) for row in db.execute("SELECT * FROM tasks ORDER BY created DESC")]

    def create(self, task, conversation, config):
        with self.transaction() as db:
            old = db.execute("SELECT * FROM tasks WHERE id = ?", (task,)).fetchone()
            if old:
                summary = self._summary(old)
                saved = json.loads(old["data"])
                keys = ("project", "provider", "model", "mode", "prompt", "voice", "use_context")
                if (summary["conversation"] != conversation or summary["flex"] != config.get("flex", False)
                        or any(saved.get(key) != config.get(key) for key in keys)):
                    raise ValueError("This task ID already belongs to another request.")
                return summary
            rows = db.execute(
                "SELECT data FROM tasks WHERE conversation = ? AND status = 'completed' ORDER BY created DESC LIMIT 8",
                (conversation,),
            ).fetchall()
            provider = config["provider"]
            history = []
            for row in reversed(rows):
                previous = json.loads(row["data"])
                if previous["project"] == config["project"] and previous["provider"] == provider:
                    history.extend([user_message(provider, previous["prompt"][:1600]),
                                    user_message(provider, previous["answer"][:1600], "assistant")])
            data = {**config, "history": history, "messages": [user_message(provider, config["prompt"])],
                    "pending": [], "finished": [], "changed": [], "round": 0, "answer": ""}
            now = time.time()
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)",
                       (task, conversation, "queued", now, now, json.dumps(data)))
            self._event(db, task, "status", {"status": "queued"})
        self._launch(task)
        return self.get(task)

    def _launch(self, task):
        threading.Thread(target=self._work, args=(task,), daemon=True).start()

    def decide(self, task, action, approved):
        with self.transaction() as db:
            row = self._row(db, task)
            data = json.loads(row["data"])
            if row["status"] != "waiting" or data["pending"][0]["id"] != action:
                raise ValueError("This approval is no longer pending.")
            data["pending"][0]["decision"] = approved
            self._save(db, task, data)
            self._event(db, task, "decision", {"id": action, "approved": approved})
            self._status(db, task, "queued")
        self._launch(task)

    def cancel(self, task):
        with self.transaction() as db:
            status = self._row(db, task)["status"]
            if status in ("waiting", "queued"):
                self._status(db, task, "cancelled")
            elif status == "running":
                self._status(db, task, "cancelling")

    def resume(self, task):
        with self.transaction() as db:
            row = self._row(db, task)
            if row["status"] not in ("cancelled", "interrupted"):
                raise ValueError("Only cancelled or interrupted tasks can continue.")
            data = json.loads(row["data"])
            if data.get("undo_started"):
                raise ValueError("This task's changes have been undone or undo is in progress. Start a new task.")
            data.pop("remaining_seconds", None)
            self._save(db, task, data)
            self._status(db, task, "queued")
        self._launch(task)

    def undo(self, task):
        with self.file_lock:
            with self.transaction() as db:
                row = self._row(db, task)
                data = json.loads(row["data"])
                records = data.get("undo_files", {})
                if row["status"] not in TERMINAL or not records:
                    raise ValueError("There are no recorded file changes to undo for this task.")
                if data.get("undo_uncertain") or any(
                    action.get("started") and action["call"]["name"] in FILE_MUTATIONS
                    for action in data["pending"]
                ):
                    raise ValueError("An interrupted file change has an uncertain outcome. Review the task changes manually.")
                root = Path(data["project"]).resolve()
                if str(root) != data["project"] or not root.is_dir():
                    raise ValueError("The selected project folder has moved or is unavailable.")
                for relative, record in records.items():
                    if record.get("conflict"):
                        raise ValueError(f"{relative}: The file changed between edits. Review its changes manually.")
                    try:
                        undo_path(root, relative, record)
                    except (OSError, ValueError) as exc:
                        raise ValueError(f"{relative}: {exc}") from exc
                data["undo_started"] = True
                self._save(db, task, data)

            restored = []
            for relative in list(records):
                try:
                    checked = undo_path(root, relative, records[relative])
                    restore_file(checked, records[relative])
                except (OSError, ValueError) as exc:
                    return {"restored": restored, "error": f"{relative}: {exc}"}
                restored.append(relative)
                del records[relative]
                self._persist(task, data, "undo", {"path": relative})
            return {"restored": restored}

    def _execute_file(self, data, root, mode, name, args, decision, emit, checkpoint):
        with self.file_lock:
            result = execute(root, mode, name, args, decision, emit, checkpoint, TOOL_OUTPUT)
            change = result.pop("_undo")
            relative = result["changed"]
            records = data.setdefault("undo_files", {})
            previous = records.get(relative)
            if previous:
                if previous["after_revision"] != change["before_revision"]:
                    previous["conflict"] = True
                previous["after_revision"] = change["after_revision"]
            else:
                records[relative] = change
            return result

    def _work(self, task):
        with self.transaction() as db:
            row = self._row(db, task)
            if row["status"] != "queued":
                return
            data = json.loads(row["data"])
            self._status(db, task, "running")

        def check_cancelled():
            with self.transaction(write=False) as db:
                status = self._row(db, task)["status"]
            if status in ("cancelling", "interrupted"):
                raise Cancelled()

        def emit(kind, payload):
            self.emit(task, kind, payload)

        try:
            status = self._run(task, data, emit, check_cancelled)
        except Cancelled:
            status = "cancelled"
        except (ValueError, OSError) as exc:
            emit("error", {"message": str(exc)})
            status = "failed"
        except Exception as exc:
            emit("error", {"message": f"The selected provider or task failed ({type(exc).__name__}). "
                  "Check the model, credentials, and provider availability."})
            status = "failed"
        if status:
            with self.transaction() as db:
                current = self._row(db, task)["status"]
                if current == "cancelling":
                    status = "cancelled"
                if current in ("running", "cancelling"):
                    self._save(db, task, data)
                    self._status(db, task, status)
                    if status == "completed":
                        self._event(db, task, "summary", {"changed": data["changed"]})

    def _run(self, task, data, emit, check_cancelled):
        end = time.monotonic() + data.get("remaining_seconds", MAX_SECONDS)

        def checkpoint():
            check_cancelled()
            if time.monotonic() >= end:
                raise TimeoutError("Task time limit reached.")

        root = Path(data["project"]).resolve() if data["project"] else None
        if root and (str(root) != data["project"] or not root.is_dir()):
            raise ValueError("The selected project folder has moved or is unavailable.")
        provider = data["provider"]
        flex = provider == "gemini" and data.get("flex", False)
        mode = data["mode"]
        available = schemas(mode) if root else []
        if root and data.get("use_context") and not data.get("context_loaded"):
            from context import get_goal_profile, get_relevant_chunks, load_goals

            try:
                goal = data["goal"]
                profile = get_goal_profile(goal, load_goals())[:2400] if goal else ""
                excerpts = get_relevant_chunks([str(root)], data["prompt"], goal_id=goal or "")
                if profile:
                    data["system"] += "\n\nProject profile:\n" + profile
                if excerpts:
                    data["system"] += (
                        "\n\nIndexed excerpts (search hints). Verify relevant code in the current file "
                        "before relying on an excerpt to diagnose a bug or make a change.\n" + excerpts
                    )
            except Exception:
                emit("notice", {"message": "Project retrieval is unavailable. File tools can still inspect the project."})
            data["context_loaded"] = True
            self._persist(task, data)
        while True:
            checkpoint()
            while data["pending"]:
                action = data["pending"][0]
                call = action["call"]
                name = call["name"]
                args = call.get("args", call.get("arguments"))
                if action.get("started"):
                    if name in FILE_MUTATIONS:
                        data["undo_uncertain"] = True
                    result = {"error": "Previous execution was interrupted and its outcome is uncertain. "
                              "Inspect current files and state before proposing any new action."}
                else:
                    try:
                        if root is None:
                            raise ValueError("Tools require a selected project.")
                        args = validate(root, mode, name, args)
                        if name in APPROVED and "decision" not in action:
                            with self.transaction() as db:
                                if self._row(db, task)["status"] == "cancelling":
                                    raise Cancelled()
                                data["remaining_seconds"] = max(0, end - time.monotonic())
                                self._save(db, task, data)
                                self._status(db, task, "waiting")
                                self._event(db, task, "approval", action)
                            return None
                        if action.get("decision") is False:
                            result = {"error": "The user rejected this action."}
                        else:
                            action["started"] = True
                            self._persist(task, data, "tool_started", action)
                            if name in FILE_MUTATIONS:
                                result = self._execute_file(
                                    data, root, mode, name, args, action.get("decision"), emit, checkpoint
                                )
                            else:
                                result = execute(root, mode, name, args, action.get("decision"),
                                                 emit, checkpoint, TOOL_OUTPUT)
                    except (ValueError, OSError) as exc:
                        if type(exc) is TimeoutError:
                            raise
                        result = {"error": str(exc)}
                if result.get("changed") and result["changed"] not in data["changed"]:
                    data["changed"].append(result["changed"])
                data["finished"].append({"call": call, "result": result})
                data["pending"].pop(0)
                self._persist(task, data, "tool_result", {"name": name, "id": action["id"], **result})
                checkpoint()
            if data["finished"]:
                finished = data["finished"]
                results = []
                for item in finished:
                    result = item["result"]
                    if len(json.dumps(result, ensure_ascii=False)) > TOOL_OUTPUT:
                        result = {"truncated": True, "preview": json.dumps(result, ensure_ascii=False)[:TOOL_OUTPUT],
                                  **{key: result[key] for key in ("exit_code", "changed") if key in result}}
                    results.append(result)
                data["messages"].extend(tool_messages(
                    provider, [item["call"] for item in finished], results,
                ))
                data["finished"] = []
                self._persist(task, data)
            if data["round"] >= MAX_ROUNDS:
                raise ValueError("Task reached its tool round limit.")
            messages = data["messages"]
            used = len(json.dumps(messages, ensure_ascii=False)) + len(data["system"])
            if used > CONTEXT_CHARS:
                raise ValueError("Task reached its context limit. Start a follow-up with a narrower request.")
            # Add whole earlier exchanges newest first. The active tool sequence stays intact.
            history = data.get("history", [])
            selected = []
            for index in range(len(history) - 2, -1, -2):
                pair = history[index:index + 2]
                used += len(json.dumps(pair, ensure_ascii=False))
                if used > CONTEXT_CHARS:
                    break
                selected[0:0] = pair

            answer = []

            def model_event(kind, payload):
                if kind == "text":
                    answer.append(payload["text"])
                emit(kind, payload)

            emit("turn", {})
            if flex:
                checkpoint()
                started = time.monotonic()
                turn = request_turn(provider, data["model"], data["system"], selected + messages,
                                    available, model_event, check_cancelled, MAX_OUTPUT, flex=True)
                # Flex requests have a separate timeout and can outlast the task's tool budget.
                end += time.monotonic() - started
                checkpoint()
            else:
                turn = request_turn(provider, data["model"], data["system"], selected + messages,
                                    available, model_event, checkpoint, MAX_OUTPUT)
            data["messages"].append(turn.message)
            data["round"] += 1
            if not turn.calls:
                data["answer"] = "".join(answer)
                return "completed"
            if not available:
                raise ValueError("Tools require a selected project.")
            data["pending"] = [{"id": uuid.uuid4().hex, "call": call, "directory": str(root)}
                               for call in turn.calls]
            self._persist(task, data, "tool_requests", {"actions": data["pending"]})
