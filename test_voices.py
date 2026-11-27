import tempfile
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

from providers import ModelTurn, request_turn, tool_messages, user_message
from server import create_app
from task_tools import digest
from tasks import Tasks


class VoicesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.file = self.root / "sample.txt"
        self.file.write_bytes(b"before\r\n")
        self.client = create_app(self.root / "tasks.sqlite3").test_client()

    def start(self, mode="edit", conversation=None, provider="ollama", task=None):
        task = task or str(uuid.uuid4())
        payload = {"id": task, "conversation": conversation or str(uuid.uuid4()),
                   "model": "model", "provider": provider, "mode": mode,
                   "project": str(self.root), "prompt": "Change sample.txt"}
        with patch("server.project_options", return_value={str(self.root): "test"}):
            response = self.client.post("/api/tasks", json=payload)
        self.assertEqual(response.status_code, 202, response.get_json())
        return f"/api/tasks/{task}"

    def wait_for(self, url, state):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            record = self.client.get(url).get_json()
            if record["status"] == state:
                return record
            if record["status"] == "failed":
                self.fail(self.client.get(url + "/events").get_data(as_text=True))
            time.sleep(0.01)
        self.fail(f"Expected {state}, received {record}")

    @staticmethod
    def turn(calls=()):
        return ModelTurn({"role": "assistant", "content": "Done"}, list(calls))

    def test_edit_and_diff(self):
        edit = {"name": "edit_file", "arguments": {"path": "sample.txt",
                "revision": digest(b"before\r\n"), "old_text": "before", "new_text": "after"}}
        with patch("tasks.request_turn", side_effect=[self.turn([edit]), self.turn()]):
            url = self.start()
            self.assertEqual(self.wait_for(url, "completed")["changed"], ["sample.txt"])
        self.assertEqual(self.file.read_bytes(), b"after\r\n")
        self.assertIn("+after", self.client.get(url + "/events").get_data(as_text=True))

    def test_pending_command_reject_and_resume(self):
        call = {"name": "run_command", "arguments": {"command": "echo example"}}
        with patch("tasks.request_turn", side_effect=[self.turn([call]), self.turn()]), patch("tasks.execute") as execute:
            url = self.start()
            action = self.wait_for(url, "waiting")["approval"]["id"]
            self.assertEqual(self.client.post(url + "/cancel", json={}).status_code, 200)
            self.wait_for(url, "cancelled")
            self.assertEqual(self.client.post(url + "/resume", json={}).status_code, 200)
            self.wait_for(url, "waiting")
            wrong = self.client.post(url + "/decision", json={"approved": True, "action": "different"})
            self.assertEqual(wrong.status_code, 400)
            reply = self.client.post(url + "/decision", json={"approved": False, "action": action})
            self.assertEqual(reply.status_code, 200)
            self.wait_for(url, "completed")
            execute.assert_not_called()
        reconnect = self.client.get(url + "/events", headers={"Last-Event-ID": "1"}).get_data(as_text=True)
        self.assertNotIn("id: 1\n", reconnect)
        self.assertIn("event: end", reconnect)

    def test_read_only_and_outside_paths_are_rejected(self):
        calls = [
            {"name": "delete_file", "arguments": {"path": "sample.txt", "revision": "value"}},
            {"name": "read_file", "arguments": {"path": "../outside.txt"}},
            {"name": "run_command", "arguments": {"command": "echo unexpected"}},
        ]
        with patch("tasks.request_turn", side_effect=[self.turn(calls), self.turn()]), patch("tasks.execute") as execute:
            url = self.start(mode="read")
            self.wait_for(url, "completed")
            execute.assert_not_called()
        self.assertTrue(self.file.exists())

    def test_stale_edit_leaves_current_file_intact(self):
        edit = {"name": "edit_file", "arguments": {"path": "sample.txt",
                "revision": digest(b"old content"), "old_text": "before", "new_text": "after"}}
        with patch("tasks.request_turn", side_effect=[self.turn([edit]), self.turn()]):
            url = self.start()
            self.assertEqual(self.wait_for(url, "completed")["changed"], [])
        self.assertEqual(self.file.read_bytes(), b"before\r\n")
        self.assertIn("File changed since", self.client.get(url + "/events").get_data(as_text=True))

    def test_local_startup_without_gemini_key(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}):
            with self.client.get("/") as response:
                self.assertEqual(response.status_code, 200)
            with patch("server.project_options", return_value={}), patch("server.model_catalog", return_value={}):
                self.assertFalse(self.client.get("/api/options").get_json()["gemini_configured"])

    def test_gemini_round_preserves_native_tool_metadata(self):
        from google.genai import types

        signature = bytes([0, 127, 255])
        call = types.FunctionCall(name="read_file", args={"path": "sample.txt"}, id="read-1")
        first = types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
            role="model", parts=[types.Part(function_call=call, thought_signature=signature)],
        ))])
        second = types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
            role="model", parts=[types.Part(text="Done")],
        ))])
        transport = MagicMock()
        transport.__enter__.return_value = transport
        transport.models.generate_content_stream.side_effect = [iter([first]), iter([second])]
        messages = [user_message("gemini", "Read sample.txt")]
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), patch(
            "google.genai.Client", return_value=transport
        ):
            turn = request_turn("gemini", "fake", "system", messages, [], MagicMock(), MagicMock(), 1024)
            messages.append(turn.message)
            messages.extend(tool_messages("gemini", turn.calls, [{"text": "before"}]))
            request_turn("gemini", "fake", "system", messages, [], MagicMock(), MagicMock(), 1024)
        contents = transport.models.generate_content_stream.call_args.kwargs["contents"]
        self.assertEqual(contents[1].parts[0].thought_signature, signature)
        self.assertEqual(contents[2].parts[0].function_response.id, "read-1")

    def test_restart_does_not_repeat_an_uncertain_command(self):
        database = self.root / "tasks.sqlite3"
        task = str(uuid.uuid4())
        call = {"name": "run_command", "arguments": {"command": "echo example"}}
        store = Tasks(database)
        config = {"project": str(self.root), "provider": "ollama", "model": "model",
                  "mode": "edit", "prompt": "Check", "system": "System"}
        with patch.object(store, "_launch"):
            store.create(task, str(uuid.uuid4()), config)
        import json

        with store.transaction() as db:
            data = json.loads(store._row(db, task)["data"])
            data["messages"].append({"role": "assistant", "content": ""})
            data["pending"] = [{"id": "action", "call": call, "directory": str(self.root),
                                "decision": True, "started": True}]
            store._save(db, task, data)
            store._status(db, task, "running")
        restarted = create_app(database).test_client()
        self.client = restarted
        url = f"/api/tasks/{task}"
        self.wait_for(url, "interrupted")
        with patch("tasks.request_turn", return_value=self.turn()), patch("tasks.execute") as execute:
            self.assertEqual(restarted.post(url + "/resume", json={}).status_code, 200)
            self.wait_for(url, "completed")
            execute.assert_not_called()
        self.assertIn("outcome is uncertain", restarted.get(url + "/events").get_data(as_text=True))

    def test_approved_command_returns_output_and_exit_status(self):
        call = {"name": "run_command", "arguments": {"command": "echo Voices-test"}}
        with patch("tasks.request_turn", side_effect=[self.turn([call]), self.turn()]):
            url = self.start()
            action = self.wait_for(url, "waiting")["approval"]["id"]
            self.client.post(url + "/decision", json={"approved": True, "action": action})
            self.wait_for(url, "completed")
        events = self.client.get(url + "/events").get_data(as_text=True)
        self.assertIn("Voices-test", events)
        self.assertIn('"exit_code": 0', events)

    def test_cancelling_an_approved_command_stops_its_child(self):
        child = self.root / "child.py"
        child.write_text("from pathlib import Path\nimport time\n"
                         "Path('child-started').touch()\ntime.sleep(2)\n"
                         "Path('child-finished').touch()\n", encoding="utf-8")
        command = subprocess.list2cmdline([sys.executable, "child.py"])
        if sys.platform != "win32":
            import shlex
            command = shlex.join([sys.executable, "child.py"])
        call = {"name": "run_command", "arguments": {"command": command}}
        with patch("tasks.request_turn", return_value=self.turn([call])):
            url = self.start()
            action = self.wait_for(url, "waiting")["approval"]["id"]
            self.client.post(url + "/decision", json={"approved": True, "action": action})
            end = time.monotonic() + 5
            while time.monotonic() < end and not (self.root / "child-started").exists():
                time.sleep(0.01)
            self.assertTrue((self.root / "child-started").exists())
            self.client.post(url + "/cancel", json={})
            self.wait_for(url, "cancelled")
            time.sleep(2.1)
        self.assertFalse((self.root / "child-finished").exists())

    def test_duplicate_submissions_and_conversation_history(self):
        task = str(uuid.uuid4())
        conversation = str(uuid.uuid4())
        with patch("tasks.request_turn", return_value=self.turn()) as model:
            url = self.start(conversation=conversation, task=task)
            self.wait_for(url, "completed")
            self.start(conversation=conversation, task=task)
            self.assertEqual(model.call_count, 1)
            self.wait_for(self.start(conversation=conversation), "completed")
            self.assertEqual(len(model.call_args.args[3]), 3)
            self.wait_for(self.start(), "completed")
            self.assertEqual(len(model.call_args.args[3]), 1)

    def test_context_budget_trims_prior_exchanges_before_the_active_tool_cycle(self):
        conversation = str(uuid.uuid4())
        call = {"name": "read_file", "arguments": {"path": "sample.txt"}}
        with patch("tasks.request_turn", side_effect=[self.turn(), self.turn([call]), self.turn()]) as model:
            self.wait_for(self.start(conversation=conversation), "completed")
            with patch("tasks.CONTEXT_CHARS", 580):
                self.wait_for(self.start(conversation=conversation), "completed")
        messages = model.call_args.args[3]
        self.assertEqual([message["role"] for message in messages], ["user", "assistant", "tool"])
        self.assertIn("before", messages[-1]["content"])

    def test_retrieval_fits_whole_unique_excerpts_into_budget(self):
        from context import MAX_EXCERPT_CHARS, get_relevant_chunks

        first = "# [sample.txt lines 1-1]\nfirst match"
        duplicate = "# [sample.txt lines 2-2]\nfirst match"
        oversized = "# [sample.txt lines 3-3]\nmatch " + "x" * MAX_EXCERPT_CHARS
        last = "# [sample.txt lines 4-4]\nlast match"
        documents = [first, duplicate, oversized, last]
        metadata = {"folder": str(self.root), "file": str(self.file)}
        index = MagicMock()
        index.count.return_value = len(documents)
        index.query.return_value = {
            "documents": [documents],
            "distances": [[0.1, 0.2, 0.3, 0.4]],
            "metadatas": [[metadata] * len(documents)],
        }

        with patch("context._get_project_col", return_value=index), patch("context.indexable", return_value=True):
            excerpts = get_relevant_chunks([str(self.root)], "match", top_k=2)

        self.assertEqual(excerpts, first + "\n\n" + last)

    def test_reindex_keeps_previous_entries_on_failure_and_removes_deleted_files(self):
        from context import sync_all_goals

        index = MagicMock()
        index.get.side_effect = lambda **options: (
            {"ids": ["previous"], "metadatas": [{"folder": str(self.root), "file": str(self.file)}]}
            if options.get("include") else {"ids": ["previous"]}
        )
        with patch("context.INDEX_CACHE_FILE", self.root / "cache.json"), patch(
            "context._get_project_col", return_value=index
        ), patch("context.ignored_paths", return_value={"cache.json"}):
            index.upsert.side_effect = RuntimeError("Embedding unavailable")
            self.assertFalse(sync_all_goals({str(self.root): "original"}))
            index.delete.assert_not_called()
            index.upsert.side_effect = None
            self.assertTrue(sync_all_goals({str(self.root): "updated"}))
            self.assertEqual(index.upsert.call_args.kwargs["metadatas"][0]["goal"], "updated")
            self.assertIn("sample.txt lines 1-1", index.upsert.call_args.kwargs["documents"][0])
            self.file.unlink()
            self.assertTrue(sync_all_goals({str(self.root): "updated"}))
            index.delete.assert_called_with(ids=["previous"])

    def test_undo_restores_edits_and_deletions_and_removes_new_files(self):
        removed = self.root / "removed.txt"
        removed.write_bytes(b"restore me\r\n")
        edit = {"name": "edit_file", "arguments": {"path": "sample.txt",
                "revision": digest(b"before\r\n"), "old_text": "before", "new_text": "after"}}
        create = {"name": "edit_file", "arguments": {"path": "created.txt",
                  "revision": "new", "old_text": "", "new_text": "new file"}}
        delete = {"name": "delete_file", "arguments": {"path": "removed.txt",
                  "revision": digest(b"restore me\r\n")}}
        with patch("tasks.request_turn", side_effect=[self.turn([edit, create, delete]), self.turn()]):
            url = self.start()
            action = self.wait_for(url, "waiting")["approval"]["id"]
            self.client.post(url + "/decision", json={"approved": True, "action": action})
            self.assertTrue(self.wait_for(url, "completed")["undo_available"])
        self.assertFalse(removed.exists())
        self.client = create_app(self.root / "tasks.sqlite3").test_client()
        response = self.client.post(url + "/undo", json={})
        self.assertEqual(set(response.get_json()["restored"]), {"sample.txt", "created.txt", "removed.txt"})
        self.assertEqual(self.file.read_bytes(), b"before\r\n")
        self.assertEqual(removed.read_bytes(), b"restore me\r\n")
        self.assertFalse((self.root / "created.txt").exists())
        self.assertFalse(self.client.get(url).get_json()["undo_available"])

    def test_undo_refuses_to_overwrite_a_later_edit(self):
        create = {"name": "edit_file", "arguments": {"path": "created.txt",
                  "revision": "new", "old_text": "", "new_text": "new file"}}
        edit = {"name": "edit_file", "arguments": {"path": "sample.txt",
                "revision": digest(b"before\r\n"), "old_text": "before", "new_text": "after"}}
        with patch("tasks.request_turn", side_effect=[self.turn([create, edit]), self.turn()]):
            url = self.start()
            self.wait_for(url, "completed")
        self.file.write_bytes(b"later user edit\r\n")
        response = self.client.post(url + "/undo", json={})
        self.assertEqual(response.status_code, 400)
        self.assertIn("sample.txt", response.get_json()["error"])
        self.assertEqual(self.file.read_bytes(), b"later user edit\r\n")
        self.assertEqual((self.root / "created.txt").read_text(), "new file")


if __name__ == "__main__":
    unittest.main()
