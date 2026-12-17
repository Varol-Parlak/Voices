import json
import tempfile
import time
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import ollama
from google.genai import types

from context_budget import summarized_messages
from limits import LimitReached, Limits
from providers import ModelTurn, clear_tool_results, request_turn, tool_messages, user_message
from task_runtime import CommandOutput, check_repetition, check_stall, fit_context, model_output
from tasks import Tasks
from test_support import mock_environment


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        environment = mock_environment({}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def test_settings_overrides_and_clamping(self):
        with mock_environment({"VOICES_MAX_CONTEXT_CHARS": "12000", "VOICES_MAX_OUTPUT_TOKENS": "99999",
                               "VOICES_GEMINI_THINKING": "0"}):
            limits = Limits.load("gemini", 100_000, 8192)
        self.assertEqual((limits.context, limits.output, limits.rounds, limits.thinking), (3000, 8192, 100, 0))
        with mock_environment({"VOICES_OLLAMA_NUM_CTX": "8192", "VOICES_CONTEXT_TOKENS": "16000"}):
            limits = Limits.load("ollama")
        self.assertEqual((limits.context, limits.ollama_ctx, limits.output), (8192, 8192, 4096))

    def test_ollama_usage_context_and_truncation(self):
        client = MagicMock()
        client.show.return_value.capabilities = ["tools"]
        client.show.return_value.remote_model = None
        chunk = ollama.ChatResponse(message=ollama.Message(role="assistant", content="cut"),
                                    done=True, done_reason="length", prompt_eval_count=123, eval_count=22)
        client.chat.return_value = (packet for packet in [chunk])
        with patch("ollama.Client", return_value=client):
            turn = request_turn("ollama", "model", "system", [], [], lambda *_: None, lambda: None, 4096, num_ctx=8192)
        self.assertTrue(turn.truncated)
        self.assertEqual(turn.usage, {"input": 123, "output": 22, "total": 145})
        self.assertEqual(client.chat.call_args.kwargs["options"], {"num_ctx": 8192, "num_predict": 4096})

    def test_ollama_invalid_streamed_tool_arguments_request_a_repair(self):
        def malformed_chunks():
            yield ollama.ChatResponse(message={"role": "assistant", "tool_calls": [
                {"function": {"name": "read_file", "arguments": "{unquoted"}}
            ]})

        client = MagicMock()
        client.show.return_value.remote_model = None
        client.show.return_value.capabilities = ["tools"]
        client.chat.return_value = malformed_chunks()
        with patch("ollama.Client", return_value=client):
            turn = request_turn("ollama", "model", "system", [], [], lambda *_: None, lambda: None, 4096)
        self.assertTrue(turn.partial_call)
        self.assertTrue(turn.truncated)
        self.assertEqual(turn.calls, [])

    def test_gemini_usage_truncated_complete_and_partial_calls(self):
        from providers import _read_gemini_stream
        client = MagicMock()
        parts = [
            types.Part(function_call=types.FunctionCall(name="read_file", args={"path": "x"})),
            types.Part(function_call=types.FunctionCall(name="edit_file", will_continue=True)),
        ]
        client.models.generate_content_stream.return_value = [types.GenerateContentResponse(
            candidates=[types.Candidate(finish_reason="MAX_TOKENS", content=types.Content(role="model", parts=parts))],
            usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=150, candidates_token_count=10,
                cached_content_token_count=100, thoughts_token_count=15, total_token_count=175),
        )]
        turn = _read_gemini_stream(client, "model", [], {}, lambda *_: None, lambda: None, False)
        self.assertTrue(turn.truncated)
        self.assertTrue(turn.partial_call)
        self.assertEqual([call["name"] for call in turn.calls], ["read_file"])
        self.assertEqual(len(turn.message["parts"]), 1)
        self.assertEqual(turn.usage, {"input": 150, "output": 10, "cached": 100, "thoughts": 15, "total": 175})

    def test_clearing_preserves_signatures_pairing_and_prefix(self):
        provider = "gemini"
        messages = [user_message(provider, "prompt")]
        for index in range(9):
            call = {"name": "read_file", "id": str(index), "args": {"path": f"{index}.py"}}
            messages.extend([{"role": "model", "parts": [{"function_call": call, "thought_signature": "c2ln"}]},
                             *tool_messages(provider, [call], [{"text": "original"}])])
        compacted, cut = clear_tool_results(provider, messages, 0, 6)
        self.assertEqual(compacted[1], messages[1])
        self.assertEqual(compacted[2]["parts"][0]["function_response"]["id"], "0")
        self.assertTrue(compacted[2]["parts"][0]["function_response"]["response"]["cleared"])
        after, _ = clear_tool_results(provider, compacted, cut, 4)
        self.assertEqual(json.dumps(after[:cut]), json.dumps(compacted[:cut]))
        summary = summarized_messages({"provider": provider, "messages": messages,
                                       "prompt": "prompt verbatim"}, "Summary")
        self.assertIn("prompt verbatim", summary[0]["parts"][0]["text"])
        self.assertEqual(summary[1:], messages[-4:])

    def test_summary_failure_falls_back_and_hard_limit_is_clear(self):
        data = {"round": 1, "provider": "ollama", "prompt": "original", "system": "system",
                "messages": [user_message("ollama", "original")]}
        for index in range(3):
            call = {"name": "read_file", "arguments": {"path": f"{index}.py"}}
            data["messages"].extend([
                {"role": "assistant", "tool_calls": [{"function": call}]},
                *tool_messages("ollama", [call], [{"text": "z" * (2600 if index == 0 else 90)}]),
            ])
        limits = replace(Limits.load("ollama"), context=380)
        failed = MagicMock(side_effect=ValueError("Summary rejected"))
        messages, _ = fit_context(data, limits, [], failed, lambda *_: None, lambda: None, lambda: 0)
        self.assertTrue(json.loads(messages[2]["content"])["cleared"])
        self.assertIn("text", json.loads(messages[-1]["content"]))
        with self.assertRaisesRegex(ValueError, "95%"):
            fit_context(data, replace(limits, context=10), [], failed, lambda *_: None, lambda: None, lambda: 0)

    def test_truncation_recovery_and_retry_ceiling(self):
        data = {"round": 0, "provider": "ollama", "prompt": "original", "system": "",
                "messages": [user_message("ollama", "original")]}
        partial = ModelTurn(user_message("ollama", "cut", "assistant"), [], {"thoughts": 20}, True, True)
        final = ModelTurn(user_message("ollama", "done", "assistant"), [])
        invoke = MagicMock(side_effect=[partial, final])
        result, _ = model_output(data, Limits.load("ollama"), [], invoke, lambda *_: None, lambda: None, lambda: 0)
        self.assertIs(result, final)
        self.assertIn("smaller", data["messages"][-1]["content"])
        with self.assertRaisesRegex(LimitReached, "20 thinking tokens"):
            model_output(data, Limits.load("ollama"), [], MagicMock(return_value=partial),
                         lambda *_: None, lambda: None, lambda: 0)

    def test_head_tail_and_loop_warning(self):
        output = CommandOutput(20)
        output.add("stdout", "START" + "x" * 50)
        output.add("stdout", "test failed")
        result, truncated = output.result()
        self.assertTrue(truncated)
        self.assertTrue(result["stdout"].startswith("START"))
        self.assertTrue(result["stdout"].endswith("test failed"))
        data = {}
        for index in range(6):
            value = {"text": "same"}
            self.assertEqual(check_repetition(data, "read_file", {"path": "x"}, value), index == 5)
            self.assertEqual("warning" in value, index == 2)

    def test_interleaved_repetition_and_stalled_rounds(self):
        data = {}
        for index in range(6):
            result = {"text": "same"}
            self.assertEqual(check_repetition(data, "read_file", {"path": "a"}, result), index == 5)
            check_repetition(data, "read_file", {"path": "b"}, {"text": "other"})
        varying = {}
        for index in range(6):
            result = {"exit_code": 1, "stderr": f"attempt {index}"}
            self.assertEqual(check_repetition(varying, "run_command", {"command": "check"}, result),
                             index == 5)
        stalled = {}
        reverted = [{"result": {"changed": "sample.py", "modified": True, "reverted": True, "warning": "Reverted"}}]
        for index in range(5):
            self.assertEqual(bool(check_stall(stalled, reverted)), index == 2)
        with self.assertRaisesRegex(LimitReached, "no progress"):
            check_stall(stalled, reverted)
        check_stall(stalled, [{"result": {"changed": "sample.py", "modified": True}}])
        self.assertEqual(stalled["stalled_rounds"], 0)

    def test_round_and_token_limits_can_continue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            store = Tasks(root / "tasks.sqlite3")
            for env in ({"VOICES_MAX_ROUNDS": "1"}, {"VOICES_MAX_TOTAL_TOKENS": "10"}):
                with self.subTest(env=env), mock_environment(env):
                    call = {"name": "list_files", "arguments": {"path": "."}}
                    tool = ModelTurn({"role": "assistant", "tool_calls": [{"function": call}]},
                                     [call], {"input": 12, "cached": 2, "output": 5})
                    final = ModelTurn(user_message("ollama", "done", "assistant"), [])
                    task = str(uuid.uuid4())
                    with patch("tasks.request_turn", side_effect=[tool, final]):
                        store.create(task, task, {"project": str(root), "provider": "ollama", "model": "model",
                                                 "mode": "read", "prompt": "original", "system": ""})
                        self.wait(store, task, "interrupted")
                        self.assertIn("Continue", str(store.events(task, 0)))
                        store.resume(task)
                        self.wait(store, task, "completed")
                    self.assertEqual(store.get(task)["usage"]["input"], 12)

    def wait(self, store, task, state):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if store.get(task)["status"] == state:
                return
            time.sleep(0.02)
        self.fail(store.events(task, 0))
