import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values

from limits import Limits
from server import create_app


class AppSettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / ".env"
        self.path.write_text("# keep this comment\nOTHER=value\n", encoding="utf-8")
        self.env = {name: value for name, value in os.environ.items()
                    if not name.startswith("VOICES_") and name != "GEMINI_API_KEY"}
        self.enterContext(patch("os.environ", self.env))
        app = create_app(self.directory / "tasks.sqlite3", env_path=self.path)
        self.client = app.test_client()
        page = self.client.get("/").get_data(as_text=True)
        self.token = page.split('name="voices-token" content="')[1].split('"')[0]

    def put(self, data):
        return self.client.put("/api/settings", json=data, headers={"X-Voices-Token": self.token})

    def test_startup_lists_only_local_chat_models(self):
        with patch("providers.HTTPConnection") as connect:
            connection = connect.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = (
                b'{"models":[{"model":"local:7b"},{"model":"hosted:cloud"},{"model":"other-cloud"},'
                b'{"model":"nomic-embed-text"},{"model":"minicpm-v"},{"model":null}]}'
            )
            options = self.client.get("/api/options").json
            self.assertEqual(options["models"]["ollama"], ["local:7b"])
            connection.request.assert_called_once_with("GET", "/api/tags")
            connection.close.assert_called_once()

    def test_settings_key_is_write_only_and_options_update_live(self):
        self.assertFalse(self.client.get("/api/settings").json["gemini_api_key_set"])
        key = "fixture-private-key"
        updated = self.put({"GEMINI_API_KEY": key, "VOICES_GEMINI_MODELS": "gemini-test"})
        self.assertEqual(updated.status_code, 200)
        self.assertTrue(updated.json["gemini_api_key_set"])
        self.assertNotIn(key, updated.get_data(as_text=True))
        self.assertNotIn(key, self.client.get("/api/settings").get_data(as_text=True))
        self.assertEqual(self.env["GEMINI_API_KEY"], key)
        with patch("providers.HTTPConnection", side_effect=OSError):
            options = self.client.get("/api/options").json
            self.assertEqual(options["models"]["ollama"], ["llama3.1:8b"])
            self.assertTrue(options["gemini_configured"])
            self.assertEqual(options["models"]["gemini"], ["gemini-test"])

        self.put({"VOICES_MAX_ROUNDS": "22"})
        self.assertEqual(dotenv_values(self.path)["GEMINI_API_KEY"], key)
        self.assertEqual(self.env["GEMINI_API_KEY"], key)
        self.assertFalse(self.put({"GEMINI_API_KEY": ""}).json["gemini_api_key_set"])
        self.assertNotIn("GEMINI_API_KEY", self.env)
        self.assertEqual(dotenv_values(self.path)["GEMINI_API_KEY"], "")

    def test_settings_reset_preserves_unknown_keys_and_comments(self):
        reply = self.put({"VOICES_MAX_ROUNDS": "24", "VOICES_MAX_TOTAL_TOKENS": "0",
                          "VOICES_GEMINI_THINKING": "-1", "VOICES_ENV_PASSTHROUGH": "JAVA_HOME, USER"})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json["values"]["VOICES_MAX_ROUNDS"], "24")
        self.assertEqual(Limits.load("gemini").rounds, 24)
        self.assertEqual(Limits.load("gemini").total, 0)
        self.assertEqual(Limits.load("gemini").thinking, -1)
        self.assertEqual(self.put({"VOICES_MAX_ROUNDS": ""}).status_code, 200)
        self.assertEqual(Limits.load("gemini").rounds, 100)
        self.assertNotIn("VOICES_MAX_ROUNDS", self.env)
        self.assertIn("# keep this comment\nOTHER=value\n", self.path.read_text(encoding="utf-8"))

    def test_invalid_request_never_writes_or_applies_partial_changes(self):
        before = self.path.read_bytes()
        for invalid in ({"VOICES_MAX_ROUNDS": "0"}, {"VOICES_MAX_SECONDS": "-1"},
                        {"VOICES_OLLAMA_NUM_CTX": "1.5"}, {"VOICES_CONTEXT_TOKENS": 10},
                        {"VOICES_MAX_TOTAL_TOKENS": "-1"}, {"VOICES_GEMINI_THINKING": "-2"},
                        {"VOICES_ENV_PASSTHROUGH": "NAME=value"}, {"PATH": "bad"},
                        {"GEMINI_API_KEY": "a\nB=value"}):
            with self.subTest(invalid=invalid):
                result = self.put({"VOICES_GEMINI_MODELS": "new-model", **invalid})
                self.assertEqual(result.status_code, 400)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn("VOICES_GEMINI_MODELS", self.env)
        self.assertEqual(self.client.put("/api/settings", json={}).status_code, 403)
        self.assertEqual(self.client.put("/api/settings", json={}, headers={
            "X-Voices-Token": self.token, "Origin": "http://external.invalid"}).status_code, 403)

    def test_no_key_leaks_via_misconfigured_field(self):
        self.env["GEMINI_API_KEY"] = "another-fixture-secret"
        self.env["VOICES_GEMINI_MODELS"] = "another-fixture-secret"
        self.assertNotIn("another-fixture-secret", self.client.get("/api/settings").get_data(as_text=True))
