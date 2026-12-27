import json
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from providers import ModelTurn
from server import create_app
from test_support import mock_environment, web_client
from voices_cli import main as cli_main, run_headless
from worktrees import Worktrees


def answer():
    return ModelTurn({"role": "assistant", "content": "Done."}, [])


def tool(name, **args):
    step = {"name": name, "arguments": args}
    return ModelTurn({"role": "assistant", "tool_calls": [{"function": step}]}, [step])


@unittest.skipUnless(shutil.which("git"), "Git unavailable")
class WorktreeTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.origin = self.root / "repo"
        self.project = self.origin / "src"
        self.project.mkdir(parents=True)
        self.source = self.project / "file.txt"
        self.source.write_bytes(b"base change point\n")
        (self.origin / ".gitignore").write_bytes(b".env\n")
        (self.project / "AGENTS.md").write_bytes(b"SIGNED-FIXTURE-INSTRUCTIONS\n")
        self.git("init")
        self.git("config", "core.autocrlf", "false")
        self.git("add", ".")
        self.commit("fixture")
        self.db = self.root / "private" / "tasks.sqlite3"
        self.start_app()

    def start_app(self):
        self.app = create_app(self.db, permissions=self.db.parent / "permissions.json")
        self.client = web_client(self.app)

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.origin), *args], check=check, capture_output=True,
                              timeout=15).stdout

    def commit(self, subject):
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", subject)

    def state(self):
        return (self.source.read_bytes(), self.git("rev-parse", "HEAD"), self.git("ls-files", "--stage"),
                (self.origin / ".git" / "index").read_bytes())

    def start(self, mode="edit"):
        task = str(uuid4())
        with patch("server.project_options", return_value={str(self.project): "fixture"}):
            response = self.client.post("/api/tasks", json={
                "id": task, "conversation": task, "project": str(self.project), "mode": mode,
                "provider": "ollama", "model": "fixture", "prompt": "RAW-USER-PROMPT-CANARY", "use_context": True,
            })
        self.assertEqual(response.status_code, 202, response.json)
        return task

    def wait_for(self, task, expected):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            state = self.client.get(f"/api/tasks/{task}").json
            if state["status"] == expected:
                return state
            if state["status"] in {"completed", "failed", "cancelled", "interrupted"} and expected != "interrupted":
                break
            time.sleep(0.04)
        stream = self.client.get(f"/api/tasks/{task}/events").get_data(as_text=True)
        errors = [line for line in stream.splitlines() if '"kind": "error"' in line]
        self.fail(f"Expected {expected}, got {state['status']}: {errors}")

    def edit(self, text="task edit"):
        with patch("tasks.request_turn", side_effect=[
            tool("read_file", path="file.txt"), tool("write_file", path="file.txt", content=text + "\n"), answer(),
        ]):
            task = self.start()
            self.wait_for(task, "completed")
        return task

    def view(self, task, page=0):
        result = self.client.get(f"/api/tasks/{task}/review?page={page}")
        self.assertEqual(result.status_code, 200, result.json)
        return result.json

    def review(self, task, action, view, *, confirm=False, client=None):
        return (client or self.client).post(f"/api/tasks/{task}/review", json={
            "action": action, "tip": view["tip"], "head": view["origin_head"], "confirmed": confirm,
        })

    def test_safe_check_defaults_and_headless_opt_in(self):
        command = tool("run_command", command="python -m unittest")
        with patch("tasks.request_turn", side_effect=[command, answer()]):
            task = self.start()
            self.wait_for(task, "completed")
            self.assertIn("built-in: safe worktree check", self.client.get(
                f"/api/tasks/{task}/events").get_data(as_text=True))
        for enabled in (False, True):
            data = dict(project=str(self.project), mode="edit", provider="ollama", model="fixture", prompt="Test")
            with patch("tasks.request_turn", side_effect=[command, answer()]):
                run = run_headless(data, worktree_auto=enabled, state_parent=self.root / "cli")
            self.assertEqual(any(e["kind"] == "approval" for e in run["events"]), not enabled)
            self.assertEqual("safe worktree check" in str(run["events"]), enabled)

    def test_dirty_nested_origin_and_shell_output_are_isolated(self):
        (self.project / "AGENTS.md").write_bytes(b"UNCOMMITTED-INSTRUCTIONS\n")
        self.source.write_bytes(b"dirty origin\n")
        before = self.state()
        with patch("context.get_relevant_chunks", side_effect=AssertionError("Do not query the origin")), patch(
            "tasks.request_turn", side_effect=[tool("read_file", path="file.txt"),
                tool("run_command", command="echo fixture > shell.txt"), answer()],
        ) as model:
            task = self.start()
            waiting = self.wait_for(task, "waiting")
            approval = waiting["approval"]
            workdir = Path(approval["directory"])
            self.assertEqual(workdir.parent.parent, self.db.parent / "worktrees")
            self.assertEqual(workdir.name, "src")
            self.assertIn("SIGNED-FIXTURE-INSTRUCTIONS", model.call_args.args[2])
            self.assertNotIn("UNCOMMITTED-INSTRUCTIONS", model.call_args.args[2])
            response = self.client.post(f"/api/tasks/{task}/decision",
                                        json={"approved": True, "action": approval["id"]})
            self.assertEqual(response.status_code, 200)
            result = self.wait_for(task, "completed")
        self.assertEqual(result["changed"], ["shell.txt"])
        self.assertFalse(result["undo_available"])
        view = self.view(task)
        self.assertEqual(view["files"], ["src/shell.txt"])
        self.assertIn("fixture", view["patch"])
        self.assertNotIn("RAW-USER-PROMPT-CANARY", self.git("show", "-s", "--format=%s", view["tip"]).decode())
        self.assertEqual(self.review(task, "apply", view).status_code, 400)
        self.assertEqual(self.state(), before)
        self.assertFalse((self.project / "shell.txt").exists())

    def test_apply_pins_origin_and_serializes_two_tasks(self):
        first, second = self.edit("first task"), self.edit("second task")
        before = self.state()
        view, second_view = self.view(first), self.view(second)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.review(first, "apply", view, client=web_client(self.app)), range(2)))
        self.assertEqual([result.status_code for result in results], [200, 200], [r.json for r in results])
        after = self.state()
        self.assertEqual(after[0], b"first task\n")
        self.assertEqual(after[1], before[1])
        self.assertNotEqual(after[2], before[2])
        self.assertEqual(self.review(second, "apply", second_view).status_code, 400)
        self.assertEqual(self.state(), after)
        self.assertEqual(self.review(second, "discard", second_view).status_code, 400)
        self.assertEqual(self.review(second, "discard", second_view, confirm=True).json["state"], "discarded")
        self.assertEqual(self.git("branch", "--list", second_view["branch"]), b"")
        self.assertEqual(self.state(), after)

    def test_moved_origin_requires_new_review_and_conflict_is_side_effect_free(self):
        task = self.edit()
        old = self.view(task)
        self.source.write_bytes(b"overlapping origin edit\n")
        self.git("add", ".")
        self.commit("conflicting change")
        before = self.state()
        stale = self.review(task, "apply", old)
        self.assertEqual(stale.status_code, 400)
        self.assertIn("HEAD changed", stale.json["error"])
        self.assertEqual(self.state(), before)
        newer = self.view(task)
        self.assertNotEqual(newer["origin_head"], old["origin_head"])
        self.assertEqual(self.review(task, "apply", newer).status_code, 400)
        self.assertEqual(self.state(), before)

    def test_apply_rolls_back_after_git_writes_and_reports_failure(self):
        task = self.edit()
        view, before = self.view(task), self.state()
        original = Worktrees.apply_patch

        def fail_after_write(instance, origin, data, **options):
            original(instance, origin, data, **options)
            if not options:
                raise PermissionError("fixture write error")

        with patch.object(Worktrees, "apply_patch", fail_after_write):
            result = self.review(task, "apply", view)
        self.assertEqual(result.status_code, 400, result.json)
        self.assertIn("restored", result.json["error"])
        self.assertEqual(self.state(), before)
        self.assertEqual(self.view(task)["state"], "ready")
        applied = self.review(task, "apply", view)
        self.assertEqual(applied.status_code, 200, applied.json)

    def test_protected_and_outside_subtree_shell_changes_block_application(self):
        for command, message in (("echo CANARY > ../.env", "Protected"),
                                 ("echo CANARY > ../outside.txt", "outside")):
            with self.subTest(command=command):
                before = self.state()
                with patch("tasks.request_turn", side_effect=[tool("run_command", command=command), answer()]):
                    task = self.start()
                    approval = self.wait_for(task, "waiting")["approval"]
                    self.client.post(f"/api/tasks/{task}/decision", json={"action": approval["id"], "approved": True})
                    self.wait_for(task, "completed")
                view = self.view(task)
                self.assertEqual(view["state"], "blocked")
                self.assertIn(message, view["message"])
                self.assertNotIn("CANARY", json.dumps(view))
                self.assertEqual(self.review(task, "apply", view).status_code, 400)
                self.assertEqual(self.state(), before)
                self.assertFalse((self.origin / Path(command.split()[-1]).name).exists())

    def test_restart_continue_and_checkpoint_after_git_commit_before_sqlite_update(self):
        with patch("tasks.request_turn", side_effect=[tool("run_command", command="echo resumed > resumed.txt")]):
            task = self.start()
            approval = self.wait_for(task, "waiting")["approval"]
        self.client.post(f"/api/tasks/{task}/cancel", json={})
        self.start_app()
        with patch("tasks.request_turn", return_value=answer()):
            self.assertEqual(self.client.post(f"/api/tasks/{task}/resume", json={}).status_code, 200)
            self.assertEqual(self.wait_for(task, "waiting")["approval"]["id"], approval["id"])
            self.client.post(f"/api/tasks/{task}/decision", json={"action": approval["id"], "approved": True})
            self.wait_for(task, "completed")
        view = self.view(task)
        self.assertIn("src/resumed.txt", view["files"])
        with closing(sqlite3.connect(self.db)) as db, db:
            review = json.loads(db.execute("SELECT data FROM task_reviews WHERE task=?", (task,)).fetchone()[0])
            review.update(state="open", tip=None)
            db.execute("UPDATE task_reviews SET data=? WHERE task=?", (json.dumps(review), task))
            db.execute("UPDATE tasks SET status='running' WHERE id=?", (task,))
        self.start_app()
        self.wait_for(task, "interrupted")
        with patch("tasks.request_turn", side_effect=AssertionError("Do not replay a completed model turn")):
            self.client.post(f"/api/tasks/{task}/resume", json={})
            self.wait_for(task, "completed")
        self.assertEqual(self.view(task)["tip"], view["tip"])

    def test_cleanup_preview_excludes_kept_and_resumable_work(self):
        first, second = self.edit("keep"), self.edit("delete")
        self.assertEqual(self.review(first, "keep", self.view(first)).json["state"], "kept")
        with closing(sqlite3.connect(self.db)) as db, db:
            for task in (first, second):
                row = db.execute("SELECT data FROM task_reviews WHERE task=?", (task,)).fetchone()
                review = json.loads(row[0])
                review["updated"] = time.time() - 3 * 86400
                db.execute("UPDATE task_reviews SET data=? WHERE task=?", (json.dumps(review), task))
        candidates = self.client.get("/api/worktree-cleanup?days=2").json["candidates"]
        self.assertEqual([candidate["task"] for candidate in candidates], [second])
        self.assertEqual(self.client.post("/api/worktree-cleanup", json={"days": 2, "candidates": candidates})
                         .status_code, 400)
        result = self.client.post("/api/worktree-cleanup", json={"days": 2, "candidates": candidates, "confirmed": True})
        self.assertEqual(result.json, {"errors": [], "removed": [second]})
        self.assertEqual(self.view(first)["state"], "kept")
        self.assertEqual(self.view(second)["state"], "discarded")

    def test_harness_git_writes_disable_hooks_and_configured_filters(self):
        (self.origin / ".gitattributes").write_bytes(b"src/file.txt filter=fixture\n")
        self.git("add", ".gitattributes")
        self.commit("attributes")
        for name in ("post-checkout", "pre-commit", "post-commit"):
            hook = self.origin / ".git" / "hooks" / name
            hook.write_bytes(b"#!/bin/sh\necho HOOK > hook-canary.txt\nexit 1\n")
            hook.chmod(0o755)
        self.git("config", "filter.fixture.clean", "false")
        self.git("config", "filter.fixture.smudge", "false")
        self.git("config", "filter.fixture.required", "true")
        task = self.edit()
        view = self.view(task)
        self.assertEqual(view["state"], "ready")
        self.assertEqual(view["files"], ["src/file.txt"])
        self.assertFalse((self.origin / "hook-canary.txt").exists())
        self.assertEqual(self.review(task, "apply", view).status_code, 200)

    def test_unborn_repository_is_rejected_without_creating_a_task(self):
        uncommitted = self.root / "uncommitted"
        uncommitted.mkdir()
        subprocess.run(["git", "-C", str(uncommitted), "init"], check=True, capture_output=True, timeout=15)
        task = str(uuid4())
        with patch("server.project_options", return_value={str(uncommitted): "uncommitted"}):
            result = self.client.post("/api/tasks", json={"id": task, "conversation": task, "mode": "edit",
                "project": str(uncommitted), "provider": "ollama", "model": "fixture", "prompt": "Edit."})
        self.assertEqual(result.status_code, 400)
        self.assertIn("first commit", result.json["error"])
        self.assertEqual(self.client.get(f"/api/tasks/{task}").status_code, 404)

    def test_headless_git_review_persists_in_its_private_store(self):
        before = self.state()
        state = self.root / "headless"
        data = {"project": str(self.project), "mode": "edit", "provider": "ollama",
                "model": "fixture", "prompt": "Edit the fixture."}
        with patch("voices_cli.HEADLESS_STATE", state), patch("tasks.request_turn", side_effect=[
            tool("read_file", path="file.txt"), tool("write_file", path="file.txt", content="CLI edit\n"), answer(),
        ]):
            outcome = run_headless(data)
        self.assertEqual(self.state(), before)
        self.assertEqual(outcome["review"]["state"], "ready",
                         [event["data"] for event in outcome["events"] if event["kind"] == "error"])
        output = StringIO()
        with patch("voices_cli.HEADLESS_STATE", state), redirect_stdout(output):
            code = cli_main(["review", outcome["task"], "view"])
        self.assertEqual(code, 0, output.getvalue())
        self.assertIn("+CLI edit", json.loads(output.getvalue())["patch"])
        self.assertTrue((state / outcome["task"] / "tasks.sqlite3").is_file())

    def test_fresh_review_can_apply_after_unrelated_origin_commit(self):
        task = self.edit()
        old = self.view(task)
        (self.origin / "separate.txt").write_text("unrelated\n", encoding="utf-8")
        self.git("add", "separate.txt")
        self.commit("unrelated change")
        before = self.state()
        self.assertEqual(self.review(task, "apply", old).status_code, 400)
        self.assertEqual(self.state(), before)
        review = self.view(task)
        self.assertEqual(review["tip"], old["tip"])
        self.assertEqual(self.review(task, "apply", review).status_code, 200)
        self.assertEqual(self.source.read_bytes(), b"task edit\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), before[1])
        self.assertEqual(self.git("diff", "--cached", "--name-only").strip(), b"src/file.txt")

    def test_paged_patch_reports_all_changes(self):
        with mock_environment({"VOICES_OLLAMA_NUM_CTX": "65536", "VOICES_CONTEXT_TOKENS": "65536",
                               "VOICES_MAX_CONTEXT_CHARS": ""}):
            task = self.edit("p" * 25_000)
        first, second = self.view(task), self.view(task, 1)
        self.assertEqual(first["next_page"], 1)
        self.assertEqual(second["tip"], first["tip"])
        self.assertIsNone(second["next_page"])
        self.assertIn("+" + "p" * 25_000, first["patch"] + second["patch"])
        self.assertFalse(first["truncated"])
