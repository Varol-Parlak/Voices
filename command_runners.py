"""Local and Docker command execution for approved task actions."""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

from process_tools import bounded_process
from project_paths import protected, scoped_private_path

DOCKER_IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
DEFAULTS = {"cpu": 2, "memory": 1024, "pids": 128, "timeout": 120}
RANGES = {"cpu": (1, 8), "memory": (128, 8192), "pids": (16, 512), "timeout": (1, 900)}


def settings(value):
    if not isinstance(value, dict) or value.get("kind") not in ("local", "docker"):
        raise ValueError("Select the local or Docker runner.")
    if value["kind"] == "local":
        return {"kind": "local"}
    image, network = value.get("image"), value.get("network", False)
    if not isinstance(image, str) or not DOCKER_IMAGE.fullmatch(image):
        raise ValueError("Enter the sha256 image ID of an installed Linux Docker image.")
    if type(network) is not bool:
        raise ValueError("Specify whether this runner may use Docker's bridge network.")
    parsed = {"kind": "docker", "image": image, "network": network}
    for key, (low, high) in RANGES.items():
        setting = value.get(key, DEFAULTS[key])
        if type(setting) is not int or not low <= setting <= high:
            raise ValueError(f"The Docker {key} setting must be between {low} and {high}.")
        parsed[key] = setting
    return parsed


def workspace(root, checkout, checkpoint):
    if checkout is None or not root.is_relative_to(checkout):
        raise ValueError("Docker needs an owned Git task worktree for its writable workspace.")
    count = 0
    pending = [root]
    while pending:
        checkpoint()
        for path in pending.pop().iterdir():
            checkpoint()
            count += 1
            if count > 50_000:
                raise ValueError("The Docker workspace exceeds the mount safety inspection limit.")
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("Docker workspace contains a symlink or reparse point.")
            if path == checkout / ".git" and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                continue
            if protected(path.name) or scoped_private_path(path):
                raise ValueError("Docker workspace includes a protected file or directory.")
            if stat.S_ISDIR(info.st_mode):
                if path.is_mount():
                    raise ValueError("Docker workspace contains an existing mount.")
                pending.append(path)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Docker workspace contains a special file or multiple links to a file.")
    return root == checkout and (checkout / ".git").is_file()


def bind(source, target, *, readonly=False):
    if any(char in str(source) for char in ',"\n\r'):
        raise ValueError("Docker cannot safely bind this workspace path.")
    return f"type=bind,source={source},target={target},bind-recursive=disabled" + (",readonly" if readonly else "")


class CommandRunners:
    def __init__(self, database, transaction, *, control=None, attach=None):
        self.database = Path(database).resolve()
        self.transaction = transaction
        self.owner = hashlib.sha256(os.fsencode(self.database)).hexdigest()[:24]
        self.control = control or self._control
        self.attach = attach or self._attach

    def _cli(self):
        executable = shutil.which("docker")
        if executable is None:
            raise ValueError("Docker is unavailable. Start Docker or change the project's runner.")
        endpoint = "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
        return [executable, "--host", endpoint, "--config", str(self.database.parent / "docker-cli")]

    def _environment(self):
        return {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                if key in os.environ}

    def _control(self, args, checkpoint):
        data, clipped, code = bounded_process(self._cli() + args, env=self._environment(),
                                             limit=8192, timeout=5, checkpoint=checkpoint,
                                             cwd=self.database.parent)
        if clipped:
            raise ValueError("Docker returned an oversized control response.")
        return code, data.decode("utf-8", errors="replace").strip()

    def _attach(self, name, emit, checkpoint, limit):
        from task_tools import stream_command

        with subprocess.Popen(self._cli() + ["start", "--attach", name], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, cwd=self.database.parent,
                              env=self._environment()) as process:
            return stream_command(process, emit, checkpoint, limit, is_group=False)

    def _forget(self, name):
        with self.transaction() as db:
            db.execute("DELETE FROM command_containers WHERE name = ?", (name,))

    def _cleanup(self, name):
        try:
            code, output = self.control(
                ["ps", "-a", "--filter", f"label=org.voices.owner={self.owner}", "--filter", f"name=^/{name}$",
                 "--format", "{{.Names}}"], lambda: None,
            )
            if code:
                return
            if output.splitlines() == [name]:
                code, _ = self.control(["rm", "--force", "--volumes", name], lambda: None)
                if code:
                    return
            elif output:
                return
            self._forget(name)
        except (OSError, ValueError):
            # The record is retained for the next startup reconciliation.
            return

    def reconcile(self):
        with self.transaction(write=False) as db:
            names = [row["name"] for row in db.execute("SELECT name FROM command_containers")]
        for name in names:
            self._cleanup(name)

    def run(self, root, checkout, config, action, command, emit, checkpoint, limit):
        if config["kind"] == "local":
            from task_tools import run_command

            return run_command(root, command, emit, checkpoint, limit)

        shield_git = workspace(root, checkout, checkpoint)
        started = time.monotonic()

        def timed_checkpoint():
            checkpoint()
            if time.monotonic() - started >= config["timeout"]:
                raise ValueError("The Docker command exceeded its configured time limit.")

        uid = os.getuid() if hasattr(os, "getuid") else 0
        gid = os.getgid() if hasattr(os, "getgid") else 0
        with self.transaction() as db:
            name = f"voices-{self.owner}-{action}"
            db.execute("INSERT INTO command_containers VALUES (?)", (name,))
        try:
            args = [
                "create", "--name", name, "--label", f"org.voices.owner={self.owner}", "--pull", "never",
                "--user", f"{uid or 65534}:{gid or 65534}", "--network", "bridge" if config["network"] else "none",
                "--cpus", str(config["cpu"]), "--memory", f"{config['memory']}m",
                "--memory-swap", f"{config['memory']}m", "--pids-limit", str(config["pids"]),
                "--read-only", "--no-healthcheck", "--cap-drop", "ALL", "--security-opt", "no-new-privileges=true",
                "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m", "--env", "HOME=/tmp",
                "--mount", bind(root, "/workspace"), "--workdir", "/workspace", "--entrypoint", "/bin/sh",
            ]
            if shield_git:
                marker = self.database.parent / "docker-empty-git"
                with marker.open("wb"):
                    pass
                args += ["--mount", bind(marker, "/workspace/.git", readonly=True)]
            try:
                code, _ = self.control(args + [config["image"], "-c", command], timed_checkpoint)
            except OSError as exc:
                raise ValueError("Docker is unavailable. Start Docker and retry the command.") from exc
            if code:
                raise ValueError("Docker could not create the container. Verify the local image, workspace and daemon.")
            result = self.attach(name, emit, timed_checkpoint, limit)
            code, state = self.control(["inspect", "--format", "{{json .State}}", name], timed_checkpoint)
            try:
                observed = json.loads(state) if code == 0 else {}
            except json.JSONDecodeError:
                observed = {}
            if observed.get("Status") != "exited" or type(observed.get("ExitCode")) is not int:
                raise ValueError("Docker could not confirm the command exit status.")
            return {**result, "exit_code": observed["ExitCode"]}
        finally:
            self._cleanup(name)
