"""Bounded subprocesses for programs invoked by the harness."""

import os
import queue
import subprocess
import threading
import time

ENV_NAMES = frozenset("""
PATH PATHEXT SYSTEMROOT SYSTEMDRIVE COMSPEC WINDIR TEMP TMP TMPDIR HOME USERPROFILE
APPDATA LOCALAPPDATA LANG TERM PYTHONUTF8 VIRTUAL_ENV JAVA_HOME GOPATH CARGO_HOME RUSTUP_HOME
""".split())
ENV_PREFIXES = ("PROGRAMFILES", "LC_", "NODE_", "NPM_CONFIG_")
# Extend this allowlist with comma-separated variable names via VOICES_ENV_PASSTHROUGH.
# Secret names and settings that inject code or override shell dispatch stay excluded.
UNSAFE_ENV = {"NODE_OPTIONS", "NPM_CONFIG_SCRIPT_SHELL", "COMSPEC_OVERRIDE"}
PRIVATE_NAMES = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def scrub_environment():
    extra = {key.strip().upper() for key in os.getenv("VOICES_ENV_PASSTHROUGH", "").split(",")}
    return {key: value for key, value in os.environ.items()
            if not any(word in key.upper() for word in PRIVATE_NAMES)
            and key.upper() not in UNSAFE_ENV
            and not key.upper().startswith(("GIT_", "LD_", "DYLD_"))
            and (key.upper() in ENV_NAMES or key.upper().startswith(ENV_PREFIXES) or key.upper() in extra)}


class ProcessTimeout(ValueError):
    pass


def bounded_process(argv, *, env, limit, checkpoint, timeout=15, stdin=subprocess.DEVNULL, cwd=None):
    """Read a bounded prefix, killing the process on overflow, timeout or cancellation."""
    # The desktop shortcut runs via pythonw, so Windows would allocate a console for Git.
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with subprocess.Popen(argv, shell=False, stdin=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env, cwd=cwd, creationflags=creationflags) as process:
        chunks = queue.Queue(maxsize=4)
        stopped = threading.Event()

        def pump():
            try:
                while not stopped.is_set():
                    chunk = process.stdout.read1(8192)
                    while not stopped.is_set():
                        try:
                            chunks.put(chunk, timeout=0.1)
                            break
                        except queue.Full:
                            pass
                    if not chunk:
                        return
            except OSError:
                return

        threading.Thread(target=pump, daemon=True).start()
        data = bytearray()
        end = time.monotonic() + timeout
        eof = False
        try:
            while True:
                checkpoint()
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise ProcessTimeout("The program exceeded its time limit.")
                interval = min(0.1, remaining)
                if eof:
                    try:
                        return bytes(data), False, process.wait(timeout=interval)
                    except subprocess.TimeoutExpired:
                        continue
                try:
                    chunk = chunks.get(timeout=interval)
                except queue.Empty:
                    continue
                if not chunk:
                    eof = True
                    continue
                if len(data) + len(chunk) > limit:
                    data.extend(chunk[:limit - len(data)])
                    return bytes(data), True, None
                data.extend(chunk)
        finally:
            stopped.set()
            if process.poll() is None:
                process.kill()
