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
    if risky_segment(command, argv) or (len(argv) == 1 and command_name in INTERPRETERS):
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


def segments(command, windows):
    # Both cmd.exe and /bin/sh support these two conditionals. Treat anything
    # ambiguous, including an operator within a quoted argument, as opaque.
    parts = re.split(r" *(&&|\|\|) *", command)
    parsed = [(part, tokenize(part, windows)) for part in parts[::2]]
    return parsed if len(parsed) <= 8 and all(argv for _, argv in parsed) else None


PYTHON_CHECKS = set("""
unittest pytest ruff mypy flake8 py_compile compileall doctest coverage evals.run evals.compare
""".split())


def risky_segment(command, argv):
    # Inspect parsed tokens too, so quotes or a Windows executable suffix
    # cannot hide a risky operation from the text-based approval hints.
    name = argv[0].casefold()
    if (name in DONT_REMEMBER or name in {"unlink", "shred", "remove-item", "ri", "clear-content",
            "format", "robocopy", "rsync", "ftp", "sftp", "telnet", "invoke-restmethod"}
            or inline_invocation(argv) or risk_flags(command) or risk_flags(" ".join(argv))):
        return True
    args = [arg.casefold() for arg in argv[1:]]
    if name == "git" and args and args[0] not in {"status", "log", "diff", "show", "rev-parse"}:
        return True
    if name in {"npx", "pipx", "telnet", "socat", "nc", "sftp", "ftp"}:
        return True
    if any(arg in {"install", "uninstall", "remove", "delete", "publish", "download"} for arg in args):
        return True
    if name in {"npm", "pnpm", "yarn", "pip", "pip3", "cargo", "go", "dotnet", "uv"} and any(
            arg in {"i", "add", "ci", "get", "restore", "update", "upgrade", "exec", "dlx"} for arg in args):
        return True
    for token in argv[1:]:
        value = token.split("=", 1)[-1].strip()
        if (value.startswith(("..", "/", "\\", "~", "@")) or ":" in value
                or re.search(r"(?:^|[\\/])\.\.(?:[\\/]|$)", token)
                or re.match(r"^-[a-zA-Z](?:\.\.|[\\/~])", token)):
            return True
    return False


def worktree_safe_command(command, windows=None):
    argv = tokenize(command, windows)
    if not argv or risky_segment(command, argv):
        return False
    name, *args = argv
    python = name in {"python", "python3", "py"}
    if python:
        if len(args) < 2 or args[0] != "-m" or args[1] not in PYTHON_CHECKS:
            return False
        name, args = args[1], args[2:]
    # Permit only known check options. Unknown flags can select another
    # executable, write output files, install dependencies or change scope.
    flags = {"-m", "-v", "-vv", "-vvv", "-q", "--quiet", "--verbose", "--help", "--version",
             "--", "--check", "--diff", "--check-only", "--noEmit", "--silent",
             "--no-cache", "--no-color", "--no-fix", "--disable-warnings", "--maxfail",
             "--strict", "--no-incremental", "--runInBand", "--no-restore", "--no-build",
             "--offline", "--locked", "--frozen", "--all-targets", "--all-features",
             "--short", "--stat", "--oneline", "--name-only", "--cached", "--staged",
             "--porcelain", "--branch", "--show-toplevel", "--abbrev-ref", "--no-patch",
             "-s", "--start-directory", "-p", "--pattern", "-t", "--top-level-directory",
             "-f", "--failfast", "--catch", "-b", "--buffer", "-x", "--exitfirst", "-k",
             "-l", "--showlocals", "--lf", "--last-failed", "--ff", "--failed-first",
             "--nf", "--co", "--collect-only", "--tb"}
    safe_kv = re.compile(r"--(?:tb=(?:auto|long|short|line|native|no)|(?:maxfail|durations)=\d+|color=(?:auto|yes|no))\Z")
    for arg in args:
        if safe_kv.fullmatch(arg):
            continue
        if not re.fullmatch(r"[\w./\\ +\-]+", arg) or arg.strip() != arg:
            return False
        if arg.startswith("-") and arg not in flags and not re.fullmatch(r"-\d+", arg):
            return False
    options = args[:args.index("--")] if "--" in args else args
    first = args[0] if args else ""
    if name == "ruff":
        return first in {"check", "version"} or (first == "format" and "--check" in options)
    if name in {"black", "isort"}:
        return "--check" in options or "--diff" in options or (name == "isort" and "--check-only" in options)
    if name == "tsc":
        return "--noEmit" in options and "false" not in args
    if name == "vitest":
        return first == "run"
    if name == "node":
        return first == "--check" and len(args) > 1 and all(not a.startswith("-") for a in args[1:])
    if name in {"npm", "pnpm", "yarn"}:
        return first == "test" or (first == "run" and len(args) > 1 and
                                   args[1] in {"test", "lint", "check", "typecheck", "build"})
    if name == "coverage":
        return not args or first in {"report", "--version"} or (
            first == "run" and args[1:3] in (["-m", "pytest"], ["-m", "unittest"]))
    if name == "cargo":
        return first in {"test", "check", "clippy"}
    if name == "go":
        return first in {"test", "vet", "build"}
    if name == "dotnet":
        return first in {"test", "build"}
    if name == "git":
        return first in {"status", "diff", "log", "show", "rev-parse"}
    return python or name in {"pytest", "mypy", "flake8", "pyright", "eslint", "jest"}


