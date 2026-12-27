import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

from command_policy import headless_command, invocation_grant
from evals.cases import CASES, SCRIPTED_ONLY
from evals.compare import compare_reports
from evals.run import decode_worker, main as eval_main, run_case
from evals.verify import verify
from providers import ModelTurn
from server import create_app
from test_support import web_client
from voices_cli import run_headless, usage_totals


def answer():
    return ModelTurn({"role": "assistant", "content": "Done."}, [], {"input": 20, "output": 0})


def calls(*items):
    functions = [{"name": name, "arguments": args} for name, args in items]
    return ModelTurn({"role": "assistant", "tool_calls": [{"function": fn} for fn in functions]}, functions)


class HeadlessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.fixture = self.project / "sample.txt"
        self.fixture.write_text("fixture\n", encoding="utf-8")
        self.request = {"project": str(self.project), "provider": "ollama", "model": "fixture",
                        "mode": "edit", "prompt": "Inspect the fixture."}
        self.sent = []
        self.client = web_client(create_app(self.root / "web.sqlite3",
                                 permissions=self.root / "web-permissions.json"))

    def web_task(self, desired):
        task = str(uuid4())
        with patch("server.project_options", return_value={str(self.project): "fixture"}):
            response = self.client.post("/api/tasks", json={**self.request, "id": task, "conversation": task})
            self.assertEqual(response.status_code, 202, response.json)
        path = "/api/tasks/" + task
        end = time.monotonic() + 5
        while time.monotonic() < end:
            snapshot = self.client.get(path).json
            if snapshot["status"] == desired:
                return path, snapshot
            time.sleep(0.025)
        self.fail(f"Task did not reach {desired}: {snapshot}")

    def test_headless_only_advertises_available_tools(self):
        def model(provider, model_id, system, messages, tools, *_args, **options):
            self.sent.append((provider, model_id, system, messages, tools, options))
            return answer()

        with patch("tasks.request_turn", side_effect=model):
            self.web_task("completed")
            cli = run_headless(self.request)
            run_headless(self.request, prefixes=("python -m unittest",))
        web, plain, granted = self.sent
        self.assertEqual(web[:2], plain[:2])
        self.assertEqual(web[3], plain[3])
        self.assertIn("Shell commands are unavailable", plain[2])
        self.assertNotIn("Shell commands are unavailable", granted[2])
        web_tools, cli_tools, granted_tools = ({t["name"] for t in request[4]} for request in self.sent)
        self.assertTrue({"browser_check", "start_process", "ask_user", "process_control", "run_command",
                         "web_fetch", "delete_file"} <= web_tools - cli_tools)
        self.assertEqual(granted_tools, cli_tools | {"run_command"})
        self.assertTrue({"read_file", "edit_file", "git_diff"} <= cli_tools)
        self.assertEqual(cli["status"], "completed")
        self.assertEqual(cli["rounds"], 1)
        self.assertEqual(cli["tokens"], {"input": 20, "output": 0, "thoughts": None, "cached": None, "total": None})
        self.assertEqual(usage_totals({"input": 20, "observations": {"input": 1}, "turns": 2})["input"], None)

    def test_separate_process_leaves_waiting_web_task_untouched(self):
        pending = calls(("run_command", {"command": "python -m unittest"}))
        with patch("tasks.request_turn", return_value=pending):
            url, waiting = self.web_task("waiting")
        output = self.root / "out.json"
        module_path = str(Path(__file__).resolve().parent)
        bootstrap = (
            "import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from unittest.mock import patch; from providers import ModelTurn; from voices_cli import main; "
            "p = patch('tasks.request_turn', return_value=ModelTurn({'role':'assistant','content':'Done.'}, [])); "
            "p.start(); raise SystemExit(main())"
        )
        cli = subprocess.run(
            [sys.executable, "-I", "-c", bootstrap, module_path, "run", "--project", str(self.project),
             "--provider", "ollama", "--model", "fixture", "--prompt", "Read the fixture", "--json", str(output)],
            capture_output=True, timeout=30,
        )
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertEqual(cli.stdout.strip(), b"Done.")
        self.assertIn(b"completed", cli.stderr)
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "completed")
        self.assertEqual(self.client.get(url).json, waiting)
        self.assertEqual(len(self.client.get("/api/tasks").json), 1)
        self.assertFalse((self.root / "web-permissions.json").exists())

    def test_headless_rejects_default_unknown_prefix_denial_and_deletion(self):
        destructive = ("git clean -fd", "rm sample.txt", "git rm sample.txt", "python -c delete")
        for command in destructive:
            self.assertFalse(headless_command(command))
            with self.assertRaises(ValueError):
                invocation_grant(command)

        pending = calls(("run_command", {"command": "python -m unittest"}),
                        ("run_command", {"command": "python -m unittestx"}),
                        ("delete_file", {"path": "sample.txt"}))
        with patch("tasks.request_turn", side_effect=[pending, answer()]):
            default = run_headless(self.request)
        self.assertEqual(sum(event["kind"] == "decision" for event in default["events"]), 3)
        self.assertTrue(self.fixture.is_file())

        with patch("tasks.request_turn", side_effect=[pending, answer()]), patch(
            "voices_cli.Permissions.read_denials", return_value=[invocation_grant("python -m unittest")]
        ):
            denied = run_headless(self.request, prefixes=("python -m unittest",))
        results = [event["data"] for event in denied["events"] if event["kind"] == "tool_result"]
        self.assertTrue(all("error" in item for item in results))
        self.assertIn("denied by", results[0]["error"])
        self.assertTrue(self.fixture.is_file())

    def test_headless_cancels_via_normal_task_cancel(self):
        def model(_provider, _model, _system, _messages, _tools, _emit, checkpoint, *_args, **_options):
            while True:
                checkpoint()
                time.sleep(0.01)

        def interrupt(event):
            if event["kind"] == "status" and event["data"]["status"] == "running":
                raise KeyboardInterrupt

        result = run_headless(self.request, model_request=model, on_event=interrupt)
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("cancelled", [event["data"]["status"] for event in result["events"] if event["kind"] == "status"])

    def test_headless_budget_interrupts_before_next_turn(self):
        first = ModelTurn({"role": "assistant", "content": "Done."}, [], {"input": 11, "output": 0})
        with patch("tasks.request_turn", return_value=first):
            outcome = run_headless(self.request, max_total_tokens=10)
        self.assertEqual(outcome["status"], "interrupted")
        self.assertEqual(outcome["tokens"]["input"], 11)


