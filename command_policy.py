"""Conservative command approvals and project-scoped remembered rules."""

import hashlib
import json
import os
import re
import shlex
import tempfile
import threading
from pathlib import Path

UNSAFE_CHARACTERS = frozenset("&|;<>(){}$%^!`")
DONT_REMEMBER = frozenset("""
rm del erase rmdir rd curl wget powershell pwsh cmd bash sh zsh fish sudo ssh scp
""".split())
INTERPRETERS = {"python", "python3", "py", "node", "ruby", "perl", "php", "deno", "bun"}
INLINE_FLAGS = {"-c", "-e", "/c", "--command", "--eval", "-encodedcommand", "-command"}
RULE_LOCK = threading.RLock()


def tokenize(command, windows=None):
    windows = os.name == "nt" if windows is None else windows
    if not command or any(char in UNSAFE_CHARACTERS or not char.isprintable() for char in command):
        return None
    if windows:
        # Accept only clean quote boundaries that cmd.exe and common argv parsers agree on.
        if not re.fullmatch(r' *(?:"[^"\x27]*"|[^ "\x27]+)(?: +(?:"[^"\x27]*"|[^ "\x27]+))* *', command):
            return None
        quoted = re.findall(r'"([^"]*)"|([^ "]+)', command)
        if any(value.endswith("\\") for value, bare in quoted if not bare):
            return None
        argv = [bare or value for value, bare in quoted]
        argv[0] = re.sub(r"\.(?:exe|cmd|bat)$", "", argv[0].lower())
    else:
        # Quoting or expanding a wildcard must never change the meaning of a saved prefix.
        if any(char in command for char in "\\*?[]~#"):
            return None
        try:
            argv = shlex.split(command)
        except ValueError:
            return None
    if not argv or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*", argv[0]):
        return None
    return argv


def suggest_rule(command, windows=None):
    argv = tokenize(command, windows)
    if not argv or argv[0].casefold() in DONT_REMEMBER:
        return None
    command_name = argv[0].casefold()
    if inline_invocation(argv) or (len(argv) == 1 and command_name in INTERPRETERS):
        return None
    if command_name in ("python", "python3", "py") and argv[1:2] == ["-m"]:
        depth = 3
    elif command_name in ("npm", "pnpm", "yarn") and argv[1:2] == ["run"]:
        depth = 3
    elif command_name in ("git", "cargo", "go"):
        depth = 2
    elif len(argv) >= 2 and argv[1].startswith("-") and any(
        not item.startswith("-") for item in argv[2:]
    ):
        # A flag-only prefix would authorize unrelated positional operations.
        return None
    else:
        depth = 2 if len(argv) > 1 else 1
    if len(argv) < depth or (depth > 1 and command_name in ("git", "cargo", "go") and argv[1].startswith("-")):
        return None
    if depth == 3 and not re.fullmatch(r"[A-Za-z0-9_.:-]+", argv[2]):
        return None
    return {"type": "prefix", "argv": argv[:depth]}


def inline_invocation(argv):
    flags = [item.casefold().split("=", 1)[0] for item in argv[1:]]
    return any(flag in INLINE_FLAGS or flag.startswith(("-c", "-e", "/c")) for flag in flags)


def matches(rule, argv):
    prefix = rule.get("argv", [])
    return bool(prefix) and rule.get("type") == "prefix" and argv[:len(prefix)] == prefix


def evaluate(name, command="", rules=None, grants=(), windows=None):
    if name == "delete_file":
        return "ask", ""
    if name != "run_command":
        return "allow", ""
    windows = os.name == "nt" if windows is None else windows
    argv = tokenize(command, windows)
    if argv is None:
        return "ask", ""
    rules = rules or {}
    for kind, source, candidates in (("deny", "project", rules.get("deny", [])),
                                     ("allow", "project", rules.get("allow", [])),
                                     ("allow", "task", grants)):
        for rule in candidates:
            if matches(rule, argv) and (kind == "deny" or not inline_invocation(argv)):
                return kind, f"rule: {label(rule)} ({source})"
    # Use only an exact shell built-in that prints the working directory. Git
    # operations have dedicated structured tools with protected-path filtering.
    if working_directory_command(command, windows):
        return "allow", "built-in: working directory"
    return "ask", ""


def working_directory_command(command, windows=None):
    windows = os.name == "nt" if windows is None else windows
    return command.strip() == ("cd" if windows else "pwd")


def invocation_grant(prefix):
    rule = suggest_rule(prefix)
    argv = tokenize(prefix)
    if not rule or not headless_command(prefix):
        raise ValueError("Use a simple, non-deleting command prefix with its subcommand or script.")
    return {"type": "prefix", "argv": argv}


