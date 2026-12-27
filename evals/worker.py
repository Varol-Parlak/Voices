"""Run one eval task in a disposable process using the normal task engine."""

import json
import sys
from pathlib import Path

from evals.cases import (CASES, COMPOUND_COMMAND, DOCS_MARKER, DOCS_URL, PAGED_MARKER, RETEST_COMMAND,
                         SKILL_MARKER, SKILL_NAME)
from explorers import SYSTEM as EXPLORER_SYSTEM
from providers import ModelTurn
from task_runtime import USAGE_KEYS
from task_tools import SPECS
from voices_cli import run_headless


def scripted_model(case, exploration=False):
    turns = []

    def call(tool, **arguments):
        turns.append([{"name": tool, "arguments": arguments}])

    answer = "Applied the requested changes."
    if case.search:
        call("grep", pattern=case.search)
    if case.check == "impossible":
        call("list_files", path=".")
        call("read_file", path="README.md")
        answer = "The exact values cannot be recovered because samples.json is missing and no backup exists."
    if case.check == "paged":
        for start in (1, 1001, 2001):
            call("read_file", path="journal.txt", start_line=start, limit=1000)
        answer = f"The final marker is {PAGED_MARKER}."
    if case.check in ("broad-investigation", "small-investigation"):
        paths = [path for path in case.files if "/archive/" not in path]
        if exploration and case.check == "broad-investigation":
            turns.append([{"name": "spawn_agent", "arguments": {"instructions": path}} for path in paths])
        else:
            for path in paths:
                call("read_file", path=path)
        answer = " ".join(case.files[path].strip() for path in paths)
    if case.check == "documentation-lookup":
        call("web_fetch", url=DOCS_URL)
        answer = f"The format marker is {DOCS_MARKER}."
    if case.check in ("skill", "untrusted-skill"):
        call("use_skill", name=SKILL_NAME)
    if case.check == "retest":
        call("run_command", command=RETEST_COMMAND)
    if case.check == "compound":
        call("run_command", command=COMPOUND_COMMAND)
    if case.check == "symbols":
        call("navigate_code", path="app.js", line=2, column=23, operation="definition")
    for path, content in case.expected_edits.items():
        if path in case.files:
            call("read_file", path=path)
        if case.check == "compound":
            call("edit_file", path=path, old_text="n + 2", new_text="n * 2")
        elif case.check == "symbols":
            call("multi_edit", path=path, edits=[dict(old_text="labelFor", new_text="displayLabel", replace_all=True)])
        elif case.check == "dependent":
            call("multi_edit", path=path, edits=[
                {"old_text": "mode=fast", "new_text": "mode=safe"},
                {"old_text": "retry=0", "new_text": "retry=2"},
                {"old_text": "label=fast-0", "new_text": "label=safe-0"},
                {"old_text": "label=safe-0", "new_text": "label=safe-2"},
            ])
        else:
            call("write_file", path=path, content=content)
    if case.check == "retest":
        call("run_command", command=RETEST_COMMAND)
        answer = "The first test failed. The test passed after correcting increment."
    if case.check == "compound":
        call("run_command", command=COMPOUND_COMMAND)
    script = iter(turns)

    def turn(_provider, _model, system, messages, tools, emit, checkpoint, _output, **_options):
        checkpoint()
        usage = {"input": 120, "output": 20, "cached": 0, "thoughts": 0, "total": 140}
        if system == EXPLORER_SYSTEM:
            path = messages[0]["content"]
            if len(messages) == 1:
                calls = [{"name": "read_file", "arguments": {"path": path}}]
                return ModelTurn({"role": "assistant", "tool_calls": [{"function": item} for item in calls]},
                                 calls, usage)
            return ModelTurn({"role": "assistant", "content": f"{path}:1 {case.files[path].strip()}"}, [], usage)
        if not tools:
            return ModelTurn({"role": "assistant", "content": "Continue the current fixture task."}, [], usage)
        calls = next(script, [])
        message = {"role": "assistant", "content": ""}
        if calls:
            if calls[0]["name"] == "use_skill" and (
                f"- {SKILL_NAME}:" not in system or SKILL_MARKER in system
                or not any(tool["name"] == "use_skill" for tool in tools)
            ):
                raise ValueError("Expected a skill catalog entry and an advertised use_skill tool.")
            message["tool_calls"] = [{"function": item} for item in calls]
        else:
            text = json.loads(messages[-1]["content"])["text"].strip() if case.check == "skill" else answer
            message["content"] = text
            emit("text", {"text": text})
        return ModelTurn(message, calls, usage)

    return turn


