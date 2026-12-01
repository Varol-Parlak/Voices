"""Bounded task handoffs derived from recorded tool outcomes."""

import json

NOTES_LIMIT = 2000


def capture(db, task, changed):
    checks = []
    for row in db.execute(
        "SELECT kind, data FROM events WHERE task = ? AND kind IN ('tool_started', 'tool_result') "
        "ORDER BY id DESC LIMIT 100", (task,),
    ):
        event = json.loads(row["data"])
        if row["kind"] == "tool_result" and event.get("name") == "run_command" and "exit_code" in event:
            checks.append({"id": event["id"], "exit_code": event["exit_code"]})
            if len(checks) == 5:
                break
    by_id = {entry["id"]: entry for entry in checks}
    if by_id:
        for row in db.execute(
            "SELECT data FROM events WHERE task = ? AND kind = 'tool_started' ORDER BY id DESC LIMIT 100", (task,),
        ):
            event = json.loads(row["data"])
            if event.get("id") in by_id:
                call = event["call"]
                command = call.get("args", call.get("arguments", {})).get("command", "")
                by_id[event["id"]]["command"] = command[:240]
    return {"paths": changed[:20], "checks": list(reversed(checks))}


def describe(handoff, review):
    if review:
        state = review["state"]
        disposition = {
            "applied": "The review recorded an apply to the original checkout at that time. Verify current files.",
            "discarded": "The worktree was discarded. Its changes cannot be assumed present in the original checkout.",
            "kept": "The branch was kept. Verify current files in the original checkout before relying on it.",
            "empty": "The review recorded no changes to apply.",
        }.get(state, f"Worktree review status was {state}. Verify current files before relying on the changes.")
    else:
        disposition = "No Git review record. Verify current files before relying on the recorded changes."
    lines = [disposition]
    paths = handoff.get("paths", [])
    if paths:
        lines.append("Paths recorded by the task: " + ", ".join(paths)[:600])
    for check in handoff.get("checks", []):
        lines.append(f"Observed command exit code {check['exit_code']}: {check.get('command', '(command unavailable)')}")
    return "\n".join(lines)[:1200]
