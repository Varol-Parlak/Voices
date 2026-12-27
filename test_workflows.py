import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import workflows
import writing_workers
from limits import Limits
from providers import ModelTurn
from server import create_app
from tasks import Tasks
from test_support import web_client


class Workflows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.root = self.folder / "project"
        self.root.mkdir()
        self.path = self.folder / "test.db"
        self.project = str(self.root)

    def test_independent_changes_and_separate_approval(self):
        jobs = [{"path": filename, "instructions": "Change"} for filename in ["one.txt", "two.txt"]]
        for job in jobs:
            (self.root / job["path"]).write_text("old")

        def call(name, args):
            return ModelTurn({"role": "assistant", "content": ""}, [dict(name=name, arguments=args)])

        def model(provider, model, system, messages, tools, *args, **kwargs):
            if not tools:
                data = json.loads(messages[-1]["content"])
                self.assertEqual(data["content"], "old")
                return ModelTurn(
                    dict(role="assistant", content=json.dumps(dict(edits=[
                        dict(old_text="old", new_text=data["path"])
                    ]))),
                    [],
                    dict(input=20, output=10, total=30),
                )
            results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            if not results:
                return call("delegate_edits", dict(workers=jobs))
            if len(results) <= 2:
                return call(
                    "apply_proposal", dict(proposal=results[0]["workers"][len(results) - 1]["proposal"])
                )
            return ModelTurn(dict(role="assistant", content="Done"), [])

        tasks = Tasks(self.path, model_request=model)
        tasks._launch = tasks._work
        key = str(uuid.uuid4())
        config = dict(
            project=self.project,
            provider="ollama",
            model="demo",
            mode="edit",
            prompt="secret prompt",
            exploration=True,
            system="system",
            use_context=False,
        )
        result = tasks.create(key, key, config)
        self.assertEqual(result["status"], "waiting")
        tasks.decide(key, result["approval"]["id"], True)
        self.assertEqual((self.root / "one.txt").read_text(), "old")
        for job in jobs:
            result = tasks.get(key)
            self.assertEqual(result["status"], "waiting", tasks.events(key, 0))
            self.assertIn(job["path"], result["approval"]["preview"])
            tasks.decide(key, result["approval"]["id"], True)
            self.assertEqual((self.root / job["path"]).read_text(), job["path"])
        result = tasks.get(key)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["usage"]["total"], 60)
        self.assertEqual(result["changed"], ["one.txt", "two.txt"])
        report = workflows.diagnostics(tasks)
        self.assertNotIn("secret prompt", str(report))
        self.assertNotIn("one.txt", str(report))
        self.assertEqual(3, sum(t["kind"] == "approval" for t in report["entries"]))
        self.assertFalse(workflows.diagnostics(tasks, 0)["entries"])

    def draft(self, path, proposal, *, truncated=False):
        data = dict(provider="ollama", model="demo")
        inputs = writing_workers.prepare(self.root, [dict(path=path, instructions="Change")], lambda: None, data)

        def request(*args, **kwargs):
            return ModelTurn(dict(content=json.dumps(proposal)), [], dict(input=30, output=5, total=35), truncated)

        result = writing_workers.delegate(inputs, data, Limits.load("ollama"), lambda: None, request, lambda: None)
        self.assertEqual(data["usage"]["total"], 35)
        self.assertEqual(data["usage"]["reservation_charge"], 0)
        return result["workers"][0], data["proposals"]

    def test_worker_ordered_edits_preserve_newlines_and_check_revision(self):
        path = self.root / "code.py"
        path.write_bytes(b"a = 1\r\nb = 1\r\n")
        result, proposals = self.draft(path.name, dict(edits=[
            dict(old_text="= 1", new_text="= 2", replace_all=True),
            dict(old_text="a = 2", new_text="a = 3"),
        ]))
        proposal = proposals[result["proposal"]]
        self.assertEqual(proposal["content"], "a = 3\r\nb = 2\r\n")
        self.assertIn("+a = 3", proposal["preview"])
        self.assertEqual(path.read_bytes(), b"a = 1\r\nb = 1\r\n")
        path.write_text("a = 42")
        with self.assertRaisesRegex(ValueError, "conflict"):
            writing_workers.verify(self.root, proposal, lambda: None)

    def test_worker_rewrites_and_syntax_rejection(self):
        for path, valid, invalid in (("code.py", "a = 1", "a ="), ("data.json", "{}", "{"),
                                     ("config.toml", "x = true", "x =")):
            with self.subTest(path=path):
                result, proposals = self.draft(path, {"content": valid})
                self.assertEqual(proposals[result["proposal"]]["content"], valid)
                self.assertFalse((self.root / path).exists())
                (self.root / path).write_text(valid)
                result, proposals = self.draft(path, dict(edits=[dict(old_text=valid, new_text=invalid)]))
                self.assertFalse(proposals)
                self.assertIn("syntax", result["error"])
                self.assertIn(path, result["error"])
                self.assertEqual((self.root / path).read_text(), valid)
                result, proposals = self.draft(path, {"content": valid + "\n"})
                self.assertIn(result["proposal"], proposals)

    def test_worker_rejects_partial_ambiguous_or_malformed_edits(self):
        path = self.root / "settings.txt"
        path.write_text("a a")
        edit = dict(old_text="a", new_text="b")
        for proposal in (dict(edits=[edit]), dict(edits=[dict(edit, replace_all=True), edit]),
                         dict(edits=[]), dict(edits=[edit], content="bad"), dict(edits=[{}]),
                         dict(content="\0"), dict(content=1), dict(content="é" * 256001)):
            result, proposals = self.draft(path.name, proposal)
            self.assertIn("error", result)
            self.assertFalse(proposals)
        result, proposals = self.draft(path.name, dict(content="partial"), truncated=True)
        self.assertIn("Incomplete", result["error"])
        self.assertFalse(proposals)
        self.assertEqual(path.read_text(), "a a")

    def test_ownership_conflict_and_budget(self):
        job = dict(path="one.txt", instructions="Update")
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            writing_workers.prepare(self.root, [job, job], lambda: None, {})
        inputs = writing_workers.prepare(self.root, [job], lambda: None, {})
        (self.root / job["path"]).write_text("someone else's change")
        with self.assertRaisesRegex(ValueError, "conflict"):
            writing_workers.verify(self.root, inputs[0], lambda: None)
        limits = Limits.load("ollama")
        with self.assertRaisesRegex(ValueError, "budget"):
            writing_workers.delegate(
                inputs,
                dict(provider="ollama", usage=dict(input=limits.total)),
                limits,
                lambda: None,
                None,
                None,
            )
        with self.assertRaises(ValueError):
            writing_workers.prepare(self.root, [dict(path=".env", instructions="Read")], lambda: None, {})

    def test_restart_after_committed_run_never_repeats(self):
        tasks = Tasks(self.path)
        tasks._launch = lambda _: None

        def submit(task, job):
            config = dict(
                project=self.project,
                provider="ollama",
                model="demo",
                mode="read",
                prompt="Check",
                headless=True,
                schedule=job["id"],
                system="test",
            )
            tasks.create(task, task, config)
            raise RuntimeError("simulated crash")

        scheduler = workflows.Scheduler(tasks, submit)
        scheduler.add(self.project, "demo", "Check", 5, 2)
        now = time.time() + 305
        with self.assertRaises(RuntimeError):
            scheduler.tick(now)
        restarted = Tasks(self.path)
        jobs = workflows.Scheduler(restarted, lambda *_: self.fail("duplicate"))
        jobs.tick(now + 1)
        jobs.tick(now + 2)
        self.assertEqual(len(restarted.list()), 1)
        self.assertEqual(jobs.list()[0]["remaining"], 1)
        jobs.stop(jobs.list()[0]["id"])
        jobs.tick(now + 500)

    def test_schedule_api_scope_and_hooks(self):
        app = create_app(self.path)
        client = web_client(app)
        scheduler = app.extensions["voices_scheduler"]
        tasks = scheduler.tasks
        tasks._launch = tasks._work

        def model(provider, model, system, messages, tools, *args, **kwargs):
            if len(messages) == 1:
                self.assertEqual({s["name"] for s in tools}, workflows.READ_TOOLS)
                return ModelTurn(
                    dict(role="assistant", content=""),
                    [
                        dict(name="ask_user", arguments=dict(question="Stop?")),
                        dict(name="read_file", arguments=dict(path="file.txt")),
                    ],
                )
            return ModelTurn(dict(role="assistant", content="Report"), [])

        tasks.model_request = model
        (self.folder / "integrations.json").write_text(
            json.dumps({self.project: {"hooks": {"before": {"deny": ["read_file"]}}}})
        )
        with patch("server.model_catalog", return_value={"ollama": ["demo"]}), patch(
            "server.project_options", return_value={self.project: "demo"}
        ):
            fields = dict(project=self.project, model="demo", prompt="Check", minutes=5, runs=1)
            self.assertEqual(client.post("/api/schedules", json={**fields, "runs": 0}).status_code, 400)
            self.assertEqual(client.post("/api/schedules", json=fields).status_code, 201)
            scheduler.tick(time.time() + 500)
        job = client.get("/api/schedules").json[0]
        self.assertEqual(job["state"], "finished")
        self.assertEqual(job["outcome"], "completed")
        events = str(tasks.events(job["last"], 0))
        self.assertIn("Scheduled workflows permit", events)
        self.assertIn("Denied by local project hook", events)