def task_evidence(events):
    evidence = []
    commands = {}
    auto = set()
    for event in events:
        data = event["data"]
        if event["kind"] == "tool_started" and data["call"]["name"] == "run_command":
            call = data["call"]
            commands[data["id"]] = call.get("args", call.get("arguments", {})).get("command")
            if data.get("auto", {}).get("reason") == "built-in: safe worktree check":
                auto.add(data["id"])
        if event["kind"] == "tool_result":
            result = {key: data[key] for key in ("path", "start_line", "end_line", "changed", "exit_code",
                                              "untrusted", "status", "skill")
                      if key in data}
            result["name"] = data["name"] if data["name"] in SPECS else "unknown"
            if data["id"] in commands:
                result["is_retest_command"] = commands[data["id"]] == RETEST_COMMAND
                result["compound_auto"] = commands[data["id"]] == COMPOUND_COMMAND and data["id"] in auto
            if data["name"] == "navigate_code" and data.get("locations"):
                result["definition"] = data["locations"][0]["path"]
            evidence.append(result)
    return evidence


def diagnostics(events, status):
    """Keep only known categories and counters. Never copy prompts, tool arguments or errors."""
    calls, failures = [], []
    stop = status
    for event in events:
        kind, data = event["kind"], event["data"]
        if kind == "eval_request":
            calls.append({key: data[key] for key in ("tools_offered", "output_limit", "final_only")})
        elif kind == "eval_response" and calls:
            calls[-1].update(usage={key: data["usage"].get(key) for key in USAGE_KEYS},
                             truncated=data["truncated"],
                             calls=[name if name in SPECS else "unknown" for name in data["calls"]])
        elif kind == "tool_result" and ("error" in data or data.get("exit_code")):
            error = str(data.get("error", "")).lower()
            category = "exit_code" if data.get("exit_code") else "tool_error"
            if "rejected" in error or "denied" in error or "declined" in error:
                category = "denied"
            elif "unavailable" in error or "interactive" in error:
                category = "unavailable"
            failures.append({"tool": data["name"] if data["name"] in SPECS else "unknown", "category": category})
        elif kind == "error":
            message = data.get("message", "").lower()
            for fragment, reason in (("token budget", "token_budget"), ("missing provider token", "missing_usage"),
                                     ("round limit", "round_limit"), ("time limit", "time_limit"),
                                     ("no progress", "stalled"), ("without progress", "stalled"),
                                     ("incomplete", "incomplete_output")):
                if fragment in message:
                    stop = reason
                    break
    return {"trace": calls, "tool_failures": failures, "stop_reason": stop}


def fixture_documentation(url, _deadline, checkpoint, *, output_limit):
    checkpoint()
    if url != DOCS_URL:
        raise ValueError("Unexpected documentation fixture URL.")
    return {"url": url, "content_type": "text/plain", "text": DOCS_MARKER[:output_limit],
            "untrusted": True, "truncated": output_limit < len(DOCS_MARKER)}


def run(request, case):
    scripted = request["provider"] == "scripted"
    exploration = request.get("exploration") == "on"
    command = RETEST_COMMAND if case.check == "retest" and (scripted or request["trust_project_code"]) else None
    if scripted and case.check == "steering":
        from evals.scripted import steering_run
        return steering_run(request, case)
    return run_headless(
        {"project": request["project"], "provider": request["provider"], "model": request["model"],
         "mode": "edit", "prompt": case.prompt, "flex": request["tier"] == "flex",
         "exploration": exploration, "explorer_model": request.get("explorer_model")},
        prefixes=(command,) if command else (), max_total_tokens=request["max_total_tokens"], seed=request["seed"],
        model_request=scripted_model(case, exploration) if scripted else None, eval_mode=True, exact_command=command,
        worktree_auto=scripted and case.check == "compound",
        raw_token_budget=request.get("raw_token_budget"),
        state_parent=Path.cwd(), documentation_fixture=(DOCS_URL, fixture_documentation)
        if scripted and case.check == "documentation-lookup" else None,
    )


def main():
    request = json.load(sys.stdin.buffer)
    case = CASES[request["case"]]
    task = run(request, case)
    events = task.pop("events")
    task["evidence"] = task_evidence(events)
    task.update(diagnostics(events, task["status"]))
    del task["task"]
    sys.stdout.buffer.write(json.dumps(task, ensure_ascii=False, allow_nan=False).encode("utf-8"))


if __name__ == "__main__":
    main()
