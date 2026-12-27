"""Run isolated Voices fixtures and write a versioned evaluation report."""

import argparse
import json
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from evals.cases import CASES, EXPLORER_CASES, SCRIPTED_ONLY, WORKTREE_CASES, fixture_revision
from evals.verify import verify
from git_tools import git
from process_tools import ProcessTimeout, bounded_process, scrub_environment
from task_runtime import USAGE_KEYS
from tasks import TERMINAL
from voices_cli import write_json

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 1
WORKER = "import sys; sys.path.insert(0, sys.argv[1]); from evals.worker import main; main()"
RESULT_BUDGET = 512_000


def worker_environment(provider, timeout, max_rounds=50, max_output_tokens=8192):
    env = scrub_environment()
    env.update(PYTHON_DOTENV_DISABLED="1", VOICES_MAX_ROUNDS=str(max_rounds),
               VOICES_MAX_SECONDS=str(max(1, timeout - 3)), VOICES_MAX_OUTPUT_TOKENS=str(max_output_tokens),
               VOICES_OLLAMA_NUM_CTX="16384", PYTHONDONTWRITEBYTECODE="1",
               VOICES_ENV_PASSTHROUGH="PYTHONDONTWRITEBYTECODE")
    if provider == "gemini":
        env.update(GEMINI_API_KEY=os.environ["GEMINI_API_KEY"], VOICES_GEMINI_MODELS=os.environ["VOICES_GEMINI_MODELS"])
    return env


def harness_revision():
    try:
        output, capped = git(ROOT, ["rev-parse", "--verify", "HEAD"], lambda: None, 128)
        status, status_capped = git(ROOT, ["status", "--porcelain=v1", "-z"], lambda: None, 16_384)
        return output.decode("ascii").strip() + ("+dirty" if status or status_capped else "") if not capped else None
    except (ValueError, OSError):
        return None


def decode_worker(raw):
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Invalid worker result.")
    tokens, evidence = result.get("tokens"), result.get("evidence")
    trace = result.get("trace")
    status = result.get("status")
    if (type(result.get("schema_version")) is not int or result["schema_version"] != SCHEMA_VERSION
            or not isinstance(status, str) or status not in TERMINAL
            or not isinstance(result.get("answer"), str) or type(result.get("rounds")) is not int
            or result["rounds"] < 0
            or not isinstance(tokens, dict) or set(tokens) != set(USAGE_KEYS)
            or any(value is not None and (type(value) is not int or value < 0) for value in tokens.values())
            or not isinstance(evidence, list)
            or not isinstance(trace, list) or any(not isinstance(call, dict) for call in trace)
            or not isinstance(result.get("tool_failures"), list) or not isinstance(result.get("stop_reason"), str)
            or any(not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in evidence)):
        raise ValueError("Invalid worker result.")
    return result


