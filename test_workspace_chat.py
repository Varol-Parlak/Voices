import base64
import html
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import test_worktrees as fixtures
from test_conversations import ConversationTests as _ConversationTests
from test_support import web_client
from server import create_app


class SidebarTests(_ConversationTests):
    def test_migrate_and_manage(self):
        ids = [str(uuid4()) for _ in range(10)]
        for number, chat in enumerate(ids):
            self.add_turn(chat, "start", number, "voices")
            self.add_turn(chat, "follow", number+10, "voices")
        mixed = str(uuid4())
        self.add_turn(mixed, "old", 40, "other")
        self.add_turn(mixed, "new", 41, "voices")
        self.add_turn(str(uuid4()), "hi", 42)
        with patch("server.project_options", return_value={"voices":"Voices","empty":"Empty"}):
            groups = self.client.get("/api/projects").json
            self.assertEqual({g["id"]:g["count"] for g in groups if not g["available"]}, {"mixed":1})
            voices = next(g for g in groups if g["root"]=="voices")
            self.assertEqual(voices["count"],10)
            url = "/api/conversations?project=" + voices["id"]
            self.assertEqual(len(self.client.get(url).json["items"]),10)
            client = web_client(self.client.application)
            self.assertEqual(client.patch("/api/conversations/"+ids[0],
                                          json={"title":"Saved","pinned":True}).status_code,200)
            self.assertEqual(client.get(url).json["items"][0]["title"],"Saved")
            client.patch("/api/conversations/"+ids[0],json={"archived":True})
            self.assertEqual(len(client.get(url).json["items"]),9)
            self.assertEqual(len(client.get(url+"&archived=1").json["items"]),1)
            self.assertEqual(len(client.get("/api/conversations/"+ids[0]+"/turns?transcript=1").json["items"]),2)

    def test_remove_project_preserves_history_and_readd_restores_group(self):
        home = Path(self.db.execute("PRAGMA database_list").fetchone()[2]).parent.resolve()
        project = home / "first" / "Project"
        other = home / "second" / "Project"
        for folder in (project, other):
            folder.mkdir(parents=True)
        source = project / "source.txt"
        source.write_text("source", encoding="utf-8")
        chat = str(uuid4())
        self.add_turn(chat, "Remember this chat", 1, str(project))
        client = web_client(self.client.application)

        def groups(archived=False):
            return {row["root"]: row for row in client.get(f"/api/projects?archived={int(archived)}").json}

        with patch("project_registry.GOALS_FILE", home / "goals.json"), patch(
            "project_registry.PROJECTS_FILE", home / "projects.json"
        ):
            for folder in (project, other):
                self.assertEqual(client.post("/api/projects", json={"path": str(folder)}).status_code, 201)
            entry = groups()[str(project)]
            self.assertEqual(entry["label"], "Project")
            self.assertEqual(groups()[str(other)]["label"], "Project")
            self.assertEqual(entry["count"], 1)

            moved = project.with_name("Moved")
            project.rename(moved)
            self.assertFalse(groups()[str(project)]["available"])
            moved.rename(project)

            url = f"/api/projects/{entry['id']}"
            self.assertEqual(client.delete(url, headers={"Origin": "https://example.invalid"}).status_code, 403)
            self.assertEqual(client.delete(url).json, {"ok": True})
            self.assertEqual(client.delete(url).status_code, 404)
            self.assertNotIn(str(project), groups())
            self.assertNotIn(str(project), groups(archived=True))
            self.assertIn(str(other), groups())
            self.assertEqual(source.read_text(encoding="utf-8"), "source")
            transcript = client.get(f"/api/conversations/{chat}/turns?transcript=1").json
            self.assertEqual(transcript["items"][0]["prompt"], "Remember this chat")
            self.assertEqual(client.get("/api/conversations?sidebar=1&q=Remember").json["items"][0]["conversation"],
                             chat)

            self.assertEqual(client.post("/api/projects", json={"path": str(project)}).status_code, 201)
            self.assertEqual(groups()[str(project)], entry)

    def test_legacy_backup(self):
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        self.add_turn(str(uuid4()), "old", 1)
        self.db.execute("DROP TABLE chats")
        self.db.commit()
        app = create_app(path)
        self.assertEqual(len(app.test_client().get("/api/conversations?sidebar=1").json["items"]),1)
        with closing(sqlite3.connect(str(path)+".before-chats-v1")) as backup:
            self.assertEqual(backup.execute("SELECT count(*) FROM tasks").fetchone()[0],1)

    def test_ui_state_persists_and_embeds_in_home(self):
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        raw = self.client.application.test_client()
        self.assertEqual(raw.put("/api/ui-state", json={"flex": True}).status_code, 403)
        client = web_client(self.client.application)
        for bad in ({}, {"unknown": True}, {"sidebar_collapsed": "yes"},
                    {"history_tab": "Invalid"}, {"folders_open": [123]}, {"flex": 1}):
            with self.subTest(bad=bad):
                self.assertEqual(client.put("/api/ui-state", json=bad).status_code, 400)
        saved = {"sidebar_collapsed": True, "history_tab": "Recent",
                 "folders_open": ["general", "general"], "flex": True}
        expected = {**saved, "folders_open": ["general"]}
        res = client.put("/api/ui-state", json=saved)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json, expected)
        page = create_app(path).test_client().get("/").get_data(as_text=True)
        match = re.search(r'<meta name="voices-ui-state" content="([^"]*)">', page)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(html.unescape(match.group(1))), expected)

    def test_create_idempotency_checks_branch_and_image(self):
        client = web_client(self.client.application)
        task_id = str(uuid4())
        chat_id = str(uuid4())
        branch_a = str(uuid4())
        branch_b = str(uuid4())
        img_a = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR").decode("ascii")
        img_b = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x01IHDR").decode("ascii")
        base = dict(id=task_id, conversation=chat_id, prompt="inspect", provider="ollama",
                    model="fixture", mode="read", project="", use_context=False,
                    branch_from=branch_a, image=img_a)
        with patch("server.model_catalog", return_value={"ollama": ["fixture"], "gemini": []}), \
             patch("tasks.Tasks._launch", lambda store, task: None):
            first = client.post("/api/tasks", json=base)
            self.assertEqual(first.status_code, 202, first.json)
            repeat = client.post("/api/tasks", json=base)
            self.assertEqual(repeat.status_code, 202, repeat.json)
            self.assertEqual(repeat.json["id"], task_id)
            for override in ({"branch_from": branch_b}, {"branch_from": None},
                             {"image": img_b}, {"image": None}):
                with self.subTest(override=list(override)):
                    changed = {**base, **override}
                    self.assertEqual(client.post("/api/tasks", json=changed).status_code, 400)


