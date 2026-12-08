import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from local_open import open_local, resolve_target, vscode_executable
from server import create_app


class LocalOpenTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.parent = Path(directory).resolve()
        self.root = self.parent / "project"
        self.root.mkdir()
        self.file = self.root / "file with spaces.py"
        self.file.touch()
        self.outside = self.parent / "outside.py"
        self.outside.touch()

    def web_client(self, app):
        client = app.test_client()
        page = client.get("/").get_data(as_text=True)
        client.environ_base["HTTP_X_VOICES_TOKEN"] = page.split('name="voices-token" content="')[1].split('"')[0]
        return client

    def test_path_validation(self):
        self.assertEqual(resolve_target(self.root, "."), self.root)
        self.assertEqual(resolve_target(self.root, self.file.name), self.file)
        self.assertEqual(resolve_target(self.root, str(self.file)), self.file)
        (self.root / ".env").touch()
        for target in (str(self.outside), "../outside.py", "nested/../file with spaces.py", "missing.txt", ".env",
                       "file with spaces.py:stream"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                resolve_target(self.root, target)

    def test_escaping_symlink_is_rejected(self):
        link = self.root / "linked.py"
        try:
            link.symlink_to(self.outside)
        except OSError:
            self.skipTest("File symlinks are unavailable")
        with self.assertRaisesRegex(ValueError, "outside"):
            resolve_target(self.root, link.name)

    def test_resolve_standard_vscode_shim_to_its_executable(self):
        install = self.parent / "VS Code"
        shim = install / "bin" / "code.cmd"
        shim.parent.mkdir(parents=True)
        shim.touch()
        executable = install / "Code.exe"
        with patch("local_open.find_on_path", side_effect=lambda name: shim if name == "code.cmd" else None):
            with self.assertRaisesRegex(ValueError, "not found on PATH"):
                vscode_executable()
            executable.touch()
            self.assertEqual(vscode_executable(), executable)

    @unittest.skipUnless(sys.platform == "win32", "Windows application launch")
    def test_launch_uses_fixed_arguments_and_no_shell(self):
        code = self.parent / "Code.exe"
        with patch("local_open.vscode_executable", return_value=code), patch("local_open.subprocess.Popen") as launch:
            open_local(self.root, self.file.name, "vscode", 35)
            self.assertEqual(launch.call_args.args[0], [str(code), "--goto", f"{self.file}:35"])
            self.assertFalse(launch.call_args.kwargs["shell"])
            open_local(self.root, self.file.name, "explorer")
            self.assertEqual(launch.call_args.args[0][-2:], ["/select,", str(self.file)])
            with patch("local_open.find_on_path", return_value=None):
                open_local(self.root, ".", "terminal")
            self.assertEqual(launch.call_args.kwargs["cwd"], self.root)
            self.assertEqual(launch.call_args.kwargs["creationflags"], subprocess.CREATE_NEW_CONSOLE)
            for target, action in (("../outside.py", "explorer"), (".", "cmd")):
                with self.assertRaises(ValueError):
                    open_local(self.root, target, action)
            self.assertEqual(launch.call_count, 3)

    def test_endpoint_requires_registered_project_and_launch_token(self):
        app = create_app(self.parent / "tasks.sqlite3")
        payload = {"project": os.fspath(self.root), "action": "vscode", "target": self.file.name}
        client = self.web_client(app)
        with patch("server.project_options", return_value={str(self.root): "fixture"}), \
                patch("server.open_local") as launch:
            self.assertEqual(app.test_client().post("/api/open-local", json=payload).status_code, 403)
            self.assertEqual(client.post("/api/open-local", json={**payload, "project": str(self.parent)}).status_code, 400)
            self.assertEqual(client.post("/api/open-local", json={**payload, "worktree": True}).status_code, 400)
            launch.assert_not_called()
            self.assertEqual(client.post("/api/open-local", json=payload).status_code, 200)
            launch.assert_called_once_with(str(self.root), self.file.name, "vscode", None)

    def test_task_worktree_is_resolved_from_server_record(self):
        app = create_app(self.parent / "tasks.sqlite3")
        client = self.web_client(app)
        task = str(uuid4())
        checkout = self.parent / "worktree"
        folder = checkout / "nested"
        folder.mkdir(parents=True)
        fixture = {"id": task, "project": str(self.root), "review": {"state": "kept"}}
        with patch("server.project_options", return_value={str(self.root): "fixture"}), \
                patch("server.Tasks.get", return_value=fixture), \
                patch("server.Tasks.review_record", return_value={"folder": "nested"}), \
                patch("worktrees.Worktrees.ensure_origin", return_value=self.root), \
                patch("worktrees.Worktrees.open_checkout", return_value=checkout) as validate, \
                patch("server.open_local") as launch:
            payload = {"task_id": task, "action": "vscode", "target": "."}
            self.assertEqual(client.post("/api/open-local", json=payload).status_code, 200)
            launch.assert_called_with(folder, ".", "vscode", None)
            self.assertEqual(client.post("/api/open-local", json={**payload, "worktree": True}).status_code, 200)
            validate.assert_called_with({"folder": "nested"}, self.root)
            launch.assert_called_with(checkout, ".", "vscode", None)
