"""Conversation-owned commands with bounded output and explicit lifecycle."""
import json
import threading
import time
from dataclasses import dataclass, field

from process_tools import scrub_environment
from task_tools import start_command, stream_command

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY, chat TEXT NOT NULL, task TEXT NOT NULL, created REAL NOT NULL,
    runner TEXT NOT NULL, state TEXT NOT NULL, output TEXT DEFAULT '', code INTEGER
);
CREATE INDEX IF NOT EXISTS sessions_chat ON sessions(chat,created DESC);
UPDATE sessions SET state='interrupted — process identity unconfirmed' WHERE state='running';
"""


@dataclass
class Session:
    chat: str
    runner: dict
    stop: threading.Event = field(default_factory=threading.Event)
    output: str = ""
    process: object = None
    thread: object = None


class Processes:
    def __init__(self, transaction, runners):
        self.transaction = transaction
        self.runners = runners
        self.live = {}
        self.lock = threading.RLock()

    def start(self, chat, task, root, checkout, runner, identifier, command, timeout):
        with self.lock:
            if len(self.live) >= 8:
                raise ValueError("Stop an existing process before starting another.")
            session = Session(chat, runner)
            with self.transaction() as db:
                db.execute("INSERT INTO sessions(id,chat,task,created,runner,state) VALUES(?,?,?,?,?,'running')",
                           (identifier,chat,task,time.time(),json.dumps(runner)))
            self.live[identifier] = session
            session.thread = threading.Thread(target=self._run, daemon=True, name="Voices process",
                args=(identifier,session,root,checkout,command,time.monotonic()+timeout))
            session.thread.start()
        return {"session":identifier,"state":"started"}

    def _run(self, identifier, session, root, checkout, command, deadline):
        def checkpoint():
            if session.stop.is_set() or time.monotonic() >= deadline:
                raise InterruptedError()

        def record(kind, item):
            session.output = (session.output + item["text"])[-64000:]

        code = None
        try:
            checkpoint()
            if session.runner["kind"] == "docker":
                result = self.runners.run(root,checkout,session.runner,identifier,command,record,checkpoint,64000)
            else:
                process, job = start_command(root,command,scrub_environment(),interactive=True)
                session.process = process
                result = stream_command(process,record,checkpoint,64000,job=job,continuous=True)
            code = result["exit_code"]
            state = "finished" if code == 0 else "failed"
        except InterruptedError:
            state = "stopped" if session.stop.is_set() else "timed out"
        except Exception as exc:
            state = "failed"
            record("error", {"text":"\n" + str(exc)})
        finally:
            if session.process is not None:
                session.process.stdin.close()
        with self.lock:
            with self.transaction() as db:
                db.execute("UPDATE sessions SET state=?,output=?,code=? WHERE id=?",
                           (state,session.output,code,identifier))
            self.live.pop(identifier,None)

    def list(self, chat):
        with self.transaction(write=False) as db:
            return [dict(row) for row in db.execute("""SELECT id,task,created,state,runner,code
                        FROM sessions WHERE chat=? ORDER BY created DESC LIMIT 50""",(chat,))]

    def control(self, chat, identifier, operation, text="", runner=None):
        with self.lock:
            session = self.live.get(identifier)
            if operation == "poll":
                with self.transaction(write=False) as db:
                    row = db.execute("SELECT state,output,code FROM sessions WHERE id=? AND chat=?",
                                     (identifier,chat)).fetchone()
                if not row:
                    raise ValueError("Unknown process in this conversation.")
                return {**dict(row),"output":session.output if session else row["output"]}
            if not session or session.chat != chat:
                raise ValueError("No such running process in this conversation.")
            if operation == "stop":
                session.stop.set()
                return {"state":"stopping"}
            if operation != "input" or runner != session.runner or not session.process:
                raise ValueError("Input requires the original live local runner.")
            if not isinstance(text,str) or not 1 <= len(text) <= 1000 or any(ord(c)<32 for c in text):
                raise ValueError("Send a single line of up to 1000 characters.")
            if session.process.poll() is not None:
                raise ValueError("This process has exited.")
            pipe = session.process.stdin
            threading.Thread(target=self._send,args=(pipe,text),daemon=True).start()
            return {"state":"input queued"}

    @staticmethod
    def _send(pipe,text):
        try:
            pipe.write((text+"\n").encode("utf-8"))
            pipe.flush()
        except (ValueError,OSError):
            pass

    def stop(self,chat=None):
        with self.lock:
            sessions = [s for s in self.live.values() if chat is None or s.chat==chat]
        for session in sessions:
            session.stop.set()
        for session in sessions:
            session.thread.join(timeout=12)
