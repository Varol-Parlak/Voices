import io
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from google.genai import errors, types

import workflows
import writing_workers
from context_budget import SUMMARY_SYSTEM
from limits import Limits
from providers import ModelTurn, message_text, request_turn, user_message
from server import create_app
from tasks import Tasks
from test_support import mock_environment, web_client
from voices_cli import model_usage


def chunk(*parts, reason=None):
    return types.GenerateContentResponse(candidates=[types.Candidate(
        finish_reason=reason, content=types.Content(role="model", parts=parts))])


class StreamingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "tasks.db"
        self.enterContext(mock_environment(dict(GEMINI_API_KEY="test", VOICES_GEMINI_MODELS="lead,small",
                                                VOICES_GEMINI_HELPER_MODEL="small", VOICES_GEMINI_THINKING="")))
        self.enterContext(patch("providers._local_models", return_value=[]))
        self.enterContext(patch("providers._gemini_model_limits", return_value=(None, None, True)))
        self.client = MagicMock()
        self.client.__enter__.return_value = self.client
        self.enterContext(patch("google.genai.Client", return_value=self.client))

    def test_live_thought_and_answer_before_finish(self):
        events = []

        def stream():
            yield chunk(types.Part(text="notes", thought=True))
            self.assertEqual(events[-2:], [("flex_wait", {"message": ""}), ("thought", {"text": "notes"})])
            yield chunk(types.Part(text="hello"))
            self.assertEqual(events[-1], ("text", {"text": "hello"}))
            yield chunk(types.Part(text="!"), reason="STOP")

        self.client.models.generate_content_stream.return_value = stream()
        result = request_turn("gemini", "lead", "system", [], [], lambda *a: events.append(a),
                              lambda: None, 100, flex=True)
        self.assertEqual(message_text("gemini", result.message), "hello!")
        self.assertEqual(events.count(("flex_wait", {"message": ""})), 1)

    def test_unsupported_thoughts_retry_once(self):
        stream = self.client.models.generate_content_stream
        stream.side_effect = [errors.ClientError(400, {"error": {"message": "include_thoughts unsupported"}}),
                              [chunk(types.Part(text="ok"), reason="STOP")]]
        request_turn("gemini", "lead", "system", [], [], MagicMock(), lambda: None, 100, thinking=512)
        first, second = [call.kwargs["config"].thinking_config for call in stream.call_args_list]
        self.assertTrue(first.include_thoughts)
        self.assertIsNone(second.include_thoughts)
        self.assertEqual(second.thinking_budget, 512)

    def test_saved_thoughts_bounded_and_separate(self):
        def model(provider, model, system, messages, tools, emit, *args, **kwargs):
            for _ in range(500):
                emit("thought", {"text": "é" * 100})
            emit("text", {"text": "answer"})
            return ModelTurn(user_message("gemini", "answer", "assistant"), [])

        store = Tasks(self.path, model_request=model)
        store._launch = store._work
        key = str(uuid4())
        store.create(key, key, dict(project="", mode="read", provider="gemini", model="lead",
                                    system="system", prompt="question"))
        events = [e for e in store.events(key, 0) if e["kind"] == "thought"]
        self.assertLess(len(events), 10)
        self.assertEqual(sum(len(e["data"]["text"].encode()) for e in events), 16384)
        self.assertEqual(store.answer(key), "answer")

    def test_helper_compaction_and_billing(self):
        store = Tasks(self.path)
        store._launch = lambda _: None
        key = str(uuid4())
        store.create(key, key, dict(project="", mode="read", provider="gemini", model="lead",
                                    system="system", prompt="question"))
        with store.transaction() as db:
            data = json.loads(store._row(db, key)["data"])
            data["messages"].extend([user_message("gemini", "x" * 3300), user_message("gemini", "ok", "assistant")])
            store._save(db, key, data)
        seen = []

        def model(provider, model, system, *args, **kwargs):
            seen.append((model, system))
            return ModelTurn(user_message(provider, "done", "assistant"), [], dict(input=10, output=1))

        store.model_request = model
        with mock_environment({"VOICES_MAX_CONTEXT_CHARS": "4000"}):
            store._work(key)
        self.assertEqual(seen, [("small", SUMMARY_SYSTEM), ("lead", "system")])
        records = model_usage(store.get(key))
        self.assertEqual([(r["model"], r["tokens"]["input"]) for r in records], [("lead", 10), ("small", 10)])

    def test_explorer_uses_helper_unless_explicit(self):
        for override, expected in (("", "small"), ("lead", "lead")):
            store = Tasks(self.path)
            store._launch = store._work
            key = str(uuid4())
            call = dict(name="spawn_agent", args={"instructions": "research"})
            store.model_request = MagicMock(side_effect=[
                ModelTurn(dict(role="model", parts=[dict(function_call=call)]), [call]),
                ModelTurn(user_message("gemini", "notes", "assistant"), []),
                ModelTurn(user_message("gemini", "done", "assistant"), [])])
            result = store.create(key, key, dict(project=str(self.root), mode="read", provider="gemini",
                                  model="lead", system="system", prompt="check", exploration=True,
                                  explorer_model=override))
            self.assertEqual(result["explorers"][0]["model"], expected)
            self.assertEqual(store.model_request.call_args_list[1].args[1], expected)

    def test_helper_workers_and_critique(self):
        data = dict(provider="gemini", model="lead", flex=True, checks={}, prompt="review")
        request = MagicMock(return_value=ModelTurn(user_message("gemini", '{"content":"ok"}'), []))
        writing_workers.delegate([dict(path="a", original="", instructions="write")], data,
                                 Limits.load("gemini"), lambda: None, request, lambda: None)
        self.assertEqual(request.call_args.args[1], "small")
        client = web_client(create_app(self.path))
        with patch.object(Tasks, "get", return_value=data), patch.object(Tasks, "review", return_value=dict(
                tip="tip", patch="example", next_page=None)), patch("providers.request_turn", request):
            self.assertEqual(client.post("/api/tasks/test/critique", json={"tip": "tip"}).status_code, 200)
        self.assertEqual(request.call_args.args[1], "small")
        self.assertTrue(request.call_args.kwargs["flex"])

    def test_legacy_schedule_and_gemini_defaults(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(workflows.SCHEMA)
            db.execute("INSERT INTO schedules VALUES('old','','demo','check',5,0,0,NULL,NULL,'stopped')")
            db.commit()
        app = create_app(self.path)
        client = web_client(app)
        scheduler = app.extensions["voices_scheduler"]
        old = scheduler.list()[0]
        self.assertEqual((old["provider"], old["flex"]), ("ollama", 0))
        scheduler.tasks._launch = scheduler.tasks._work
        model = MagicMock(return_value=ModelTurn(user_message("gemini", "done", "assistant"), [],
                                                dict(input=200, output=10, total=210)))
        scheduler.tasks.model_request = model
        with patch("server.project_options", return_value={str(self.root): "demo"}):
            fields = dict(provider="gemini", model="lead", project=str(self.root), prompt="check", minutes=5, runs=1)
            self.assertEqual(client.post("/api/schedules", json=fields).status_code, 201)
            scheduler.tick(time.time() + 305)
        job = scheduler.list()[0]
        self.assertEqual((job["provider"], job["flex"], job["outcome"]), ("gemini", 1, "completed"))
        self.assertTrue(model.call_args.kwargs["flex"])
        self.assertLessEqual(model.call_args.kwargs["request_timeout"], 300)
        self.assertLessEqual(model.call_args.args[7], 16000)
        self.assertEqual({tool["name"] for tool in model.call_args.args[4]}, workflows.READ_TOOLS)

    def test_no_silent_image_upload(self):
        client = web_client(create_app(self.path))
        with patch("vision.text_reader.read_text", side_effect=OSError()), patch("providers.request_turn") as request:
            image = b"\x89PNG\r\n\x1a\nexample"
            response = client.post("/upload_image", data={"file": (io.BytesIO(image), "test.png")})
            self.assertIn("Ollama", response.text)
            request.assert_not_called()
            request.return_value = ModelTurn(user_message("gemini", "ok"), [])
            response = client.post("/upload_image", data={"provider": "gemini", "model": "lead",
                                                          "file": (io.BytesIO(image), "test.png")})
            self.assertEqual(response.text, "ok")
            self.assertIn("inline_data", str(request.call_args.args[3]))
