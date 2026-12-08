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