class ContinuityTests(fixtures.WorktreeTests):
    def test_apply_then_followup(self):
        first = self.edit("first edit")
        self.assertEqual(self.review(first,"apply",self.view(first)).status_code,200)
        self.start_app()
        for mode in ("read","edit"):
            task = str(uuid4())
            with patch("server.project_options",return_value={str(self.project):"test"}), patch(
                "tasks.request_turn",side_effect=[fixtures.tool("read_file",path="file.txt"),fixtures.answer()]):
                res = self.client.post("/api/tasks",json=dict(id=task,conversation=first,project=str(self.project),
                    mode=mode,model="test",provider="ollama",prompt="read"))
                self.assertEqual(res.status_code,202,res.json)
                self.wait_for(task,"completed")
                self.assertIn("first edit",self.client.get("/api/tasks/"+task+"/events").get_data(as_text=True))
        self.assertEqual(self.view(first)["state"],"historical")
        self.assertEqual(self.view(task)["state"],"empty")
        self.assertEqual(self.review(first,"discard",self.view(first),confirm=True).status_code,400)


def load_tests(loader, tests, pattern):
    import unittest
    return unittest.TestSuite([SidebarTests("test_migrate_and_manage"),SidebarTests("test_legacy_backup"),
                               SidebarTests("test_remove_project_preserves_history_and_readd_restores_group"),
                               SidebarTests("test_ui_state_persists_and_embeds_in_home"),
                               SidebarTests("test_create_idempotency_checks_branch_and_image"),
                               ContinuityTests("test_apply_then_followup")])
