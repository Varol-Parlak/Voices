"""Open an existing project path in a fixed Windows application."""

import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from process_tools import scrub_environment
from project_paths import protected, scoped_private_path


def resolve_target(root, target):
    if not isinstance(target, str) or not target.strip() or any(ord(c) < 32 for c in target):
        raise ValueError("Choose an existing file or folder.")
    windows_path = PureWindowsPath(target)
    parts = windows_path.parts[1:] if windows_path.anchor else windows_path.parts
    if windows_path.drive.startswith(("\\\\?\\", "\\\\.\\")) or any(
            part == ".." or ":" in part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
            for part in parts):
        raise ValueError("The file path contains an unsupported component.")
    candidate = Path(target)
    if candidate.anchor and not candidate.is_absolute():
        raise ValueError("Use a project-relative or absolute path.")
    try:
        root = Path(root).resolve(strict=True)
        requested = root / candidate
        resolved = requested.resolve(strict=True)
        if not root.is_dir() or not all(path.is_relative_to(root) for path in (requested, resolved)):
            raise ValueError("The path is outside the selected project or worktree.")
        if any(scoped_private_path(path) or any(map(protected, path.relative_to(root).parts))
               for path in (requested, resolved)):
            raise ValueError("The path is protected.")
        if not (resolved.is_file() or resolved.is_dir()):
            raise ValueError("Choose an existing file or folder.")
        return resolved
    except (OSError, RuntimeError) as exc:
        raise ValueError("The file or folder no longer exists or could not be resolved.") from exc


def find_on_path(name):
    for entry in os.get_exec_path():
        folder = Path(entry.strip('"'))
        if folder.is_absolute() and (folder / name).is_file():
            return folder / name
    return None


def vscode_executable():
    executable = find_on_path("Code.exe")
    if executable is None and (shim := find_on_path("code.cmd")):
        # The standard VS Code shim sits in bin beside the parent Code.exe.
        # Launch the executable directly so cmd.exe never parses the file path.
        candidate = shim.parent.parent / "Code.exe"
        if candidate.is_file():
            executable = candidate
    if executable is None:
        raise ValueError("VS Code was not found on PATH. Add VS Code's bin folder to PATH and relaunch Voices.")
    return executable


def open_local(root, target, action, line=None):
    if action not in ("explorer", "vscode", "terminal"):
        raise ValueError("Choose Explorer, VS Code, or Terminal.")
    if line is not None and (type(line) is not int or not 1 <= line <= 2_147_483_647 or action != "vscode"):
        raise ValueError("Enter a valid line number for VS Code.")
    if sys.platform != "win32":
        raise ValueError("Native Open in actions are available on Windows.")

    path = resolve_target(root, target)
    folder = path if path.is_dir() else path.parent
    windows = Path(os.getenv("SystemRoot", "C:/Windows"))
    flags = 0
    if action == "explorer":
        args = [str(windows / "explorer.exe")]
        if path.is_file():
            args.append("/select,")
        args.append(str(path))
    elif action == "vscode":
        if line is not None and not path.is_file():
            raise ValueError("A line number requires a file.")
        args = [str(vscode_executable())]
        args.extend(["--goto", f"{path}:{line}"] if line is not None else [str(path)])
    else:
        terminal = find_on_path("wt.exe")
        # Windows Terminal treats semicolons as command separators.
        if terminal is not None and ";" not in str(folder):
            args = [str(terminal), "-d", str(folder)]
        else:
            args = [str(windows / "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile"]
            flags = subprocess.CREATE_NEW_CONSOLE
    try:
        subprocess.Popen(args, shell=False, cwd=folder, creationflags=flags, env=scrub_environment())
    except OSError as exc:
        raise ValueError("Windows could not launch the selected application.") from exc
