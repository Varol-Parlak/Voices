"""Project tools and the policy shared by model providers."""

import difflib
import base64
import codecs
import hashlib
import json
import os
import queue
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from git_tools import git_result
from search_tools import glob_result, grep_result
from process_tools import scrub_environment
from task_runtime import CommandOutput
from tool_registry import Param, ToolSpec, normalize_object

APP_DATA = Path(__file__).resolve().parent
EXCLUDED = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", "dist", "build",
            ".aws", ".ssh", ".codex", ".agents", ".next", ".pytest_cache", ".mypy_cache",
            "coverage", "target", ".dart_tool", ".gradle"}
PRIVATE_APP_PATHS = {"memory", "profiles", "temp", "projects_cache.json"}
MAX_FILE = 512_000


def visible(path):
    return not any(
        part.casefold() in EXCLUDED or part.casefold().startswith(".env")
        or part.casefold().endswith((".pem", ".key", ".pfx", ".p12"))
        or part.casefold() == "credentials.json" or part.casefold().startswith("secrets.")
        for part in path.parts
    )


def resolve_path(root, value):
    path = Path(value)
    if path.anchor or ".." in path.parts or any(":" in part for part in path.parts):
        raise ValueError("Use a path relative to the selected project.")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root) or not visible(path) or not visible(resolved.relative_to(root)):
        raise ValueError("Path is outside the project or protected.")
    for candidate in (root / path, resolved):
        if candidate.is_relative_to(APP_DATA):
            relative = candidate.relative_to(APP_DATA)
            if relative.parts and relative.parts[0].casefold() in PRIVATE_APP_PATHS:
                raise ValueError("Voices application data is protected.")
    return resolved


def read_bytes(path):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("The path must be a regular file.")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("File exceeds the tool size limit.")
    return data


def digest(data):
    return hashlib.sha256(data).hexdigest()


PROJECT_MODES = frozenset({"read", "edit"})
EDIT_MODE = frozenset({"edit"})
FILE_PATH = Param("string", "Relative file path.")
SPECS = {spec.name: spec for spec in (
    ToolSpec("list_files", "List immediate files and directories.", {
        "path": Param("string", "Relative directory. Use . for the root."),
    }, PROJECT_MODES),
    ToolSpec("read_file", "Read a UTF-8 file with line numbers and its revision.", {
        "path": FILE_PATH, "start_line": Param("integer", "First line to return.",
                                               required=False, minimum=1, default=1),
        "limit": Param("integer", "Maximum lines to return.", required=False, minimum=1,
                       maximum=2000, default=2000),
    }, PROJECT_MODES),
    ToolSpec("glob", "Find files matching a project-relative glob.", {
        "pattern": Param("string", "Glob such as **/*.py.", max_length=1000, min_length=1),
        "path": Param("string", "Relative search base.", required=False, default="."),
    }, PROJECT_MODES),
    ToolSpec("grep", "Search UTF-8 project files for a regular expression.", {
        "pattern": Param("string", "Python regular expression.", max_length=1000),
        "path": Param("string", "Relative search base.", required=False, default="."),
        "glob": Param("string", "Optional glob filter.", required=False, max_length=1000),
        "output_mode": Param("string", "Result format.", required=False, default="files_with_matches",
                             enum=("files_with_matches", "content", "count")),
        "case_insensitive": Param("boolean", "Ignore case.", required=False, default=False),
        "context_lines": Param("integer", "Surrounding lines in content mode.", required=False,
                               default=0, minimum=0, maximum=10),
        "multiline": Param("boolean", "Allow matches across lines.", required=False, default=False),
        "head_limit": Param("integer", "Maximum entries.", required=False, default=100, minimum=1, maximum=500),
        "offset": Param("integer", "Number of matching entries to skip.", required=False, default=0, minimum=0),
    }, PROJECT_MODES),
    ToolSpec("git_status", "Read Git status for visible project paths.", {}, PROJECT_MODES),
    ToolSpec("git_diff", "Read the staged or unstaged patch.", {
        "path": Param("string", "Optional relative path.", required=False),
        "staged": Param("boolean", "Read staged changes.", required=False, default=False),
    }, PROJECT_MODES),
    ToolSpec("git_log", "Read recent Git commit subjects.", {
        "path": Param("string", "Optional relative path.", required=False),
        "max_count": Param("integer", "Number of commits.", required=False, default=10, minimum=1, maximum=100),
    }, PROJECT_MODES),
    ToolSpec("git_show", "Read a commit patch for visible project paths.", {
        "path": Param("string", "Optional relative path.", required=False),
        "ref": Param("string", "Commit ref such as HEAD.", min_length=1, max_length=100),
    }, PROJECT_MODES),
    ToolSpec("edit_file", "Replace one unique exact string. Use revision 'new' and empty old_text to create.", {
        "path": FILE_PATH, "revision": Param("string", "Revision returned by read_file, or new."),
        "old_text": Param("string", "Exact existing text, without line numbers."),
        "new_text": Param("string", "Replacement text."),
    }, EDIT_MODE, mutates_files=True),
    ToolSpec("delete_file", "Request approval to delete a file.", {
        "path": FILE_PATH, "revision": Param("string", "Revision returned by read_file."),
    }, EDIT_MODE, mutates_files=True),
    # Read mode stays shell-free because there is no OS sandbox.
    ToolSpec("run_command", "Request approval to run a command in the selected project.", {
        "command": Param("string", "Exact shell command.", max_length=8000, min_length=1),
    }, EDIT_MODE),
)}
APPROVED = {"delete_file", "run_command"}


