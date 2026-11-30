"""Read Git metadata and patches scoped to visible project files."""

import os
import re
import shutil
import tempfile
from pathlib import Path

from process_tools import bounded_process, scrub_environment

GIT_OUTPUT = 4_000_000
READ_CONFIG = ("core.quotepath=false", "color.ui=never", "core.fsmonitor=false", "core.longpaths=true",
               "core.pager=cat", "log.showSignature=false", "protocol.allow=never")
DIFF_FLAGS = ("--no-ext-diff", "--no-textconv", "--no-renames", "--relative", "--no-color",
              "--ignore-submodules=all")


def git(root, args, checkpoint, limit=GIT_OUTPUT, *, stdin=None, ok_codes=(0,), hooks_dir=None, index=None):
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
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    config = [item for option in READ_CONFIG for item in ("-c", option)]
    prefix = [executable, "-C", str(root), "--no-pager"]
    if args[0] != "check-ignore":
        prefix.append("--literal-pathspecs")
    prefix.extend(config)
    if hooks_dir is not None:
        if hooks_dir.is_symlink() or hooks_dir.is_junction() or any(hooks_dir.iterdir()):
            raise ValueError("The private directory used to disable Git hooks is unavailable.")
        prefix.extend(("-c", f"core.hooksPath={hooks_dir.as_posix()}", "-c", "commit.gpgsign=false",
                       "-c", "submodule.recurse=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
                       "-c", "core.splitIndex=false", "-c", "core.untrackedCache=false",
                       "-c", "core.alternateRefsCommand=", "-c", "rerere.enabled=false"))
    if args[0] in ("status", "diff") or hooks_dir is not None:
        # Git can run repository-configured filters on status, checkout, or add.
        names, capped, code = bounded_process(
            [*prefix, "config", "--null", "--name-only", "--get-regexp",
             r"^filter\..+\.(clean|smudge|process|required)$"], env=env, limit=32_768, checkpoint=checkpoint,
        )
        if capped or code not in (0, 1):
            git_top(root, checkpoint)
            raise ValueError("Git could not safely inspect repository filter configuration.")
        drivers = {name.rsplit(".", 1)[0] for name in paths_from_git(names)}
        for driver in sorted(drivers):
            if not re.fullmatch(r"filter\.[A-Za-z0-9_.-]+", driver):
                raise ValueError("Git filter configuration uses an unsupported driver name.")
            prefix.extend(("-c", f"{driver}.clean=", "-c", f"{driver}.smudge=", "-c", f"{driver}.process=",
                           "-c", f"{driver}.required=false"))
    process_input = {} if stdin is None else {"stdin": stdin}
    data, truncated, code = bounded_process(
        [*prefix, *args],
        env=env, limit=limit, checkpoint=checkpoint, **process_input,
    )
    if not truncated and code not in ok_codes:
        if args == ["rev-parse", "--show-toplevel"]:
            raise ValueError("The selected folder is not in a Git work tree.")
        git_top(root, checkpoint)
        raise ValueError("Git could not complete the request. Check the repository, ref, and permissions.")
    return data, truncated


def git_top(root, checkpoint):
    output, _ = git(root, ["rev-parse", "--show-toplevel"], checkpoint, 16_384)
    return Path(output.decode("utf-8").rstrip("\r\n")).resolve()


def paths_from_git(output):
    return [part.decode("utf-8", errors="surrogateescape") for part in output.split(b"\0")[:-1]]


def git_ignored(root, paths, checkpoint, *, include_tracked=False):
    if not paths:
        return set()
    data = b"\0".join(path.encode("utf-8", errors="surrogateescape") for path in paths) + b"\0"
    args = ["check-ignore", "-z", "--stdin"]
    if include_tracked:
        args.append("--no-index")
    with tempfile.TemporaryFile() as stream:
        stream.write(data)
        stream.seek(0)
        output, truncated = git(root, args, checkpoint, len(data), stdin=stream, ok_codes=(0, 1))
    if truncated:
        raise ValueError("Git ignore output exceeded its limit.")
    return set(paths_from_git(output))


def git_status(root, checkpoint, limit):
    from project_paths import ProjectPaths

    top = git_top(root, checkpoint)
    prefix = root.relative_to(top)
    output, truncated = git(root, ["status", "--porcelain=v1", "-z", "--no-renames",
                                   "--untracked-files=all", "--ignore-submodules=all", "--", "."], checkpoint)
    entries = []
    size = 0
    statuses = {Path(item[3:]).relative_to(prefix).as_posix(): item[:2]
                for item in paths_from_git(output)
                if len(item) >= 4 and Path(item[3:]).is_relative_to(prefix)}
    for relative in ProjectPaths(root, checkpoint, repo=top).candidates(statuses):
        status = statuses[relative]
        if size + len(relative) + 45 > limit:
            truncated = True
            break
        size += len(relative) + 45
        entries.append({"status": status, "path": relative})
    return {"entries": entries, "truncated": truncated}


def git_log(root, path, maximum, checkpoint, limit, policy):
    # NULs delimit both paths and complete records. Git prefixes the first path with LF.
    output, truncated = git(root, ["log", "--format=%x00%h %as %s%x00", "--name-only",
                                   "--no-renames", "-z", f"-{maximum}", "--", path], checkpoint)
    if truncated:
        output = output[:output.rfind(b"\0") + 1]
    fields = iter(paths_from_git(output))
    prefix = root.relative_to(policy.repo)
    records = []
    subject, paths = "", []
    for field in fields:
        if not field:
            if subject:
                records.append((subject, paths))
            subject, paths = next(fields, ""), []
            if not subject or next(fields, None) != "":
                break
        elif subject:
            paths.append(Path(field if paths else field.removeprefix("\n")))
    else:
        if subject:
            records.append((subject, paths))
    relative = [(subject, [p.relative_to(prefix).as_posix() for p in paths if p.is_relative_to(prefix)])
                for subject, paths in records]
    allowed = policy.candidates({p for _, paths in relative for p in paths})
    rendered = "\n".join(subject for subject, paths in relative if any(p in allowed for p in paths))
    data = rendered.encode("utf-8", errors="replace")
    return {"text": data[:limit].decode("utf-8", errors="ignore"),
            "truncated": truncated or len(data) > limit}


def git_result(root, name, args, checkpoint, limit):
    from project_paths import ProjectPaths

    if name == "git_status":
        return git_status(root, checkpoint, limit)
    path = args.get("path", ".")
    top = git_top(root, checkpoint)
    policy = ProjectPaths(root, checkpoint, repo=top)
    if name == "git_log":
        return git_log(root, path, args["max_count"], checkpoint, limit, policy)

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
    allowed = list(policy.candidates(paths_from_git(names)))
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