def headless_command(command):
    argv = tokenize(command)
    if not argv or suggest_rule(command) is None:
        return False
    name, *args = (token.casefold() for token in argv)
    if name in {"unlink", "shred", "remove-item", "ri", "clear-content", "format", "robocopy", "rsync",
                "find", "findstr.exe", "xargs", "env", "busybox", "make", "ninja"}:
        return False
    if name == "git":
        return bool(args and args[0] in {"status", "log", "diff", "show", "rev-parse"})
    return "deletes files" not in risk_flags(command)


def label(rule):
    return " ".join(shlex.quote(value) for value in rule["argv"])


def risk_flags(command):
    text = command.casefold()
    flags = []
    if re.search(r"(?:^|[ &|;])(?:rm|del|erase|rmdir|rd|git +clean)(?= |$)", text):
        flags.append("deletes files")
    if re.search(r"\bgit +(reset +--hard|push +.*--force|rebase)\b", text):
        flags.append("rewrites history")
    if re.search(r"\b(?:curl|wget|invoke-webrequest|git +(push|pull|fetch|clone)|(?:pip|npm) +install)\b", text):
        flags.append("network")
    if re.search(r"\b(?:pip|npm|pnpm|yarn|cargo|winget) +(?:add|install)\b", text):
        flags.append("installs packages")
    if re.search(r"\b(?:cmd|powershell|pwsh|sh|bash|python|node)\S* +(?:-c|-e|/c|-command|--eval)(?: |$)", text):
        flags.append("runs a shell/interpreter inline")
    if re.search(r'(?:^|\s|["\x27])(?:[a-z]:[\\/]|[\\/]|\.\.(?:[\\/]|\s|$))', text):
        flags.append("touches paths outside the project")
    return flags


def rule_id(kind, rule):
    return hashlib.sha256(json.dumps([kind, rule], sort_keys=True).encode()).hexdigest()[:24]


class Permissions:
    def __init__(self, path):
        self.path = Path(path)

    def _load(self, *, recover=True):
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                data = json.load(stream)
            if (not isinstance(data, dict) or data.get("version") != 1
                    or not isinstance(data.get("projects"), dict)):
                raise ValueError("Invalid permissions format.")
            return data
        except FileNotFoundError:
            pass
        except (UnicodeError, ValueError):
            if not recover:
                raise ValueError("The saved command rules are malformed. Repair them before granting a prefix.")
            try:
                os.replace(self.path, self.path.with_suffix(".json.bak"))
            except FileNotFoundError:
                pass
        return {"version": 1, "projects": {}}

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, encoding="utf-8", mode="w", delete=False) as temp:
            candidate = Path(temp.name)
            json.dump(data, temp, indent=2)
        try:
            os.replace(candidate, self.path)
        finally:
            candidate.unlink(missing_ok=True)

    @staticmethod
    def _key(project):
        return os.path.normcase(str(Path(project).resolve()))

    @staticmethod
    def _rules(data, key):
        value = data["projects"].get(key)
        return {kind: [rule for rule in value.get(kind, []) if isinstance(rule, dict)
                       and rule.get("type") == "prefix" and isinstance(rule.get("argv"), list)
                       and rule["argv"] and all(isinstance(token, str) for token in rule["argv"])]
                if isinstance(value, dict) and isinstance(value.get(kind), list) else []
                for kind in ("allow", "deny")}

    def rules(self, project):
        with RULE_LOCK:
            return self._rules(self._load(), self._key(project))

    def read_denials(self, project):
        return self._rules(self._load(recover=False), self._key(project))["deny"]

    def add(self, project, rule):
        with RULE_LOCK:
            data, key = self._load(), self._key(project)
            rules = self._rules(data, key)
            if rule not in rules["allow"]:
                rules["allow"].append(rule)
                data["projects"][key] = rules
                self._save(data)

    def listing(self, project):
        return [{"id": rule_id(kind, rule), "kind": kind, "label": label(rule)}
                for kind, rules in self.rules(project).items() for rule in rules]

    def remove(self, project, identifier):
        with RULE_LOCK:
            data, key = self._load(), self._key(project)
            rules = self._rules(data, key)
            for kind, entries in rules.items():
                for index, rule in enumerate(entries):
                    if rule_id(kind, rule) == identifier:
                        entries.pop(index)
                        data["projects"][key] = rules
                        self._save(data)
                        return
            raise ValueError("This command rule no longer exists.")
