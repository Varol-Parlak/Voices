import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import code_intelligence as code
import context
from project_paths import owned_worktree
from providers import ModelTurn
from tasks import Tasks


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.args = dict(path="main.py", line=3, column=1, operation="definition")
        self.target = self.root / "main.py"
        self.target.write_text("def fetchItem():\n    return 7\nfetchItem()\n")

    def test_blocks_symbols_secrets_and_workspace(self):
        (self.root / "noise.md").write_text("fetchItem " * 300)
        (self.root / "sample.py").write_text("password = 'fetchItem CANARY'")
        (self.root / "credentials.json").write_text('{"fetchItem":"CANARY"}')
        (self.root / "web.ts").write_text("renderItem();\nexport function renderItem() {\n  return 4;\n}")
        before = code.excerpts(self.root, "fetchItem", lambda: None)
        self.assertTrue(before.startswith("# [main.py lines 1-2]\ndef fetchItem():\n    return 7"))
        self.assertIn("Symbols", before)
        self.assertNotIn("CANARY", before)
        self.assertLessEqual(len(before), 3000)
        self.assertTrue(code.excerpts(self.root, "render_item", lambda: None).startswith("# [web.ts lines 2-4]"))
        checkout = self.root / "isolated"
        checkout.mkdir()
        with owned_worktree(checkout, self.root):
            path = checkout / "main.py"
            path.write_text("def changed_name(): pass")
            result = code.excerpts(checkout, "changedName", lambda: None)
            self.assertIn("changed_name", result)
            self.assertNotIn("fetchItem", result)
            path.write_text("def newer(): pass")
            self.assertIn("newer", code.excerpts(checkout, "newer", lambda: None))
        self.assertIn("fetchItem", self.target.read_text())

    def test_fallback_ranks_declarations(self):
        for suffix, declaration in [("ts", "interface Found {}"), ("tsx", "const Found = () => 1"),
                                    ("js", "function Found() {}"), ("rs", "fn Found() {}"),
                                    ("go", "func (r Receiver) Found() {}")]:
            path = self.root / ("example." + suffix)
            path.write_text("Found()\n" * 120 + declaration)
            result = code.navigate(self.root, dict(self.args, path=path.name, line=1), lambda: None)
            self.assertIn(declaration, [hit["preview"] for hit in result["locations"][:3]])

    def test_silent_index_fallback(self):
        for reason in (OSError("offline"), ""):
            model = MagicMock(return_value=ModelTurn(dict(role="assistant", content="ok"), []))
            tasks = Tasks(self.root / "tasks.db", model_request=model)
            tasks._launch = tasks._work
            key = str(uuid4())
            with patch("context.get_relevant_chunks", side_effect=[reason]):
                row = tasks.create(key, key, dict(project=str(self.root), mode="read", system="static",
                    provider="ollama", model="test", prompt="fetchItem", use_context=True))
            self.assertIn("return 7", model.call_args.args[2])
            self.assertEqual(row["context_sources"][0]["source"], "local AST/BM25 index")
            self.assertNotIn("unavailable", str(tasks.events(key, 0)))

    def test_offline_watcher_backs_off(self):
        stop = MagicMock()
        stop.is_set.side_effect = [False, False, False, True]
        with patch("context.Observer"), patch("context.configured_folders", return_value={str(self.root): "demo"}), \
                patch("context.socket.create_connection", side_effect=OSError()), patch("context.sync_all_goals") as sync:
            context._watcher_loop(stop)
        sync.assert_not_called()
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [30, 60, 120])

    def test_real_warm_revision_and_removal(self):
        pool = code.LspPool()
        self.addCleanup(pool.close)
        peer = self.root / "peer.py"
        peer.write_text("def other(): pass")
        (self.root / "private.py").write_text("api_key = 'private'")
        with patch.object(code, "POOL", pool):
            first = code.navigate(self.root, self.args, lambda: None)
            self.assertEqual(first["engine"], "pylsp")
            session = pool.sessions[self.root][0]
            self.assertFalse((session.folder / "private.py").exists())
            mtime = (session.folder / "peer.py").stat().st_mtime_ns
            self.target.write_text("def newSymbol():\n    return 7\nnewSymbol()\n")
            second = code.navigate(self.root, self.args, lambda: None)
            self.assertEqual(second["locations"][0]["line"], 1)
            self.assertIs(pool.sessions[self.root][0], session)
            self.assertEqual(session.opened[Path("main.py")], 2)
            self.assertEqual((session.folder / "peer.py").stat().st_mtime_ns, mtime)
            peer.write_text("password = 'hidden'")
            code.navigate(self.root, self.args, lambda: None)
            self.assertFalse(session.folder.exists())
            self.assertFalse((pool.sessions[self.root][0].folder / "peer.py").exists())

    def test_lru_idle_and_timeout(self):
        pool = code.LspPool(idle=0.2)
        self.addCleanup(pool.close)
        with patch("code_intelligence.LanguageSession") as factory:
            session = factory.return_value
            session.process.poll.return_value = None
            for root in ("one", "two", "three"):
                pool.query(root, {}, None, "", 1, 1)
            self.assertEqual(list(pool.sessions), ["two", "three"])
            session.close.assert_called_once()
            for _, timer in list(pool.sessions.values()):
                timer.join(2)
            self.assertFalse(pool.sessions)
            killed = threading.Event()
            session.process.kill.side_effect = killed.set
            session.query.side_effect = lambda *_: killed.wait(1)
            pool.timeout = 0.05
            with self.assertRaises(TimeoutError):
                pool.query("four", {}, None, "", 1, 1)
            self.assertTrue(killed.is_set())
            self.assertFalse(pool.sessions)
