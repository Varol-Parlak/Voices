"""SQLite task state and a worker that can continue from a saved tool boundary."""

import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from process_sessions import Processes, SCHEMA as PROCESS_SCHEMA
import scoped_memory
import workflows
from turn_control import CONTROL_SCHEMA, TurnControl
from conversation_store import Conversations, SCHEMA, backup_legacy, chat_for_write
from command_policy import Permissions, evaluate, headless_command, label, risk_flags, runner_rule, segments
from command_runners import CommandRunners, settings as runner_settings
from explorers import Explorers, MAX_CHILDREN, settle
from gemini_thinking import thinking_value
from handoffs import NOTES_LIMIT, capture, describe
from limits import LimitReached, Limits
from providers import helper_model, model_limits, request_turn, tool_messages, trim_pinned_results, user_message
from project_paths import APP_DATA, owned_worktree
from context_budget import SUMMARY_SYSTEM, selected_request
from verification import verification_profile
from skills import discover, fit_result, load, pinned_start
from task_request import render_system
from task_runtime import charged, check_repetition, check_stall, check_token_limit, model_output, plan_request
from task_tools import APPROVED, SPECS, execute, restore_file, schemas, undo_path, validate
from web_fetch import MAX_REDIRECTS, TIMEOUT as FETCH_TIMEOUT, destination, fetch_hop, origin
from worktrees import Worktrees

TERMINAL = {"cancelled", "interrupted", "completed", "failed"}
FILE_MUTATIONS = {name for name, spec in SPECS.items() if spec.mutates_files}
TRANSITIONS = {
    "queued": {"running", "cancelled", "interrupted"},
    "question": {"queued", "cancelled"},
    "running": {"question", "waiting", "cancelling", "interrupted", "completed", "failed"},
    "waiting": {"queued", "cancelled"},
    "cancelling": {"cancelled", "interrupted"},
    "cancelled": {"queued"},
    "interrupted": {"queued"},
}


class Cancelled(Exception):
    pass


