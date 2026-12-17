"""Owned task checkouts and revision-pinned review operations."""

import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID

from git_tools import git, git_top, paths_from_git
from project_paths import GENERATED, ProjectPaths, owned_worktree, protected, scoped_private_path

OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
DIFF = ["--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "--ignore-submodules=none"]
PATCH_LIMIT = 4_000_000
PAGE_SIZE = 24_000
FILE_LIMIT = 1000
ACTIVE = {"queued", "running", "waiting", "question", "cancelling"}
TERMINAL_REVIEW = {"ready", "empty", "blocked", "kept", "applied", "discarded", "attention"}


class ReviewError(ValueError):
    pass


def idle():
    pass


def project_repo(project):
    try:
        top = git_top(project, idle)
    except ValueError as exc:
        if "not in a Git work tree" not in str(exc) and "Git is unavailable" not in str(exc):
            raise
        if any((parent / ".git").exists() for parent in (project, *project.parents)):
            raise ReviewError("Git could not inspect this checkout. Fix Git access before starting an edit task.") from exc
        return None
    if not project.is_relative_to(top):
        raise ReviewError("Git's root is outside the selected filesystem tree.")
    return top


class Worktrees:
    def __init__(self, home, transaction):
        self.home = home.absolute()
        self.transaction = transaction

    def get(self, task, db=None):
        if db is None:
            with self.transaction(write=False) as connection:
                return self.get(task, connection)
        row = db.execute("SELECT data FROM task_reviews WHERE task = ?", (task,)).fetchone()
        return json.loads(row["data"]) if row else None

    def save(self, review, db=None):
        if db is None:
            with self.transaction() as connection:
                self.save(review, connection)
            return
        review["updated"] = time.time()
        db.execute("INSERT OR REPLACE INTO task_reviews VALUES (?, ?)", (review["task"], json.dumps(review)))

    @staticmethod
    def summary(review):
        return {key: review[key] for key in ("state", "base", "tip", "branch", "message")}

    def command(self, root, *args, checkpoint=idle, limit=PATCH_LIMIT, allow_clip=False, write=False,
                stdin=None, index=None):
        hooks = None
        if write:
            hooks = self.home / "no-hooks"
            self.safe_home()
            hooks.mkdir(exist_ok=True)
        raw, clipped = git(root, list(args), checkpoint, limit, hooks_dir=hooks, stdin=stdin, index=index)
        if clipped and not allow_clip:
            raise ReviewError("Git output exceeded the review limit.")
        return raw

    def text(self, root, *args, **options):
        return self.command(root, *args, **options).decode("utf-8").rstrip("\r\n")

    def rev(self, root, ref="HEAD", **options):
        value = self.text(root, "rev-parse", "--verify", "--end-of-options", ref, limit=128, **options)
        if not OID.fullmatch(value):
            raise ReviewError("Git did not resolve the expected revision.")
        return value

    def common(self, root):
        path = self.text(root, "rev-parse", "--path-format=absolute", "--git-common-dir", limit=16_384)
        return Path(path).resolve(strict=True)

    def origin_branch(self, root):
        try:
            return self.text(root, "symbolic-ref", "--quiet", "HEAD", limit=16_384)
        except ValueError:
            return None

    def describe(self, task, project):
        selected = Path(project).resolve(strict=True)
        if str(selected) != project:
            raise ReviewError("The selected project folder moved.")
        origin = project_repo(selected)
        if origin is None:
            return None
        try:
            base = self.rev(origin)
        except ValueError:
            raise ReviewError("Create the repository's first commit before starting a Git edit task.") from None
        return {"task": task, "origin": str(origin), "common": str(self.common(origin)),
                "folder": selected.relative_to(origin).as_posix(), "base": base, "tip": None,
                "branch": f"voices/task-{UUID(task).hex}", "origin_branch": self.origin_branch(origin),
                "state": "creating", "message": "Creating the task worktree."}

    def next_turn(self, task, project, previous, db, branch_from=None):
        if branch_from:
            source = self.get(branch_from, db)
            if (previous or not source or not source["tip"] or
                    Path(source["origin"]) / source["folder"] != Path(project)):
                raise ReviewError("Choose a checkpoint from this project in a fresh chat.")
            new = self.describe(task, project)
            if not new or new["common"] != source["common"]:
                raise ReviewError("The repository has changed.")
            new.update(start_tip=source["tip"], turn_base=source["tip"],
                       base=source["base"], initial_base=source.get("initial_base", source["base"]))
            return new
        if not previous:
            return self.describe(task, project)
        if previous["state"] not in {"ready", "empty", "kept", "applied"} or not previous["tip"]:
            raise ReviewError("Finish or review this workspace before starting another edit.")
        origin = self.ensure_origin(previous)
        if origin / previous["folder"] != Path(project):
            raise ReviewError("The workspace root changed.")
        self.pinned_checkout(previous, origin, previous["tip"])
        base = previous["tip"] if previous["state"] == "applied" else previous["base"]
        new = {k: previous[k] for k in ("common","origin","folder","branch","origin_branch")}
        new.update(task=task, owner=previous.get("owner", previous["task"]), base=base,
                   initial_base=previous.get("initial_base", previous["base"]), turn_base=previous["tip"],
                   state="open", tip=None, kept=previous.get("kept", False), message="Continuing this chat's workspace.")
        previous.update(state="historical", message="Earlier checkpoint. Review the latest turn to apply changes.")
        self.save(previous, db)
        return new

    def safe_home(self):
        if self.home.resolve() != self.home:
            raise ReviewError("The private worktree directory moved.")
        self.home.mkdir(parents=True, exist_ok=True)
        if self.home.resolve(strict=True) != self.home:
            raise ReviewError("The private worktree directory moved.")

    def checkout(self, review):
        return self.home / UUID(review.get("owner", review["task"])).hex

    def ensure_origin(self, review):
        origin = Path(review["origin"])
        if (not origin.is_dir() or origin.resolve() != origin or project_repo(origin) != origin
                or self.common(origin) != Path(review["common"])):
            raise ReviewError("The original Git checkout moved or is unavailable.")
        return origin

    @contextmanager
    def lock(self, review):
        origin = self.ensure_origin(review)
        lockfile = Path(review["common"]) / "voices-review-lock.sqlite3"
        if lockfile.is_symlink() or lockfile.is_junction():
            raise ReviewError("The repository review lock has an unexpected location.")
        try:
            connection = sqlite3.connect(lockfile, timeout=3)
            with closing(connection):
                try:
                    connection.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as exc:
                    raise ReviewError("Another review operation is using this repository.") from exc
                yield origin
        except sqlite3.Error as exc:
            raise ReviewError("The repository review lock could not be opened.") from exc

    def list_worktrees(self, origin):
        raw = self.command(origin, "worktree", "list", "--porcelain", "-z")
        records = {}
        for item in raw.split(b"\0\0"):
            fields = item.decode("utf-8", errors="surrogateescape").strip("\0").split("\0")
            if fields and fields[0].startswith("worktree "):
                directory = Path(fields[0][len("worktree "):])
                branch = next((field[len("branch "):] for field in fields if field.startswith("branch ")), None)
                records[directory] = branch
        return records

    def validate_checkout(self, review, origin):
        path = self.checkout(review)
        branch = f"refs/heads/{review['branch']}"
        if (not path.is_dir() or path.resolve() != path or self.list_worktrees(origin).get(path) != branch
                or self.common(path) != Path(review["common"]) or self.origin_branch(path) != branch):
            raise ReviewError("The owned worktree or its task branch is missing or has changed.")
        return path

    def open_checkout(self, review, origin):
        if review["state"] not in {"open", "ready", "empty", "blocked", "kept", "applied"}:
            raise ReviewError("This task worktree is unavailable.")
        return self.validate_checkout(review, origin)

    def work_status(self, root, *, ignored=False):
        raw = self.command(root, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                           "--ignore-submodules=none", "--ignored=matching" if ignored else "--ignored=no")
        rows = paths_from_git(raw)
        if len(rows) > FILE_LIMIT:
            raise ReviewError("Too many changed paths to review safely.")
        return rows

    def task_status(self, review, checkout):
        folder = Path(review["folder"])
        visible = []
        with owned_worktree(checkout, Path(review["origin"])):
            for entry in self.work_status(checkout, ignored=True):
                path = Path(entry[3:])
                if scoped_private_path(checkout / path) or any(map(protected, path.parts)):
                    raise ReviewError("Protected changes block application.")
                if entry.startswith("!!"):
                    continue
                if entry.startswith("??") and path.is_relative_to(folder):
                    scoped = path.relative_to(folder)
                    if any(p.parts and p.parts[0].casefold() in GENERATED for p in (path, scoped)):
                        continue
                visible.append(entry)
        return visible

    def ensure_checkout(self, review, checkpoint):
        with self.lock(review) as origin:
            path = self.checkout(review)
            if review["state"] in {"discarded", "attention"}:
                raise ReviewError(review["message"])
            first = review["state"] == "creating"
            if first and not path.exists():
                registered = self.list_worktrees(origin)
                if path in registered or f"refs/heads/{review['branch']}" in registered.values():
                    raise ReviewError("A partial worktree creation needs manual review.")
                self.safe_home()
                self.command(origin, "worktree", "add", "--no-track", "-b", review["branch"], str(path),
                             review.get("start_tip", review["base"]), write=True, checkpoint=checkpoint)
            path = self.validate_checkout(review, origin)
            execution = path / review["folder"]
            if not execution.is_dir() or execution.resolve() != execution:
                raise ReviewError("The selected folder is missing at the recorded commit.")
            with owned_worktree(path, origin):
                ProjectPaths(execution, checkpoint, repo=path).resolve(".")
            dirty = bool(self.work_status(origin)) if first else False
            if first:
                review.update(state="open", message="Task changes are isolated in a private worktree.")
                self.save(review)
            return path, execution, dirty

    @staticmethod
    def assert_visible(review, checkout, paths):
        folder = Path(review["folder"])
        paths = {Path(name) for name in paths}
        if any(not path.is_relative_to(folder) for path in paths):
            raise ReviewError("Changes outside the selected project folder block application.")
        with owned_worktree(checkout, Path(review["origin"])):
            policy = ProjectPaths(checkout / folder, repo=checkout)
            relative = [path.relative_to(folder) for path in paths]
            if len(policy.candidates(relative)) != len(relative):
                raise ReviewError("Protected or unreviewable changes block application.")

    def changes(self, review, checkout, tip):
        base = review["base"]
        ancestor = self.text(checkout, "merge-base", base, tip, limit=128)
        if ancestor != base:
            raise ReviewError("The task branch no longer descends from its recorded base.")
        if tip != base:
            historical = self.command(checkout, "log", "--format=", "--name-only", "-m", "--no-renames",
                                      "--no-ext-diff", "--no-textconv", "-z", f"{base}..{tip}", "--")
            self.assert_visible(review, checkout, filter(None, paths_from_git(historical)))
        raw = self.command(checkout, "diff", *DIFF, "--raw", "-z", base, tip, "--")
        entries = paths_from_git(raw)
        if len(entries) % 2 or len(entries) // 2 > FILE_LIMIT:
            raise ReviewError("The task diff has too many paths or an unsupported entry.")
        names = []
        for meta, name in zip(entries[::2], entries[1::2], strict=True):
            modes = meta.removeprefix(":").split()[:2]
            if len(modes) != 2 or any(mode not in ("000000", "100644", "100755") for mode in modes):
                raise ReviewError("Changes involving links or submodules block application.")
            names.append(name)
        self.assert_visible(review, checkout, names)
        return names

    def checkpoint(self, review, checkpoint=idle):
        with self.lock(review) as origin:
            checkpoint()
            review = self.get(review["task"])
            if review["state"] in TERMINAL_REVIEW:
                return review
            try:
                checkout = self.validate_checkout(review, origin)
                tip = self.rev(checkout)
                self.changes(review, checkout, tip)
                pending = [entry[3:] for entry in self.task_status(review, checkout)]
                self.assert_visible(review, checkout, pending)
                if pending:
                    # Stage exactly the disclosed paths. Use stdin to avoid Windows argv limits.
                    with tempfile.TemporaryFile() as listing:
                        listing.write(b"\0".join(os.fsencode(name) for name in pending) + b"\0")
                        listing.seek(0)
                        self.command(checkout, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
                                     write=True, stdin=listing, checkpoint=checkpoint)
                    staged = self.command(checkout, "diff", *DIFF, "--cached", "--name-only", "-z")
                    self.assert_visible(review, checkout, paths_from_git(staged))
                    if staged:
                        self.command(checkout, "-c", "user.name=Voices", "-c", "user.email=voices@localhost",
                                     "commit", "--no-gpg-sign", "-m", "Checkpoint Voices task", write=True,
                                     checkpoint=checkpoint)
                    tip = self.rev(checkout)
                if self.task_status(review, checkout):
                    raise ReviewError("Changes arrived during checkpointing. Review the task branch manually.")
                names = self.changes(review, checkout, tip)
                binary = self.binary_paths(checkout, review["base"], tip)
                preview = self.command(checkout, "diff", *DIFF, "--full-index", review["base"], tip, "--",
                                       allow_clip=True)
                truncated = len(preview) >= PATCH_LIMIT
                representable = preview.decode("utf-8", errors="replace").encode("utf-8") == preview
                state = "blocked" if binary or truncated or not representable else "ready" if names else "empty"
                message = {"blocked": ("The patch exceeds the review limit and requires manual application."
                                       if truncated else "Binary or non-UTF-8 changes require manual application."),
                           "ready": "Review the checkpoint before applying changes.",
                           "empty": "The task branch has no changes to apply."}[state]
                review.update(state=state, tip=tip, message=message, files=names, binary=binary, truncated=truncated)
            except (ValueError, OSError) as exc:
                message = str(exc) if isinstance(exc, ReviewError) else "Git could not checkpoint the task safely."
                review.update(state="blocked", message=message)
            checkpoint()
            self.save(review)
            return review

    def binary_paths(self, checkout, base, tip):
        stats = self.command(checkout, "diff", *DIFF, "--numstat", "-z", base, tip, "--")
        return [entry.split("\t", 2)[2] for entry in paths_from_git(stats) if entry.startswith("-\t-\t")]

    def pinned_checkout(self, review, origin, tip):
        checkout = self.validate_checkout(review, origin)
        if not tip or tip != review["tip"] or self.rev(checkout) != tip or self.task_status(review, checkout):
            raise ReviewError("The task branch changed. Review its current state before proceeding.")
        return checkout

    def view(self, review, page):
        if not isinstance(page, int) or not 0 <= page <= PATCH_LIMIT // PAGE_SIZE:
            raise ReviewError("Choose a valid diff page.")
        result = {**self.summary(review), "files": [], "binary": [], "commits": [], "diffstat": "",
                  "patch": "", "page": page, "next_page": None, "origin_head": None, "can_apply": False,
                  "truncated": False, "has_worktree": False}
        if not review["tip"] or review["state"] in {"discarded", "attention", "applying", "discarding"}:
            if review["state"] in {"open", "blocked"}:
                try:
                    self.open_checkout(review, self.ensure_origin(review))
                except (OSError, ValueError):
                    pass
                else:
                    result["has_worktree"] = True
            return result

        with self.lock(review) as origin:
            historical = review["state"] == "historical"
            checkout = self.validate_checkout(review, origin) if historical else self.pinned_checkout(review, origin, review["tip"])
            result["has_worktree"] = True
            base, tip = review["base"], review["tip"]
            result["files"] = self.changes(review, checkout, tip)
            result["binary"] = self.binary_paths(checkout, base, tip)
            result["diffstat"] = self.text(checkout, "diff", *DIFF, "--stat", base, tip, "--", limit=128_000)
            commits = self.text(checkout, "rev-list", "--max-count=100", f"{base}..{tip}", "--", limit=16_384)
            result["commits"] = commits.splitlines()
            raw = self.command(checkout, "diff", *DIFF, "--full-index", base, tip, "--", allow_clip=True)
            patch = raw.decode("utf-8", errors="replace")
            start, stop = page * PAGE_SIZE, (page + 1) * PAGE_SIZE
            result.update(patch=patch[start:stop], next_page=page + 1 if len(patch) > stop else None,
                          truncated=len(raw) >= PATCH_LIMIT,
                          origin_head=self.rev(origin), origin_branch=self.origin_branch(origin))
            result["can_apply"] = (not review.get("snapshot") and review["state"] in {"ready", "kept"} and result["origin_branch"] is not None
                                   and result["origin_branch"] == review["origin_branch"] and bool(result["files"])
                                   and not result["truncated"] and not result["binary"])
            return result

    def index_path(self, origin):
        location = self.text(origin, "rev-parse", "--path-format=absolute", "--git-path", "index", limit=16_384)
        directory = self.text(origin, "rev-parse", "--absolute-git-dir", limit=16_384)
        path = Path(location)
        if path.parent.resolve() != Path(directory).resolve() or path.resolve(strict=True) != path:
            raise ReviewError("The origin index is in an unexpected location.")
        return path

    def clean_origin(self, review, origin, head):
        if (not head or self.rev(origin) != head or not review["origin_branch"]
                or self.origin_branch(origin) != review["origin_branch"]):
            raise ReviewError("The origin branch or HEAD changed. Open a fresh review on the original branch.")
        if self.work_status(origin):
            raise ReviewError("The origin index and working tree must be clean before applying.")
        entries = paths_from_git(self.command(origin, "ls-files", "-v", "-z"))
        if any(not line.startswith("H ") for line in entries):
            raise ReviewError("The origin has sparse, unmerged, or assume-unchanged index entries.")

    def apply_patch(self, origin, patch, *, index=None, check=False):
        with tempfile.TemporaryFile() as stream:
            stream.write(patch)
            stream.seek(0)
            options = ["--cached"] if index else ["--index"]
            if check:
                options.append("--check")
            self.command(origin, "apply", *options, "--whitespace=nowarn", "-", stdin=stream,
                         write=True, index=index)

    def snapshot(self, origin, names):
        paths = ProjectPaths(origin, repo=origin).candidates(names)
        if len(paths) != len(names):
            raise ReviewError("A reviewed path is no longer safe in the origin.")
        backups = {}
        missing_dirs = set()
        total = 0
        for path in paths.values():
            if path.exists():
                if not path.is_file() or path.stat().st_size + total > 16_000_000:
                    raise ReviewError("A reviewed path cannot be backed up safely.")
                content = path.read_bytes()
                total += len(content)
                info = path.stat()
                backups[path] = (content, info.st_mode, info.st_atime_ns, info.st_mtime_ns)
            else:
                backups[path] = None
                for parent in path.parents:
                    if parent == origin or parent.exists():
                        break
                    missing_dirs.add(parent)
        return backups, missing_dirs

    @staticmethod
    def restore_index(index, before):
        if index.read_bytes() == before:
            return
        with tempfile.NamedTemporaryFile(dir=index.parent, delete=False) as output:
            candidate = Path(output.name)
            output.write(before)
        try:
            os.replace(candidate, index)
        finally:
            candidate.unlink(missing_ok=True)

    def rollback(self, origin, head, index, index_bytes, backups, missing_dirs):
        if self.rev(origin) != head or index.with_suffix(".lock").exists():
            raise ReviewError("The origin changed during application. Inspect the origin and task branch manually.")
        paths = [path.relative_to(origin).as_posix() for path in backups]
        if len(ProjectPaths(origin, repo=origin).candidates(paths)) != len(paths):
            raise ReviewError("An origin path changed during application. Inspect the origin manually.")
        for path, before in backups.items():
            if before is None:
                path.unlink(missing_ok=True)
            else:
                content, mode, atime, mtime = before
                if not path.exists() or path.read_bytes() != content or path.stat().st_mode != mode:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                        staged = Path(stream.name)
                        stream.write(content)
                    try:
                        staged.chmod(mode)
                        os.utime(staged, ns=(atime, mtime))
                        os.replace(staged, path)
                    finally:
                        staged.unlink(missing_ok=True)
        for directory in sorted(missing_dirs, key=lambda path: len(path.parts), reverse=True):
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
        self.restore_index(index, index_bytes)
        if self.work_status(origin):
            raise ReviewError("The origin still contains changes after restoration. Inspect it manually.")

    def apply(self, review, task_status, tip, head):
        with self.lock(review) as origin:
            review = self.get(review["task"])
            if review["state"] == "applied" and review["tip"] == tip and review.get("apply_head") == head:
                return self.summary(review)
            if task_status() != "completed" or review["state"] not in {"ready", "kept"}:
                raise ReviewError("This task has no applicable checkpoint.")
            checkout = self.pinned_checkout(review, origin, tip)
            names = self.changes(review, checkout, tip)
            if not names or self.binary_paths(checkout, review["base"], tip):
                raise ReviewError("The reviewed changes cannot be applied automatically.")
            self.clean_origin(review, origin, head)
            patch = self.command(checkout, "diff", *DIFF, "--full-index", review["base"], tip, "--")
            self.apply_patch(origin, patch, check=True)
            index = self.index_path(origin)
            if index.stat().st_size > 16_000_000:
                raise ReviewError("The origin index is too large to back up safely.")
            original_index = index.read_bytes()
            backups, missing_dirs = self.snapshot(origin, names)
            with tempfile.TemporaryDirectory(prefix="apply-", dir=self.home) as temporary:
                scratch_index = Path(temporary) / "index"
                scratch_index.write_bytes(original_index)
                self.apply_patch(origin, patch, index=scratch_index)
                expected_tree = self.text(origin, "write-tree", write=True, index=scratch_index, limit=128)
            self.clean_origin(review, origin, head)
            previous = review["state"]
            review.update(state="applying", apply_head=head, apply_tree=expected_tree, apply_previous=previous,
                          message="Applying the reviewed patch to the original checkout.")
            self.save(review)
            try:
                self.apply_patch(origin, patch)
                if not self.applied_tree(origin, review):
                    raise ReviewError("Git did not leave the reviewed result staged as expected.")
            except (OSError, ValueError) as exc:
                try:
                    self.rollback(origin, head, index, original_index, backups, missing_dirs)
                except (OSError, ValueError) as recovery:
                    review.update(state="attention", message="Application was interrupted. Inspect the origin and "
                                  "the retained task branch before retrying.")
                    self.save(review)
                    raise ReviewError(review["message"]) from recovery
                review.update(state=previous, message="Application failed. The origin was restored.")
                self.save(review)
                raise ReviewError(review["message"]) from exc
            review.update(state="applied", message="Changes are staged and uncommitted in the original checkout.")
            self.save(review)
            return self.summary(review)

    def applied_tree(self, origin, review):
        if self.rev(origin) != review["apply_head"] or self.origin_branch(origin) != review["origin_branch"]:
            return False
        status = self.work_status(origin)
        if not all(item[0] not in (" ", "?") and item[1] == " " for item in status):
            return False
        return self.text(origin, "write-tree", write=True, limit=128) == review["apply_tree"]

    def disposition(self, review, task_status, action, tip, confirmed=False, *, cleanup=None):
        with self.lock(review) as origin:
            review = self.get(review["task"])
            if review["state"] == "historical":
                raise ReviewError("Only the current workspace can be changed.")
            if task_status() in ACTIVE:
                raise ReviewError("Stop or finish the task before changing its worktree.")
            if cleanup and (task_status() not in {"completed", "failed"} or review.get("kept")
                            or review["updated"] != cleanup["updated"]):
                raise ReviewError("The worktree changed after the cleanup preview.")
            if action == "keep":
                if review["state"] not in {"open", "ready", "kept", "empty", "blocked"}:
                    raise ReviewError("This worktree cannot be kept at its current state.")
                if review["tip"] and tip != review["tip"]:
                    raise ReviewError("The reviewed tip changed. Open a fresh review.")
                checkout = self.validate_checkout(review, origin)
                if review["tip"] and self.rev(checkout) != review["tip"]:
                    raise ReviewError("The task branch moved. Open a fresh review.")
                review["kept"] = True
                if review["state"] == "ready":
                    review["state"] = "kept"
                review["message"] = "The task branch and worktree are kept."
            else:
                if not confirmed:
                    raise ReviewError("Confirm discarding the task worktree and deleting its branch.")
                if review["state"] == "discarded":
                    return self.summary(review)
                if review["state"] in {"attention", "applying", "discarding"} or tip != review["tip"]:
                    raise ReviewError("The reviewed task state changed. Refresh the review.")
                self.remove(review, origin, task_status, cleanup=bool(cleanup))
            self.save(review)
            return self.summary(review)

    def remove(self, review, origin, task_status, *, cleanup=False):
        checkout = self.validate_checkout(review, origin)
        current = self.rev(checkout)
        if review["tip"] and current != review["tip"]:
            raise ReviewError("The task branch moved after review.")
        if cleanup and self.task_status(review, checkout):
            raise ReviewError("The worktree has changes beyond its checkpoint. Review it individually.")
        with self.transaction() as db:
            if task_status(db) in ACTIVE:
                raise ReviewError("The task is active again. Stop it before discarding.")
            review.update(state="discarding", discard_tip=current, message="Removing the owned worktree and task branch.")
            self.save(review, db)
        try:
            self.command(origin, "worktree", "remove", "--force", str(checkout), write=True)
            self.command(origin, "update-ref", "-d", f"refs/heads/{review['branch']}", current, write=True)
        except (OSError, ValueError) as exc:
            review.update(state="attention", message="Cleanup did not finish. Inspect the owned worktree and branch.")
            self.save(review)
            raise ReviewError(review["message"]) from exc
        review.update(state="discarded", message="The task worktree and branch were deleted.")

    def reconcile(self):
        with self.transaction(write=False) as db:
            reviews = [json.loads(row["data"]) for row in db.execute("SELECT data FROM task_reviews")]
        for review in reviews:
            state = review["state"]
            if state in {"discarded", "attention", "historical"}:
                continue
            try:
                with self.lock(review) as origin:
                    if state == "applying":
                        if self.applied_tree(origin, review):
                            review.update(state="applied", message="Changes are staged and uncommitted in the original checkout.")
                        else:
                            review.update(state="attention", message="An interrupted application needs manual inspection.")
                        self.save(review)
                    elif state == "discarding":
                        if (self.checkout(review).exists() or self.checkout(review) in self.list_worktrees(origin)
                                or self.has_branch(review, origin)):
                            raise ReviewError("Interrupted cleanup needs manual inspection.")
                        review.update(state="discarded", message="The task worktree and branch were deleted.")
                        self.save(review)
                    elif state != "creating" or self.checkout(review).exists():
                        checkout = self.validate_checkout(review, origin)
                        if review["tip"] and self.rev(checkout) != review["tip"]:
                            raise ReviewError("The task branch moved after checkpointing.")
                    elif self.checkout(review) in self.list_worktrees(origin) or self.has_branch(review, origin):
                        raise ReviewError("A partial worktree creation needs manual inspection.")
            except (OSError, ValueError):
                review.update(state="attention", message="The original checkout, owned worktree, or task branch needs inspection.")
                self.save(review)

    def has_branch(self, review, origin):
        raw = self.text(origin, "for-each-ref", "--format=%(refname)", f"refs/heads/{review['branch']}", limit=1024)
        return f"refs/heads/{review['branch']}" in raw.splitlines()

    def cleanup_preview(self, days):
        threshold = time.time() - days * 86400
        with self.transaction(write=False) as db:
            entries = db.execute("""SELECT status, task_reviews.data FROM task_reviews JOIN tasks
                ON tasks.id=task_reviews.task WHERE NOT EXISTS (
                    SELECT 1 FROM sessions WHERE chat=tasks.conversation AND state='running')
                AND NOT EXISTS (
                    SELECT 1 FROM tasks current WHERE current.conversation=tasks.conversation
                    AND current.status IN ('running','queued','waiting','question','cancelling','interrupted'))
                """).fetchall()
        candidates = []
        for row in entries:
            review = json.loads(row["data"])
            if (row["status"] in {"completed", "failed"} and not review.get("kept")
                    and review["state"] in {"ready", "empty", "applied"}
                    and review["updated"] < threshold):
                candidates.append({"task": review["task"], "branch": review["branch"], "tip": review["tip"],
                                   "updated": review["updated"]})
        return candidates
