"""Run a Voices task without a Flask process."""

import argparse
import json
import os
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID, uuid4

from command_policy import Permissions, invocation_grant
from project_paths import APP_DATA
from project_registry import configured_folders
from providers import model_catalog
from task_request import prepare_task, voice_options
from task_runtime import USAGE_KEYS
from tasks import TERMINAL, Tasks
from worktrees import project_repo

EXIT_CODES = {"completed": 0, "failed": 1, "interrupted": 3, "cancelled": 130}
HEADLESS_STATE = APP_DATA / "memory" / "headless"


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


def run_headless(data, *, prefixes=(), worktree_auto=False, max_total_tokens=None, seed=None, model_request=None,
                 eval_mode=False, exact_command=None, state_parent=None, on_event=lambda event: None,
                 documentation_fixture=None, raw_token_budget=None):
    config, system = prepare_task(
        data, projects=dict if eval_mode else cli_projects,
        models=model_catalog, voices=voice_options, allow_explicit_project=True,
        allow_scripted=model_request is not None,
    )
    if not config["project"]:
        raise ValueError("Specify an existing project folder.")
    if not config["goal"]:
        config["use_context"] = False
    grants = [invocation_grant(prefix) for prefix in prefixes]
    permissions = Permissions(APP_DATA / "memory" / "permissions.json")
    denials = permissions.read_denials(config["project"]) if not eval_mode else []
    invocation_runner = permissions.runner(config["project"]) if not eval_mode else {"kind": "local"}
    config.update(headless=True, worktree_auto=worktree_auto, fixture_eval=eval_mode, grants=grants, denials=denials,
                  max_total_tokens=max_total_tokens, raw_token_budget=raw_token_budget,
                  documentation_fixture=bool(documentation_fixture),
                  seed=seed, exact_command=exact_command, invocation_runner=invocation_runner)
    start = time.monotonic()
    task, conversation = str(uuid4()), str(uuid4())
    events = []
    git_edit = config["mode"] == "edit" and project_repo(Path(config["project"])) is not None
    private_root = state_parent or HEADLESS_STATE
    saved = private_root / task if git_edit else None
    state_context = nullcontext(saved) if saved else tempfile.TemporaryDirectory(
        prefix="voices-cli-", dir=state_parent, ignore_cleanup_errors=True,
    )
    with state_context as directory:
        state = Path(directory)
        tasks = Tasks(state / "tasks.sqlite3", state / "permissions.json", model_request=model_request,
                      worktree_home=private_root / "trees" if git_edit else None,
                      documentation_fetch=documentation_fixture[1] if documentation_fixture else None)
        tasks.create(task, conversation, config, build_system=system)
        cursor, cancel_deadline = 0, None
        while True:
            try:
                status, batch = tasks.event_page(task, cursor)
                for event in batch:
                    events.append(event)
                    cursor = event["id"]
                    on_event(event)
                if status in TERMINAL:
                    if batch:
                        continue
                    break
                if cancel_deadline and time.monotonic() >= cancel_deadline:
                    status = "cancelled"
                    break
                if status == "waiting" and cancel_deadline is None:
                    action = tasks.get(task)["approval"]
                    approved = bool(eval_mode and documentation_fixture and action["call"]["name"] == "web_fetch"
                                    and action.get("fetch_url") == documentation_fixture[0])
                    tasks.decide(task, action["id"], approved)
                time.sleep(0.025)
            except KeyboardInterrupt:
                tasks.cancel(task)
                if cancel_deadline is not None:
                    status = "cancelled"
                    break
                cancel_deadline = time.monotonic() + 5
        summary = tasks.get(task)
        answer = tasks.answer(task)
    return {"schema_version": 1, "task": task, "status": status, "provider": config["provider"],
            "model": config["model"], "tier": "flex" if config["flex"] else "standard",
            "seed": seed, "answer": answer, "changed": summary["changed"], "rounds": summary["rounds"],
            "tokens": usage_totals(summary["usage"]), "latency_seconds": time.monotonic() - start,
            "model_usage": model_usage(summary), "cost_usd": summary["cost_usd"],
            "cache_hit_ratio": summary["cache_hit_ratio"],
            "events": events, **({"review": summary["review"]} if "review" in summary else {})}


def model_usage(summary):
    records = [{"role": "lead", "model": summary["model"], "usage": summary["lead_usage"]}]
    records.extend(summary.get("model_usage", []))
    for child in summary.get("explorers", []):
        records.append({"role": "explorer", "model": child["model"], "usage": child["usage"]})
    totals = {}
    for record in records:
        usage = record["usage"]
        aggregate = totals.setdefault((record["role"], record["model"]), {"turns": 0, "observations": {}})
        aggregate["turns"] += usage.get("turns", 0)
        for key in USAGE_KEYS:
            aggregate[key] = aggregate.get(key, 0) + usage.get(key, 0)
            observations = aggregate["observations"]
            observations[key] = observations.get(key, 0) + usage.get("observations", {}).get(key, 0)
    return [{"role": role, "model": model, "tokens": usage_totals(usage)}
            for (role, model), usage in totals.items()]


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
    run.add_argument("--provider", choices=("ollama", "gemini", "openai", "anthropic", "compatible"), required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--mode", choices=("read", "edit"), default="read")
    run.add_argument("--prompt", required=True)
    run.add_argument("--tier", choices=("standard", "flex"), default="standard")
    run.add_argument("--voice")
    run.add_argument("--no-context", action="store_true")
    run.add_argument("--exploration", action="store_true")
    run.add_argument("--explorer-model", help="Optional explorer model from the selected provider.")
    run.add_argument("--auto-approve-worktree", "--worktree-auto", action="store_true")
    run.add_argument("--auto-approve-prefix", action="append", default=[], metavar="COMMAND")
    run.add_argument("--max-total-tokens", type=nonnegative)
    run.add_argument("--seed", type=int)
    run.add_argument("--json", type=Path, dest="output")
    review = commands.add_parser("review")
    review.add_argument("task", type=UUID)
    review.add_argument("action", choices=("view", "apply", "keep", "discard"))
    review.add_argument("--page", type=nonnegative, default=0)
    review.add_argument("--tip")
    review.add_argument("--head")
    review.add_argument("--confirm", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "review":
        state = HEADLESS_STATE / str(args.task)
        database = state / "tasks.sqlite3"
        if not database.is_file():
            parser.error("No saved headless task with that ID.")
        try:
            tasks = Tasks(database, state / "permissions.json", worktree_home=HEADLESS_STATE / "trees")
            result = (tasks.review(str(args.task), args.page) if args.action == "view"
                      else tasks.review_decision(str(args.task), args.action, tip=args.tip, head=args.head,
                                                 confirmed=args.confirm))
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        except (ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if args.tier == "flex" and args.provider != "gemini":
        parser.error("Flex is available only with Gemini.")
    data = {**vars(args), "flex": args.tier == "flex", "use_context": not args.no_context}
    try:
        result = run_headless(data, worktree_auto=args.auto_approve_worktree,
                              prefixes=args.auto_approve_prefix, max_total_tokens=args.max_total_tokens,
                              seed=args.seed, on_event=log_event)
        if args.output:
            write_json(args.output, result)
        if result["answer"]:
            print(result["answer"])
        if result.get("review"):
            print(f"Review worktree: python voices_cli.py review {result['task']} view", file=sys.stderr)
        return EXIT_CODES[result["status"]]
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
