"""Read current, visible workspace files. Language analysis uses bounded workspace snapshots."""
import ast
import atexit
import math
import os
from collections import Counter
import json
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import unquote

from project_paths import ProjectPaths
from process_tools import scrub_environment
from scoped_memory import SECRET


def sources(root, checkpoint, suffixes, maximum=150):
    total = 0
    for path in ProjectPaths(root,checkpoint).walk(root):
        if path.suffix not in suffixes:
            continue
        try:
            if not path.is_file() or path.stat().st_size > 180_000:
                continue
            text = path.read_text(encoding="utf8")
        except (OSError,UnicodeError):
            continue
        if "\0" in text or SECRET.search(text):
            continue
        yield path.relative_to(root),text
        total += len(text)
        maximum -= 1
        if maximum<=0 or total>=2_000_000:
            break


SUFFIXES = {".py", ".js", ".ts", ".tsx", ".html", ".css", ".md", ".rs", ".go", ".json", ".toml"}
DECLARATION = re.compile(
    r"\b(?:def|class|function|interface|type|fn|struct|enum|trait|func(?:\s*\([^)]*\))?)\s+(\w+)"
    r"|\b(?:const|let|var)\s+(\w+)(?:\s*:[^=;]+)?\s*="
)
BOUNDARY = re.compile(r"^\s*(?:#{1,6} |<\w+|[^{}]*\{\s*$|\[[\w.-]+\]|\"[^\"]+\"\s*:\s*[\[{])")


def terms(text):
    for word in re.findall(r"\w+", text):
        yield word.casefold()
        parts = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", word).split("_")
        if len(parts) > 1:
            yield from (part.casefold() for part in parts if part)


def blocks(path, text):
    from context import python_chunks
    if path.suffix == ".py":
        yield from python_chunks(text)
        return
    lines = text.splitlines()
    start = 0
    for index, line in enumerate(lines):
        if index > start and (index - start >= 36 or DECLARATION.search(line)
                              or (index - start >= 4 and BOUNDARY.match(line))):
            yield "\n".join(lines[start:index]), start + 1, index
            start = index
    if start < len(lines):
        yield "\n".join(lines[start:]), start + 1, len(lines)


def declarations(line):
    return [m.group(1) or m.group(2) for m in DECLARATION.finditer(line)]


def excerpts(root, query, checkpoint):
    from context import MAX_EXCERPT_CHARS
    wanted = set(terms(query))
    exact = set(re.findall(r"\w+", query.casefold()))
    if not wanted:
        return ""
    matches, outline = [], {}
    frequency = Counter()
    total = count = 0
    for path, text in sources(root, checkpoint, SUFFIXES):
        names = outline[path] = []
        filename = set(terms(path.stem))
        for body, first, last in blocks(path, text):
            words = Counter(terms(body))
            length = sum(words.values())
            total += length
            count += 1
            common = words.keys() & wanted
            frequency.update(common)
            symbols = declarations(body) if path.suffix not in {".md", ".json", ".toml"} else []
            names.extend(symbols[:8])
            if not common and not filename & wanted:
                continue
            boost = 3 * len(filename & wanted) + 3 * len(common & exact)
            for symbol in symbols:
                boost += 25 if symbol.casefold() in exact else 4 * len(set(terms(symbol)) & wanted)
            matches.append((boost, length, {w: words[w] for w in common}, path, first, last, body))
    if not matches:
        return ""
    average = max(1, total / count)

    def score(item):
        boost, length, hits = item[:3]
        norm = 1.2 * (0.25 + 0.75 * length / average)
        return boost + sum(math.log(1 + (count - frequency[w] + 0.5) / (frequency[w] + 0.5))
                           * n * 2.2 / (n + norm) for w, n in hits.items())

    ranked = sorted(matches, key=score, reverse=True)
    files = list(dict.fromkeys(item[3] for item in ranked))[:5]
    summary = "\n".join(f"{path.as_posix()}: {', '.join(outline[path][:8])}" for path in files if outline[path])
    summary = "\n\nSymbols\n" + summary[:450] if summary else ""
    result = ""
    for _, _, _, path, first, last, body in ranked:
        header = f"# [{path.as_posix()} lines {first}-{last}]\n"
        remaining = MAX_EXCERPT_CHARS - len(result) - len(summary) - len(header) - 2
        if remaining < 1:
            break
        if len(body) > remaining:
            if result or remaining < 40:
                continue
            body = body[:remaining - 1] + "…"
        result += header + body + "\n\n"
    return result.rstrip() + summary


def rpc(process, method, params, number=None):
    envelope = {"jsonrpc":"2.0","method":method,"params":params}
    if number is not None:
        envelope["id"]=number
    data = json.dumps(envelope).encode()
    process.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode()+data)
    process.stdin.flush()
    if number is None:
        return
    while True:
        length = 0
        while True:
            line = process.stdout.readline(500)
            if not line:
                raise ValueError("Language server disconnected.")
            if not line.strip():
                break
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        if not 0<length<=4_000_000:
            raise ValueError("Invalid language response.")
        packet = json.loads(process.stdout.read(length))
        if packet.get("id")==number:
            return packet.get("result") or []


