"""Choose a project check to run through the standard command approval flow."""

import json
import tomllib

from project_paths import ProjectPaths


def project_text(path, max_bytes=64_000):
    if path is None or not path.is_file():
        return None
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def verification_profile(root):
    """Snapshot the approved check candidates before any model edits."""
    path = ProjectPaths(root).candidates([".voices/checks.json"]).get(".voices/checks.json")
    if path and path.is_file():
        checks = json.loads(project_text(path) or "null")
        if not isinstance(checks,list) or not 1 <= len(checks) <= 12:
            raise ValueError("Use 1 to 12 checks in .voices/checks.json.")
        for check in checks:
            if (not isinstance(check,dict) or not  {"name","command"} <= check.keys()
                    or check.keys()-{"name","command","paths"} or not all(
                        isinstance(check[k],str) and 0<len(check[k].strip())<=8000
                        and len(check[k].splitlines())==1 and "\0" not in check[k] for k in ("name","command"))
                    or not isinstance(check.get("paths",[]),list)
                    or not all(isinstance(p,str) for p in check.get("paths",[]))):
                raise ValueError("Each check needs a name, command and optional path patterns.")
        if len({c["name"] for c in checks})!=len(checks):
            raise ValueError("Give each check a distinct name.")
        return checks
    command = verification_command(root)
    return [{"name":"Project check","command":command}] if command else []


def verification_command(root):
    candidates = ProjectPaths(root).candidates(
        [".voices/verify.txt", "package.json", "pyproject.toml", "pytest.ini", "tests", "requirements.txt"]
    )
    explicit = candidates.get(".voices/verify.txt")
    if explicit is not None and explicit.exists():
        command = project_text(explicit, max_bytes=8000)
        if not command or not command.strip() or len(command.splitlines()) != 1 or "\0" in command:
            raise ValueError(".voices/verify.txt must contain one nonempty command on a single line.")
        return command.strip()

    manifest = project_text(candidates.get("package.json"))
    if manifest:
        try:
            config = json.loads(manifest)
            scripts = config.get("scripts") if isinstance(config, dict) else None
            if isinstance(scripts, dict):
                test = scripts.get("test")
                if isinstance(test, str) and test.strip() and "no test specified" not in test.lower():
                    return "npm test"
                lint = scripts.get("lint")
                if isinstance(lint, str) and lint.strip():
                    return "npm run lint"
        except (ValueError, RecursionError):
            pass
    pytest_ini = candidates.get("pytest.ini")
    if pytest_ini and pytest_ini.is_file():
        return "python -m pytest"
    pyproject = project_text(candidates.get("pyproject.toml"))
    if pyproject:
        try:
            tools = tomllib.loads(pyproject).get("tool")
            if isinstance(tools, dict) and "pytest" in tools:
                return "python -m pytest"
        except (ValueError, RecursionError):
            pass
    tests = candidates.get("tests")
    if tests and tests.is_dir() and any(path.is_file() for path in tests.glob("test*.py")):
        return "python -m unittest discover -s tests"
    requirements = candidates.get("requirements.txt")
    if requirements and requirements.is_file() and any(path.is_file() for path in root.glob("test_*.py")):
        return "python -m unittest discover"
    return None