def run_case(case_id, repeat, settings):
    case = CASES[case_id]
    start = time.monotonic()
    record = {"case": case_id, "fixture_revision": fixture_revision(case), "repeat": repeat,
              "result": "error", "verifier": "not_run", "passed": False, "failure_category": None,
              "rounds": None, "tools": {}, "tokens": dict.fromkeys(USAGE_KEYS)}
    if "raw_token_budget" in settings:
        record["raw_token_budget"] = settings["raw_token_budget"]
    with tempfile.TemporaryDirectory(prefix="voices-eval-") as directory:
        control = Path(directory).resolve()
        origin = control / "project"
        project = origin / "src" if case_id in WORKTREE_CASES else origin
        for relative, content in case.files.items():
            path = project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode("utf-8"))
        request = {**settings, "case": case_id, "project": str(project)}
        try:
            if case_id in WORKTREE_CASES:
                hooks = control / "empty-hooks"
                hooks.mkdir()
                for args in (["init"], ["config", "core.autocrlf", "false"], ["add", "src"],
                             ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                              "commit", "-m", "Fixture"]):
                    git(origin, args, lambda: None, hooks_dir=hooks)
            with tempfile.TemporaryFile(dir=control) as stream:
                stream.write(json.dumps(request).encode("utf-8"))
                stream.seek(0)
                raw, capped, code = bounded_process(
                    [sys.executable, "-I", "-c", WORKER, str(ROOT)], cwd=control,
                    env=worker_environment(settings["provider"], settings["timeout"],
                                           settings.get("max_rounds", 50), settings.get("max_output_tokens", 8192)),
                    limit=RESULT_BUDGET,
                    checkpoint=lambda: None, timeout=settings["timeout"], stdin=stream,
                )
            if capped or code != 0:
                record["failure_category"] = "worker_error"
            else:
                task = decode_worker(raw)
                outcome, reason = verify(case, project, control, task,
                                         trust_project_code=settings["trust_project_code"])
                result = task["status"]
                failure = {"error": "verifier_error", "fail": "verification_failed", "pass": None}[outcome]
                if result != "completed":
                    failure = f"task_{result}"
                record.update(result=result, verifier=outcome, verifier_reason=reason, failure_category=failure,
                              passed=failure is None, rounds=task["rounds"], tokens=task["tokens"],
                              model_usage=task.get("model_usage", []),
                              cost_usd=task.get("cost_usd"), cache_hit_ratio=task.get("cache_hit_ratio"),
                              trace=task["trace"], tool_failures=task["tool_failures"], stop_reason=task["stop_reason"],
                              tools=dict(sorted(Counter(item["name"] for item in task["evidence"]).items())))
        except ProcessTimeout:
            record["failure_category"] = "timeout"
        except (ValueError, UnicodeError):
            record["failure_category"] = "malformed_worker_result"
        except OSError:
            record["failure_category"] = "worker_error"
    record["latency_seconds"] = round(time.monotonic() - start, 3)
    return record


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("use a positive integer")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=tuple(CASES), help="Repeat to select several cases.")
    parser.add_argument("--list", action="store_true", help="List the available cases.")
    parser.add_argument("--repeats", type=positive, default=1)
    parser.add_argument("--provider", choices=("scripted", "ollama", "gemini"), default="scripted")
    parser.add_argument("--model")
    parser.add_argument("--tier", choices=("standard", "flex"), default="standard")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--exploration", choices=("off", "on"))
    parser.add_argument("--explorer-model")
    parser.add_argument("--max-total-tokens", type=positive, default=25_000)
    parser.add_argument("--max-rounds", type=positive, default=50)
    parser.add_argument("--max-output-tokens", type=positive, default=8192)
    parser.add_argument("--suite-token-budget", type=positive,
                        help="Reserve estimated input and bounded output across all cases, including cache hits.")
    parser.add_argument("--timeout", type=positive, default=120, help="Wall-clock seconds per task.")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--yes", action="store_true", help="Authorize live inference.")
    parser.add_argument("--trust-project-code", action="store_true",
                        help="Allow running edited fixture code locally for behavioral verification.")
    args = parser.parse_args(argv)
    if args.list:
        print("\n".join(CASES))
        return 0
    if not args.output:
        parser.error("Specify --output PATH.")
    live = args.provider != "scripted"
    if live and not (args.yes and args.model):
        parser.error("Live evaluations require --yes and --model.")
    if args.tier == "flex" and args.provider != "gemini":
        parser.error("Flex is available only with Gemini.")
    if args.provider == "gemini":
        if not os.getenv("GEMINI_API_KEY"):
            parser.error("Set GEMINI_API_KEY to run a live Gemini evaluation.")
        configured = os.getenv("VOICES_GEMINI_MODELS", "")
        if args.model not in {value.strip() for value in configured.split(",")}:
            parser.error("Select a Gemini model configured in VOICES_GEMINI_MODELS.")
    if args.provider == "scripted" and args.model not in (None, "replay-v1"):
        parser.error("The scripted provider uses model replay-v1.")
    if args.explorer_model and args.exploration != "on":
        parser.error("Specify --exploration on to select an explorer model.")
    if args.suite_token_budget and args.exploration == "on":
        parser.error("Suite budgets require exploration off because concurrent explorers cannot reserve tokens.")
    defaults = EXPLORER_CASES if args.exploration else CASES
    unavailable = {}
    if live:
        unavailable.update({key: f"{key} is a scripted fixture." for key in SCRIPTED_ONLY})
        if not args.trust_project_code:
            unavailable["test-fix-retest"] = "The live test-fix-retest case requires --trust-project-code."
    cases = list(dict.fromkeys(args.case or [case for case in defaults if case not in unavailable]))
    for case in cases:
        if case in unavailable:
            parser.error(unavailable[case])
    settings = {"provider": args.provider, "model": args.model or "replay-v1", "tier": args.tier,
                "seed": args.seed, "max_total_tokens": args.max_total_tokens, "timeout": args.timeout,
                "trust_project_code": args.trust_project_code, "exploration": args.exploration,
                "explorer_model": args.explorer_model, "max_rounds": args.max_rounds,
                "max_output_tokens": args.max_output_tokens, "suite_token_budget": args.suite_token_budget}
    report = {"schema_version": SCHEMA_VERSION, "harness_revision": harness_revision(),
              "kind": "live" if live else "scripted", "execution": settings,
              "configured_token_budget": args.max_total_tokens * len(cases) * args.repeats, "runs": []}
    remaining = args.suite_token_budget
    if remaining is not None:
        report["configured_token_budget"] = min(remaining, report["configured_token_budget"])
        report["remaining_suite_tokens"] = remaining
    print(f"{report['kind']} evaluation: {len(cases)} case(s), {args.repeats} repeat(s) each", file=sys.stderr)
    if live:
        print(f"Configured exposure: {report['configured_token_budget']} counted tokens. A provider turn can "
              "overshoot the limit, and unreported tokens cannot be counted.", file=sys.stderr)
    try:
        for case in cases:
            for repeat in range(1, args.repeats + 1):
                run_settings = settings
                if remaining is not None:
                    run_settings = dict(settings, raw_token_budget=min(remaining, args.max_total_tokens))
                run = run_case(case, repeat, run_settings)
                report["runs"].append(run)
                print(f"{case} [{repeat}]: {run['verifier']} ({run['result']})", file=sys.stderr)
                if remaining is not None:
                    used = run["tokens"]["total"]
                    if used is None or any("usage" not in call for call in run.get("trace", [])):
                        report["remaining_suite_tokens"] = None
                        report["suite_stop_reason"] = run.get("stop_reason", "missing_usage")
                    else:
                        remaining -= used
                        report["remaining_suite_tokens"] = remaining
                        if remaining < 0 or (remaining == 0 and len(report["runs"]) < len(cases) * args.repeats):
                            report["suite_stop_reason"] = "token_budget"
                write_json(args.output, report)
                if "suite_stop_reason" in report:
                    print("Suite stopped:", report["suite_stop_reason"], file=sys.stderr)
                    return 1
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f"Could not write evaluation results ({type(exc).__name__}).", file=sys.stderr)
        return 2
    return 0 if all(run["passed"] for run in report["runs"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
