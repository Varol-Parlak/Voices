"""Local bounded schedules and metadata-only diagnostics for the task runner."""

from pricing import cost_usd
import sqlite3
import threading
import time
import uuid
from integrations import configuration

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules(
    id TEXT PRIMARY KEY, project TEXT, model TEXT, prompt TEXT,
    minutes INTEGER, remaining INTEGER, due REAL, pending TEXT, last TEXT, state TEXT);
CREATE TABLE IF NOT EXISTS job_runs(
    id TEXT PRIMARY KEY, schedule TEXT, due REAL, state TEXT, UNIQUE(schedule,due));
CREATE TABLE IF NOT EXISTS traces(
    task TEXT, created REAL, kind TEXT, name TEXT, ms INTEGER, outcome TEXT,
    tokens INTEGER, cost REAL);
CREATE INDEX IF NOT EXISTS trace_time ON traces(created);
CREATE TABLE IF NOT EXISTS trace_settings(id INTEGER PRIMARY KEY, days INTEGER);
INSERT OR IGNORE INTO trace_settings VALUES(1,14);
"""
READ_TOOLS = frozenset({"list_files", "read_file", "grep", "glob"})


def migrate(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(schedules)")}
    if "provider" not in columns:
        db.execute("ALTER TABLE schedules ADD COLUMN provider TEXT DEFAULT 'ollama'")
    if "flex" not in columns:
        db.execute("ALTER TABLE schedules ADD COLUMN flex INTEGER DEFAULT 0")


class Scheduler:
    def __init__(self, tasks, submit):
        self.tasks, self.submit = tasks, submit
        self.lock = threading.Lock()
        self.stopped = threading.Event()

    def start(self):
        def worker():
            recovered = False
            while not self.stopped.wait(10):
                try:
                    if not recovered:
                        self.tasks.recover_queued()
                        recovered = True
                    self.tick(time.time())
                except (OSError, sqlite3.Error):
                    continue

        threading.Thread(target=worker, daemon=True, name="voices-schedules").start()
        return self.stopped.set

    def add(self, project, model, prompt, minutes, runs, provider="ollama", flex=None):
        if provider not in ("ollama", "gemini"):
            raise ValueError("Choose Ollama or Gemini.")
        if flex is None:
            flex = provider == "gemini"
        if type(flex) not in (bool, int) or flex not in (0, 1) or (flex and provider != "gemini"):
            raise ValueError("Flex is only available for Gemini.")
        if type(minutes) != int or not 5 <= minutes <= 43200 or type(runs) != int or not 1 <= runs <= 100:
            raise ValueError("Use 5 to 43200 minutes and 1 to 100 runs.")
        if not isinstance(prompt, str) or not 0 < len(prompt.strip()) <= 4000:
            raise ValueError("Supply a workflow of up to 4000 characters.")
        key = str(uuid.uuid4())
        with self.tasks.transaction() as db:
            db.execute(
                """INSERT INTO schedules(id,project,model,prompt,minutes,remaining,due,state,provider,flex)
                   VALUES(?,?,?,?,?,?,?,'active',?,?)""",
                (key, project, model, prompt, minutes, runs, time.time() + minutes * 60, provider, int(flex)),
            )
        return key

    def list(self):
        with self.tasks.transaction(write=False) as db:
            return [dict(row) for row in db.execute("""SELECT s.*,coalesce(t.status,r.state) AS outcome
                FROM schedules s LEFT JOIN job_runs r ON r.id=s.last LEFT JOIN tasks t ON t.id=r.id
                ORDER BY s.rowid DESC""")]

    def stop(self, key):
        with self.tasks.transaction() as db:
            db.execute("UPDATE schedules SET state='stopped' WHERE id=?", (key,))
            db.execute("UPDATE job_runs SET state='stopped' WHERE schedule=? AND state='claimed'", (key,))

    def tick(self, now):
        # A crash after claim reuses the same task id. A committed task never launches again.
        with self.lock:
            with self.tasks.transaction() as db:
                db.execute("DELETE FROM traces WHERE created<?", (now - 86400 * retention(db),))
                due = db.execute(
                    """SELECT s.* FROM schedules s LEFT JOIN tasks t ON t.id=s.last
                    WHERE s.state='active' AND s.due<=? AND s.remaining>0 AND
                    (t.status IS NULL OR t.status IN ('completed','failed','cancelled','interrupted'))
                    ORDER BY s.due LIMIT 1""",
                    (now,),
                ).fetchone()
                if due is None:
                    return
                key = due["id"]
                identifier = due["pending"] or str(uuid.uuid4())
                db.execute(
                    "INSERT OR IGNORE INTO job_runs VALUES(?,?,?,'claimed')", (identifier, key, due["due"])
                )
                db.execute("UPDATE schedules SET pending=? WHERE id=?", (identifier, key))
                exists = db.execute("SELECT 1 FROM tasks WHERE id=?", (identifier,)).fetchone()
            state = "submitted"
            try:
                if not exists:
                    self.submit(identifier, dict(due))
            except (ValueError, KeyError, OSError):
                state = "unavailable"
            with self.tasks.transaction() as db:
                db.execute("UPDATE job_runs SET state=? WHERE id=? AND state='claimed'", (state, identifier))
                db.execute(
                    """UPDATE schedules SET last=?,pending=NULL,due=?,remaining=remaining-1,
                   state=CASE WHEN remaining=1 THEN 'finished' ELSE 'active' END
                   WHERE id=? AND pending=? AND state='active'""",
                    (identifier, now + due["minutes"] * 60, key, identifier),
                )


def retention(db):
    return db.execute("SELECT days FROM trace_settings WHERE id=1").fetchone()[0]


def diagnostics(tasks, days=None):
    with tasks.transaction() as db:
        if days is not None:
            if type(days) != int or days not in (0, 1, 7, 14, 30):
                raise ValueError("Choose a valid retention period.")
            db.execute("UPDATE trace_settings SET days=? WHERE id=1", (days,))
        days = retention(db)
        db.execute("DELETE FROM traces WHERE created<?", (time.time() - days * 86400,))
        return dict(
            days=days,
            entries=[dict(row) for row in db.execute("SELECT * FROM traces ORDER BY created DESC LIMIT 150")],
        )


def trace(tasks, task, kind, name="", started=None, outcome="ok", usage=None, route=None, flex=False):
    # No prompts, arguments, URLs, file names, model text or exception strings.
    try:
        cost = None
        if usage and route:
            cost = cost_usd(*route.split("/", 1), usage, flex)
        with tasks.transaction() as db:
            if retention(db):
                db.execute(
                    "INSERT INTO traces VALUES(?,?,?,?,?,?,?,?)",
                    (
                        task,
                        time.time(),
                        kind,
                        name,
                        round((time.monotonic() - started) * 1000) if started else 0,
                        outcome,
                        (usage or {}).get("total"),
                        cost,
                    ),
                )
    except (ValueError, IndexError, TypeError, KeyError, AttributeError, sqlite3.Error):
        # Failure to write optional metrics must never repeat a tool action.
        return


def hooks(tasks, task, project, name, phase):
    policy = configuration(tasks.database.parent, project).get("hooks", {})
    rules = policy.get(phase, {})
    if name in rules.get("audit", []):
        tasks.emit(task, "notice", {"message": f"Project audit: {phase} {name}"})
    if phase == "before" and name in rules.get("deny", []):
        raise ValueError("Denied by local project hook.")
