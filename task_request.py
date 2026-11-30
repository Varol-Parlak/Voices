"""Prepare the same task request for web and headless callers."""

import os
from pathlib import Path

from project_paths import APP_DATA, resolve_path
from prompts import build_system_prompt


def voice_options():
    return {path.stem.removeprefix("p_"): path for path in (APP_DATA / "profiles").glob("p_*.md")}


def explicit_project(value, projects):
    try:
        path = Path(value).expanduser().resolve(strict=True)
        if not path.is_dir() or path == Path(path.anchor):
            raise ValueError
        resolve_path(path, ".")
    except (OSError, RuntimeError, ValueError):
        raise ValueError("Select an existing project directory outside private storage.") from None
    return str(path), projects.get(str(path))


def prepare_task(data, *, projects, models, voices, build_prompt=build_system_prompt,
                 allow_explicit_project=False, allow_scripted=False):
    if not isinstance(data, dict):
        raise ValueError("Send task options as an object.")
    provider, model = data.get("provider"), data.get("model")
    providers = ("ollama", "gemini", "scripted") if allow_scripted else ("ollama", "gemini")
    if provider not in providers or not isinstance(model, str) or not 0 < len(model) < 200:
        raise ValueError("Select a valid provider and model.")
    if provider == "gemini" and not os.getenv("GEMINI_API_KEY"):
        raise ValueError("Set GEMINI_API_KEY in the backend environment.")
    if provider == "gemini" and model not in models()["gemini"]:
        raise ValueError("Select a model configured in VOICES_GEMINI_MODELS.")
    flex = data.get("flex", False)
    if type(flex) is not bool:
        raise ValueError("Flex must be a boolean.")
    mode, project, prompt = data.get("mode"), data.get("project"), data.get("prompt")
    if mode not in ("read", "edit") or type(project) is not str:
        raise ValueError("Select a permission mode and project.")
    selected = projects() if project else {}
    if project and allow_explicit_project:
        project, goal = explicit_project(project, selected)
    else:
        if (project and project not in selected) or (mode == "edit" and not project):
            raise ValueError("Select a configured project folder.")
        goal = selected.get(project)
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 12_000:
        raise ValueError("Enter a task of at most 12000 characters.")

    voice = data.get("voice") if isinstance(data.get("voice"), str) else None
    use_context = data.get("use_context") is True

    def system():
        persona, profile = "", ""
        voice_file = voices().get(voice)
        if voice_file:
            try:
                with voice_file.open(encoding="utf-8") as stream:
                    persona = stream.read(2500)
            except (OSError, UnicodeError):
                pass
        if goal and use_context:
            from context import get_goal_profile, load_goals
            try:
                profile = get_goal_profile(goal, load_goals())
            except (OSError, ValueError):
                pass
        return build_prompt(root=project or None, mode=mode, provider=provider, model=model,
                            profile=profile, persona=persona)

    return ({"provider": provider, "model": model, "mode": mode, "project": project,
             "flex": provider == "gemini" and flex, "goal": goal, "voice": voice,
             "prompt": prompt, "use_context": use_context}, system)
