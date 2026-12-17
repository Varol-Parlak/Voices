"""Durable instructions and clarification answers at tool boundaries."""
import json
from uuid import UUID


CONTROL_SCHEMA = """
CREATE TABLE IF NOT EXISTS instructions(
    id TEXT PRIMARY KEY, conversation TEXT NOT NULL, task TEXT NOT NULL,
    kind TEXT NOT NULL, text TEXT NOT NULL, state TEXT NOT NULL, action TEXT
);
CREATE INDEX IF NOT EXISTS instruction_pending ON instructions(conversation,state,kind);
"""


class TurnControl:
    def instruct(self, task, payload):
        if not isinstance(payload, dict):
            raise ValueError("Send an instruction object.")
        identifier = str(UUID(str(payload.get("id"))))
        kind, text = payload.get("kind"), payload.get("text")
        if kind not in ("steer", "queue", "answer") or not isinstance(text, str) or not 1 <= len(text.strip()) <= 12000:
            raise ValueError("Send a nonempty message up to 12,000 characters.")
        launch = False
        with self.transaction() as db:
            row = self._row(db, task)
            old = db.execute("SELECT * FROM instructions WHERE id=?", (identifier,)).fetchone()
            if old:
                if (old["task"],old["text"],old["kind"]) != (task,text,kind):
                    raise ValueError("Instruction ID already used.")
                return old["state"]
            if row["status"] not in ("queued","running","waiting","question"):
                raise ValueError("This task has ended. Send a new message.")
            data = json.loads(row["data"])
            if data.get("headless"):
                raise ValueError("Interactive instructions require an interactive task.")
            action = None
            if kind == "answer":
                if row["status"] != "question" or data["pending"][0]["id"] != payload.get("action"):
                    raise ValueError("This question has closed.")
                action = payload["action"]
                data["pending"][0]["answer"] = text
                self._save(db, task, data)
            state = "consumed" if kind == "answer" else "received"
            db.execute("INSERT INTO instructions VALUES(?,?,?,?,?,?,?)",
                       (identifier, row["conversation"], task, kind, text, state, action))
            self._event(db, task, "instruction", dict(id=identifier,kind=kind,text=text,state=state))
            if kind != "queue" and row["status"] in ("waiting","question"):
                self._status(db, task, "queued")
                launch = True
        if launch:
            self._launch(task)
        return state

    def _steering_pending(self, db, task):
        return db.execute("SELECT 1 FROM instructions WHERE task=? AND kind='steer' AND state='received'",
                          (task,)).fetchone()

    def _consume_steering(self, task, data):
        with self.transaction(write=False) as db:
            if not self._steering_pending(db, task):
                return False
        with self.transaction() as db:
            rows = db.execute("""SELECT * FROM instructions WHERE task=? AND kind='steer'
                                AND state='received' ORDER BY rowid""", (task,)).fetchall()
            # Balance outstanding provider tool calls before appending user input.
            for pending in data["pending"]:
                if not pending.get("verification"):
                    detail = ("Execution interrupted, check current state." if pending.get("started")
                              else "Superseded by a newer user instruction. Not executed.")
                    data["finished"].append({"call":pending["call"],"result":{"error":detail}})
                self._event(db, task, "superseded", {"id":pending["id"]})
            data["pending"] = []
            data.pop("final_ready",None)
            data["plan"] = []
            self._event(db, task, "plan", {"plan":[]})
            for row in rows:
                data.setdefault("steering",[]).append(row["text"])
                data.setdefault("corrections",[]).append(row["text"])
                db.execute("UPDATE instructions SET state='consumed' WHERE id=?", (row["id"],))
                self._event(db,task,"instruction",dict(id=row["id"],state="consumed",kind="steer"))
            self._save(db,task,data)
        return True

    def recover_queued(self):
        """Recover a crash between a completed turn and creation of its next queued task."""
        with self.transaction(write=False) as db:
            rows = db.execute("""SELECT DISTINCT c.latest FROM instructions i
                JOIN chats c ON c.id=i.conversation JOIN tasks t ON t.id=c.latest
                WHERE i.kind='queue' AND i.state='received' AND t.status='completed'
                AND c.archived=0""").fetchall()
        for row in rows:
            self._next_queued(row["latest"])

    def _next_queued(self, task):
        with self.transaction(write=False) as db:
            current = self._row(db, task)
            row = db.execute("""SELECT * FROM instructions WHERE conversation=? AND kind='queue'
                         AND state='received' ORDER BY rowid LIMIT 1""", (current["conversation"],)).fetchone()
            if not row:
                return
            original = json.loads(self._row(db,row["task"])["data"])
        if self.queue_handler:
            try:
                self.queue_handler(row["id"],row["conversation"],row["text"],original)
            except (ValueError, OSError) as exc:
                self.emit(task,"notice",{"message":f"Queued message needs attention: {exc}"})
