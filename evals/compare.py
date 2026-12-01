"""Compare paired evaluation outcomes by case revision and repeat."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from evals.run import SCHEMA_VERSION


def read_report(path):
    with Path(path).open(encoding="utf-8") as stream:
        report = json.load(stream)
    if (not isinstance(report, dict) or type(report.get("schema_version")) is not int
            or report["schema_version"] != SCHEMA_VERSION or report.get("kind") not in ("live", "scripted")
            or not isinstance(report.get("execution"), dict) or not isinstance(report.get("runs"), list)
            or not report["runs"]):
        raise ValueError("Unsupported or malformed evaluation report.")
    execution = report["execution"]
    if any(not isinstance(execution.get(key), str) for key in ("provider", "model", "tier")):
        raise ValueError("Missing provider, model, or tier in evaluation report.")
    return report


def group_runs(report):
    cases = defaultdict(dict)
    for run in report["runs"]:
        if (not isinstance(run, dict) or any(not isinstance(run.get(key), str) or not run[key]
                                            for key in ("case", "fixture_revision"))
                or type(run.get("repeat")) is not int or run["repeat"] < 1 or type(run.get("passed")) is not bool):
            raise ValueError("Malformed case record.")
        repeats = cases[run["case"]]
        if run["repeat"] in repeats:
            raise ValueError("Duplicate case and repeat in evaluation report.")
        repeats[run["repeat"]] = run
    return cases


def compare_reports(old, new):
    before, after = group_runs(old), group_runs(new)
    mode_changed = old["kind"] != new["kind"] or (
        old["execution"].get("trust_project_code") != new["execution"].get("trust_project_code")
    )
    exploration = any(report["execution"].get("exploration") for report in (old, new))
    if exploration:
        mode_changed |= any(
            old["execution"].get(key) != new["execution"].get(key)
            for key in ("provider", "model", "tier", "seed", "max_total_tokens", "timeout")
        )
    cases = []
    for case in sorted(before.keys() | after.keys()):
        old_runs, new_runs = before.get(case, {}), after.get(case, {})
        counts, changed = Counter(), []
        for repeat in sorted(old_runs.keys() | new_runs.keys()):
            a, b = old_runs.get(repeat), new_runs.get(repeat)
            if a is None or b is None:
                outcome = "unpaired"
            elif mode_changed or a["fixture_revision"] != b["fixture_revision"]:
                outcome = "incompatible"
            elif exploration and any(run.get("verifier") not in ("pass", "fail") or
                                     run.get("result") != "completed" for run in (a, b)):
                outcome = "inconclusive"
            elif a["passed"] and not b["passed"]:
                outcome = "regression"
            elif not a["passed"] and b["passed"]:
                outcome = "improvement"
            else:
                outcome = "unchanged"
            counts[outcome] += 1
            if outcome != "unchanged":
                changed.append((repeat, outcome))
        cases.append({"case": case, "old": len(old_runs), "new": len(new_runs), "counts": counts,
                      "outcomes": changed})
    return cases


def exploration_totals(report):
    by_model = defaultdict(list)
    for run in report["runs"]:
        for item in run.get("model_usage", []):
            by_model[(item["role"], item["model"])].append(item["tokens"])
    totals = {}
    for key, rows in by_model.items():
        totals[key] = {}
        for token in rows[0]:
            values = [row.get(token) for row in rows]
            totals[key][token] = sum(values) if all(value is not None for value in values) else None
    return totals


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    args = parser.parse_args(argv)
    try:
        old, new = read_report(args.old), read_report(args.new)
        cases = compare_reports(old, new)
    except (OSError, ValueError) as exc:
        print(f"Cannot compare reports: {exc}", file=sys.stderr)
        return 2
    for title, report in (("Old", old), ("New", new)):
        execution = report["execution"]
        print(f"{title}: {report['kind']} {execution['provider']}/{execution['model']} "
              f"({execution['tier']}), harness {report.get('harness_revision') or 'unknown'}")
        if execution.get("exploration"):
            runs = report["runs"]
            verified = sum(run["passed"] for run in runs)
            seconds = sum(run.get("latency_seconds", 0) for run in runs)
            print(f"  Exploration {execution['exploration']}, verified {verified}/{len(runs)}, {seconds:.2f}s total")
            for (role, model), tokens in exploration_totals(report).items():
                amounts = ", ".join(f"{key}: {value if value is not None else 'unknown'}"
                                    for key, value in tokens.items())
                print(f"  {role} {model}: {amounts}")
    print()
    for case in cases:
        c = case["counts"]
        print(f"{case['case']} ({case['old']} to {case['new']} repeats): "
              f"{c['regression']} regressions, {c['improvement']} improvements, {c['unchanged']} unchanged, "
              f"{c['incompatible']} incompatible, {c['unpaired']} unpaired, {c['inconclusive']} inconclusive")
        for repeat, outcome in case["outcomes"]:
            print(f"  Repeat {repeat}: {outcome}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
