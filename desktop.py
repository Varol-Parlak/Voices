"""Run Voices in a Windows WebView2 window from its checkout."""

import ctypes
import hashlib
import logging
import os
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_PATH = BASE_DIR / "memory" / "desktop.log"
logger = logging.getLogger(__name__)


@contextmanager
def desktop_instance(root):
    """Hold a Windows mutex for this checkout until desktop shutdown finishes."""
    import win32api
    import win32event
    import winerror

    path = os.path.normcase(str(root.resolve()))
    name = "Global\\Voices-" + hashlib.sha256(path.encode("utf-8")).hexdigest()
    mutex = win32event.CreateMutex(None, False, name)
    already_open = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
    try:
        yield not already_open
    finally:
        mutex.Close()


@contextmanager
def serve_locally(app):
    from waitress import create_server

    server = create_server(app, host="127.0.0.1", port=0, threads=8)

    def close_connections():
        for channel in list(server.active_channels.values()):
            channel.handle_close()
        server.close()

    def serve():
        try:
            server.run()
        finally:
            close_connections()
            server.task_dispatcher.shutdown()

    thread = threading.Thread(target=serve, name="Voices HTTP server", daemon=True)
    try:
        thread.start()
    except BaseException:
        close_connections()
        server.task_dispatcher.shutdown()
        raise

    try:
        yield f"http://127.0.0.1:{server.effective_port}/"
    finally:
        # Close sockets on the Waitress I/O thread. Closing active channels
        # also wakes streaming workers the next time they write a heartbeat.
        if thread.is_alive():
            try:
                server.trigger.pull_trigger(close_connections)
            except OSError:
                # The I/O loop has already closed its wakeup socket.
                pass
        thread.join()


def center_window(window):
    """Position the native window on the launch monitor before its first paint."""
    from System.Windows.Forms import Cursor, FormStartPosition, Screen

    form = window.native
    area = Screen.FromPoint(Cursor.Position).WorkingArea
    width, height = min(form.Width, area.Width), min(form.Height, area.Height)
    form.StartPosition = FormStartPosition.Manual
    form.SetBounds(area.Left + (area.Width - width) // 2, area.Top + (area.Height - height) // 2,
                   width, height)


def run_desktop():
    started = time.perf_counter()
    if sys.platform != "win32":
        raise RuntimeError("The Voices desktop launcher requires Windows.")

    with desktop_instance(BASE_DIR) as first_instance:
        if not first_instance:
            logger.info("Voices is already open for this checkout.")
            return

        os.chdir(BASE_DIR)
        from dotenv import load_dotenv

        load_dotenv(BASE_DIR / ".env")

        import webview
        from context import start_background_watcher
        from server import create_app

        with ExitStack() as cleanup:
            app = create_app()
            cleanup.callback(app.extensions["voices_processes"].stop)
            cleanup.callback(app.extensions["voices_scheduler"].start())
            url = cleanup.enter_context(serve_locally(app))
            window = webview.create_window("Voices", url, width=1200, height=700, min_size=(900, 600))
            window.events.before_show += center_window
            ready = threading.Event()

            def page_loaded():
                if not ready.is_set():
                    logger.info("Voices page loaded in %.2fs", time.perf_counter() - started)
                    ready.set()

            window.events.loaded += page_loaded
            cleanup.callback(start_background_watcher(ready=ready))

            def pick_project_folder():
                if window.get_current_url() not in (url, url + "index.html"):
                    return None
                selected = window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=False)
                return str(Path(selected[0]).absolute()) if selected else None

            window.expose(pick_project_folder)
            logger.info("Opening Voices at %s", url)
            webview.start(gui="edgechromium", icon=str(BASE_DIR / "templates" / "voices.ico"))
        logger.info("Voices closed.")


def main():
    console = sys.stderr
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8", buffering=1) as log, ExitStack() as stack:
            if sys.stdout is None:
                stack.enter_context(redirect_stdout(log))
            if sys.stderr is None:
                stack.enter_context(redirect_stderr(log))

            logging.basicConfig(stream=log, level=logging.INFO,
                                format="%(asctime)s %(levelname)s %(name)s: %(message)s")
            stack.callback(logging.shutdown)
            try:
                run_desktop()
            except Exception:
                logger.exception("Voices desktop failed")
                raise
    except Exception as error:
        message = f"Voices could not run.\n\n{error}\n\nLog: {LOG_PATH}"
        if console is not None:
            print(message, file=console)
        elif sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, message, "Voices", 0x10)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
