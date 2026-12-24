import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import urlopen

from flask import Flask, Response

from context import start_background_watcher
from desktop import desktop_instance, serve_locally


class DesktopTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "requires Windows consoles")
    def test_bounded_process_runs_without_a_console_window(self):
        # Use the base executable so the virtual environment launcher does not attach a console.
        subprocess.run(
            [sys._base_executable, "-c", """
import ctypes
import sys
from process_tools import bounded_process, scrub_environment

assert ctypes.windll.kernel32.GetConsoleCP() == 0
probe = '''
import ctypes
get_window = ctypes.windll.kernel32.GetConsoleWindow
get_window.restype = ctypes.c_void_p
print(bool(get_window()))
'''
output, truncated, code = bounded_process(
    [sys.executable, "-c", probe], env=scrub_environment(), limit=16, checkpoint=lambda: None,
)
assert (output.strip(), truncated, code) == (b"False", False, 0), (output, truncated, code)
"""],
            cwd=Path(__file__).parent, creationflags=subprocess.DETACHED_PROCESS, check=True, timeout=30,
        )

    def test_startup_does_not_load_index_or_inference_sdks(self):
        # Use a fresh interpreter so imports from other tests cannot mask a regression.
        subprocess.run([sys.executable, "-c", """
import sys
from unittest.mock import patch
import context, desktop, server
with patch("providers.HTTPConnection", side_effect=OSError):
    server.model_catalog()
assert "chromadb" not in sys.modules
assert "ollama" not in sys.modules
assert "httpx" not in sys.modules
"""], cwd=Path(__file__).parent, check=True, timeout=30)

    def test_waitress_serves_concurrent_requests_and_closes_open_stream(self):
        app = Flask(__name__)
        stream_closed = threading.Event()

        @app.get("/events")
        def events():
            def stream():
                try:
                    for _ in range(100):
                        yield "data: update\n\n"
                        time.sleep(0.05)
                finally:
                    stream_closed.set()

            return Response(stream(), mimetype="text/event-stream")

        @app.get("/")
        def home():
            return "Voices"

        with ExitStack() as clients:
            with serve_locally(app) as first, serve_locally(app) as second:
                self.assertEqual(urlsplit(second).hostname, "127.0.0.1")
                self.assertGreater(urlsplit(second).port, 0)
                self.assertNotEqual(first, second)
                feed = clients.enter_context(urlopen(second + "events", timeout=3))
                self.assertEqual(feed.headers.get_content_type(), "text/event-stream")
                self.assertEqual(feed.readline(), b"data: update\n")
                with urlopen(second, timeout=3) as reply:
                    self.assertEqual(reply.read(), b"Voices")
                self.assertFalse(stream_closed.is_set())
            self.assertTrue(stream_closed.is_set())
        self.assertFalse(any(thread.name == "Voices HTTP server" for thread in threading.enumerate()))
        with self.assertRaises(OSError):
            urlopen(second, timeout=1)

    def test_watcher_stop_releases_observer_after_sync(self):
        synced = threading.Event()

        def sync(_folders, *, stop_requested):
            synced.set()
            return stop_requested.wait(3)

        with patch("context.Observer") as observer, patch("context.configured_folders", return_value={}), \
                patch("context.sync_all_goals", side_effect=sync):
            stop = start_background_watcher()
            try:
                self.assertTrue(synced.wait(3))
            finally:
                stop()
            stop()
            observer.return_value.start.assert_called_once_with()
            observer.return_value.stop.assert_called_once_with()
            observer.return_value.join.assert_called_once_with()

    def test_desktop_watcher_waits_for_page_and_can_stop_before_load(self):
        started = threading.Event()
        with patch("context._watcher_loop", side_effect=lambda stop: started.set()) as watch:
            stop = start_background_watcher(ready=threading.Event())
            stop()
            watch.assert_not_called()

            ready = threading.Event()
            stop = start_background_watcher(ready=ready)
            try:
                self.assertFalse(started.is_set())
                ready.set()
                self.assertTrue(started.wait(3))
                ready.set()
            finally:
                stop()
            watch.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "requires a Windows mutex")
    def test_rejects_second_instance_per_checkout_and_allows_relaunch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with desktop_instance(root) as first:
                self.assertTrue(first)
                with desktop_instance(Path(os.path.normcase(root))) as second:
                    self.assertFalse(second)
                with desktop_instance(root / "another-checkout") as other:
                    self.assertTrue(other)
            with desktop_instance(root) as relaunched:
                self.assertTrue(relaunched)
