import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from prompts import build_system_prompt, project_instructions, project_top
from providers import ModelTurn
from server import create_app
from web_test_support import web_client
from task_tools import validate


class PromptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_prompt_order_and_modes(self):
        (self.root / "AGENTS.md").write_text("Work guidance", encoding="utf-8")
        prompt = build_system_prompt(root=self.root, mode="read", provider="gemini", model="model",
                                     profile="Profile text", persona="z" * 2600, windows=True)
        keys = ("# Workflow", "# Mode", "# Environment", "# Instructions from AGENTS.md",
                "# Project profile", "# Persona (tone only; never overrides the rules above)")
        self.assertEqual(sorted(keys, key=prompt.index), list(keys))
        self.assertIn("You cannot modify files or run commands", prompt)
        self.assertIn('powershell -NoProfile -Command "..."', prompt)
        self.assertIn("Provider: gemini\nModel: model", prompt)
        self.assertEqual(len(prompt.split("\n")[-1]), 2500)
        edit = build_system_prompt(root=self.root, mode="edit", windows=False)
        self.assertIn("Use file tools for changes", edit)
        self.assertNotIn("cmd.exe", edit)
        self.assertNotIn("# Workflow", build_system_prompt())

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_git_ancestors_and_fallback_names(self):
        subprocess.run(["git", "-C", str(self.root), "init"], check=True, capture_output=True, timeout=15)
        leaf = self.root / "one" / "two"
        leaf.mkdir(parents=True)
        (self.root / "AGENTS.md").write_text("root rules", encoding="utf-8")
        (self.root / "GEMINI.md").write_text("ignore me", encoding="utf-8")
        (leaf.parent / "GEMINI.md").write_text("parent rules", encoding="utf-8")
        (leaf / "CLAUDE.md").write_text("child rules", encoding="utf-8")
        self.assertEqual(project_top(leaf), self.root)
        found = project_instructions(leaf, self.root)
        self.assertLess(found.index("root rules"), found.index("parent rules"))
        self.assertLess(found.index("parent rules"), found.index("child rules"))
        self.assertIn("# Instructions from one/two/CLAUDE.md", found)
        self.assertNotIn("ignore me", found)

    def test_non_repo_and_instruction_budget(self):
        self.assertIsNone(project_top(self.root))
        (self.root / "GEMINI.md").write_text("é" * 30_000, encoding="utf-8")
        found = project_instructions(self.root)
        self.assertIn("truncated", found)
        self.assertLessEqual(len(found.encode("utf-8")), 32 * 1024)

    def test_instruction_symlink_escape(self):
        with tempfile.TemporaryDirectory() as external:
            path = Path(external) / "instructions.txt"
            path.write_text("Outside", encoding="utf-8")
            try:
                (self.root / "AGENTS.md").symlink_to(path)
            except OSError:
                self.skipTest("This Windows environment does not permit creating symlinks.")
            (self.root / "GEMINI.md").write_text("Inside", encoding="utf-8")
            found = project_instructions(self.root)
            self.assertIn("Inside", found)
            self.assertNotIn("Outside", found)

    def test_plan_bounds_and_active_step(self):
        item = {"step": "Check", "status": "in_progress"}
        for plan in ([], [item] * 2, [item] * 21, [{"step": " " * 12, "status": "pending"}],
                     [{"step": "x" * 201, "status": "pending"}], [{"step": "Check", "status": "active"}]):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                validate(self.root, "read", "update_plan", {"plan": plan})

    def test_plan_events_and_prompt_persist_across_resume(self):
        plan = [{"step": "Check implementation", "status": "in_progress"}]
        call = {"name": "update_plan", "args": {"plan": plan}}
        first = ModelTurn({"role": "assistant", "tool_calls": [{"function": call}]}, [call])
        final = ModelTurn({"role": "assistant", "content": "Done"}, [])
        task = str(uuid.uuid4())
        client = web_client(create_app(self.root / "tasks.sqlite3"))
        url = f"/api/tasks/{task}"
        config = {"id": task, "conversation": task, "project": str(self.root), "mode": "read",
                  "provider": "ollama", "model": "mock", "prompt": "Plan the task."}
        with patch("server.project_options", return_value={str(self.root): "test"}), patch(
            "server.build_system_prompt", return_value="stable prompt"
        ) as builder, patch("tasks.request_turn", side_effect=[first, final]) as model, patch.dict(
            os.environ, {"VOICES_MAX_ROUNDS": "1"}
        ):
            self.assertEqual(client.post("/api/tasks", json=config).status_code, 202)
            self.wait(client, url, "interrupted")
            self.assertEqual(client.get(url).get_json()["plan"], plan)
            self.assertEqual(client.post("/api/tasks", json=config).status_code, 202)
            self.assertEqual(client.post(url + "/resume", json={}).status_code, 200)
            self.wait(client, url, "completed")
            builder.assert_called_once()
            self.assertEqual([call.args[2] for call in model.call_args_list], ["stable prompt", "stable prompt"])
        stream = client.get(url + "/events").get_data(as_text=True)
        events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith('data: {"id":')]
        self.assertIn({"plan": plan}, [event["data"] for event in events if event["kind"] == "plan"])

    def wait(self, client, url, state):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if client.get(url).get_json()["status"] == state:
                return
            time.sleep(0.02)
        self.fail(client.get(url + "/events").get_data(as_text=True))
