"""Run a Voices task without a Flask process."""

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from command_policy import Permissions, invocation_grant
from project_paths import APP_DATA
from project_registry import configured_folders
from providers import model_catalog
from task_request import prepare_task, voice_options
from task_runtime import USAGE_KEYS
from tasks import TERMINAL, Tasks

EXIT_CODES = {"completed": 0, "failed": 1, "interrupted": 3, "cancelled": 130}


def write_json(path, data):
    path = Path(path)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
            staged = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def usage_totals(usage):
    turns = usage.get("turns", 0)
    observations = usage.get("observations", {})
    return {key: usage[key] if turns and observations.get(key) == turns else None for key in USAGE_KEYS}


def run_headless(data, *, prefixes=(), max_total_tokens=None, seed=None, model_request=None,
                 eval_mode=False, exact_command=None, state_parent=None, on_event=lambda event: None):
    config, system = prepare_task(
        data, projects=(lambda: {}) if eval_mode else cli_projects,
        models=model_catalog, voices=voice_options, allow_explicit_project=True,
        allow_scripted=model_request is not None,
    )
    if not config["project"]:
        raise ValueError("Specify an existing project folder.")
    if not config["goal"]:
        config["use_context"] = False
    grants = [invocation_grant(prefix) for prefix in prefixes]
    denials = (Permissions(APP_DATA / "memory" / "permissions.json").read_denials(config["project"])
               if grants and not eval_mode else [])
    config.update(headless=True, grants=grants, denials=denials, max_total_tokens=max_total_tokens,
                  seed=seed, exact_command=exact_command)
    start = time.monotonic()
    task, conversation = str(uuid4()), str(uuid4())
    events = []
    with tempfile.TemporaryDirectory(prefix="voices-cli-", dir=state_parent, ignore_cleanup_errors=True) as directory:
        state = Path(directory)
        tasks = Tasks(state / "tasks.sqlite3", state / "permissions.json", model_request=model_request)
        tasks.create(task, conversation, config, build_system=system)
        cursor, cancel_deadline = 0, None
        while True:
            try:
                batch = tasks.events(task, cursor)
                for event in batch:
                    events.append(event)
                    cursor = event["id"]
                    on_event(event)
                summary = tasks.get(task)
                status = summary["status"]
                if status in TERMINAL and not tasks.events(task, cursor):
                    break
                if cancel_deadline and time.monotonic() >= cancel_deadline:
                    status = "cancelled"
                    break
                if status == "waiting" and cancel_deadline is None:
                    tasks.decide(task, summary["approval"]["id"], False)
                time.sleep(0.025)
            except KeyboardInterrupt:
                tasks.cancel(task)
                if cancel_deadline is not None:
                    status = "cancelled"
                    break
                cancel_deadline = time.monotonic() + 5
        answer = tasks.answer(task)
    return {"schema_version": 1, "task": task, "status": status, "provider": config["provider"],
            "model": config["model"], "tier": "flex" if config["flex"] else "standard",
            "seed": seed, "answer": answer, "changed": summary["changed"], "rounds": summary["rounds"],
            "tokens": usage_totals(summary["usage"]), "latency_seconds": time.monotonic() - start,
            "events": events}


def cli_projects():
    try:
        return configured_folders()
    except (OSError, ValueError):
        # An explicit path can run without the registry or optional context.
        return {}


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("use a nonnegative integer")
    return number


def log_event(event):
    kind, data = event["kind"], event["data"]
    if kind in ("status", "error", "notice", "flex_wait"):
        print(data.get("message", data.get("status")), file=sys.stderr)
    elif kind == "decision" and not data["approved"]:
        print("Rejected an action that requires approval.", file=sys.stderr)
    elif kind == "tool_started":
        print(f"Tool: {data['call']['name']}", file=sys.stderr)
    elif kind == "command_output":
        print(data["text"], file=sys.stderr, end="")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--project", required=True)
    run.add_argument("--provider", choices=("ollama", "gemini"), required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--mode", choices=("read", "edit"), default="read")
    run.add_argument("--prompt", required=True)
    run.add_argument("--tier", choices=("standard", "flex"), default="standard")
    run.add_argument("--voice")
    run.add_argument("--no-context", action="store_true")
    run.add_argument("--auto-approve-prefix", action="append", default=[], metavar="COMMAND")
    run.add_argument("--max-total-tokens", type=nonnegative)
    run.add_argument("--seed", type=int)
    run.add_argument("--json", type=Path, dest="output")
    args = parser.parse_args(argv)
    if args.tier == "flex" and args.provider != "gemini":
        parser.error("Flex is available only with Gemini.")
    data = {**vars(args), "flex": args.tier == "flex", "use_context": not args.no_context}
    try:
        result = run_headless(data, prefixes=args.auto_approve_prefix, max_total_tokens=args.max_total_tokens,
                              seed=args.seed, on_event=log_event)
        if args.output:
            write_json(args.output, result)
        if result["answer"]:
            print(result["answer"])
        return EXIT_CODES[result["status"]]
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
