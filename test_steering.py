import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch
from test_support import web_client
from test_worktrees import tool, answer
from server import create_app


class SteeringTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch("server.project_options",return_value={str(self.root):"fixture"}))
        self.enterContext(patch("tasks.Tasks._launch",lambda store,task: store._work(task)))
        self.start()
        self.task = str(uuid4())
        self.url = "/api/tasks/" + self.task

    def start(self):
        self.client = web_client(create_app(self.root / "tasks.sqlite3"))

    def create(self):
        return self.client.post("/api/tasks",json={"id":self.task,"conversation":self.task,
            "project":str(self.root),"mode":"edit","provider":"ollama","model":"fixture","prompt":"work"}).json

    def test_question_survives_restart_and_queue(self):
        with patch("tasks.request_turn", side_effect=[
                tool("ask_user",question="Which?",choices=["Red","Blue"]),answer(),answer()]) as model:
            task = self.create()
            self.assertEqual(task["status"],"question")
            self.start()
            queued = dict(id=str(uuid4()),kind="queue",text="Check my work")
            for _ in range(2):
                self.assertEqual(self.client.post(self.url+"/instructions",json=queued).status_code,200)
            reply = dict(id=str(uuid4()),kind="answer",text="Blue",action=task["question"]["id"])
            self.assertEqual(self.client.post(self.url+"/instructions",json=reply).status_code,200)
            self.assertEqual(self.client.get("/api/tasks/"+queued["id"]).json["status"],"completed")
            self.assertEqual(model.call_count,3)

    def test_queue_recovered_once_after_completion(self):
        with patch("tasks.request_turn", side_effect=[tool("ask_user",question="Which?"),answer(),answer()]) as model:
            task = self.create()
            queued = dict(id=str(uuid4()),kind="queue",text="Follow up")
            self.client.post(self.url+"/instructions",json=queued)
            with patch("tasks.Tasks._next_queued"):
                reply = dict(id=str(uuid4()),kind="answer",text="Yes",action=task["question"]["id"])
                self.client.post(self.url+"/instructions",json=reply)
            self.start()
            store = self.client.application.extensions["voices_scheduler"].tasks
            store.recover_queued()
            store.recover_queued()
            self.assertEqual(store.get(queued["id"])["status"],"completed")
            self.assertEqual(model.call_count,3)

    def test_steer_retires_approval(self):
        with patch("tasks.request_turn",side_effect=[tool("run_command",command="echo old"),answer()]) as model:
            task = self.create()
            self.assertEqual(task["status"],"waiting")
            edit = dict(id=str(uuid4()),kind="steer",text="Don't run it.")
            self.assertEqual(self.client.post(self.url+"/instructions",json=edit).status_code,200)
            self.assertIn(edit["text"],str(model.call_args.args[3]))
            self.assertEqual(self.client.post(self.url+"/decision",json={
                "action":task["approval"]["id"],"approved":True}).status_code,400)
            self.assertEqual(self.client.get(self.url).json["status"],"completed")
