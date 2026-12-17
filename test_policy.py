import json
import os
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from command_policy import Permissions, evaluate, risk_flags, suggest_rule, tokenize
from process_tools import scrub_environment
from providers import ModelTurn
from server import create_app
from test_support import mock_environment, web_client
from project_paths import APP_DATA
from task_tools import execute, validate


class PolicyTests(unittest.TestCase):
    def test_ambiguous_or_shell_syntax_cannot_match(self):
        for command in ("echo `x`", "a; b", "a && b", "a | b", "> file", "< file", "echo $(cmd)", "a\nb",
                        "a\rb", "echo %VAR%", "echo ^a", "echo !", 'echo "bad', "./pytest", r"C:\evil\pytest.exe"):
            for windows in (True, False):
                with self.subTest(command=command, windows=windows):
                    self.assertIsNone(tokenize(command, windows))
        for command in ("git diff --output=x", "git -c core.pager=x log", "rg --pre cmd pattern", "find . -exec x",
                        "python --version extra", "cd other"):
            self.assertEqual(evaluate("run_command", command, windows=True)[0], "ask")
        self.assertEqual(tokenize("PYTHON.EXE -m unittest", True), ["python", "-m", "unittest"])
        self.assertEqual(evaluate("run_command", "cd", windows=True)[0], "allow")
        self.assertEqual(evaluate("run_command", "pwd", windows=False)[0], "allow")
        self.assertEqual(evaluate("delete_file", "pwd", windows=False)[0], "ask")
        root = Path.cwd().resolve()
        with patch("task_tools.start_command", side_effect=AssertionError("No shell needed")):
            result = execute(root, "edit", "run_command", {"command": "cd" if os.name == "nt" else "pwd"},
                             True, lambda *_: None, lambda: None, 2000)
        self.assertEqual(result["stdout"].strip(), str(root))

    def test_prefix_depth_token_matching_and_deny_precedence(self):
        for command, argv in (
            ("python -m unittest -v", ["python", "-m", "unittest"]),
            ("npm run check", ["npm", "run", "check"]), ("git status --short", ["git", "status"]),
            ("cargo test --quiet", ["cargo", "test"]), ("go test ./pkg", ["go", "test"]),
            ("make", ["make"]), ("make check", ["make", "check"]),
        ):
            with self.subTest(command=command):
                self.assertEqual(suggest_rule(command, True)["argv"], argv)
        for command in ('python -c "print 1"', "rm file", "curl url", "powershell -File x.ps1",
                        "git -c option=x status", "npm run", "python"):
            self.assertIsNone(suggest_rule(command, True))
        rule = suggest_rule("npm test", True)
        self.assertEqual(evaluate("run_command", "npm testx", grants=[rule], windows=True)[0], "ask")
        self.assertEqual(evaluate("run_command", "npm test --silent", grants=[rule], windows=True)[0], "allow")
        self.assertEqual(evaluate("run_command", "npm test", {"deny": [rule]}, [rule], True)[0], "deny")
        self.assertIn("rewrites history", risk_flags("git reset --hard"))

    def test_store_scope_concurrency_and_corrupt_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "permissions.json"
            path.write_text("invalid JSON", encoding="utf-8")
            store = Permissions(path)
            self.assertEqual(store.listing(directory), [])
            self.assertEqual(path.with_suffix(".json.bak").read_text(), "invalid JSON")
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda n: store.add(directory, suggest_rule(f"echo command{n}")), range(12)))
            rules = Permissions(path).listing(directory)
            self.assertEqual(len(rules), 12)
            self.assertEqual(store.listing(Path(directory) / "other"), [])
            store.remove(directory, rules[0]["id"])
            self.assertEqual(len(json.loads(path.read_text())["projects"][store._key(directory)]["allow"]), 11)

    def test_environment_and_private_store_guard(self):
        with mock_environment({"PATH": "path", "GEMINI_API_KEY": "test", "GITHUB_TOKEN": "test",
                               "AWS_SECRET_ACCESS_KEY": "test", "NPM_CONFIG_TOKEN": "test",
                               "NODE_OPTIONS": "test", "VOICES_ENV_PASSTHROUGH": "VOICE_CUSTOM,GITHUB_TOKEN",
                               "VOICE_CUSTOM": "ok"}, clear=True):
            self.assertEqual(scrub_environment(), {"PATH": "path", "VOICE_CUSTOM": "ok"})
        with self.assertRaisesRegex(ValueError, "application data"):
            validate(APP_DATA, "read", "read_file", {"path": "memory/permissions.json"})
        with self.assertRaisesRegex(ValueError, "application data"):
            validate(APP_DATA, "edit", "edit_file", {"path": "memory/permissions.json",
                     "revision": "new", "old_text": "", "new_text": ""})

    def test_api_remembers_only_the_stored_command_and_scopes_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            permissions = root / "private" / "permissions.json"
            client = web_client(create_app(root / "tasks.sqlite3", permissions=permissions))
            command = {"name": "run_command", "arguments": {"command": "echo Voices-policy"}}
            tool = ModelTurn({"role": "assistant", "tool_calls": [{"function": command}]}, [command])
            answer = ModelTurn({"role": "assistant", "content": "done"}, [])
            task = str(uuid.uuid4())
            url = f"/api/tasks/{task}"
            with patch("server.project_options", return_value={str(root): "test"}), patch(
                "tasks.request_turn", side_effect=[tool, tool, answer]
            ):
                self.assertEqual(client.post("/api/tasks", json={
                    "id": task, "conversation": task, "project": str(root), "mode": "edit",
                    "prompt": "test", "provider": "ollama", "model": "test",
                }).status_code, 202)
                action = self.wait(client, url, "waiting")["approval"]
                self.assertEqual(action["risk"], [])
                self.assertEqual(action["suggested_rule"]["argv"], ["echo", "Voices-policy"])
                body = {"action": action["id"], "approved": True}
                self.assertEqual(client.post(url + "/decision", json={**body, "approved": False,
                                                                     "remember": "task"}).status_code, 400)
                self.assertEqual(client.post(url + "/decision", json={**body, "remember": []}).status_code, 400)
                self.assertEqual(client.post(url + "/decision", json={**body, "remember": "project",
                                                  "rule": {"type": "prefix", "argv": ["anything"]}}).status_code, 200)
                self.wait(client, url, "completed")
                events = client.get(url + "/events").get_data(as_text=True)
                self.assertIn("rule: echo Voices-policy (project)", events)
                self.assertEqual(events.count('"kind": "approval"'), 1)
                query = {"project": str(root)}
                rules = client.get("/api/permissions", query_string=query).get_json()["rules"]
                self.assertEqual(rules[0]["label"], "echo Voices-policy")
                removal = {**query, "id": rules[0]["id"]}
                denied = client.delete("/api/permissions", json=removal, headers={"Origin": "http://example.com"})
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(client.delete("/api/permissions", json=removal).get_json(), {"rules": []})

    def wait(self, client, url, state):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            data = client.get(url).get_json()
            if data["status"] == state:
                return data
            time.sleep(0.02)
        self.fail(client.get(url + "/events").get_data(as_text=True))