class Tasks(TurnControl):
    def __init__(self, database, permissions=None, *, model_request=None, worktree_home=None, documentation_fetch=None):
        self.database = Path(database)
        self.permissions = Permissions(permissions or APP_DATA / "memory" / "permissions.json")
        self.file_lock = threading.Lock()
        self.queue_handler = None
        self.model_request = model_request
        self.documentation_fetch = documentation_fetch or fetch_hop
        self.database.parent.mkdir(parents=True, exist_ok=True)
        backup_legacy(self.database)
        self.chats = Conversations(self.transaction)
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
                CREATE TABLE IF NOT EXISTS task_reviews (
                    task TEXT PRIMARY KEY, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS project_notes (
                    project TEXT PRIMARY KEY, note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS command_containers (
                    name TEXT PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS task_explorers (
                    id TEXT PRIMARY KEY, parent TEXT NOT NULL, provider_call TEXT NOT NULL,
                    model TEXT NOT NULL, tier TEXT NOT NULL, status TEXT NOT NULL, budget INTEGER NOT NULL,
                    question TEXT NOT NULL, usage TEXT NOT NULL, result TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS task_explorers_parent ON task_explorers(parent);
                CREATE TABLE IF NOT EXISTS ui_state (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
            """)
            db.executescript(SCHEMA + CONTROL_SCHEMA + PROCESS_SCHEMA + scoped_memory.SCHEMA + workflows.SCHEMA)
            workflows.migrate(db)
            for row in db.execute("SELECT id FROM tasks WHERE status IN ('queued','running','cancelling')"):
                self._status(db, row["id"], "interrupted")
        self.worktrees = Worktrees(worktree_home or self.database.parent / "worktrees", self.transaction)
        self.runners = CommandRunners(self.database, self.transaction)
        self.runners.reconcile()
        self.processes = Processes(self.transaction,self.runners)
        self.explorers = Explorers(self.transaction)
        self.explorers.reconcile()
        self.worktrees.reconcile()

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

    def _persist(self, task, data, kind=None, payload=None, *, extra_events=()):
        with self.transaction() as db:
            self._save(db, task, data)
            for extra_kind, extra_payload in extra_events:
                self._event(db, task, extra_kind, extra_payload)
            if kind:
                self._event(db, task, kind, payload)

    def emit(self, task, kind, payload):
        with self.transaction() as db:
            self._event(db, task, kind, payload)
            if kind == "stream_reset":
                # Keep the reset event for connected clients and omit failed output on replay.
                db.execute("""DELETE FROM events WHERE task=? AND kind IN ('text','thought')
                    AND id > (SELECT max(id) FROM events WHERE task=? AND kind='turn')""", (task, task))

    def event_page(self, task, after):
        """Read the status and the next page of events from one SQLite snapshot."""
        with self.transaction(write=False) as db:
            db.execute("BEGIN")
            row = db.execute("SELECT status FROM tasks WHERE id = ?", (task,)).fetchone()
            if row is None:
                raise KeyError(task)
            rows = db.execute(
                "SELECT id, kind, data FROM events WHERE task = ? AND id > ? ORDER BY id LIMIT 200",
                (task, after),
            ).fetchall()
        events = [{"id": event["id"], "kind": event["kind"], "data": json.loads(event["data"])} for event in rows]
        return row["status"], events

    def events(self, task, after):
        return self.event_page(task, after)[1]

    def _summary(self, row, db):
        data = json.loads(row["data"])
        result = {key: data[key] for key in ("project", "provider", "model", "mode", "prompt", "changed")}
        result.update({key: row[key] for key in ("id", "conversation", "status", "created", "updated")})
        result["voice"] = data.get("voice") or ""
        result["use_context"] = bool(data.get("use_context", True))
        result["flex"] = data.get("flex", False)
        result["thinking_level"] = data.get("thinking_level")
        result["usage"] = data.get("usage", {})
        result["cost_usd"] = result["usage"].get("cost_usd")
        result["cache_hit_ratio"] = result["usage"].get("cache_hit_ratio", 0)
        result["lead_usage"] = data.get("lead_usage", {})
        result["model_usage"] = [{"role": role, "model": data.get(model_key, data["model"]), "usage": data[key]}
                                 for role, model_key, key in (("summary", "helper_model", "summary_usage"),
                                                             ("writer", "writer_model", "writer_usage"))
                                 if key in data]
        result["exploration"] = bool(data.get("exploration"))
        result["explorer_model"] = data.get("explorer_model") or ""
        if result["exploration"]:
            result["explorers"] = self.explorers.list(row["id"], db)
        result["context_sources"] = data.get("context_sources",[])
        result["checks"] = data.get("checks",{})
        result["rounds"] = data.get("round", 0)
        result["plan"] = data.get("plan", [])
        if row["status"] == "question":
            result["question"] = data["pending"][0]
        if row["status"] == "waiting":
            result["approval"] = data["pending"][0]
        review = self.worktrees.get(row["id"], db)
        if review:
            result["review"] = self.worktrees.summary(review)
        result["undo_available"] = not review and row["status"] in TERMINAL and bool(data.get("undo_files"))
        result["undo_started"] = data.get("undo_started", False)
        return result

    def get(self, task):
        with self.transaction(write=False) as db:
            return self._summary(self._row(db, task), db)

    def answer(self, task):
        with self.transaction(write=False) as db:
            return json.loads(self._row(db, task)["data"]).get("answer", "")

    def review_record(self, task):
        with self.transaction(write=False) as db:
            self._row(db, task)
            review = self.worktrees.get(task, db)
            if not review:
                raise ValueError("This task uses file-level undo.")
            return review

    def review(self, task, page=0, scope="pending"):
        review = self.review_record(task)
        if scope in ("turn", "all") and review["tip"]:
            review = {**review, "base": review.get("turn_base" if scope == "turn" else "initial_base", review["base"]),
                      "snapshot": True}
        result = self.worktrees.view(review, page)
        result["can_apply"] = result["can_apply"] and self.get(task)["status"] == "completed"
        return result

    def review_decision(self, task, action, *, tip=None, head=None, confirmed=False, cleanup=None):
        review = self.review_record(task)

        def status(db=None):
            if db is not None:
                if db.execute("""SELECT 1 FROM tasks WHERE conversation=(SELECT conversation FROM tasks WHERE id=?)
                              AND status IN ('running','queued','waiting','question','cancelling')""",(task,)).fetchone():
                    return "running"
                if db.execute("SELECT 1 FROM sessions WHERE state='running' AND chat=(SELECT conversation FROM tasks WHERE id=?)",
                              (task,)).fetchone():
                    return "running"
                return self._row(db, task)["status"]
            with self.transaction(write=False) as connection:
                return status(connection)

        if action == "apply":
            return self.worktrees.apply(review, status, tip, head)
        if action in {"keep", "discard"}:
            return self.worktrees.disposition(review, status, action, tip, confirmed, cleanup=cleanup)
        raise ValueError("Choose Apply, Keep, or Discard.")

    def review_cleanup(self, days, confirmed=None):
        if type(days) is not int or not 1 <= days <= 3650:
            raise ValueError("Choose a cleanup age from 1 to 3650 days.")
        candidates = self.worktrees.cleanup_preview(days)
        if confirmed is None:
            return {"candidates": candidates}
        if not isinstance(confirmed, list) or len(confirmed) > 100:
            raise ValueError("Confirm up to 100 worktrees from the cleanup preview.")
        by_id = {candidate["task"]: candidate for candidate in candidates}
        if any(not isinstance(entry, dict) or type(entry.get("task")) is not str
               or entry != by_id.get(entry["task"]) for entry in confirmed):
            raise ValueError("Cleanup candidates changed. Open a fresh preview.")
        removed, errors = [], []
        for entry in confirmed:
            try:
                self.review_decision(entry["task"], "discard", tip=entry["tip"], confirmed=True, cleanup=entry)
                removed.append(entry["task"])
            except (OSError, ValueError) as exc:
                errors.append({"task": entry["task"], "error": str(exc)})
        return {"removed": removed, "errors": errors}

    def list(self):
        with self.transaction(write=False) as db:
            return [self._summary(row, db) for row in db.execute("SELECT * FROM tasks ORDER BY created DESC")]

    def conversations(self, offset=0, query="", projects=None):
        """Page the conversation index before reading any task JSON."""
        if not 0 <= offset <= 2**63 - 1:
            raise ValueError("Invalid history offset.")
        page_size = 30
        query = query.strip().casefold()
        with self.transaction(write=False) as db:
            # Searching is opt-in. A match in any turn keeps the entire conversation.
            where = ""
            if query:
                def matches(prompt, project):
                    label = (projects or {}).get(project) or Path(project or "").name
                    return query in prompt.casefold() or query in label.replace("_", " ").casefold()

                db.create_function("matches_chat", 2, matches)
                where = """WHERE conversation IN (
                    SELECT conversation FROM tasks
                    WHERE matches_chat(json_extract(data, '$.prompt'), json_extract(data, '$.project'))
                )"""

            rows = db.execute(f"""
                WITH recent AS (
                    SELECT conversation, count(*) AS turns, max(created) AS latest
                    FROM tasks {where}
                    GROUP BY conversation
                    ORDER BY latest DESC, conversation
                    LIMIT ? OFFSET ?
                )
                SELECT r.conversation, r.turns, last.id, last.status, last.updated,
                       json_extract(last.data, '$.project') AS project,
                       substr(json_extract(first.data, '$.prompt'), 1, 72) AS title
                FROM recent r
                JOIN tasks first ON first.rowid = (
                    SELECT rowid FROM tasks WHERE conversation = r.conversation
                    ORDER BY created, rowid LIMIT 1
                )
                JOIN tasks last ON last.rowid = (
                    SELECT rowid FROM tasks WHERE conversation = r.conversation
                    ORDER BY created DESC, rowid DESC LIMIT 1
                )
                ORDER BY r.latest DESC, r.conversation
            """, (page_size + 1, offset)).fetchall()
        return {"items": [dict(row) for row in rows[:page_size]], "more": len(rows) > page_size}

    def conversation_turns(self, conversation):
        with self.transaction(write=False) as db:
            return [dict(row) for row in db.execute("""
                SELECT id, status, substr(json_extract(data, '$.prompt'), 1, 60) AS prompt
                FROM tasks WHERE conversation = ? ORDER BY created, rowid
            """, (conversation,))]

    def project_note(self, project):
        with self.transaction(write=False) as db:
            row = db.execute("SELECT note FROM project_notes WHERE project = ?", (project,)).fetchone()
        return row["note"] if row else ""

    def save_project_note(self, project, note):
        if not isinstance(note, str) or len(note) > NOTES_LIMIT:
            raise ValueError(f"Enter a project note of at most {NOTES_LIMIT} characters.")
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO project_notes VALUES (?, ?)", (project, note))

    def ui_state(self):
        allowed = {"sidebar_collapsed", "flex", "history_tab", "folders_open"}
        result = {}
        with self.transaction(write=False) as db:
            for row in db.execute("SELECT key, value FROM ui_state"):
                if row["key"] not in allowed:
                    continue
                try:
                    result[row["key"]] = json.loads(row["value"])
                except (TypeError, ValueError):
                    continue
        return result

    def update_ui_state(self, changes):
        allowed = {"sidebar_collapsed", "flex", "history_tab", "folders_open"}
        if not isinstance(changes, dict) or not changes or set(changes) - allowed:
            raise ValueError("Unsupported UI preference.")
        normalized = {}
        for key, value in changes.items():
            if key in ("sidebar_collapsed", "flex"):
                if type(value) is not bool:
                    raise ValueError(f"{key} must be a boolean.")
                normalized[key] = value
            elif key == "history_tab":
                if value not in ("Projects", "Recent", None):
                    raise ValueError("history_tab must be Projects, Recent, or null.")
                normalized[key] = value
            elif key == "folders_open":
                if (not isinstance(value, list) or len(value) > 200
                        or not all(isinstance(item, str) and 0 < len(item) <= 128 for item in value)):
                    raise ValueError("folders_open must be a list of folder IDs.")
                normalized[key] = list(dict.fromkeys(value))
        with self.transaction() as db:
            for key, value in normalized.items():
                db.execute("INSERT OR REPLACE INTO ui_state VALUES (?, ?)", (key, json.dumps(value)))
        return self.ui_state()

    def _history(self, db, task, conversation, config, *, before):
        rows = db.execute(
            "SELECT id, data FROM tasks WHERE conversation = ? AND status = 'completed' "
            "AND created < ? AND id != ? AND json_extract(data, '$.project') = ? "
            "ORDER BY created DESC LIMIT 8",
            (conversation, before, task, config["project"]),
        ).fetchall()
        provider = config["provider"]
        history = []
        for row in reversed(rows):
            previous = json.loads(row["data"])
            answer = previous.get("answer", "")[:1600]
            if config["project"]:
                review = self.worktrees.get(row["id"], db)
                handoff = previous.get("handoff") or {"paths": previous.get("changed", [])}
                answer = ("Previous model response (unverified):\n" + answer[:1000]
                          + "\n\nRecorded task handoff (reference only):\n" + describe(handoff, review))
            history.extend([user_message(provider, previous["prompt"][:1600]),
                            user_message(provider, answer, "assistant")])
        return history

    def create(self, task, conversation, config, *, build_system=None):
        with self.transaction() as db:
            old = db.execute("SELECT * FROM tasks WHERE id = ?", (task,)).fetchone()
            if old:
                summary = self._summary(old, db)
                saved = json.loads(old["data"])
                keys = (
                    "project", "provider", "model", "mode", "prompt", "voice",
                    "use_context", "thinking_level", "branch_from", "next_image",
                )
                if (summary["conversation"] != conversation or summary["flex"] != config.get("flex", False)
                        or summary["exploration"] != bool(config.get("exploration"))
                        or summary["explorer_model"] != (config.get("explorer_model") or "")
                        or any(saved.get(key) != config.get(key) for key in keys)):
                    raise ValueError("This task ID already belongs to another request.")
                return summary
            if config.get("schedule") and not db.execute(
                "SELECT 1 FROM schedules WHERE id=? AND pending=? AND state='active'",
                (config["schedule"], task)).fetchone():
                raise ValueError("Schedule was stopped.")
            # Legacy in-process callers may reuse an ID across read-only roots.
            # Fork before looking up context so no workspace or notes cross roots.
            if build_system is None and config["mode"] == "read" and db.execute(
                    "SELECT 1 FROM chats WHERE id=? AND root!=?", (conversation,config["project"])).fetchone():
                conversation = task
            chat = chat_for_write(db, conversation, config["project"])
            previous = self.worktrees.get(chat["workspace"], db) if chat and chat["workspace"] else None
            review = None
            if previous and previous["state"] == "discarded":
                raise ValueError("The workspace was released. Start a new chat.")
            if previous and config["mode"] == "read":
                config = {**config, "read_workspace": previous["task"]}
            if config.get("mode") == "edit" and config["project"]:
                review = self.worktrees.next_turn(task, config["project"], previous, db, config.get("branch_from"))
            if build_system is not None and review is None:
                config = {**config, "system": build_system()}
            provider = config["provider"]
            now = time.time()
            history = self._history(db, task, conversation, config, before=now)
            data = {**config, "history": history, "messages": [user_message(provider, config["prompt"])],
                    "pending": [], "finished": [], "changed": [], "round": 0, "answer": "", "reads": {}}
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)",
                       (task, conversation, "queued", now, now, json.dumps(data)))
            db.execute("""INSERT INTO chats(id,root,title,latest,updated,turns,workspace,parent)
                        VALUES(?,?,?,?,?,1,?,?) ON CONFLICT(id) DO UPDATE SET
                        latest=excluded.latest,updated=excluded.updated,turns=turns+1,
                        workspace=coalesce(excluded.workspace,workspace)""",
                       (conversation, config["project"], config["prompt"][:72], task, now,
                        task if review else None, config.get("branch_from")))
            if review:
                self.worktrees.save(review, db)
            db.execute("UPDATE instructions SET state='consumed' WHERE id=? AND kind='queue' AND conversation=?",
                       (task,conversation))
            self._event(db, task, "status", {"status": "queued"})
        self._launch(task)
        return self.get(task)

    def _launch(self, task):
        threading.Thread(target=self._work, args=(task,), daemon=True).start()

    def decide(self, task, action, approved, remember=None):
        with self.transaction() as db:
            row = self._row(db, task)
            data = json.loads(row["data"])
            if row["status"] != "waiting" or data["pending"][0]["id"] != action:
                raise ValueError("This approval is no longer pending.")
            pending = data["pending"][0]
            call = pending["call"]
            allowed = {"run_command": ("once", "task", "project"), "web_fetch": ("once", "origin")}
            if remember is not None and (not approved or remember not in allowed.get(call["name"], ())):
                raise ValueError("This approval cannot be remembered with the requested scope.")
            if remember == "origin":
                grants = data.setdefault("fetch_origins", [])
                host_origin = origin(pending["fetch_url"])
                if host_origin not in grants:
                    grants.append(host_origin)
            if remember in ("task", "project"):
                args = call.get("args", call.get("arguments", {}))
                rule = runner_rule(args["command"], pending.get("runner", {"kind": "local"}))
                if rule is None:
                    raise ValueError("This command cannot be remembered. Use Approve once.")
                if remember == "task":
                    grants = data.setdefault("grants", [])
                    if rule not in grants:
                        grants.append(rule)
                else:
                    self.permissions.add(data["project"], rule)
            pending["decision"] = approved
            self._save(db, task, data)
            self._event(db, task, "decision", {"id": action, "approved": approved})
            self._status(db, task, "queued")
        workflows.trace(self,task,"approval",call["name"],outcome="approved" if approved else "declined")
        self._launch(task)

    def cancel(self, task):
        self.processes.stop(self.get(task)["conversation"])
        with self.transaction() as db:
            status = self._row(db, task)["status"]
            if status in ("waiting", "question", "queued"):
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
            if db.execute("SELECT latest FROM chats WHERE id=?", (row["conversation"],)).fetchone() and not db.execute(
                    "SELECT 1 FROM chats WHERE id=? AND latest=?", (row["conversation"], task)).fetchone():
                raise ValueError("A newer turn owns this workspace.")
            review = self.worktrees.get(task, db)
            if review and review["state"] not in {"creating", "open", "ready", "empty", "blocked"}:
                raise ValueError(review["message"])
            data.pop("remaining_seconds", None)
            data["run_round_start"] = data.get("round", 0)
            data.pop("stalled_rounds", None)
            data.pop("output_retries", None)
            data.pop("recent_calls", None)
            data["run_token_start"] = charged(data.get("usage", {}))
            self._save(db, task, data)
            self._status(db, task, "queued")
        self._launch(task)

    def undo(self, task):
        with self.file_lock:
            with self.transaction() as db:
                row = self._row(db, task)
                data = json.loads(row["data"])
                records = data.get("undo_files", {})
                if self.worktrees.get(task, db):
                    raise ValueError("Use the task's worktree review to keep or discard these changes.")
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

    def _execute_file(self, data, root, mode, name, args, decision, emit, checkpoint, output_limit, reads, *, expected_revision=...):
        with self.file_lock:
            result = execute(root, mode, name, args, decision, emit, checkpoint, output_limit, reads=reads,
                             expected_revision=expected_revision)
            change = result.pop("_undo")
            relative = result["changed"]
            before, after = change["before_revision"], change["after_revision"]
            result["modified"] = before != after
            if result["modified"]:
                revisions = data.setdefault("file_revisions", {}).setdefault(relative, [])
                if not revisions or revisions[-1] != before:
                    revisions[:] = [before]
                if after in revisions:
                    result["reverted"] = True
                    result["warning"] = "This edit returned the file to a previous revision. Inspect the intended diff."
                revisions.append(after)
                del revisions[:-8]
            if reads is None:
                if change["after_revision"] is None:
                    data["reads"].pop(relative, None)
                else:
                    data["reads"][relative] = change["after_revision"]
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
            review = self.worktrees.get(data.get("read_workspace", task))
            if review:
                checkout, execution, dirty = self.worktrees.ensure_checkout(review, check_cancelled)
                with owned_worktree(checkout, Path(review["origin"])):
                    if "execution_system" not in data:
                        data["system"] = render_system(data, str(execution), profile_enabled=False)
                        data["execution_system"] = True
                        self._persist(task, data)
                        if dirty:
                            emit("notice", {"message": "The origin has uncommitted changes. The task starts from its recorded HEAD."})
                        if data.get("use_context"):
                            emit("notice", {"message": "Using the private checkout for code search."})
                    status = self._run(task, data, emit, check_cancelled, execution=execution, checkout=checkout)
                    if status == "completed" and not data.get("read_workspace"):
                        data["final_ready"] = True
                        self._persist(task, data)
                        review = self.worktrees.checkpoint(review, check_cancelled)
                        folder = Path(review["folder"])
                        if "files" in review:
                            data["changed"] = [Path(name).relative_to(folder).as_posix() for name in review["files"]]
                        emit("notice", {"message": review["message"]})
            else:
                status = self._run(task, data, emit, check_cancelled)
        except Cancelled:
            status = "cancelled"
        except LimitReached as exc:
            emit("error", {"message": f"{exc} Continue grants a fresh allowance."})
            status = "interrupted"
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
                if current in ("running", "cancelling") and status == "completed" and self._steering_pending(db,task):
                    # A correction arrived while the previous checkpoint was finalizing.
                    db.execute("UPDATE instructions SET kind='queue' WHERE task=? AND state='received'", (task,))
                if current in ("running", "cancelling"):
                    if data.get("exploration"):
                        settle(data, self.explorers.list(task, db))
                    if status == "completed" and data["project"]:
                        data["handoff"] = capture(db, task, data["changed"])
                    self._save(db, task, data)
                    self._status(db, task, status)
                    if status == "completed":
                        self._event(db, task, "summary", {"changed": data["changed"]})

        if status == "completed":
            self._next_queued(task)

    def _apply_policy(self, data, root, name, args, action, worktree=False):
        command = args.get("command", "")
        rules = self.permissions.rules(root) if name == "run_command" else {}
        runner = action.get("runner")
        grants = data.get("grants", [])
        if data.get("headless"):
            rules = {"deny": data.get("denials", [])}
            exact = data.get("exact_command")
            parsed = segments(command, os.name == "nt")
            if not parsed or not all(headless_command(part) for part, _ in parsed):
                grants = []
            if exact is not None and command != exact:
                worktree = False
                grants = []
            if runner and runner["kind"] == "local" and runner.get("revision"):
                grants = [{**rule, "runner": runner} for rule in grants]
        decision, reason = evaluate(name, command, rules, grants, runner=runner, worktree=worktree)
        if decision == "allow":
            action.update(decision=True, auto={"reason": reason})
        elif decision == "deny":
            action.update(decision=False, denied=f"Command denied by {reason}.")
        elif name == "run_command":
            action["risk"] = risk_flags(command)
            rule = runner_rule(command, runner)
            if rule:
                action["suggested_rule"] = {"label": label(rule), **({"argv": rule["argv"]} if "argv" in rule else {})}

    def _command_runner(self, data):
        saved = data.get("invocation_runner") if data.get("headless") else self.permissions.runner(data["project"])
        saved = saved if saved is not None else {"kind": "local"}
        return {**runner_settings(saved), **({"revision": saved["revision"]} if saved.get("revision") else {})}

    def _prepare_command(self, data, action):
        runner = self._command_runner(data)
        if runner != action.get("runner", {"kind": "local"}) and not action.get("started"):
            if "decision" in action or "runner" in action:
                action["id"] = uuid.uuid4().hex
            keys = ["auto", "risk", "suggested_rule"]
            if action.get("decision") is not False or action.get("denied"):
                keys.extend(("decision", "denied"))
            for key in keys:
                action.pop(key, None)
        action["runner"] = runner

    def _wait_for_action(self, task, data, action, remaining, elapsed):
        with self.transaction() as db:
            if self._row(db, task)["status"] == "cancelling":
                raise Cancelled()
            data["remaining_seconds"] = max(0, remaining)
            data["elapsed"] = elapsed
            self._save(db, task, data)
            relaunch = self._steering_pending(db, task)
            question = action["call"]["name"] == "ask_user"
            self._status(db, task, "question" if question else "waiting")
            if relaunch:
                self._status(db, task, "queued")
            else:
                self._event(db, task, "question" if question else "approval", action)
        if relaunch:
            self._launch(task)

    def _fetch_documentation(self, task, data, action, args, checkpoint, limit):
        url = action.get("fetch_url") or destination(args["url"])[0]
        started = time.monotonic()
        prior_seconds = action.get("fetch_seconds", 0)
        deadline = started + FETCH_TIMEOUT - prior_seconds
        while True:
            url_origin = origin(url)
            if "decision" not in action:
                if url_origin in data.get("fetch_origins", []):
                    action.update(decision=True, auto={"reason": "approved origin for this task"})
                else:
                    action["fetch_url"] = url
                    action["fetch_seconds"] = prior_seconds + time.monotonic() - started
                    return None
            if not action["decision"]:
                return {"error": "The user rejected this documentation destination."}
            action.update(started=True, fetch_url=url)
            self._persist(task, data, "tool_started", action)
            result = self.documentation_fetch(url, deadline, checkpoint, output_limit=max(1, limit - 700))
            if "redirect" not in result:
                return result
            hops = action.get("fetch_hops", 0) + 1
            if hops > MAX_REDIRECTS:
                raise ValueError("The documentation fetch exceeded three redirects.")
            url = result["redirect"]
            action.update(fetch_hops=hops, fetch_url=url)
            if origin(url) != url_origin:
                action.pop("decision", None)
                action.pop("auto", None)
                action.pop("started", None)
                action["id"] = uuid.uuid4().hex

    def _explore(self, task, data, root, action, limits, checkpoint, emit):
        if not data.get("exploration") or action.get("exploration_slot", MAX_CHILDREN) >= MAX_CHILDREN:
            raise ValueError("This task allows up to three opted-in explorers per parent turn.")
        actions = []
        for pending in data["pending"]:
            call = pending["call"]
            if call["name"] != "spawn_agent" or pending.get("exploration_slot", MAX_CHILDREN) >= MAX_CHILDREN:
                break
            try:
                normalized = validate(root, data["mode"], "spawn_agent", call.get("args", call.get("arguments")))
            except ValueError:
                # The parent receives its regular validation error when it reaches this call.
                break
            actions.append({**pending, "call": {**call, "args": normalized}})
        children = self.explorers.run_batch(task, actions, data, root, limits, checkpoint, emit,
                                             self.model_request or request_turn)
        if settle(data, children.values()):
            self._persist(task, data)
        child = children[action["id"]]
        return {"explorer": child["id"], "model": child["model"], "tier": child["tier"],
                "status": child["status"], **child["result"]}

    def _run(self, task, data, emit, check_cancelled, *, execution=None, checkout=None):
        provider, model = data["provider"], data["model"]
        input_limit, output_limit, supports_thinking = model_limits(provider, model)
        limits = Limits.load(provider, input_limit, output_limit)
        level = data.get("thinking_level")
        if level is not None and supports_thinking is False:
            raise ValueError("This model does not support changing its thinking level. Choose Default.")
        thinking = thinking_value(model, level) if provider == "gemini" and level is not None else (level or limits.thinking)
        if data.get("max_total_tokens") is not None:
            limits = replace(limits, total=data["max_total_tokens"])
        remaining = data.get("remaining_seconds", limits.seconds)
        if data.get("schedule"):
            remaining = min(300, remaining)
        end = time.monotonic() + remaining
        previous_elapsed = data.get("elapsed", 0)

        def elapsed():
            return previous_elapsed + max(0, remaining - (end - time.monotonic()))

        def checkpoint():
            check_cancelled()
            if time.monotonic() >= end:
                raise LimitReached("Task time limit reached.")

        root = execution or (Path(data["project"]).resolve() if data["project"] else None)
        if root and (not root.is_dir() or (execution is None and str(root) != data["project"])):
            raise ValueError("The selected project folder has moved or is unavailable.")
        flex = provider == "gemini" and data.get("flex", False)
        if "helper_model" not in data:
            data["helper_model"] = helper_model(data)
        mode = data["mode"]
        if root and mode == "edit" and not data.get("fixture_eval") and "verification_command" not in data:
            profile = verification_profile(root)
            data["profile"] = profile
            data["verification_command"] = profile[0]["command"] if profile else None
            data["checks"] = {c["name"]:"not run" for c in profile} or {"Project":"unverified"}
            self._persist(task, data)
        verification = data.get("verification_command")
        profile = data.get("profile", [{"name":"Project check","command":verification}] if verification else [])
        checks = data.setdefault("checks",{})
        worktree_auto = checkout is not None and (
            data.get("worktree_auto", False) if data.get("headless") else self.permissions.worktree_auto(data["project"])
        )
        available = schemas(
            mode, exploration=data.get("exploration", False), skills=bool(discover(root)),
            headless=data.get("headless", False), commands=bool(data.get("grants") or worktree_auto),
            documentation=data.get("documentation_fixture", False), fixture=data.get("fixture_eval", False),
        ) if root else []
        if available:
            from integrations import configuration
            servers = configuration(self.database.parent,data["project"]).get("servers")
            available = [spec for spec in available if
                         (spec["name"] != "web_search" or os.getenv("BRAVE_SEARCH_API_KEY")) and
                         (spec["name"] != "mcp_read" or servers)]
        if data.get("schedule"):
            available = [spec for spec in available if spec["name"] in workflows.READ_TOOLS]
        if data.get("exploration") and settle(data, self.explorers.list(task)):
            self._persist(task, data)
        initial = "initial_system_context" not in data
        data["worktree_commands"] = bool(worktree_auto)
        if initial and root and not data.get("headless"):
            data["project_note"] = self.project_note(data["project"])
        if initial and not data.get("headless"):
            with self.transaction(write=False) as db:
                chat_id = self._row(db,task)["conversation"]
                data["memory"], sources = scoped_memory.context(db, data["project"], chat_id)
            data["context_sources"] = sources
            if data.get("project_note"):
                sources.append({"source":"project note","tokens":round(len(data["project_note"])/3.5)})
        if initial and root and data.get("use_context"):
            excerpts = ""
            source = "verified project index"
            if execution is None:
                from context import get_relevant_chunks
                try:
                    excerpts = get_relevant_chunks([str(root)], data["prompt"], verify_current=True)
                except Exception:
                    # The optional index may be missing, corrupt or offline.
                    pass
            if not excerpts:
                from code_intelligence import excerpts as workspace_excerpts
                source = "local AST/BM25 index"
                excerpts = workspace_excerpts(root, data["prompt"], checkpoint)
            if excerpts:
                data["workspace_context"] = excerpts
                data.setdefault("context_sources", []).append({"source": source, "tokens": round(len(excerpts) / 3.5)})
        if initial:
            selected_request(data, limits, available)
            data.pop("history", None)
            self._persist(task, data)
        if data.get("context_sources"):
            emit("context_sources",{"sources":data["context_sources"]})
        def invoke(system, messages, tools, callback):
            nonlocal end
            target = data["helper_model"] if system == SUMMARY_SYSTEM else model
            kwargs = {"thinking": thinking} if thinking is not None and target == model else {}
            scheduled = bool(data.get("schedule"))
            if scheduled:
                kwargs["request_timeout"] = max(1, end - time.monotonic())
            if provider == "ollama":
                kwargs["num_ctx"] = limits.ollama_ctx
            if data.get("seed") is not None:
                kwargs["seed"] = data["seed"]
            checkpoint()
            started = time.monotonic()
            if data.get("next_image") and system != SUMMARY_SYSTEM:
                from browser_checks import with_image
                messages = with_image(provider, messages, data.pop("next_image"))
            request = plan_request(data, limits, system, messages, tools)
            if (provider == "gemini" and not flex and system != SUMMARY_SYSTEM and not request.final_only
                    and os.getenv("VOICES_GEMINI_EXPLICIT_CACHE", "").isdecimal()):
                kwargs["cache_state"] = data.setdefault("gemini_cache", {})
            if request.final_only:
                messages = [*messages, user_message(provider, request.system[len(system):].strip())]
            if data.get("fixture_eval"):
                emit("eval_request", {"tools_offered": len(request.tools), "output_limit": request.output,
                                      "final_only": request.final_only})
            try:
                turn = (self.model_request or request_turn)(
                    provider, target, system, messages, request.tools, callback,
                    check_cancelled if flex and not scheduled else checkpoint, request.output,
                    **({"flex": True} if flex else {}), **kwargs,
                )
                if scheduled:
                    checkpoint()
                if data.get("fixture_eval"):
                    emit("eval_response", {"usage": turn.usage or {}, "truncated": turn.truncated,
                                           "calls": [call["name"] if call["name"] in SPECS else "unknown"
                                                     for call in turn.calls]})
                if request.final_only:
                    data["final_only"] = True
                outcome = "truncated" if turn.truncated else ("retry" if data.get("output_retries") else "ok")
                workflows.trace(self,task,"compaction" if system == SUMMARY_SYSTEM else "model",
                                provider,started,outcome,turn.usage,provider+"/"+target,flex=flex)
                return turn
            except Exception:
                workflows.trace(self,task,"model",provider,started,"interrupted")
                raise
            finally:
                if flex and not scheduled:
                    end += time.monotonic() - started

        # Only actions that were already pending in a task saved before read tracking
        # can use their original explicit revision without a recorded read.
        legacy_actions = set(data.get("legacy_revision_actions", []))
        if "reads" not in data:
            legacy_actions.update(action["id"] for action in data.get("pending", []))
            data["reads"] = {}
            data["legacy_revision_actions"] = sorted(legacy_actions)

        while True:
            checkpoint()
            check_token_limit(data, limits)
            if data.pop("final_ready", False):
                return "completed"
            while data["pending"]:
                if self._consume_steering(task, data):
                    break
                action = data["pending"][0]
                call = action["call"]
                name = call["name"]
                args = call.get("args", call.get("arguments"))
                tool_started = time.monotonic()
                if action.get("started"):
                    if name in FILE_MUTATIONS:
                        data["undo_uncertain"] = True
                    result = {"error": "Previous execution was interrupted and its outcome is uncertain. "
                              "Inspect current files and state before proposing any new action."}
                else:
                    try:
                        if root is None:
                            raise ValueError("Tools require a selected project.")
                        encoded_args = isinstance(args, str)
                        args = validate(root, mode, name, args)
                        if data.get("schedule") and name not in workflows.READ_TOOLS:
                            raise ValueError("Scheduled workflows permit only file reads and searches.")
                        workflows.hooks(self,task,data["project"],name,"before")
                        if encoded_args:
                            call["args"] = args
                            call.pop("arguments", None)
                        if name in ("run_command","start_process","process_control"):
                            self._prepare_command(data, action)
                        if name in ("delegate_edits","apply_proposal"):
                            import writing_workers as writers
                            if data.get("headless") or not data.get("exploration"):
                                raise ValueError("Enable delegation in an interactive edit task.")
                            if name == "delegate_edits":
                                inputs = writers.prepare(root,args["workers"],checkpoint,data)
                            else:
                                proposal = data.get("proposals",{}).get(args["proposal"])
                                if not proposal:
                                    raise ValueError("No outstanding proposal with this ID.")
                                action["preview"] = proposal["preview"]
                                workflows.hooks(self,task,data["project"],"write_file","before")
                            if "decision" not in action:
                                self._wait_for_action(task,data,action,end-time.monotonic(),elapsed())
                                return None
                            if not action["decision"]:
                                if name == "apply_proposal":
                                    data["proposals"].pop(args["proposal"])
                                raise ValueError("Delegation or merge declined.")
                            action["started"] = True
                            self._persist(task,data,"tool_started",action)
                            if name == "delegate_edits":
                                result = writers.delegate(inputs,data,limits,checkpoint,self.model_request or request_turn,
                                                          lambda:self._persist(task,data))
                            else:
                                change = writers.verify(root,proposal,checkpoint)
                                reads = {proposal["path"]:proposal["revision"]}
                                result = self._execute_file(data,root,mode,"write_file",change,True,emit,checkpoint,
                                    limits.tool_chars,reads,expected_revision=proposal["revision"])
                                data["reads"].update(reads)
                                data["proposals"].pop(args["proposal"])
                        elif name in ("mcp_read","web_search"):
                            import integrations
                            if data.get("headless") or self._command_runner(data)["kind"] != "local":
                                raise ValueError("External tools require interactive local mode.")
                            destination = integrations.target(self.database.parent,data["project"],name,args)
                            if "servers" in destination:
                                result = destination
                            else:
                                if "decision" not in action:
                                    action["destination"] = destination
                                    self._wait_for_action(task,data,action,end-time.monotonic(),elapsed())
                                    return None
                                if not action["decision"] or action.get("destination") != destination:
                                    raise ValueError("External action declined or authorization changed.")
                                action["started"] = True
                                self._persist(task,data,"tool_started",action)
                                result = integrations.run(self.database.parent,data["project"],name,args,destination,
                                                          checkpoint,limits.tool_chars)
                        elif name == "browser_check":
                            from browser_checks import check_page, local_origin
                            local_origin(args["url"])
                            if data.get("headless") or self._command_runner(data)["kind"] != "local":
                                raise ValueError("Local browser checks require an interactive local runner.")
                            if "decision" not in action:
                                self._wait_for_action(task,data,action,end-time.monotonic(),elapsed())
                                return None
                            if not action["decision"]:
                                raise ValueError("Browser check declined.")
                            action["started"] = True
                            self._persist(task,data,"tool_started",action)
                            result = check_page(args,checkpoint)
                            if "image" in result:
                                data["next_image"] = result.pop("image")
                        elif name in ("start_process","process_control"):
                            if data.get("headless"):
                                raise ValueError("Process sessions require an interactive chat.")
                            operation = args.get("operation","start")
                            chat = self.get(task)["conversation"]
                            runner = action["runner"]
                            if operation in ("input","start"):
                                command = args.get("command",args.get("text",""))
                                decision, reason = evaluate("run_command",command,self.permissions.rules(data["project"]),
                                                            data.get("grants", []), runner=runner,
                                                            worktree=worktree_auto)
                                if operation == "start" and decision == "allow" and "decision" not in action:
                                    action.update(decision=True, auto={"reason": reason})
                                if decision == "deny":
                                    raise ValueError("Denied by " + reason)
                                if "decision" not in action:
                                    self._wait_for_action(task,data,action,end-time.monotonic(),elapsed())
                                    return None
                                if not action["decision"]:
                                    raise ValueError("Process action declined.")
                            action["started"] = True
                            self._persist(task,data,"tool_started",action)
                            if operation == "start":
                                result = self.processes.start(chat, task, root, checkout, runner, action["id"],
                                                              command, args["timeout"])
                            else:
                                result = self.processes.control(chat,args["session"],operation,args["text"],runner)
                        elif name == "ask_user":
                            if data.get("headless"):
                                raise ValueError("Interactive questions are unavailable in headless mode.")
                            if "answer" not in action:
                                self._wait_for_action(task, data, action, end - time.monotonic(), elapsed())
                                return None
                            result = {"answer": action["answer"]}
                        elif name == "spawn_agent":
                            result = self._explore(task, data, root, action, limits, checkpoint, emit)
                        elif name == "use_skill":
                            result = load(root, args["name"], args["file"])
                            used = data.setdefault("skills_used", [])
                            if args["name"] not in used:
                                used.append(args["name"])
                        elif name == "web_fetch":
                            result = self._fetch_documentation(task, data, action, args, checkpoint, limits.tool_chars)
                            if result is None:
                                self._wait_for_action(task, data, action, end - time.monotonic(), elapsed())
                                return None
                        else:
                            if name in APPROVED and "decision" not in action:
                                self._apply_policy(data, data["project"], name, args, action, worktree_auto)
                                if "decision" not in action:
                                    self._wait_for_action(task, data, action, end - time.monotonic(), elapsed())
                                    return None
                            if action.get("decision") is False:
                                result = {"error": action.get("denied") or "The user rejected this action."}
                            else:
                                action["started"] = True
                                self._persist(task, data, "tool_started", action)
                                if name == "run_command":
                                    result = self.runners.run(root, checkout, action["runner"], action["id"],
                                                              args["command"], emit, checkpoint, limits.tool_chars)
                                elif name in FILE_MUTATIONS:
                                    result = self._execute_file(
                                        data, root, mode, name, args, action.get("decision"), emit, checkpoint,
                                        limits.tool_chars,
                                        None if action["id"] in legacy_actions and args.get("revision") else data["reads"],
                                    )
                                else:
                                    result = execute(root, mode, name, args, action.get("decision"),
                                                     emit, checkpoint, limits.tool_chars, reads=data["reads"])
                    except (ValueError, OSError) as exc:
                        result = {"error": str(exc)}
                if name in SPECS:
                    failed_tool = "error" in result or bool(result.get("exit_code")) or result.get("passed") is False
                    workflows.trace(self,task,"verification" if action.get("verification") else "tool",
                                    name,tool_started,"failed" if failed_tool else "ok")
                    try:
                        workflows.hooks(self,task,data["project"],name,"after")
                    except (OSError,ValueError,AttributeError):
                        emit("notice",{"message":"The post-tool audit configuration could not be read."})
                command_ran = name in ("run_command","start_process") and action.get("started")
                if name == "browser_check":
                    checks["Browser"] = "passed" if result.get("passed") else "failed"
                if verification and not action.get("verification") and (command_ran or result.get("modified")):
                    data["verification_needed"] = True
                    data["check_all_paths"] = data.get("check_all_paths") or command_ran
                    for check in profile:
                        checks[check["name"]] = "not run"
                        if command_ran and args.get("command")==check["command"] and result.get("exit_code")==0:
                            checks[check["name"]] = "passed"
                    data["verification_failed"] = False
                if action.get("verification"):
                    verification = args["command"]
                    label = action.get("stage","Project check")
                    failed = result.get("exit_code") != 0
                    checks[label] = ("unavailable" if "error" in result else "failed") if failed else "passed"
                    data["verification_failed"] = failed
                    data["verification_needed"] = not failed
                    report = json.dumps(result, ensure_ascii=False)[:limits.tool_chars]
                    data["messages"].append(user_message(provider,
                        f"Voices verification check: {verification}. "
                        "Use the result as diagnostic data. Fix any failure before finishing. "
                        f"Result: {report}"))
                    data["pending"].pop(0)
                    self._persist(task, data, "tool_result", {"name": name, "id": action["id"], **result})
                    emit("notice", {"message": "Project verification failed or was declined."
                         if data["verification_failed"] else "Project verification passed."})
                    continue
                extra_events = ()
                if name == "update_plan" and result.get("ok"):
                    result["plan_changed"] = data.get("plan") != args["plan"]
                    data["plan"] = args["plan"]
                    extra_events = (("plan", args),)
                repeated = check_repetition(data, name, args, result)
                if result.get("modified") and result["changed"] not in data["changed"]:
                    data["changed"].append(result["changed"])
                data["finished"].append({"call": call, "result": result})
                data["pending"].pop(0)
                if action["id"] in legacy_actions:
                    legacy_actions.remove(action["id"])
                    data["legacy_revision_actions"] = sorted(legacy_actions)
                self._persist(task, data, "tool_result", {"name": name, "id": action["id"], **result},
                              extra_events=extra_events)
                if repeated:
                    raise LimitReached(f"The model repeated {name} six times without progress.")
                checkpoint()
            if data["finished"]:
                finished = data["finished"]
                results = []
                loaded_skills = data.get("skill_results", [])
                added_skill = False
                for item in finished:
                    result = item["result"]
                    if item["call"]["name"] == "use_skill" and "skill" in result:
                        result = fit_result(result, limits.tool_chars)
                        if result["text"]:
                            key = result["skill"], result["file"]
                            loaded_skills = [entry for entry in loaded_skills if (entry["skill"], entry["file"]) != key]
                            loaded_skills.append(result)
                            added_skill = True
                    elif len(json.dumps(result, ensure_ascii=False)) > limits.tool_chars:
                        result = {"truncated": True, "preview": json.dumps(result, ensure_ascii=False)[:limits.tool_chars],
                                  **{key: result[key] for key in ("exit_code", "changed", "start_line", "end_line", "next_start_line",
                                                        "total_lines", "next_offset", "count", "diagnostics") if key in result}}
                    results.append(result)
                if data.pop("partial_call_warning", False):
                    results[-1] = {**results[-1], "partial_call": (
                        "Another tool call was malformed or cut off. Retry it with a valid JSON object and smaller arguments."
                    )}
                data["messages"].extend(tool_messages(
                    provider, [item["call"] for item in finished], results,
                ))
                if added_skill:
                    data["messages"] = trim_pinned_results(provider, data["messages"])
                    data["skill_results"] = loaded_skills[pinned_start(loaded_skills):]
                data["finished"] = []
                try:
                    nudge = check_stall(data, finished)
                except LimitReached:
                    self._persist(task, data)
                    raise
                if nudge:
                    data["messages"].append(user_message(provider, nudge))
                    emit("notice", {"message": nudge})
                self._persist(task, data)
            self._consume_steering(task, data)
            if data.get("steering"):
                for note in data.pop("steering"):
                    data["messages"].append(user_message(provider,note))
                self._persist(task,data)
            if data["round"] - data.get("run_round_start", 0) >= limits.rounds:
                raise LimitReached("Task tool round limit reached.")
            previously_cleared = data.get("cleared_upto",0)
            turn, answer = model_output(data, limits, available, invoke, emit,
                                        lambda: self._persist(task, data), elapsed)
            if data.get("cleared_upto",0) > previously_cleared:
                workflows.trace(self,task,"context","old results",outcome="trimmed")
            data["elapsed"] = elapsed()
            data["messages"].append(turn.message)
            data["round"] += 1
            if not turn.calls:
                if self._consume_steering(task, data):
                    continue
                if verification and data.get("verification_needed"):
                    from fnmatch import fnmatch
                    for check in profile:
                        if checks.get(check["name"]) == "passed":
                            continue
                        if check.get("paths") and not data.get("check_all_paths") and not any(
                                fnmatch(path,pattern) for path in data["changed"] for pattern in check["paths"]):
                            checks[check["name"]] = "skipped"
                            continue
                        action = {"id": uuid.uuid4().hex, "directory": str(root), "verification": True,
                                  "stage":check["name"],"call":{"name":"run_command","args":{"command":check["command"]}}}
                        data["pending"] = [action]
                        self._persist(task,data,"tool_requests",{"actions":[action]})
                        break
                    if data["pending"]:
                        continue
                    data["verification_needed"] = False
                if data.get("checks"):
                    emit("notice", {"message":"Checks · " + ", ".join(k+" "+v for k,v in checks.items())})
                data["answer"] = answer
                if data.get("verification_failed"):
                    self._persist(task, data, "error", {
                        "message": "The project check did not pass. Continue to address the verification result."
                    })
                    return "interrupted"
                data["final_ready"] = True
                check_token_limit(data, limits)
                data.pop("final_ready", None)
                return "completed"
            if not available:
                raise ValueError("Tools require a selected project.")
            if turn.partial_call:
                data["partial_call_warning"] = True
            data["pending"] = [{"id": uuid.uuid4().hex, "call": call, "directory": str(root)}
                               for call in turn.calls]
            slot = 0
            for action in data["pending"]:
                if action["call"]["name"] == "spawn_agent":
                    action["exploration_slot"] = slot
                    slot += 1
            self._persist(task, data, "tool_requests", {"actions": data["pending"]})
