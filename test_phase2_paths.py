import json
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4

from evals.cases import CASES
from evals.worker import scripted_model
from explorers import SYSTEM
from providers import ModelTurn
from tasks import Tasks
from voices_cli import run_headless


class PhaseTwoTaskTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()

    def config(self, **options):
        return {"project": str(self.project), "mode": "read", "provider": "scripted", "model": "fixture",
                "prompt": "Inspect the fixture.", "system": "Task system.", **options}

    def wait(self, tasks, task, desired):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = tasks.get(task)
            if result["status"] == desired:
                return result
            time.sleep(0.02)
        self.fail(tasks.events(task, 0))

    @staticmethod
    def tool(name, **args):
        call = {"name": name, "arguments": args}
        return ModelTurn({"role": "assistant", "tool_calls": [{"function": call}]}, [call],
                         {"input": 20, "output": 3})

    def test_documentation_redirect_needs_a_second_decision(self):
        called = []

        def fetch(url, *_args, **_options):
            called.append(url)
            return {"redirect": "https://reference.example/guide"}

        def model(_provider, _model, _system, messages, *_args, **_options):
            if len(messages) == 1:
                return self.tool("web_fetch", url="https://docs.example/start")
            self.assertIn("rejected", messages[-1]["content"])
            return ModelTurn({"role": "assistant", "content": "Done."}, [])

        tasks = Tasks(self.root / "tasks.db", self.root / "permissions.json",
                      documentation_fetch=fetch, model_request=model)
        task = str(uuid4())
        tasks.create(task, task, self.config())
        first = self.wait(tasks, task, "waiting")["approval"]
        self.assertEqual(called, [])
        tasks.decide(task, first["id"], True, "origin")
        # The command status may transiently be queued or running.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = tasks.get(task)
            second = row.get("approval")
            if second and second["id"] != first["id"]:
                break
            time.sleep(0.02)
        else:
            self.fail(tasks.events(task, 0))
        self.assertEqual(second["fetch_url"], "https://reference.example/guide")
        self.assertEqual(called, ["https://docs.example/start"])
        tasks.decide(task, second["id"], False)
        self.wait(tasks, task, "completed")
        self.assertEqual(len(called), 1)

    def test_explorers_only_read_and_results_follow_provider_order(self):
        (self.project / "sample.txt").write_text("original", encoding="utf-8")
        observed = []

        def model(_provider, _model, system, messages, tools, *_args, **_options):
            if system == SYSTEM:
                self.assertNotIn("write_file", {tool["name"] for tool in tools})
                if len(messages) == 1:
                    return self.tool("write_file", path="sample.txt", content="unexpected")
                self.assertIn("only read", messages[-1]["content"])
                return ModelTurn({"role": "assistant", "content": messages[0]["content"]}, [],
                                 {"input": 15, "output": 3})
            if len(messages) == 1:
                calls = [
                    {"name": "spawn_agent", "id": f"tool-{i}", "args": {"instructions": f"research-{i}"}}
                    for i in range(4)
                ]
                return ModelTurn({"role": "assistant", "tool_calls": [{"function": call} for call in calls]},
                                 calls, {"input": 25, "output": 10})
            observed.extend(json.loads(message["content"]) for message in messages if message["role"] == "tool")
            return ModelTurn({"role": "assistant", "content": "Done."}, [], {"input": 25, "output": 3})

        answer = run_headless(self.config(exploration=True, explorer_model="small"), model_request=model,
                              max_total_tokens=20_000, eval_mode=True, state_parent=self.root)
        self.assertEqual(answer["status"], "completed")
        self.assertEqual([result["report"] for result in observed[:3]],
                         ["research-0", "research-1", "research-2"])
        self.assertIn("up to three", observed[3]["error"])
        self.assertEqual((self.project / "sample.txt").read_text(), "original")
        self.assertEqual(answer["tokens"]["input"], 155)
        self.assertEqual({item["model"] for item in answer["model_usage"]}, {"fixture", "small"})

    def test_runner_change_requires_fresh_approval(self):
        def model(_provider, _model, _system, messages, *_args, **_options):
            if len(messages) == 1:
                return self.tool("run_command", command="echo approval-check")
            return ModelTurn({"role": "assistant", "content": "Done."}, [])

        tasks = Tasks(self.root / "tasks.db", self.root / "permissions.json", model_request=model)
        task = str(uuid4())
        tasks.create(task, task, self.config() | {"mode": "edit"})
        first = self.wait(tasks, task, "waiting")["approval"]
        self.assertEqual(first["runner"], {"kind": "local"})
        new_runner = tasks.permissions.set_runner(str(self.project), {
            "kind": "docker", "image": "sha256:" + "a" * 64, "cpu": 2, "memory": 256,
            "pids": 32, "timeout": 10, "network": False,
        })
        tasks.decide(task, first["id"], True, "project")
        second = self.wait(tasks, task, "waiting")["approval"]
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["runner"], new_runner)
        self.assertFalse(any(event["kind"] == "tool_started" for event in tasks.events(task, 0)))
        tasks.decide(task, second["id"], False)
        self.wait(tasks, task, "completed")

    def test_project_notes_and_handoffs_respect_context_boundary(self):
        requests = []

        def model(_provider, _model, system, messages, *_args, **_options):
            requests.append((system, messages))
            return ModelTurn({"role": "assistant", "content": "Prior answer."}, [])

        tasks = Tasks(self.root / "tasks.db", self.root / "permissions.json", model_request=model)
        tasks.save_project_note(str(self.project), "Project-only note.")
        conversation = str(uuid4())
        for project in (self.project, self.project, self.root):
            task = str(uuid4())
            tasks.create(task, conversation, self.config(project=str(project)))
            self.wait(tasks, task, "completed")
        system, messages = requests[1]
        self.assertIn("Project-only note.", system)
        self.assertIn("Recorded task handoff", messages[1]["content"])
        system, messages = requests[2]
        self.assertNotIn("Project-only note.", system)
        self.assertEqual(len(messages), 1)

    def test_broad_scripted_fixture_uses_three_completed_explorers(self):
        fixture = CASES["broad-investigation"]
        for relative, content in fixture.files.items():
            path = self.project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        outcome = run_headless(self.config(prompt=fixture.prompt, exploration=True),
                               model_request=scripted_model(fixture, True), max_total_tokens=25_000,
                               eval_mode=True, state_parent=self.root)
        self.assertEqual(outcome["status"], "completed")
        finished = [event["data"] for event in outcome["events"]
                    if event["kind"] == "explorer" and event["data"]["status"] == "completed"]
        self.assertEqual(len(finished), 3)
        self.assertIn("ALDER-PRIMARY", outcome["answer"])
