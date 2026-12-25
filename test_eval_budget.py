import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from evals.run import main
from evals.worker import diagnostics
from limits import LimitReached, Limits
from providers import ModelTurn
from task_runtime import plan_request
from voices_cli import run_headless


class EvaluationBudgetTests(unittest.TestCase):
    def test_raw_total_includes_cache_and_final_answer_removes_tools(self):
        limits = replace(Limits.load("ollama"), output=1024, rounds=5)
        tools = [{"name": "edit_file", "description": "a" * 4000}]
        data = {"round": 2, "changed": ["config.txt"], "raw_token_budget": 4000,
                "usage": {"turns": 2, "total": 2400, "cached": 2200, "observations": {"total": 2}}}
        request = plan_request(data, limits, "system", [], tools)
        self.assertTrue(request.final_only)
        self.assertFalse(request.tools)
        self.assertIn("unfinished", request.system)
        self.assertLessEqual(request.output, 1024)
        with self.assertRaisesRegex(LimitReached, "Insufficient"):
            plan_request(dict(data, raw_token_budget=2450), limits, "system", [], tools)
        data["usage"]["observations"]["total"] = 1
        with self.assertRaisesRegex(LimitReached, "Missing"):
            plan_request(data, limits, "system", [], tools)

    def test_missing_usage_prevents_another_call(self):
        with tempfile.TemporaryDirectory() as folder:
            fn = {"name": "list_files", "arguments": {"path": "."}}
            turn = ModelTurn({"role": "assistant", "tool_calls": [{"function": fn}]}, [fn], {"input": 20})
            with patch("tasks.request_turn", return_value=turn) as model:
                report = run_headless({"project": folder, "provider": "ollama", "model": "fixture",
                                       "mode": "edit", "prompt": "inspect"}, eval_mode=True, raw_token_budget=25000)
            model.assert_called_once()
            self.assertEqual(report["status"], "interrupted")
            self.assertEqual(diagnostics(report["events"], report["status"])["stop_reason"], "missing_usage")

    def test_sanitized_denial_and_missing_cache(self):
        events = [
            {"kind": "eval_request", "data": {"tools_offered": 3, "output_limit": 512, "final_only": False}},
            {"kind": "eval_response", "data": {"usage": {"total": 320}, "truncated": False,
                                               "calls": ["run_command", "private-data"]}},
            {"kind": "tool_result", "data": {"name": "run_command", "error": "denied by private-data"}},
            {"kind": "error", "data": {"message": "Task token budget reached. private-data"}},
        ]
        report = diagnostics(events, "interrupted")
        self.assertNotIn("private-data", json.dumps(report))
        self.assertEqual(report["tool_failures"], [{"tool": "run_command", "category": "denied"}])
        self.assertEqual(report["stop_reason"], "token_budget")
        self.assertIsNone(report["trace"][0]["usage"]["cached"])

    def test_shared_budget_between_repeats_and_stop_when_unknown(self):
        def run(total):
            return dict(tokens={"total": total}, verifier="pass", result="completed", passed=True)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            args = ["--case", "dependent-replacements", "--repeats", "3", "--suite-token-budget", "10000",
                    "--max-total-tokens", "7000", "--max-output-tokens", "512", "--max-rounds", "4",
                    "--output", str(path)]
            with patch("evals.run.run_case", side_effect=[run(4500), run(None)]) as mocked:
                self.assertEqual(main(args), 1)
            settings = [arg.args[2] for arg in mocked.call_args_list]
            self.assertEqual([s["raw_token_budget"] for s in settings], [7000, 5500])
            self.assertEqual(settings[0]["max_rounds"], 4)
            self.assertEqual(settings[0]["max_output_tokens"], 512)
            self.assertIsNone(json.loads(path.read_text())["remaining_suite_tokens"])

    def test_scripted_reports_and_preflight_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            args = ["--case", "dependent-replacements", "--case", "cross-file-rename",
                    "--max-output-tokens", "1024", "--output", str(path), "--suite-token-budget"]
            self.assertEqual(main(args + ["24000"]), 0)
            report = json.loads(path.read_text())
            first, second = report["runs"]
            self.assertEqual(second["raw_token_budget"], 24000 - first["tokens"]["total"])
            self.assertEqual(first["trace"][0]["output_limit"], 1024)
            self.assertFalse(first["tool_failures"])
            self.assertEqual(first["trace"][0]["calls"], ["read_file"])
            self.assertEqual(main(args + ["10"]), 1)
            stopped = json.loads(path.read_text())["runs"][0]
            self.assertEqual(stopped["stop_reason"], "token_budget")
            self.assertEqual(stopped["trace"], [])

    def test_last_round_after_edit_finishes_without_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            args = ["--case", "dependent-replacements", "--max-rounds", "3", "--max-output-tokens", "512",
                    "--suite-token-budget", "15000", "--output", str(path)]
            self.assertEqual(main(args), 0)
            run = json.loads(path.read_text())["runs"][0]
            self.assertEqual([t["final_only"] for t in run["trace"]], [False, False, True])
            self.assertEqual(run["trace"][-1]["tools_offered"], 0)
            self.assertTrue(run["passed"])
