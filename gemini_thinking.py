"""Translate composer thinking choices into Gemini API settings."""

STANDARD = ("low", "medium", "high")
WITH_MINIMAL = ("minimal", *STANDARD)
BUDGETS_25 = {"low": 1024, "medium": 4096, "high": 8192}


def thinking_levels(model):
    """Return the adjustable choices for a Gemini model ID."""
    name = model.casefold().removeprefix("models/")
    if name.startswith("gemini-3.1-flash-lite-image"):
        return "minimal", "high"
    if any(kind in name.split("-") for kind in ("image", "embedding", "tts", "audio", "live")):
        return ()
    if name.startswith(("gemini-1", "gemini-2.0")):
        return ()
    if name.startswith(("gemini-3-pro", "gemini-3.0-pro")):
        return "low", "high"
    if name.startswith(("gemini-3-flash", "gemini-3.0-flash", "gemini-3.5-flash", "gemini-3.6-flash")):
        return WITH_MINIMAL
    return STANDARD


def thinking_value(model, level):
    name = model.casefold().removeprefix("models/")
    return BUDGETS_25[level] if name.startswith("gemini-2.5-") else level