class LanguageSession:
    def __init__(self):
        self.temp = tempfile.TemporaryDirectory(prefix="voices-lsp-")
        self.folder = Path(self.temp.name).resolve()
        self.files = {}
        self.opened = {}
        self.number = 0
        self.process = subprocess.Popen([sys.executable, "-I", "-m", "pylsp"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=scrub_environment(),
            cwd=Path(sys.executable).parent)

    def close(self):
        if self.process:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
        self.temp.cleanup()

    def request(self, method, params):
        self.number += 1
        return rpc(self.process, method, params, self.number)

    def query(self, files, target, method, line, column):
        # Content comparison detects same-size changes even on coarse timestamp filesystems.
        for path, text in files.items():
            if self.files.get(path) == text:
                continue
            copy = self.folder / path
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(text.encode())
            if path in self.opened:
                self.opened[path] += 1
                rpc(self.process, "textDocument/didChange", {
                    "textDocument": {"uri": copy.as_uri(), "version": self.opened[path]},
                    "contentChanges": [{"text": text}]})
        self.files = files
        if not self.number:
            self.request("initialize", {"rootUri": self.folder.as_uri(), "capabilities": {}, "processId": None})
            rpc(self.process, "initialized", {})
        uri = (self.folder / target).as_uri()
        if target not in self.opened:
            self.opened[target] = 1
            rpc(self.process, "textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": "python", "version": 1, "text": files[target]}})
        params = {"textDocument": {"uri": uri}}
        if method != "documentSymbol":
            params["position"] = {"line": line - 1, "character": column - 1}
        if method == "references":
            params["context"] = {"includeDeclaration": True}
        found = self.request("textDocument/" + method, params)
        allowed = {os.path.normcase(unquote((self.folder / path).as_uri())): path for path in files}
        results = []
        for item in (found if isinstance(found, list) else [found])[:100]:
            loc = item.get("location", item)
            path = allowed.get(os.path.normcase(unquote(loc.get("uri", uri))))
            if path is not None:
                results.append(dict(path=path.as_posix(), line=loc["range"]["start"]["line"] + 1,
                                    name=item.get("name", "")))
        return results


class LspPool:
    def __init__(self, idle=90, timeout=10):
        self.lock = threading.Lock()
        self.sessions = {}
        self.idle = idle
        self.timeout = timeout

    def evict(self, root):
        session, timer = self.sessions.pop(root)
        timer.cancel()
        session.close()

    def expire(self, root):
        with self.lock:
            if root in self.sessions and self.sessions[root][1] is threading.current_thread():
                self.evict(root)

    def close(self):
        with self.lock:
            for root in list(self.sessions):
                self.evict(root)

    def query(self, root, files, target, method, line, column):
        with self.lock:
            if root in self.sessions:
                old, timer = self.sessions[root]
                # A file disappearing from the visibility set also invalidates server caches.
                if old.files.keys() - files.keys() or old.process.poll() is not None:
                    self.evict(root)
            if root in self.sessions:
                session, timer = self.sessions.pop(root)
                timer.cancel()
            else:
                if len(self.sessions) >= 2:
                    self.evict(next(iter(self.sessions)))
                session = LanguageSession()

            expired = threading.Event()

            def abort():
                expired.set()
                if session.process and session.process.poll() is None:
                    session.process.kill()

            deadline = threading.Timer(self.timeout, abort)
            deadline.daemon = True
            deadline.start()
            try:
                results = session.query(files, target, method, line, column)
                if expired.is_set():
                    raise TimeoutError("Language server timed out.")
            except BaseException:
                session.close()
                raise
            finally:
                deadline.cancel()
            timer = threading.Timer(self.idle, self.expire, (root,))
            timer.daemon = True
            self.sessions[root] = session, timer
            timer.start()
            return results


POOL = LspPool()
atexit.register(POOL.close)


def navigate(root,args,checkpoint):
    path = ProjectPaths(root,checkpoint).resolve(args["path"])
    relative = path.relative_to(root)
    if not path.is_file() or path.stat().st_size>180_000:
        raise ValueError("Select a source file under 180 KB.")
    source = path.read_text(encoding="utf8")
    if "\0" in source or SECRET.search(source):
        raise ValueError("File may contain credentials.")
    op,line,col = args["operation"],args["line"],args["column"]
    if op=="diagnostics" and path.suffix==".py":
        try:
            ast.parse(source)
            return {"engine":"Python syntax","diagnostics":[]}
        except SyntaxError as error:
            return {"engine":"Python syntax","diagnostics":[{"line":error.lineno,"message":error.msg}]}
    suffixes = {".js", ".ts", ".tsx"} if path.suffix in {".js", ".ts", ".tsx"} else {path.suffix}
    files = dict(sources(root, checkpoint, suffixes, maximum=149))
    files[relative] = source
    if path.suffix==".py":
        try:
            hits = POOL.query(root, files, relative, op, line, col)
            if hits:
                return {"engine":"pylsp","locations":hits}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            pass
    lines = source.splitlines()
    token = next((m.group() for m in re.finditer(r"\w+",lines[line-1] if line<=len(lines) else "")
                  if m.start()<=col-1<m.end()),"")
    if op=="documentSymbol":
        token = "def|class|function|const|interface"
    if not token:
        return {"engine":"text","locations":[]}
    pattern = re.compile(r"\b(?:"+token+r")\b")
    hits = []
    for p, content in files.items():
        for n, text in enumerate(content.splitlines(), 1):
            if pattern.search(text):
                hits.append({"path": p.as_posix(), "line": n, "preview": text[:200]})
    if op == "definition":
        hits.sort(key=lambda item: token not in declarations(item["preview"]))
    return {"engine": "text", "locations": hits[:100]}