def schemas(mode):
    return [spec.schema() for spec in SPECS.values() if mode in spec.modes]


def validate(root, mode, name, args):
    spec = SPECS.get(name)
    if spec is None or mode not in spec.modes:
        raise ValueError("Tool is unavailable in this permission mode.")
    normalized = normalize_object(spec.params, args)
    if "path" in normalized:
        resolve_path(root, normalized["path"])
    return normalized


def execute(root, mode, name, args, approved, emit, checkpoint, output_limit):
    args = validate(root, mode, name, args)
    if name in APPROVED and not approved:
        raise ValueError("This action requires approval.")
    checkpoint()
    if name == "run_command":
        return run_command(root, args["command"], emit, checkpoint, output_limit)
    if name.startswith("git_"):
        return git_result(root, name, args, checkpoint, output_limit)
    path = resolve_path(root, args["path"])
    if name == "glob":
        return glob_result(root, path, args["pattern"], checkpoint)
    if name == "grep":
        return grep_result(root, path, args, checkpoint, output_limit)
    if name == "list_files":
        entries = []
        for entry in path.iterdir():
            checkpoint()
            try:
                resolve_path(root, str(entry.relative_to(root)))
            except (ValueError, OSError):
                continue
            if len(entries) == 300:
                return {"entries": sorted(entries), "truncated": True}
            entries.append(entry.name + ("/" if entry.is_dir() else ""))
        return {"entries": sorted(entries), "truncated": False}
    if name == "read_file":
        return read_file(root, path, args, output_limit)
    return change_file(root, path, name, args)


def read_file(root, path, args, output_limit):
    data = read_bytes(path)
    if b"\0" in data:
        raise ValueError("Cannot read a binary file.")
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise ValueError("File is not valid UTF-8.") from None
    start = args["start_line"]
    numbered = []
    used = 0
    for index, line in enumerate(lines[start - 1:start - 1 + args["limit"]], start):
        line = line if len(line) <= 2000 else line[:1985] + " […]"
        entry = f"{index}: {line}"
        if used + len(entry) + bool(numbered) > output_limit:
            if not numbered:
                raise ValueError("The tool output budget is too small for this line.")
            break
        used += len(entry) + bool(numbered)
        numbered.append(entry)
    end = min(len(lines), start + len(numbered) - 1)
    truncated = end < len(lines)
    return {"path": path.relative_to(root).as_posix(), "revision": digest(data),
            "text": "\n".join(numbered), "start_line": start, "end_line": end,
            "total_lines": len(lines), "truncated": truncated, "next_start_line": end + 1 if truncated else None}


def change_file(root, path, name, args):
    creating = name == "edit_file" and args["revision"] == "new"
    data = b"" if creating else read_bytes(path)
    original_mode = None if creating else path.stat().st_mode
    if not creating and digest(data) != args["revision"]:
        raise ValueError("File changed since it was read. Read the current version first.")
    original = data.decode("utf-8")
    before = original.replace("\r\n", "\n")
    if name == "delete_file":
        replacement = None
        after = ""
    else:
        old = args["old_text"].replace("\r\n", "\n")
        new = args["new_text"].replace("\r\n", "\n")
        if creating:
            if old:
                raise ValueError("New files require empty old_text.")
            if path.exists():
                raise FileExistsError("This file already exists.")
        if creating or not original and not old:
            updated = new
        else:
            start = before.find(old)
            if not old or start < 0 or before.find(old, start + 1) >= 0:
                raise ValueError("old_text must match exactly once.")
            pattern = r"\r?\n".join(re.escape(line) for line in old.split("\n"))
            match = re.search(pattern, original)
            newline = "\r\n" if "\r\n" in original else "\n"
            updated = original[:match.start()] + new.replace("\n", newline) + original[match.end():]
        after = updated.replace("\r\n", "\n")
        replacement = updated.encode("utf-8")
        if len(replacement) > MAX_FILE:
            raise ValueError("Replacement exceeds the tool size limit.")
    relative = path.relative_to(root).as_posix()
    before_revision = None if creating else digest(data)
    write_revision(path, before_revision, replacement, original_mode)
    diff = "\n".join(difflib.unified_diff(
        before.splitlines(), after.splitlines(), fromfile=f"a/{relative}",
        tofile=f"b/{relative}", lineterm="",
    ))
    return {
        "changed": relative, "diff": diff, "deleted": name == "delete_file",
        "_undo": {
            "before": None if creating else base64.b64encode(data).decode("ascii"),
            "before_revision": before_revision, "mode": original_mode,
            "after_revision": None if replacement is None else digest(replacement),
        },
    }


