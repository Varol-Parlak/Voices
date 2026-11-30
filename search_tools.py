"""Bounded, cancellable project file discovery and text search."""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __name__ != "__main__":
    from git_tools import git, paths_from_git
    from process_tools import scrub_environment

FILE_CAP = 20_000
NARROW = "Results were truncated. Narrow the path or glob."


def glob_to_regex(pattern):
    pattern = pattern.replace("\\", "/") if os.name == "nt" else pattern
    parts = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        index += 1
        if char == "*":
            if pattern[index:index + 1] == "*":
                index += 1
                if pattern[index:index + 1] == "/":
                    index += 1
                    parts.append("(?:.*/)?")
                else:
                    parts.append(".*")
            else:
                parts.append("[^/]*")
        elif char == "?":
            parts.append("[^/]")
        elif char == "[":
            end = pattern.find("]", index + (1 if pattern[index:index + 1] in ("!", "^", "]") else 0))
            if end < 0:
                parts.append(r"\[")
            else:
                chars = pattern[index:end]
                negate = chars.startswith(("!", "^"))
                chars = chars[1:] if negate else chars
                parts.append("(?!/)[" + ("^" if negate else "") +
                             chars.replace("\\", r"\\").replace("[", r"\[").replace("]", r"\]") + "]")
                index = end + 1
        else:
            parts.append(re.escape(char))
    try:
        return re.compile("".join(parts), re.IGNORECASE if os.name == "nt" else 0)
    except re.error as exc:
        raise ValueError(f"Invalid glob: {exc}.") from exc


def walk_files(root, base, checkpoint):
    from git_tools import visible_path
    for directory, folders, files in os.walk(base):
        checkpoint()
        current = Path(directory).relative_to(root)
        folders[:] = sorted(folder for folder in folders
                            if visible_path(root, str(current / folder)) is not None)
        yield from ((current / file).as_posix() for file in sorted(files))


def candidate_files(root, base, checkpoint):
    from git_tools import visible_path
    from task_tools import MAX_FILE

    capped = False
    relative = base.relative_to(root).as_posix()
    if base.is_file():
        names = [relative]
    else:
        try:
            raw, capped = git(root, ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", relative],
                              checkpoint)
            names = paths_from_git(raw)
        except ValueError as exc:
            if "not in a Git work tree" not in str(exc) and "Git is unavailable" not in str(exc):
                raise
            names = walk_files(root, base, checkpoint)
    files = {}
    for index, name in enumerate(names):
        checkpoint()
        if index >= FILE_CAP:
            return list(files.items()), True
        path = visible_path(root, name)
        if path is None or not (path == base or path.is_relative_to(base)):
            continue
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                continue
            with path.open("rb") as stream:
                if b"\0" in stream.read(8192):
                    continue
        except OSError:
            continue
        files[name] = info.st_mtime_ns
    return list(files.items()), capped


def glob_result(root, base, pattern, checkpoint):
    matcher = glob_to_regex(pattern)
    entries, capped = candidate_files(root, base, checkpoint)
    matches = sorted(((name, mtime) for name, mtime in entries if matcher.fullmatch(name)),
                     key=lambda entry: (-entry[1], entry[0]))
    truncated = capped or len(matches) > 200
    return {"files": [name for name, _ in matches[:200]], "count": len(matches),
            "truncated": truncated, **({"hint": NARROW} if truncated else {})}


def grep_result(root, base, args, checkpoint, limit):
    matcher = glob_to_regex(args["glob"]) if args.get("glob") else None
    try:
        re.compile(args["pattern"])
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}.") from exc
    entries, capped = candidate_files(root, base, checkpoint)
    from git_tools import visible_path

    # Python's regex engine cannot be interrupted mid-match. Use one isolated
    # worker for the scan so pathological patterns remain cancellable.
    paths = []
    for name, _ in entries:
        checkpoint()
        if not matcher or matcher.fullmatch(name):
            path = visible_path(root, name)
            if path is not None:
                paths.append((name, str(path)))
    with tempfile.TemporaryFile() as request, tempfile.TemporaryFile() as response:
        request.write(json.dumps({"paths": paths, "args": args, "limit": limit}).encode())
        request.seek(0)
        with subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()), "grep-worker"],
                              stdin=request, stdout=response, stderr=subprocess.DEVNULL,
                              shell=False, env=scrub_environment()) as process:
            end = time.monotonic() + 15
            try:
                while process.poll() is None:
                    checkpoint()
                    if time.monotonic() >= end:
                        raise ValueError("Regex search exceeded 15 seconds. Narrow the path or simplify the pattern.")
                    time.sleep(0.025)
                if process.returncode:
                    raise ValueError("The regex search worker could not complete the request.")
            finally:
                if process.poll() is None:
                    process.kill()
        response.seek(0)
        result = json.loads(response.read())
    if capped:
        result["truncated"] = True
    if result["truncated"]:
        result["hint"] = NARROW
    return result


def line_matches(regex, lines, multiline):
    if not multiline:
        for number, line in enumerate(lines):
            for _ in regex.finditer(line):
                yield number, number
        return

    from bisect import bisect_right
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    for match in regex.finditer("\n".join(lines)):
        yield bisect_right(starts, match.start()) - 1, bisect_right(starts, max(match.start(), match.end() - 1)) - 1


def grep_worker(request):
    args = request["args"]
    mode = args["output_mode"]
    flags = (re.IGNORECASE if args["case_insensitive"] else 0) | (re.DOTALL if args["multiline"] else 0)
    regex = re.compile(args["pattern"], flags)
    output = []
    seen = 0
    size = 96
    matches = 0
    truncated = False
    for name, absolute in request["paths"]:
        try:
            with open(absolute, "rb") as stream:
                content = stream.read(512_001)
            if len(content) > 512_000 or b"\0" in content[:8192]:
                continue
            lines = [line[:2000] for line in content.decode("utf-8").splitlines()]
        except (OSError, UnicodeError):
            continue
        if not lines:
            continue
        selected = list(line_matches(regex, lines, args["multiline"]))
        if not selected:
            continue
        matches += len(selected)
        if mode == "count":
            records = [{"path": name, "count": len(selected)}]
        elif mode == "files_with_matches":
            records = [name]
        else:
            markers = {}
            context = args["context_lines"]
            for first, last in selected:
                for row in range(max(0, first - context), min(len(lines), last + context + 1)):
                    markers[row] = markers.get(row, False) or first <= row <= last
            records = []
            for row, matched in sorted(markers.items()):
                separator = ":" if matched else "-"
                records.append(f"{name}{separator}{row + 1}{separator}{lines[row][:300]}")
        for record in records:
            seen += 1
            if seen <= args["offset"] or truncated:
                continue
            length = len(json.dumps(record, ensure_ascii=False)) + 2
            if len(output) >= args["head_limit"] or size + length > request["limit"]:
                truncated = True
                continue
            size += length
            output.append(record)
    key = {"files_with_matches": "files", "content": "lines", "count": "counts"}[mode]
    return {key: output, "count": matches, "truncated": truncated,
            "next_offset": args["offset"] + len(output) if truncated and output else None}


if __name__ == "__main__" and sys.argv[1:] == ["grep-worker"]:
    sys.stdout.buffer.write(json.dumps(grep_worker(json.load(sys.stdin.buffer))).encode())
