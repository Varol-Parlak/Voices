"""End-to-end HTTP smoke test with a scripted model and real Git/commands."""

import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from werkzeug.serving import make_server

from command_policy import Permissions
from providers import ModelTurn
from server import create_app
from test_support import mock_environment, launch_token, web_client


@unittest.skipUnless(shutil.which("git"), "Git unavailable")
class HarnessSmokeTests(unittest.TestCase):
    def test_full_agent_flow_over_loopback(self):
        with tempfile.TemporaryDirectory() as temporary:
            private = Path(temporary).resolve()
            project = private / "fixture"
            project.mkdir()
            source = project / "fixture.py"
            source.write_bytes(b"value = 1\nname = 'old'\n")
            (project / "test_fixture.py").write_text(
                "import unittest\nimport fixture\n\n"
                "class Check(unittest.TestCase):\n"
                "    def test_result(self):\n"
                "        self.assertEqual((fixture.value, fixture.name), (3, 'new'))\n", encoding="utf-8")
            git = ["git", "-C", str(project)]
            for args in (["init"], ["add", "."],
                         ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "-m", "fixture"]):
                subprocess.run([*git, *args], capture_output=True, check=True, timeout=15)
            Permissions(private / "permissions.json").set_worktree_auto(project, False)
            app = create_app(private / "tasks.sqlite3", permissions=private / "permissions.json")
            self.run_scenario(project, self.connection(app))

    def connection(self, app):
        # Flask's test client still runs routing, JSON validation, SSE generation, and task workers
        # in restricted environments that deny opening a connection to localhost.
        client = web_client(app)

        def in_process(path, data=None):
            response = client.get(path) if data is None else client.post(path, json=data)
            try:
                raw = response.get_data(as_text=True)
                self.assertLess(response.status_code, 400, raw)
                return json.loads(raw) if response.is_json else raw
            finally:
                response.close()

        try:
            server = make_server("127.0.0.1", 0, app, threaded=True)
        except PermissionError:
            return in_process
        web = threading.Thread(target=server.serve_forever, daemon=True)
        web.start()
        self.addCleanup(web.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        opener = build_opener(ProxyHandler({}))
        base = f"http://127.0.0.1:{server.server_port}"
        token = launch_token(client.get("/").get_data(as_text=True))

        def over_loopback(path, data=None):
            contents = json.dumps(data).encode("utf-8") if data is not None else None
            req = Request(base + path, data=contents,
                          headers={"Content-Type": "application/json", "X-Voices-Token": token} if contents else {})
            with opener.open(req, timeout=10) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if response.headers.get_content_type() == "application/json" else raw

        try:
            over_loopback("/")
        except URLError as exc:
            if isinstance(exc.reason, PermissionError):
                return in_process
            raise
        return over_loopback

    def run_scenario(self, project, request):
        task = str(uuid.uuid4())
        route = f"/api/tasks/{task}"
        command = "python -m unittest -v test_fixture"

        steps = [
            ("update_plan", {"plan": [{"step": "Inspect and verify the fixture", "status": "in_progress"}]}),
            ("glob", {"pattern": "**/*.py"}),
            ("grep", {"pattern": "value", "output_mode": "content"}),
            ("read_file", {"path": "fixture.py"}),
            ("multi_edit", {"path": "fixture.py", "edits": [
                {"old_text": "value = 1", "new_text": "value = 3"},
                {"old_text": "name = 'old'", "new_text": "name = 'new'"},
            ]}),
            ("run_command", {"command": command}),
            ("run_command", {"command": command}),
            ("git_diff", {"path": "fixture.py"}),
            ("update_plan", {"plan": [{"step": "Inspect and verify the fixture", "status": "completed"}]}),
        ]
        scheduled = iter(steps)
        usage = {"input": 120, "output": 25, "cached": 20, "thoughts": 5, "total": 150}

        def model(_provider, _model, _system, _messages, _tools, emit, checkpoint, _output, **_options):
            checkpoint()
            next_step = next(scheduled, None)
            if next_step:
                name, args = next_step
                function = {"name": name, "arguments": args}
                return ModelTurn({"role": "assistant", "tool_calls": [{"function": function}]}, [function], usage)
            emit("text", {"text": "The fixture was edited and both test runs passed."})
            return ModelTurn({"role": "assistant", "content": "The fixture was edited and both test runs passed."},
                             [], usage)

        def wait_for(expected):
            end = time.monotonic() + 8
            while time.monotonic() < end:
                snapshot = request(route)
                if snapshot["status"] == expected:
                    return snapshot
                if snapshot["status"] in ("completed", "failed", "interrupted", "cancelled"):
                    self.fail(request(route + "/events"))
                time.sleep(0.04)
            self.fail(f"Task did not reach {expected}: {snapshot}")

        with patch("server.project_options", return_value={str(project): "fixture"}), patch(
            "tasks.request_turn", side_effect=model
        ), mock_environment({"VOICES_MAX_ROUNDS": "100", "VOICES_MAX_TOTAL_TOKENS": "0",
                             "VOICES_MAX_CONTEXT_CHARS": "", "VOICES_OLLAMA_NUM_CTX": "16384"}):
            self.assertIn("commandRulesDialog", request("/"))
            request("/api/tasks", {"id": task, "conversation": task, "project": str(project),
                                   "provider": "ollama", "model": "fixture", "mode": "edit", "prompt": "Edit"})
            action = wait_for("waiting")["approval"]
            self.assertEqual(action["suggested_rule"]["argv"], ["python", "-m", "unittest"])
            request(route + "/decision", {"action": action["id"], "approved": True, "remember": "project"})
            result = wait_for("completed")
            stream = request(route + "/events")
        self.assertEqual(result["changed"], ["fixture.py"])
        self.assertEqual(result["usage"]["input"], 120 * (len(steps) + 1))
        self.assertEqual((project / "fixture.py").read_bytes().replace(b"\r\n", b"\n"),
                         b"value = 1\nname = 'old'\n")
        review = request(route + "/review")
        self.assertEqual(review["state"], "ready", review)
        self.assertIn("+value = 3", review["patch"])
        applied = request(route + "/review", {"action": "apply", "tip": review["tip"], "head": review["origin_head"]})
        self.assertEqual(applied["state"], "applied")
        self.assertEqual((project / "fixture.py").read_bytes().replace(b"\r\n", b"\n"),
                         b"value = 3\nname = 'new'\n")
        events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith('data: {"id":')]
        self.assertEqual(sum(event["kind"] == "approval" for event in events), 1)
        plans = [event["data"]["plan"][0]["status"] for event in events if event["kind"] == "plan"]
        self.assertEqual(plans, ["in_progress", "completed"])
        starts = [event["data"] for event in events if event["kind"] == "tool_started"]
        self.assertEqual([event["call"]["name"] for event in starts], [name for name, _ in steps])
        self.assertIn("rule: python -m unittest (project)",
                      [event["auto"]["reason"] for event in starts if "auto" in event])
        results = [event["data"] for event in events if event["kind"] == "tool_result"]
        self.assertTrue(all("error" not in tool for tool in results), results)
        self.assertEqual([tool["exit_code"] for tool in results if tool["name"] == "run_command"], [0, 0])
        self.assertIn("+value = 3", next(tool["diff"] for tool in results if tool["name"] == "git_diff"))
        self.assertIn("The fixture was edited and both test runs passed.", stream)
