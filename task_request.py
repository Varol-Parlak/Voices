"""Prepare the same task request for web and headless callers."""

import os
from pathlib import Path

from external_models import ROUTES, capabilities
from gemini_thinking import thinking_levels
from project_paths import APP_DATA, resolve_path
from project_registry import get_goal_profile
from prompts import build_system_prompt


def voice_options():
    return {path.stem.removeprefix("p_"): path for path in (APP_DATA / "profiles").glob("p_*.md")}


def render_system(config, root, *, voices=voice_options, build_prompt=build_system_prompt, profile_enabled=True):
    persona, profile = "", ""
    voice = config.get("voice")
    voice_file = voices().get(voice)
    if voice_file:
        try:
            with voice_file.open(encoding="utf-8") as stream:
                persona = stream.read(2500)
        except (OSError, UnicodeError):
            pass
    if profile_enabled and config.get("goal") and config.get("use_context"):
        try:
            profile = get_goal_profile(config["goal"])
        except (OSError, ValueError):
            pass
    return build_prompt(root=root, mode=config["mode"], provider=config["provider"], model=config["model"],
                        profile=profile, persona=persona)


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
    if provider not in (*providers, *ROUTES) or not isinstance(model, str) or not 0 < len(model) < 200:
        raise ValueError("Select a valid provider and model.")
    if provider == "gemini" and not os.getenv("GEMINI_API_KEY"):
        raise ValueError("Set GEMINI_API_KEY in the backend environment.")
    if provider == "gemini":
        gemini_models = models()["gemini"]
        if model not in gemini_models:
            raise ValueError("Select a model configured in VOICES_GEMINI_MODELS.")
    thinking_level = data.get("thinking_level")
    if provider in ROUTES:
        if model not in models().get(provider,[]):
            raise ValueError("Select a configured model.")
        caps=capabilities(provider, model)
        if data.get("project") and not caps["tools"] or data.get("image") and not caps["images"]:
            raise ValueError("The configured model lacks the required tools or image support.")
        if thinking_level is not None and thinking_level not in caps["levels"]:
            raise ValueError("Unsupported reasoning level.")
    elif thinking_level is not None and (provider != "gemini" or thinking_level not in thinking_levels(model)):
        raise ValueError("Select a thinking level supported by the chosen Gemini model.")
    flex = data.get("flex", False)
    if type(flex) is not bool:
        raise ValueError("Flex must be a boolean.")
    exploration, explorer_model = data.get("exploration", False), data.get("explorer_model")
    explorer_model = "" if explorer_model is None else explorer_model
    if type(exploration) is not bool or not isinstance(explorer_model, str) or len(explorer_model) > 199:
        raise ValueError("Select valid explorer options.")
    if exploration and explorer_model:
        if provider in ROUTES and explorer_model not in models().get(provider,[]):
            raise ValueError("Select a configured explorer on this provider.")
        if provider == "gemini" and explorer_model not in gemini_models:
            raise ValueError("Select an explorer from the configured Gemini models.")
        if provider == "ollama" and explorer_model.endswith((":cloud", "-cloud")):
            raise ValueError("Select an Ollama explorer installed locally.")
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

    config = {"provider": provider, "model": model, "mode": mode, "project": project,
              "flex": provider == "gemini" and flex, "goal": goal, "voice": voice,
              "prompt": prompt, "use_context": use_context,
              "exploration": bool(project and exploration), "explorer_model": explorer_model if project and exploration else ""}
    if thinking_level is not None:
        config["thinking_level"] = thinking_level
    return config, lambda: render_system(config, project or None, voices=voices, build_prompt=build_prompt)
