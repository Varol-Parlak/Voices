import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from command_policy import Permissions, evaluate, runner_rule, suggest_rule
from command_runners import CommandRunners, settings, workspace


class RunnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.config = settings({"kind": "docker", "image": "sha256:" + "a" * 64})

    def test_exact_compound_rule_and_deny_precedence(self):
        command = "pytest tests && pytest more"
        rule = runner_rule(command, self.config)
        self.assertEqual(evaluate("run_command", command, grants=[rule], runner=self.config)[0], "allow")
        self.assertEqual(evaluate("run_command", command + " --quiet", grants=[rule], runner=self.config)[0], "ask")
        denial = suggest_rule("pytest more", windows=False)
        self.assertEqual(evaluate("run_command", command, {"deny": [denial]}, [rule], runner=self.config)[0], "deny")
        self.assertIsNone(runner_rule("pytest tests | pytest more", self.config))
        self.assertIsNone(runner_rule("pytest tests && python -m arbitrary", {**self.config, "network": True}))
        self.assertEqual(evaluate("run_command", command, grants=[rule], runner={"kind": "local"})[0], "ask")

    def test_setting_changes_do_not_revive_old_approvals(self):
        permissions = Permissions(self.root / "permissions.json")
        isolated = permissions.set_runner(self.root, self.config)
        rule = runner_rule("pytest tests", isolated)
        permissions.add(self.root, rule)
        permissions.set_runner(self.root, {"kind": "local"})
        changed = permissions.set_runner(self.root, self.config)
        self.assertNotEqual(isolated, changed)
        self.assertEqual(evaluate("run_command", "pytest tests", permissions.rules(self.root), runner=changed)[0], "ask")

    def test_mount_scope_and_cancellation_cleanup(self):
        checkout = self.root / "worktree"
        checkout.mkdir()
        (checkout / ".git").write_text("gitdir: private", encoding="utf-8")
        (checkout / "app.py").write_text("print(1)", encoding="utf-8")
        self.assertTrue(workspace(checkout, checkout, lambda: None))
        (checkout / ".env").touch()
        with self.assertRaisesRegex(ValueError, "protected"):
            workspace(checkout, checkout, lambda: None)
        (checkout / ".env").unlink()

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE command_containers (name TEXT PRIMARY KEY)")
        invocations = []
        owned_name = None

        @contextmanager
        def transaction(write=True):
            with db:
                yield db

        def control(argv, checkpoint):
            nonlocal owned_name
            invocations.append(argv)
            if argv[0] == "create":
                owned_name = argv[2]
            if argv[0] == "ps":
                return 0, owned_name
            return 0, ""

        def attach(name, *_):
            self.assertEqual(name, owned_name)
            raise InterruptedError("cancelled")

        runners = CommandRunners(self.root / "tasks.db", transaction, control=control, attach=attach)
        with self.assertRaises(InterruptedError):
            runners.run(checkout, checkout, self.config, "abc", "pytest tests", None, lambda: None, 100)
        create = invocations[0]
        self.assertIn("none", create)
        self.assertIn("never", create)
        self.assertIn("--read-only", create)
        self.assertTrue(any("target=/workspace/.git" in value and value.endswith(",readonly") for value in create))
        self.assertEqual(invocations[-1], ["rm", "--force", "--volumes", owned_name])
        self.assertEqual(db.execute("SELECT name FROM command_containers").fetchall(), [])
