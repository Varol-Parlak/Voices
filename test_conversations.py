import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from server import create_app


class ConversationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        database = Path(directory) / "tasks.sqlite3"
        self.client = create_app(database).test_client()
        self.db = self.enterContext(closing(sqlite3.connect(database)))

    def add_turn(self, conversation, prompt, created, project=""):
        task = str(uuid4())
        data = json.dumps({"prompt": prompt, "project": project, "answer": "private answer",
                           "plan": ["private plan"], "messages": ["private message"]})
        self.db.execute("INSERT INTO tasks VALUES (?, ?, 'completed', ?, ?, ?)",
                        (task, conversation, created, created, data))
        self.db.commit()
        return task

    def test_sidebar_pages_by_conversation_without_task_details(self):
        original = str(uuid4())
        first = self.add_turn(original, "A" * 100, 0)
        for created in range(1, 32):
            self.add_turn(str(uuid4()), "Other", created)
        last = self.add_turn(original, "Follow up", 32, "project")
        with patch("tasks.Tasks._summary", side_effect=AssertionError("Loaded task details")):
            page = self.client.get("/api/conversations").json
            self.assertEqual(len(page["items"]), 30)
            self.assertTrue(page["more"])
            self.assertEqual(page["items"][0], {
                "id": last, "turns": 2, "title": "A" * 72, "project": "project",
                "conversation": original, "status": "completed", "updated": 32,
            })
            older = self.client.get("/api/conversations?offset=30").json
            self.assertFalse(older["more"])
            self.assertEqual(len(older["items"]), 2)
            self.assertEqual(len({c["id"] for c in page["items"] + older["items"]}), 32)
            turns = self.client.get(f"/api/conversations/{original}/turns").json
            self.assertEqual(turns, [{"id": first, "prompt": "A" * 60, "status": "completed"},
                                     {"id": last, "prompt": "Follow up", "status": "completed"}])

    def test_search_includes_older_chats_and_matches_non_title_turns(self):
        original = str(uuid4())
        self.add_turn(original, "Start", 0)
        self.add_turn(original, "x" * 100 + "Needle", 1, "folder")
        last = self.add_turn(original, "End", 2)
        for created in range(3, 35):
            self.add_turn(str(uuid4()), "Other", created)
        with patch("server.project_options", return_value={"folder": "my_project"}):
            for query in ("needle", "My Project"):
                result = self.client.get("/api/conversations", query_string={"q": query}).json
                self.assertEqual([item["id"] for item in result["items"]], [last])
                self.assertEqual(result["items"][0]["turns"], 3)
            self.assertEqual(self.client.get("/api/conversations?q=absent").json["items"], [])
        self.assertEqual(self.client.get("/api/conversations?offset=-1").status_code, 400)
