import json
import sqlite3
import unittest

from handoffs import capture, describe


class HandoffTests(unittest.TestCase):
    def test_observed_command_results_and_live_disposition(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, task TEXT, kind TEXT, data TEXT)")
        for task, kind, payload in [
            ("current", "tool_started", {"id": "one", "call": {"args": {"command": "python -m unittest"}}}),
            ("current", "tool_result", {"id": "one", "name": "run_command", "exit_code": 1}),
            ("current", "tool_started", {"id": "two", "call": {"args": {"command": "not completed"}}}),
            ("other", "tool_result", {"id": "other", "name": "run_command", "exit_code": 0}),
        ]:
            db.execute("INSERT INTO events(task, kind, data) VALUES (?, ?, ?)", (task, kind, json.dumps(payload)))
        handoff = capture(db, "current", ["worker.py"])
        discarded = describe(handoff, {"state": "discarded"})
        self.assertIn("was discarded", discarded)
        self.assertIn("worker.py", discarded)
        self.assertIn("exit code 1: python -m unittest", discarded)
        self.assertNotIn("not completed", discarded)
        self.assertIn("recorded an apply", describe(handoff, {"state": "applied"}))
