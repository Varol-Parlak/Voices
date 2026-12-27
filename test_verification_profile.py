import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from flask import Flask
from desktop import serve_locally
from browser_checks import check_page, local_origin, route_socket, with_image
from task_tools import validate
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

    def test_socket_routes_match_approved_http_origin(self):
        origin = local_origin("http://localhost:5173/app")
        socket = Mock(url="ws://localhost:5173/hmr?token=test")
        route_socket(socket, origin)
        socket.connect_to_server.assert_called_once_with()
        socket.close.assert_not_called()
        for url in ("ws://localhost:5174", "ws://127.0.0.1:5173", "ws://other.org:5173",
                    "ws://other.org@localhost:5173", "ws://localhost:bad", "wss://localhost:5173"):
            with self.subTest(url=url):
                socket = Mock(url=url)
                route_socket(socket, origin)
                socket.close.assert_called_once_with()
                socket.connect_to_server.assert_not_called()

    def test_browser_step_schema(self):
        args = dict(url="http://localhost:5173", steps=[
            dict(action="press", selector="input", value="Enter"),
            dict(action="select", selector="select", value="yes"),
            dict(action="wait", selector="#done")])
        normalized = validate(Path.cwd(), "edit", "browser_check", args)
        self.assertEqual(normalized["steps"][-1]["value"], "")
        with self.assertRaises(ValueError):
            validate(Path.cwd(), "read", "browser_check", args)
        args["steps"][0]["action"] = "evaluate"
        with self.assertRaises(ValueError):
            validate(Path.cwd(), "edit", "browser_check", args)

    @unittest.skipUnless(os.getenv("VOICES_BROWSER_TEST"),"requires installed browser")
    def test_browser_click(self):
        app = Flask(__name__)
        @app.get("/")
        def home():
            return """<button onclick="this.textContent='Saved'">Click</button>
                <select><option>Default</option><option value="yes">Yes</option></select>
                <input onkeydown="if(event.key==='Enter' && document.querySelector('select').value==='yes')
                    document.querySelector('output').hidden=false">
                <output hidden>Ready</output>"""
        with serve_locally(app) as url:
            steps = [{"action":"click","selector":"button"},{"action":"expect","selector":"button","value":"Broken"}]
            args = {"url":url,"steps":steps,"mobile":True,"screenshot":True}
            with self.assertRaisesRegex(ValueError, "Expected text"):
                check_page(args,lambda:None)
            steps[1]["value"] = "Saved"
            steps.extend([dict(action="select", selector="select", value="yes"),
                          dict(action="press", selector="input", value="Enter"),
                          dict(action="wait", selector="output"),
                          dict(action="expect", selector="output", value="Ready")])
            result = check_page(args,lambda:None)
            self.assertTrue(result["passed"])
            self.assertIn("Saved",result["snapshot"])
            self.assertTrue(with_image("ollama",[],result["image"])[0]["images"])
