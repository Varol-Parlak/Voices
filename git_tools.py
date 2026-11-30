"""Read Git metadata and patches scoped to visible project files."""

import os
import re
import shutil
from pathlib import Path

from process_tools import bounded_process, scrub_environment

GIT_OUTPUT = 4_000_000
READ_CONFIG = ("core.quotepath=false", "color.ui=never", "core.fsmonitor=false",
               "core.pager=cat", "log.showSignature=false", "protocol.allow=never")
DIFF_FLAGS = ("--no-ext-diff", "--no-textconv", "--no-renames", "--relative", "--no-color",
              "--ignore-submodules=all")


def git(root, args, checkpoint, limit=GIT_OUTPUT):
    # Search a trusted PATH location and always pass an absolute executable.
    env = scrub_environment()
    path = next((value for key, value in env.items() if key.upper() == "PATH"), os.defpath)
    path = os.pathsep.join(part for part in path.split(os.pathsep) if Path(part).is_absolute())
    if os.name == "nt":
        # Python 3.12 can otherwise search the project directory before PATH.
        executable = next((str(Path(part) / "git.exe") for part in path.split(os.pathsep)
                           if (Path(part) / "git.exe").is_file()), None)
    else:
        executable = shutil.which("git", path=path)
    if not executable or not Path(executable).is_absolute():
        raise ValueError("Git is unavailable. Install Git to use repository tools.")
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat",
               GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    config = [item for option in READ_CONFIG for item in ("-c", option)]
    prefix = [executable, "-C", str(root), "--no-pager", "--literal-pathspecs", *config]
    if args[0] in ("status", "diff"):
        # Git can run a repository-configured clean filter even for status.
        names, capped, code = bounded_process(
            [*prefix, "config", "--null", "--name-only", "--get-regexp",
             r"^filter\..+\.(clean|process|required)$"], env=env, limit=32_768, checkpoint=checkpoint,
        )
        if capped or code not in (0, 1):
            git_top(root, checkpoint)
            raise ValueError("Git could not safely inspect repository filter configuration.")
        drivers = {name.rsplit(".", 1)[0] for name in paths_from_git(names)}
        for driver in sorted(drivers):
            if not re.fullmatch(r"filter\.[A-Za-z0-9_.-]+", driver):
                raise ValueError("Git filter configuration uses an unsupported driver name.")
            prefix.extend(("-c", f"{driver}.clean=", "-c", f"{driver}.process=",
                           "-c", f"{driver}.required=false"))
    data, truncated, code = bounded_process(
        [*prefix, *args],
        env=env, limit=limit, checkpoint=checkpoint,
    )
    if code:
        if args == ["rev-parse", "--show-toplevel"]:
            raise ValueError("The selected folder is not in a Git work tree.")
        git_top(root, checkpoint)
        raise ValueError("Git could not complete the read-only request. Check the repository or ref.")
    return data, truncated


def git_top(root, checkpoint):
    output, _ = git(root, ["rev-parse", "--show-toplevel"], checkpoint, 16_384)
    return Path(output.decode("utf-8").rstrip("\r\n")).resolve()


def paths_from_git(output):
    return [part.decode("utf-8", errors="surrogateescape") for part in output.split(b"\0")[:-1]]


def visible_path(root, value):
    from task_tools import resolve_path
    try:
        return resolve_path(root, value)
    except (OSError, ValueError, RuntimeError):
        return None


def git_status(root, checkpoint, limit):
    top = git_top(root, checkpoint)
    prefix = root.relative_to(top)
    output, truncated = git(root, ["status", "--porcelain=v1", "-z", "--no-renames",
                                   "--untracked-files=all", "--ignore-submodules=all", "--", "."], checkpoint)
    entries = []
    size = 0
    for item in paths_from_git(output):
        checkpoint()
        if len(item) < 4:
            continue
        project_path = Path(item[3:])
        if not project_path.is_relative_to(prefix) or visible_path(top, str(project_path)) is None:
            continue
        relative = project_path.relative_to(prefix).as_posix()
        if visible_path(root, relative) is None:
            continue
        size += len(relative) + 45
        if size > limit:
            truncated = True
            break
        entries.append({"status": item[:2], "path": relative})
    return {"entries": entries, "truncated": truncated}


def git_result(root, name, args, checkpoint, limit):
    if name == "git_status":
        return git_status(root, checkpoint, limit)
    path = args.get("path", ".")
    if name == "git_log":
        output, truncated = git(root, ["log", "--format=%h %as %s", f"-{args['max_count']}", "--", path],
                                checkpoint, limit)
        return {"text": output.decode("utf-8", errors="replace"), "truncated": truncated}

    if name == "git_show":
        ref = args["ref"]
        if ref.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/~^@{}:-]{1,100}", ref):
            raise ValueError("The Git ref has unsupported characters or starts with '-'.")
        output, truncated = git(root, ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
                                checkpoint, 128)
        commit = output.decode("ascii").strip()
        if truncated or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
            raise ValueError("Git did not resolve a commit.")
        command = ["diff-tree", "--root", "-r", "--no-commit-id", *DIFF_FLAGS, commit]
    else:
        command = ["diff", *DIFF_FLAGS]
        if args.get("staged"):
            command.append("--cached")
    names, truncated = git(root, [*command, "--name-only", "-z", "--", path], checkpoint)
    top = git_top(root, checkpoint)
    prefix = root.relative_to(top)
    allowed = []
    for value in paths_from_git(names):
        checkpoint()
        if visible_path(root, value) is not None and visible_path(
            top, str(prefix / value),
        ) is not None:
            allowed.append(value)
    patches = bytearray()
    for start in range(0, len(allowed), 20):
        if len(patches) >= limit:
            truncated = True
            break
        partial, capped = git(root, [*command, "-p", "--", *allowed[start:start + 20]],
                              checkpoint, limit - len(patches))
        patches.extend(partial)
        truncated |= capped
    return {"diff": patches.decode("utf-8", errors="replace"), "truncated": truncated}