def evaluate(name, command="", rules=None, grants=(), windows=None, runner=None, worktree=False):
    if name == "delete_file":
        return "ask", ""
    if name != "run_command":
        return "allow", ""
    docker = bool(runner and runner["kind"] == "docker")
    windows = (os.name == "nt" and not docker) if windows is None else windows
    parsed = segments(command, windows)
    if parsed is None:
        return "ask", ""
    rules = rules or {}
    for rule in rules.get("deny", []):
        if any(matches(rule, argv) for _, argv in parsed):
            return "deny", f"rule: {label(rule)} (project)"
    scope = runner if runner and (docker or runner.get("revision")) else None
    candidates = [(rule, source) for source, entries in (("project", rules.get("allow", [])), ("task", grants))
                  for rule in entries if rule.get("runner") == scope]
    if any(risky_segment(part, argv) for part, argv in parsed):
        return "ask", ""
    if docker:
        for rule, source in candidates:
            if rule.get("type") == "exact" and rule.get("command") == command:
                return "allow", f"rule: {label(rule)} ({source})"
        if working_directory_command(command, windows):
            return "allow", "built-in: working directory"
        return "ask", ""

    reasons = []
    for part, argv in parsed:
        if working_directory_command(part, windows):
            reasons.append("built-in: working directory")
        elif worktree and worktree_safe_command(part, windows):
            reasons.append("built-in: safe worktree check")
        else:
            for rule, source in candidates:
                if matches(rule, argv):
                    reasons.append(f"rule: {label(rule)} ({source})")
                    break
            else:
                return "ask", ""
    return "allow", ", ".join(dict.fromkeys(reasons))


def working_directory_command(command, windows=None):
    windows = os.name == "nt" if windows is None else windows
    return command.strip() == ("cd" if windows else "pwd")


def invocation_grant(prefix):
    rule = suggest_rule(prefix)
    argv = tokenize(prefix)
    if not rule or not headless_command(prefix):
        raise ValueError("Use a simple, non-deleting command prefix with its subcommand or script.")
    return {"type": "prefix", "argv": argv}


def headless_command(command, windows=None):
    argv = tokenize(command, windows)
    if not argv or suggest_rule(command, windows) is None:
        return False
    name, *args = (token.casefold() for token in argv)
    if name in {"unlink", "shred", "remove-item", "ri", "clear-content", "format", "robocopy", "rsync",
                "find", "findstr.exe", "xargs", "env", "busybox", "make", "ninja"}:
        return False
    if name == "git":
        return bool(args and args[0] in {"status", "log", "diff", "show", "rev-parse"})
    return "deletes files" not in risk_flags(command)


def label(rule):
    if rule["type"] == "exact":
        return rule["command"]
    return " ".join(shlex.quote(value) for value in rule["argv"])


def runner_rule(command, runner):
    if runner["kind"] == "docker":
        parsed = segments(command, False)
        if runner["network"] or not parsed or any(
            not headless_command(part, windows=False) for part, _ in parsed
        ):
            return None
        return {"type": "exact", "command": command, "runner": runner}
    rule = suggest_rule(command)
    if rule and runner.get("revision"):
        rule["runner"] = runner
    return rule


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
                       and ((rule.get("type") == "prefix" and isinstance(rule.get("argv"), list)
                       and rule["argv"] and all(isinstance(token, str) for token in rule["argv"]))
                       or (kind == "allow" and rule.get("type") == "exact"
                           and isinstance(rule.get("command"), str) and isinstance(rule.get("runner"), dict)))]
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
                data["projects"].setdefault(key, {}).update(rules)
                self._save(data)

    def worktree_auto(self, project):
        with RULE_LOCK:
            value = self._load(recover=False)["projects"].get(self._key(project), {})
            return value.get("worktree_auto", True) is True

    def set_worktree_auto(self, project, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("Expected a boolean worktree setting.")
        with RULE_LOCK:
            data = self._load(recover=False)
            data["projects"].setdefault(self._key(project), {})["worktree_auto"] = enabled
            self._save(data)

    def runner(self, project):
        with RULE_LOCK:
            value = self._load(recover=False)["projects"].get(self._key(project), {})
            return value.get("runner", {"kind": "local"}) if isinstance(value, dict) else {"kind": "local"}

    def set_runner(self, project, config):
        with RULE_LOCK:
            data, key = self._load(recover=False), self._key(project)
            value = data["projects"].setdefault(key, {})
            old = value.get("runner", {"kind": "local"})
            revision = old.get("revision", 0)
            if {k: v for k, v in old.items() if k != "revision"} != config:
                config = {**config, "revision": revision + 1}
                value["runner"] = config
                self._save(data)
                return config
            return old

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
                        data["projects"].setdefault(key, {}).update(rules)
                        self._save(data)
                        return
            raise ValueError("This command rule no longer exists.")
