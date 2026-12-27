import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from providers import ModelTurn
from server import create_app
from tasks import Tasks
from test_support import web_client


class CritiqueTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = web_client(create_app(root / "db"))
        self.row = dict(provider="ollama", model="local", prompt="check", checks={"tests": "failed"})
        self.enterContext(patch.object(Tasks, "get", return_value=self.row))
        self.request = self.enterContext(patch("providers.request_turn", return_value=ModelTurn(
            dict(content="reviewed"), [])))
        self.review = self.enterContext(patch.object(Tasks, "review"))
        self.first = dict(base="a", tip="b", page=0, next_page=1, files=["one", "two", "three"],
                          commits=["123"], diffstat="3 files", patch="diff --git a/one b/one\n")

    def post(self, **kwargs):
        return self.client.post("/api/tasks/test/critique", json={"tip": "b", **kwargs})

    def test_complete_evidence(self):
        last = dict(self.first, page=1, next_page=None, patch="diff --git a/two b/two\n+bug\n")
        self.review.side_effect = [self.first, last]
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["partial"])
        self.assertEqual(self.review.call_args.kwargs, {"page": 1})
        evidence = json.loads(self.request.call_args.args[3][0]["content"])
        self.assertEqual(evidence["patch"], self.first["patch"] + last["patch"])
        self.assertEqual(evidence["checks"], self.row["checks"])
        for key in ("commits", "diffstat", "files"):
            self.assertEqual(evidence[key], self.first[key])

    def test_budget_marks_partial_and_omitted_files(self):
        page = dict(self.first, page=1, next_page=2, patch="diff --git a/two b/two\n" + "x" * 96000)
        self.review.side_effect = [self.first, page]
        response = self.post()
        self.assertTrue(response.json["partial"])
        self.assertEqual(response.json["omitted"], ["three"])
        self.assertEqual(response.json["incomplete"], ["two"])
        evidence = json.loads(self.request.call_args.args[3][0]["content"])
        self.assertEqual(len(evidence["patch"]), 96000)
        self.assertEqual(evidence["omitted"], ["three"])
        self.assertEqual(self.review.call_count, 2)

    def test_mixed_revisions_or_changed_model_abort_before_inference(self):
        self.review.side_effect = [self.first, dict(self.first, tip="different"), self.first, self.first]
        self.assertEqual(self.post().status_code, 400)
        self.assertEqual(self.post(model="other").status_code, 400)
        self.assertEqual(self.post(tip="old").status_code, 400)
        self.request.assert_not_called()