def check_revision(path, expected):
    if path.is_symlink():
        raise ValueError("The file path now points to a different location.")
    try:
        actual = digest(read_bytes(path))
    except FileNotFoundError:
        actual = None
    if actual != expected:
        raise ValueError("The file changed since Voices last recorded it.")


def write_revision(path, expected, content, mode):
    check_revision(path, expected)
    if content is None:
        if expected is not None:
            path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary.write(content)
    try:
        if mode is not None:
            os.chmod(temporary.name, mode)
        if expected is None:
            # Both operations fail if another process created the destination.
            if os.name == "nt":
                os.rename(temporary.name, path)
            else:
                os.link(temporary.name, path)
        else:
            check_revision(path, expected)
            os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def undo_path(root, relative, record):
    path = resolve_path(root, relative)
    if path != root / relative:
        raise ValueError("The file path now points to a different location.")
    check_revision(path, record["after_revision"])
    return path


def restore_file(path, record):
    before = record["before"]
    write_revision(path, record["after_revision"],
                   None if before is None else base64.b64decode(before), record["mode"])


def start_command(root, command, env):
    options = {"cwd": root, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "env": env}
    if os.name != "nt":
        return subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL,
                                start_new_session=True, **options), None

    import win32api
    import win32con
    import win32job

    # The wrapper waits for its command on stdin, so it cannot spawn a child before
    # assignment. Closing the job then stops descendants even if the shell has exited.
    wrapper = (
        "import json, subprocess, sys\n"
        "command = json.loads(sys.stdin.buffer.read())\n"
        "sys.exit(subprocess.call(command, shell=True, stdin=subprocess.DEVNULL))\n"
    )
    job = win32job.CreateJobObject(None, "")
    process = None
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        process = subprocess.Popen([sys.executable, "-I", "-c", wrapper], stdin=subprocess.PIPE, **options)
        handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid)
        try:
            win32job.AssignProcessToJobObject(job, handle)
        finally:
            handle.Close()
        with process.stdin:
            process.stdin.write(json.dumps(command).encode("ascii"))
        return process, job
    except Exception as exc:
        job.Close()
        if process is not None:
            process.kill()
            process.wait()
            for pipe in (process.stdin, process.stdout, process.stderr):
                pipe.close()
        raise ValueError("Windows could not start the command in a cancellable process group.") from exc


def run_command(root, command, emit, checkpoint, limit):
    env = scrub_environment()
    process, job = start_command(root, command, env)
    pending = queue.Queue(maxsize=32)
    stopping = threading.Event()

    def enqueue(item):
        while not stopping.is_set():
            try:
                pending.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def pump(label, pipe):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            with pipe:
                while not stopping.is_set() and (chunk := pipe.read1(4096)):
                    enqueue((label, decoder.decode(chunk)))
                enqueue((label, decoder.decode(b"", final=True)))
        finally:
            enqueue((label, None))

    for label, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
        threading.Thread(target=pump, args=(label, pipe), daemon=True).start()
    finished = 0
    model_output = CommandOutput(max(1, limit - 150))
    remaining = 200_000
    try:
        while finished < 2 or process.poll() is None:
            checkpoint()
            try:
                label, chunk = pending.get(timeout=0.2)
            except queue.Empty:
                continue
            if chunk is None:
                finished += 1
                continue
            model_output.add(label, chunk)
            saved = chunk[:remaining]
            if saved:
                emit("command_output", {"stream": label, "text": saved})
                remaining -= len(saved)
    except BaseException:
        if job is not None:
            job.Close()
            job = None
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=10)
        raise
    finally:
        stopping.set()
        if job is not None:
            job.Close()
    output, truncated = model_output.result()
    return {**output, "exit_code": process.returncode, "truncated": truncated}
