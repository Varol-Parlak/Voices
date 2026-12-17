import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from flask import Flask
from desktop import serve_locally
from browser_checks import check_page, local_origin, with_image
from tasks import Tasks
from test_worktrees import tool, answer


class VerificationTests(unittest.TestCase):
    def test_ordered_profile(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        settings = directory / ".voices"
        settings.mkdir()
        (settings / "checks.json").write_text(json.dumps([
            dict(name="lint",command="lint example"),dict(name="css",command="lint css",paths=["*.css"]),
            dict(name="tests",command="test example")]))
        tasks = Tasks(directory / "test.db")
        tasks._launch = tasks._work
        task = str(uuid4())
        with patch("tasks.request_turn",side_effect=[tool("write_file",path="example.txt",content="hello"),
                answer(),answer(),answer()]),patch.object(tasks.runners,"run",return_value={"exit_code":0}):
            config = dict(project=str(directory),provider="ollama",model="fixture",mode="edit",system="",
                          prompt="test",use_context=False)
            tasks.create(task,task,config)
            for stage in ("lint","tests"):
                approval = tasks.get(task)["approval"]
                self.assertEqual(approval["stage"],stage)
                tasks.decide(task,approval["id"],True)
        self.assertEqual(tasks.get(task)["checks"],{"lint":"passed","tests":"passed","css":"skipped"})

    def test_browser_bounds(self):
        for url in ("file:///example","https://example.org","http://localhost","http://127.0.0.1:8000@other.org"):
            with self.assertRaises(ValueError):
                local_origin(url)
        with self.assertRaises(ValueError):
            with_image("ollama",[],"invalid")

    @unittest.skipUnless(os.getenv("VOICES_BROWSER_TEST"),"requires installed browser")
    def test_browser_click(self):
        app = Flask(__name__)
        @app.get("/")
        def home():
            return """<button onclick="this.textContent='Saved'">Click</button>"""
        with serve_locally(app) as url:
            steps = [{"action":"click","selector":"button"},{"action":"expect","selector":"button","value":"Broken"}]
            args = {"url":url,"steps":steps,"mobile":True,"screenshot":True}
            with self.assertRaisesRegex(ValueError, "Expected text"):
                check_page(args,lambda:None)
            steps[1]["value"] = "Saved"
            result = check_page(args,lambda:None)
            self.assertTrue(result["passed"])
            self.assertIn("Saved",result["snapshot"])
            self.assertTrue(with_image("ollama",[],result["image"])[0]["images"])
