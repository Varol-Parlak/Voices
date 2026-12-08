import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from gemini_thinking import thinking_levels
from providers import ModelTurn
from server import create_app
from task_request import prepare_task
from tasks import Tasks


class GeminiThinkingTests(unittest.TestCase):
    def setUp(self):
        env = {**os.environ, "GEMINI_API_KEY": "fixture", "VOICES_GEMINI_THINKING": "1024"}
        self.enterContext(patch("os.environ", env))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def prepare(self, model, level=None, provider="gemini"):
        data = {"project": "", "prompt": "Test", "mode": "read", "provider": provider, "model": model}
        if level is not None:
            data["thinking_level"] = level
        return prepare_task(data, projects=dict, models=lambda: {"gemini": [model]}, voices=dict)[0]

    def test_choices_match_model_and_api_options(self):
        catalog = {"gemini": ["gemini-3-pro-preview", "gemini-3.1-pro-preview", "gemini-3.6-flash",
                              "gemini-2.5-flash", "gemini-2.0-flash"], "ollama": []}
        with patch("server.model_catalog", return_value=catalog):
            response = create_app(self.root / "web.sqlite3").test_client().get("/api/options")
        self.assertEqual(response.json["gemini_thinking_levels"], {
            "gemini-3-pro-preview": ["low", "high"],
            "gemini-3.1-pro-preview": ["low", "medium", "high"],
            "gemini-3.6-flash": ["minimal", "low", "medium", "high"],
            "gemini-2.5-flash": ["low", "medium", "high"],
            "gemini-2.0-flash": [],
        })
        self.assertEqual(thinking_levels("models/gemini-3.1-flash-lite-image"), ("minimal", "high"))

    def test_invalid_level_is_rejected_before_task_creation(self):
        for model, level, provider in (
            ("gemini-3-pro-preview", "medium", "gemini"),
            ("gemini-2.0-flash", "low", "gemini"),
            ("gemini-3.1-pro-preview", "turbo", "gemini"),
            ("llama", "high", "ollama"),
        ):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, "thinking level"):
                self.prepare(model, level, provider)

    def test_explicit_levels_are_persisted_and_sent_with_compatible_values(self):
        request = Mock(return_value=ModelTurn({"role": "model", "parts": [{"text": "Done."}]}, []))
        store = Tasks(self.root / "tasks.sqlite3", model_request=request)
        with patch("tasks.model_limits", return_value=(None, None, True)), patch.object(store, "_launch", store._work):
            for model, level, expected in (
                ("gemini-3.1-pro-preview", "medium", "medium"),
                ("gemini-2.5-flash", "medium", 4096),
                ("gemini-3.1-pro-preview", None, 1024),
            ):
                with self.subTest(model=model, level=level):
                    task = str(uuid4())
                    config = self.prepare(model, level)
                    result = store.create(task, task, config, build_system=lambda: "System")
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(result["thinking_level"], level)
                    self.assertEqual(request.call_args.kwargs["thinking"], expected)
            with self.assertRaisesRegex(ValueError, "already belongs"):
                store.create(task, task, {**config, "thinking_level": "high"})
