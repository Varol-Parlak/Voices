import sys
import tempfile
import time
import unittest
from pathlib import Path

from tasks import Tasks


class SessionTests(unittest.TestCase):
    def test_local_session(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manager = Tasks(root/"test.sqlite3").processes
        self.addCleanup(manager.stop)
        runner = {"kind":"local"}
        (root/"demo.py").write_text("print('ready',flush=True)\nprint(input(),flush=True)\n")
        manager.start("one","task",root,None,runner,"sid",f'"{sys.executable}" -u demo.py',10)
        def wait(predicate):
            for _ in range(100):
                item = manager.control("one","sid","poll")
                if predicate(item):
                    return item
                time.sleep(.04)
            self.fail(str(item))
        wait(lambda item: "ready" in item["output"])
        with self.assertRaises(ValueError):
            manager.control("other","sid","poll")
        with self.assertRaises(ValueError):
            manager.control("one","sid","input","test",{"kind":"docker"})
        manager.control("one","sid","input","worked",runner)
        self.assertIn("worked",wait(lambda item:item["state"]=="finished")["output"])
        manager.start("one","task",root,None,runner,"two",f'"{sys.executable}" -u demo.py',10)
        time.sleep(.4)
        manager.stop("one")
        self.assertEqual(manager.control("one","two","poll")["state"],"stopped")
