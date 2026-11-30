"""Visibility for structured tools and project context."""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import batched
from pathlib import Path

from git_tools import git_ignored, git_top

APP_DATA = Path(__file__).resolve().parent
PRIVATE_APP_PATHS = {"memory", "profiles", "temp", "goals.json", "projects.json",
                     "projects_cache.json", "context_stash.txt"}
PROTECTED = {".git", ".aws", ".ssh", ".codex", ".agents"}
GENERATED = {".venv", "venv", "env", "node_modules", "__pycache__", "dist", "build",
             ".next", ".pytest_cache", ".mypy_cache", "coverage", "target", ".dart_tool", ".gradle"}
ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
_WORKTREE = ContextVar("voices_owned_worktree", default=None)


@contextmanager
def owned_worktree(checkout, origin):
    token = _WORKTREE.set((checkout, origin))
    try:
        yield
    finally:
        _WORKTREE.reset(token)


def scoped_private_path(path):
    ownership = _WORKTREE.get()
    if ownership and path.is_relative_to(ownership[0]):
        checkout, origin = ownership
        return private_app_path(origin / path.relative_to(checkout))
    return private_app_path(path)


def private_app_path(path):
    if not path.is_relative_to(APP_DATA):
        return False
    parts = path.relative_to(APP_DATA).parts
    return bool(parts and (parts[0].casefold() in PRIVATE_APP_PATHS
                           or parts[0].casefold().startswith("goals.json.")))


def protected(part):
    name = part.casefold()
    return (name in PROTECTED or name == "credentials.json" or name.startswith("secrets.")
            or name.endswith((".pem", ".key", ".pfx", ".p12"))
            or (name.startswith(".env") and name not in ENV_TEMPLATES))


class ProjectPaths:
    def __init__(self, root, checkpoint=lambda: None, *, repo=None):
        self.root = Path(root).resolve()
        self.checkpoint = checkpoint
        self.repo = repo
        if repo is None:
            try:
                self.repo = git_top(self.root, checkpoint)
            except ValueError as exc:
                if "Git is unavailable" not in str(exc) and "not in a Git work tree" not in str(exc):
                    raise

    def candidates(self, values):
        """Check names and real paths before consulting Git ignore rules in batches."""
        accepted = {}
        generated_checks = {}
        ignore_checks = {}
        for value in values:
            self.checkpoint()
            path = Path(value)
            if path.anchor or any(
                part == ".." or ":" in part or (
                    os.name == "nt" and (part.endswith((" ", ".")) or Path(part).is_reserved())
                ) for part in path.parts
            ):
                continue
            requested = self.root / path
            try:
                resolved = requested.resolve()
                if not resolved.is_relative_to(self.root):
                    continue
                if any(p.is_symlink() or p.is_junction() for p in (
                    self.root.joinpath(*path.parts[:end]) for end in range(1, len(path.parts) + 1)
                )):
                    continue
            except (OSError, RuntimeError):
                continue
            if any(scoped_private_path(p) or any(map(protected, p.parts[1:]))
                   for p in (requested, resolved)):
                continue
            selected_paths = (requested.relative_to(self.root), resolved.relative_to(self.root))
            if any(p.parts and p.parts[0].casefold() in GENERATED for p in selected_paths):
                continue
            if self.repo is not None:
                repo_paths = {p.relative_to(self.repo) for p in (requested, resolved)}
                if any(p.parts and p.parts[0].casefold() in GENERATED for p in repo_paths):
                    continue
                generated_checks[value] = {
                    Path(*p.parts[:index + 1]).as_posix() + "/"
                    for p in repo_paths for index, part in enumerate(p.parts)
                    if part.casefold() in GENERATED
                }
                ignore_checks[value] = set()
                for p in repo_paths:
                    if p.parts:
                        ignore_path = p.parent if p.name.casefold() in ENV_TEMPLATES else p
                        if ignore_path.parts:
                            suffix = "/" if ignore_path != p or resolved.is_dir() else ""
                            ignore_checks[value].add(ignore_path.as_posix() + suffix)
            accepted[value] = resolved
        if self.repo is None:
            return accepted
        ignored = git_ignored(self.repo, sorted(set().union(*ignore_checks.values())), self.checkpoint)
        ignored_generated = git_ignored(self.repo, sorted(set().union(*generated_checks.values())),
                                        self.checkpoint, include_tracked=True)
        return {value: path for value, path in accepted.items()
                if ignored.isdisjoint(ignore_checks[value])
                and ignored_generated.isdisjoint(generated_checks[value])}

    def resolve(self, value):
        accepted = self.candidates([value])
        if value not in accepted:
            raise ValueError("Path is outside the project or protected. Voices application data, symlinks "
                             "and junctions are excluded.")
        return accepted[value]

    def walk(self, base):
        def entries(directories):
            for directory in directories:
                self.checkpoint()
                try:
                    children = sorted(directory.iterdir())
                except OSError:
                    continue
                yield from (child.relative_to(self.root) for child in children)

        pending = [base]
        while pending:
            directories, pending = pending, []
            for batch in batched(entries(directories), 256):
                for path in self.candidates(batch).values():
                    if path.is_dir():
                        pending.append(path)
                    else:
                        yield path


def resolve_path(root, value):
    return ProjectPaths(root).resolve(value)
