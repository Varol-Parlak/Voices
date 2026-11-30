"""Run one eval task in a disposable process using the normal task engine."""

import json
import sys
from pathlib import Path

from evals.cases import CASES, PAGED_MARKER, RETEST_COMMAND
from providers import ModelTurn
from voices_cli import run_headless


def scripted_model(case):
    turns = []

    def call(name, **arguments):
        turns.append([{"name": name, "arguments": arguments}])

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
    if case.check == "retest":
        call("run_command", command=RETEST_COMMAND)
    for path, content in case.expected_edits.items():
        if path in case.files:
            call("read_file", path=path)
        if case.check == "dependent":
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
    script = iter(turns)

    def turn(_provider, _model, _system, _messages, tools, emit, checkpoint, _output, **_options):
        checkpoint()
        usage = {"input": 120, "output": 20, "cached": 0, "thoughts": 0, "total": 140}
        if not tools:
            return ModelTurn({"role": "assistant", "content": "Continue the current fixture task."}, [], usage)
        calls = next(script, [])
        message = {"role": "assistant", "content": ""}
        if calls:
            message["tool_calls"] = [{"function": item} for item in calls]
        else:
            message["content"] = answer
            emit("text", {"text": answer})
        return ModelTurn(message, calls, usage)

    return turn


def task_evidence(events):
    evidence = []
    commands = {}
    for event in events:
        data = event["data"]
        if event["kind"] == "tool_started" and data["call"]["name"] == "run_command":
            call = data["call"]
            commands[data["id"]] = call.get("args", call.get("arguments", {})).get("command")
        if event["kind"] == "tool_result":
            result = {key: data[key] for key in ("name", "path", "start_line", "end_line", "changed", "exit_code")
                      if key in data}
            if data["id"] in commands:
                result["is_retest_command"] = commands[data["id"]] == RETEST_COMMAND
            evidence.append(result)
    return evidence


def main():
    request = json.load(sys.stdin.buffer)
    case = CASES[request["case"]]
    scripted = request["provider"] == "scripted"
    command = RETEST_COMMAND if case.check == "retest" and (scripted or request["trust_project_code"]) else None
    task = run_headless(
        {"project": request["project"], "provider": request["provider"], "model": request["model"],
         "mode": "edit", "prompt": case.prompt, "flex": request["tier"] == "flex"},
        prefixes=(command,) if command else (), max_total_tokens=request["max_total_tokens"], seed=request["seed"],
        model_request=scripted_model(case) if scripted else None, eval_mode=True, exact_command=command,
        state_parent=Path.cwd(),
    )
    task["evidence"] = task_evidence(task.pop("events"))
    del task["task"]
    sys.stdout.buffer.write(json.dumps(task, ensure_ascii=False, allow_nan=False).encode("utf-8"))


if __name__ == "__main__":
    main()
