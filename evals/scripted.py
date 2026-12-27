"""Interactive steering replay with a local Gemini-shaped response fixture."""

import json
import os
from pathlib import Path
from uuid import uuid4

from providers import ModelTurn, user_message
from tasks import Tasks
from voices_cli import model_usage, usage_totals


def steering_run(request, case):
    task = str(uuid4())
    frames = []
    correction = "Prefix the version with v."
    usage = dict(input=100, cached=60, output=15, thoughts=5, total=120)
    # The worker process is disposable and has no API key.
    os.environ["VOICES_PRICES"] = '{"gemini/fixture":[2,8,0.2]}'

    def model(provider, name, system, messages, tools, emit, checkpoint, output, **options):
        frames.append((system, json.dumps(messages[0])))
        if len(frames) == 1:
            call = dict(name="read_file", args={"path": "version.txt"})
            return ModelTurn(dict(role="model", parts=[dict(function_call=call)]), [call], usage)
        if len(frames) == 2:
            store.instruct(task, dict(id=str(uuid4()), kind="steer", text=correction))
            return ModelTurn(user_message(provider, "1.2.3", "assistant"), [], usage)
        answer = "v1.2.3" if messages[-1] == user_message(provider, correction) else "1.2.3"
        return ModelTurn(user_message(provider, answer, "assistant"), [], usage)

    store = Tasks(Path.cwd() / "steering.db", Path.cwd() / "permissions.json", model_request=model)
    store._launch = store._work
    config = dict(provider="gemini", model="fixture", flex=True, project=request["project"], mode="read",
                  system="Use the version file.", prompt=case.prompt, fixture_eval=True,
                  max_total_tokens=request["max_total_tokens"], raw_token_budget=request.get("raw_token_budget"))
    row = store.create(task, task, config)
    return dict(task=task, schema_version=1, status=row["status"], rounds=row["rounds"], answer=store.answer(task),
                events=store.events(task, 0), tokens=usage_totals(row["usage"]), model_usage=model_usage(row),
                cost_usd=row["cost_usd"], cache_hit_ratio=row["cache_hit_ratio"],
                stable_prefix=len(frames) == 3 and len(set(frames)) == 1)
