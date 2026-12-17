import io
import json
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
from test_support import mock_environment, web_client
from task_tools import digest
from tasks import Tasks


class VoicesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.file = self.root / "sample.txt"
        self.file.write_bytes(b"before\r\n")
        self.client = web_client(create_app(self.root / "tasks.sqlite3"))

    def start(self, mode="edit", conversation=None, provider="ollama", task=None, *,
              prompt="Change sample.txt", flex=None):
        task = task or str(uuid.uuid4())
        payload = {"id": task, "conversation": conversation or str(uuid.uuid4()),
                   "model": "model", "provider": provider, "mode": mode,
                   "project": str(self.root), "prompt": prompt}
        if flex is not None:
            payload["flex"] = flex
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

    def read_sample(self):
        return {"name": "read_file", "arguments": {"path": "sample.txt"}}

    def test_edit_and_diff(self):
        edit = {"name": "edit_file", "arguments": {"path": "sample.txt",
                "revision": digest(b"before\r\n"), "old_text": "before", "new_text": "after"}}
        with patch("tasks.request_turn", side_effect=[self.turn([self.read_sample(), edit]), self.turn()]):
            url = self.start()
            self.assertEqual(self.wait_for(url, "completed")["changed"], ["sample.txt"])
        self.assertEqual(self.file.read_bytes(), b"after\r\n")
        self.assertIn("+after", self.client.get(url + "/events").get_data(as_text=True))

    def test_verification_uses_approval_and_returns_failure_before_completion(self):
        settings = self.root / ".voices"
        settings.mkdir()
        command = "python -m unittest"
        (settings / "verify.txt").write_text(command, encoding="utf-8")
        edits = [{"name": "edit_file", "args": {"path": "sample.txt", "old_text": before, "new_text": after}}
                 for before, after in (("before", "first"), ("first", "fixed"))]
        responses = iter([self.turn([self.read_sample(), edits[0]]), self.turn(),
                          self.turn([edits[1]]), self.turn(), self.turn()])
        messages_seen = []

        def model(_provider, _model, _system, messages, *_args, **_kwargs):
            messages_seen.append(list(messages))
            return next(responses)

        outcomes = [{"exit_code": 1, "stderr": "expected fixed"}, {"exit_code": 0, "stdout": "ok"}]
        with patch("tasks.request_turn", side_effect=model), patch("command_runners.CommandRunners.run",
                                                                 side_effect=outcomes) as run:
            url = self.start()
            first = self.wait_for(url, "waiting")["approval"]
            self.assertTrue(first["verification"])
            run.assert_not_called()
            response = self.client.post(url + "/decision", json={
                "approved": True, "action": first["id"], "remember": "task",
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.wait_for(url, "completed")["changed"], ["sample.txt"])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[4], command)
        self.assertIn("expected fixed", json.dumps(messages_seen[2]))
        self.assertEqual(self.file.read_bytes(), b"fixed\r\n")

    def test_declined_verification_interrupts_instead_of_completing(self):
        settings = self.root / ".voices"
        settings.mkdir()
        (settings / "verify.txt").write_text("python -m unittest", encoding="utf-8")
        edit = {"name": "edit_file", "args": {"path": "sample.txt", "old_text": "before", "new_text": "after"}}
        with patch("tasks.request_turn", side_effect=[self.turn([self.read_sample(), edit]), self.turn(), self.turn()]):
            url = self.start()
            action = self.wait_for(url, "waiting")["approval"]
            self.client.post(url + "/decision", json={"approved": False, "action": action["id"]})
            self.wait_for(url, "interrupted")
        self.assertIn("project check did not pass", self.client.get(url + "/events").get_data(as_text=True))

    def test_repaired_command_arguments_are_visible_to_approval(self):
        bad = {"name": "run_command", "arguments": '{"command": }'}
        fixed = {"name": "run_command", "arguments": '{"command": "echo example"}'}
        with patch("tasks.request_turn", side_effect=[self.turn([bad]), self.turn([fixed]), self.turn()]):
            url = self.start()
            approval = self.wait_for(url, "waiting")["approval"]
            self.assertEqual(approval["call"]["args"], {"command": "echo example"})
            reply = self.client.post(url + "/decision", json={
                "approved": True, "action": approval["id"], "remember": "task",
            })
            self.assertEqual(reply.status_code, 200)
            self.wait_for(url, "completed")
        self.assertIn("Malformed JSON", self.client.get(url + "/events").get_data(as_text=True))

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
        with patch("tasks.request_turn", side_effect=[self.turn([self.read_sample(), edit]), self.turn()]):
            url = self.start()
            self.assertEqual(self.wait_for(url, "completed")["changed"], [])
        self.assertEqual(self.file.read_bytes(), b"before\r\n")
        self.assertIn("file changed since", self.client.get(url + "/events").get_data(as_text=True))

    def test_local_startup_without_gemini_key(self):
        with mock_environment({"GEMINI_API_KEY": ""}):
            with self.client.get("/") as response:
                self.assertEqual(response.status_code, 200)
            with patch("server.project_options", return_value={}), patch("providers._local_models", return_value=[]):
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
        with mock_environment({"GEMINI_API_KEY": "test-key"}), patch(
            "google.genai.Client", return_value=transport
        ):
            turn = request_turn("gemini", "fake", "system", messages, [], MagicMock(), MagicMock(), 1024)
            messages.append(turn.message)
            messages.extend(tool_messages("gemini", turn.calls, [{"text": "before"}]))
            request_turn("gemini", "fake", "system", messages, [], MagicMock(), MagicMock(), 1024)
        contents = transport.models.generate_content_stream.call_args.kwargs["contents"]
        self.assertEqual(contents[1].parts[0].thought_signature, signature)
        self.assertEqual(contents[2].parts[0].function_response.id, "read-1")

    def test_gemini_flex_retries_and_preserves_history_when_toggled(self):
        from google.genai import errors, types

        def response(text, *extra_parts, finish_reason="STOP"):
            return types.GenerateContentResponse(candidates=[types.Candidate(
                finish_reason=finish_reason, content=types.Content(
                    role="model", parts=[types.Part(text=text), *extra_parts],
                ),
            )])

        def interrupted_stream():
            call = types.Part(
                function_call=types.FunctionCall(name="read_file", args={"path": "sample.txt"}),
            )
            yield response("Discard this partial response", call, finish_reason=None)
            raise errors.ServerError(503, {"error": {"message": "Capacity"}})

        clock = MagicMock(wraps=time)
        clock.monotonic.side_effect = time.monotonic

        def delayed_stream():
            # The first Flex chunk arrives after the normal 600-second task budget.
            clock.monotonic.side_effect = lambda: time.monotonic() + 750
            yield response("Flex reply")

        transport = MagicMock()
        transport.__enter__.return_value = transport
        generate = transport.models.generate_content_stream
        generate.side_effect = [
            iter([response("Standard reply")]),
            errors.ClientError(429, {"error": {"message": "Rate limit"}}),
            interrupted_stream(),
            delayed_stream(),
            iter([response("Last reply")]),
        ]
        conversation = str(uuid.uuid4())
        with mock_environment({"GEMINI_API_KEY": "test-key"}), patch(
            "server.model_catalog", return_value={"gemini": ["model"]}
        ), patch(
            "providers._gemini_model_limits", return_value=(None, None, None)
        ), patch("google.genai.Client", return_value=transport) as client, patch(
            "providers._wait_for_flex_retry"
        ) as wait, patch("providers.random.uniform", return_value=2), patch(
            "tasks.time", clock
        ), patch("tasks.execute") as execute:
            for prompt, flex in [("First", None), ("Second", True), ("Third", False)]:
                url = self.start(conversation=conversation, provider="gemini", prompt=prompt, flex=flex)
                self.assertEqual(self.wait_for(url, "completed")["flex"], bool(flex))
                if flex:
                    events = self.client.get(url + "/events").get_data(as_text=True)
                    self.assertIn("Waiting in Gemini Flex queue (attempt 1/5)", events)
                    self.assertIn("HTTP 429", events)
                    self.assertIn("HTTP 503", events)
                    self.assertEqual(events.count("Flex reply"), 1)
                    self.assertNotIn("Discard this partial response", events)
            execute.assert_not_called()

        def prior_reply(text):
            return (f"Previous model response (unverified):\n{text}\n\n"
                    "Recorded task handoff (reference only):\n"
                    "No Git review record. Verify current files before relying on the recorded changes.")

        standard_reply = prior_reply("Standard reply")
        flex_reply = prior_reply("Flex reply")
        self.assertEqual([entry.args[0] for entry in wait.call_args_list], [7, 12])
        self.assertEqual([entry.kwargs["http_options"].timeout for entry in client.call_args_list],
                         [90_000, 900_000, 90_000])
        requests = [entry.kwargs for entry in generate.call_args_list]
        for index in (0, 4):
            fields = requests[index]["config"].model_dump(exclude_none=True)
            self.assertNotIn("service_tier", fields)
            self.assertNotIn("http_options", fields)
        for request in requests[1:4]:
            self.assertEqual(request["config"].service_tier, "flex")
            self.assertEqual(request["config"].http_options.timeout, 900_000)
            self.assertEqual([item.parts[0].text for item in request["contents"]],
                             ["First", standard_reply, "Second"])
        self.assertEqual([item.parts[0].text for item in requests[-1]["contents"]],
                         ["First", standard_reply, "Second", flex_reply, "Third"])

    def test_exhausted_flex_turn_is_excluded_from_history(self):
        from google.genai import errors, types

        transport = MagicMock()
        transport.__enter__.return_value = transport
        generate = transport.models.generate_content_stream
        generate.side_effect = [
            *[errors.ServerError(503, {"error": {"message": "Capacity"}}) for _ in range(5)],
            iter([types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
                role="model", parts=[types.Part(text="Done")],
            ))])]),
        ]
        conversation = str(uuid.uuid4())
        with mock_environment({"GEMINI_API_KEY": "test-key"}), patch(
            "server.model_catalog", return_value={"gemini": ["model"]}
        ), patch("google.genai.Client", return_value=transport), patch("providers._wait_for_flex_retry"):
            url = self.start(conversation=conversation, provider="gemini", prompt="Failed", flex=True)
            events = self.client.get(url + "/events").get_data(as_text=True)
            self.assertIn("Gemini Flex is unavailable after 5 attempts", events)
            self.assertEqual(self.client.get(url).get_json()["status"], "failed")
            self.assertEqual(generate.call_count, 5)
            url = self.start(conversation=conversation, provider="gemini", prompt="Follow-up")
            self.wait_for(url, "completed")
        self.assertEqual([item.parts[0].text for item in generate.call_args.kwargs["contents"]], ["Follow-up"])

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
                                "decision": True, "started": True, "auto": {"reason": "rule: echo example (project)"}}]
            store._save(db, task, data)
            store._status(db, task, "running")
        restarted = web_client(create_app(database))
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
        with patch("tasks.request_turn", side_effect=[self.turn(), self.turn([call]), self.turn()]) as model, patch(
            "server.build_system_prompt", return_value="system"
        ):
            self.wait_for(self.start(conversation=conversation, prompt="prior " * 200), "completed")
            with mock_environment({"VOICES_MAX_CONTEXT_CHARS": "800"}):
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

    def test_image_upload_streams_an_ollama_iterator(self):
        def chunks():
            yield {"message": {"content": "First "}}
            yield {"message": {"content": "second"}}

        with patch("vision.text_reader.ollama.Client") as client:
            client.return_value.chat.return_value = chunks()
            with self.client.post("/upload_image", data={"file": (io.BytesIO(b"image"), "test.png")}) as response:
                self.assertEqual(response.get_data(as_text=True), "First second")
            message, = client.return_value.chat.call_args.kwargs["messages"]
            self.assertEqual(message["images"], [b"image"])

    def test_event_stream_drains_a_burst_at_completion_and_honors_reconnect(self):
        store = Tasks(self.root / "tasks.sqlite3")
        task = str(uuid.uuid4())
        with patch.object(store, "_launch"):
            store.create(task, task, {"project": "", "provider": "ollama", "model": "fixture",
                                      "mode": "read", "prompt": "fixture"})
        url = f"/api/tasks/{task}/events"
        with self.client.get(url) as response:
            with store.transaction() as db:
                store._status(db, task, "running")
                for i in range(405):
                    store._event(db, task, "text", {"text": str(i)})
                store._status(db, task, "completed")
            stream = response.get_data(as_text=True)
        ids = [int(line[4:]) for line in stream.splitlines() if line.startswith("id: ")]
        self.assertEqual(len(ids), 408)
        self.assertEqual(ids, sorted(set(ids)))
        self.assertTrue(stream.endswith("event: end\ndata: {}\n\n"))
        tail = self.client.get(url, headers={"Last-Event-ID": str(ids[-3])}).get_data(as_text=True)
        self.assertEqual([int(line[4:]) for line in tail.splitlines() if line.startswith("id: ")], ids[-2:])

    def test_reindex_keeps_previous_entries_on_failure_and_removes_deleted_files(self):
        from context import sync_all_goals

        index = MagicMock()
        index.get.side_effect = lambda **options: (
            {"ids": ["previous"], "metadatas": [{"folder": str(self.root), "file": str(self.file)}]}
            if options.get("include") else {"ids": ["previous"]}
        )
        with patch("context.INDEX_CACHE_FILE", self.root / "cache.json"), patch(
            "context._get_project_col", return_value=index
        ):
            index.upsert.side_effect = RuntimeError("Embedding unavailable")
            self.assertFalse(sync_all_goals({str(self.root): "original"}))
            index.delete.assert_not_called()
            index.upsert.side_effect = None
            with patch("context.chunk_non_python_file", side_effect=PermissionError):
                self.assertFalse(sync_all_goals({str(self.root): "updated"}))
            index.delete.assert_not_called()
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
        with patch("tasks.request_turn", side_effect=[self.turn([self.read_sample(), edit, create, delete]), self.turn()]):
            url = self.start()
            action = self.wait_for(url, "waiting")["approval"]["id"]
            self.client.post(url + "/decision", json={"approved": True, "action": action})
            self.assertTrue(self.wait_for(url, "completed")["undo_available"])
        self.assertFalse(removed.exists())
        self.client = web_client(create_app(self.root / "tasks.sqlite3"))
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
        with patch("tasks.request_turn", side_effect=[self.turn([self.read_sample(), create, edit]), self.turn()]):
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
