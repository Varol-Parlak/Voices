import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from google.genai import errors, types

import workflows
import writing_workers
from app_settings import validate_settings
from context_budget import selected_request, task_system
from limits import Limits
from pricing import cost_usd
from providers import ModelTurn, request_turn, user_message
from server import create_app
from task_runtime import fit_context
from tasks import Tasks
from test_support import mock_environment, web_client


class PrefixTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.folder / "tasks.db"
        self.enterContext(mock_environment({"VOICES_PRICES": '{"gemini/demo":[2,8,0.2]}',
                                            "GEMINI_API_KEY": "", "VOICES_GEMINI_HELPER_MODEL": ""}))

    def test_immutable_prefix_and_cross_provider_history(self):
        tasks = Tasks(self.db)
        tasks._launch = tasks._work
        chat = str(uuid4())
        config = dict(project=str(self.folder), mode="edit", model="demo", prompt="initial",
                      system="static", provider="ollama", use_context=False)
        with patch("tasks.request_turn", return_value=ModelTurn(dict(content="hello"), [])):
            tasks.create(chat, chat, config)
        config.update(provider="gemini", prompt="edit", use_context=True)
        task = str(uuid4())
        calls = iter([dict(name="write_file", args=dict(path="new.txt", content="example")),
                      dict(name="run_command", args=dict(command="echo ready")),
                      dict(name="run_command", args=dict(command="echo pending"))])
        frames = []

        def model(provider, model, system, messages, *args, **kwargs):
            frames.append((system, json.dumps(messages[:3]), messages))
            call = next(calls, None)
            parts = [{"function_call": call}] if call else [{"text": "ok"}]
            return ModelTurn(dict(role="model", parts=parts), [call] if call else [],
                             dict(input=100, output=10, thoughts=5, cached=60))

        tasks.model_request = model
        with patch("context.get_relevant_chunks", return_value="original hints") as lookup:
            row = tasks.create(task, chat, config)
            tasks.decide(task, row["approval"]["id"], True)
            tasks.instruct(task, dict(kind="steer", text="Keep the result", id=str(uuid4())))
            lookup.assert_called_once()
        self.assertEqual(len(frames), 4)
        self.assertEqual(len({(system, messages) for system, messages, _ in frames}), 1)
        self.assertIn("original hints", frames[0][0])
        self.assertIn("hello", frames[0][1])
        self.assertEqual(frames[-1][2][-1], user_message("gemini", "Keep the result"))
        self.assertEqual(tasks.get(task)["cache_hit_ratio"], 0.6)
        self.assertAlmostEqual(tasks.get(task)["cost_usd"], 4 * (80 + 12 + 120) / 1e6)

    def test_compaction_preserves_corrections_and_freezes_history(self):
        data = dict(provider="gemini", model="demo", round=3, system="fixed", prompt="start",
                    history=[user_message("gemini", "earlier"), user_message("gemini", "ok", "assistant")],
                    messages=[user_message("gemini", "start")], corrections=["keep tabs"])
        limits = replace(Limits.load("gemini"), context=1000)
        selected_request(data, limits, [])
        data["messages"] += [user_message("gemini", "x" * 3200), user_message("gemini", "ok", "assistant")]
        self.assertEqual(selected_request(data, limits, [])[0][:2], data["history"])
        self.assertNotIn("keep tabs", task_system(data))
        invoke = MagicMock(return_value=ModelTurn(user_message("gemini", "summary", "assistant"), []))
        messages, _ = fit_context(data, limits, [], invoke, lambda *_: None, lambda: None, lambda: 0)
        self.assertIn("keep tabs", str(invoke.call_args))
        self.assertIn("keep tabs", str(messages))
        self.assertEqual(data["selected_history"], [])

    def test_prices_and_trace(self):
        usage = dict(input=100, cached=60, thoughts=5, output=10)
        self.assertAlmostEqual(cost_usd("gemini", "demo", usage, True), 106 / 1e6)
        self.assertEqual(cost_usd("ollama", "demo", usage), 0)
        self.assertIsNone(cost_usd("custom", "demo", usage))
        with mock_environment({"VOICES_PRICES": '{"gemini/demo":[2,8]}'}):
            self.assertAlmostEqual(cost_usd("gemini", "demo", usage), 230 / 1e6)
        for invalid in ("[]", "broken", '{"a/b":[1]}', '{"a/b":[true,0]}', '{"a/b":[-1,0]}'):
            with self.assertRaises(ValueError):
                validate_settings(dict(VOICES_PRICES=invalid))
        with self.assertRaises(ValueError):
            validate_settings(dict(VOICES_GEMINI_EXPLICIT_CACHE="0"))
        tasks = Tasks(self.db)
        workflows.trace(tasks, "task", "model", usage=usage, route="gemini/demo", flex=True)
        self.assertAlmostEqual(workflows.diagnostics(tasks)["entries"][0]["cost"], 106 / 1e6)

    def test_flex_subcalls(self):
        data = dict(provider="gemini", model="demo", flex=True, prompt="review", checks={})
        request = MagicMock(return_value=ModelTurn(user_message("gemini", '{"content":"ok"}'), []))
        writing_workers.delegate([dict(path="file.txt", original="", instructions="write")], data,
                                 Limits.load("gemini"), lambda: None, request, lambda: None)
        self.assertTrue(request.call_args.kwargs["flex"])
        self.assertEqual(request.call_args.kwargs["request_timeout"], 900)
        app = create_app(self.db)
        with patch.object(Tasks, "get", return_value=data), patch.object(Tasks, "review", return_value=dict(
                tip="tip", patch="example", next_page=None)), patch("providers.request_turn", request):
            response = web_client(app).post("/api/tasks/test/critique", json={"tip": "tip"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(request.call_count, 2)
        self.assertTrue(request.call_args.kwargs["flex"])

    def test_explicit_cache_reuse_rejection_and_flex_exclusion(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.caches.create.return_value.name = "cachedContents/fixture"
        state = {}
        chunk = types.GenerateContentResponse(candidates=[types.Candidate(
            finish_reason="STOP", content=types.Content(parts=[types.Part(text="answer")]))])
        generate = client.models.generate_content_stream
        refused = errors.ClientError(404, {"error": {"message": "expired"}})
        generate.side_effect = [[chunk], refused, [chunk], [chunk], [chunk]]
        with mock_environment({"GEMINI_API_KEY": "test", "VOICES_GEMINI_EXPLICIT_CACHE": "10"}), patch(
                "google.genai.Client", return_value=client), patch("providers.model_limits", return_value=(None, None, False)):
            for flex in (False, False, False, True):
                request_turn("gemini", "demo", "system" * 20, [user_message("gemini", "hi")], [],
                             lambda *_: None, lambda: None, 128, cache_state=state, flex=flex)
        client.caches.create.assert_called_once()
        self.assertEqual(client.caches.create.call_args.kwargs["config"].ttl, "900s")
        configs = [call.kwargs["config"] for call in generate.call_args_list]
        self.assertTrue(all(c.cached_content and not c.system_instruction for c in configs[:2]))
        self.assertTrue(all(c.system_instruction and not c.cached_content for c in configs[2:]))