class EvalTests(unittest.TestCase):
    settings = {"provider": "scripted", "model": "replay-v1", "tier": "standard", "seed": None,
                "max_total_tokens": 25_000, "timeout": 25, "trust_project_code": False}

    def test_completed_task_can_fail_verification(self):
        case = CASES["boundary-bug"]
        with tempfile.TemporaryDirectory() as directory:
            control = Path(directory).resolve()
            fixture = control / "project"
            fixture.mkdir()
            (fixture / "rules.py").write_bytes(case.files["rules.py"].encode())
            outcome, _ = verify(case, fixture, control, {"status": "completed", "answer": "Done.", "evidence": []})
        self.assertEqual(outcome, "fail")

    def test_worker_timeout_and_malformed_result_are_distinct(self):
        for worker in ("import time; time.sleep(10)", "import os,time; os.close(1); time.sleep(10)"):
            with self.subTest(worker=worker), patch("evals.run.WORKER", worker):
                report = run_case("boundary-bug", 1, {**self.settings, "timeout": 1})
                self.assertEqual(report["failure_category"], "timeout")
        with patch("evals.run.WORKER", "print('{}')"):
            report = run_case("boundary-bug", 1, self.settings)
        self.assertEqual(report["failure_category"], "malformed_worker_result")
        for result in (b"[]", b"null", b'{"schema_version":1,"status":[]}'):
            with self.assertRaises(ValueError):
                decode_worker(result)

    def test_live_retest_requires_explicit_trust_before_spending_tokens(self):
        args = ["--provider", "ollama", "--model", "fixture", "--yes", "--output", "unused.json"]
        record = {"verifier": "pass", "result": "completed", "passed": True}
        with patch("evals.run.run_case", return_value=record) as run, patch("evals.run.write_json"), patch(
            "evals.run.harness_revision"
        ), patch("sys.stderr"):
            self.assertEqual(eval_main(args), 0)
            self.assertEqual({call.args[0] for call in run.call_args_list},
                             set(CASES) - set(SCRIPTED_ONLY) - {"test-fix-retest"})
            for key in SCRIPTED_ONLY:
                with self.assertRaises(SystemExit):
                    eval_main([*args, "--case", key, "--trust-project-code"])
            run.reset_mock()
            with self.assertRaises(SystemExit) as error:
                eval_main([*args, "--case", "test-fix-retest"])
            self.assertEqual(error.exception.code, 2)
            run.assert_not_called()
            self.assertEqual(eval_main([*args, "--case", "test-fix-retest", "--trust-project-code"]), 0)
            self.assertEqual(run.call_args.args[0], "test-fix-retest")

    def test_reproducible_replay_and_comparison(self):
        def record(case, repeat=1, *, passed=True, revision="r"):
            return {"case": case, "repeat": repeat, "fixture_revision": revision, "passed": passed}

        first = run_case("impossible-request", 1, self.settings)
        second = run_case("impossible-request", 1, self.settings)
        self.assertTrue(first["passed"])
        first.pop("latency_seconds")
        second.pop("latency_seconds")
        self.assertEqual(first, second)
        old = [first, record("b"), record("b", 2, passed=False), record("b", 3), record("b", 4)]
        new = [second, record("b", passed=False), record("b", 2), record("b", 3, revision="next")]
        comparison = compare_reports(
            {"kind": "scripted", "execution": self.settings, "runs": old},
            {"kind": "scripted", "execution": self.settings, "runs": new},
        )
        self.assertEqual(comparison[0]["outcomes"],
                         [(1, "regression"), (2, "improvement"), (3, "incompatible"), (4, "unpaired")])
        self.assertEqual(comparison[1]["counts"], {"unchanged": 1})
