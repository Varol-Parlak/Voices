"""Opt-in HTTP model routes. Keep clients and credentials out of the picker and task log."""

import json
import os
from urllib.parse import urlsplit

ROUTES = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    "compatible": ("", "VOICES_COMPATIBLE_API_KEY"),
}


class ProviderError(ValueError):
    def __init__(self, provider, code):
        self.provider, self.code = provider, code
        super().__init__(
            f"{provider} request failed ({code}). Check model capabilities, quota and credentials."
        )


def check_endpoint(url):
    u = urlsplit(url)
    if (
        not u.hostname
        or u.username is not None
        or u.query
        or u.fragment
        or (
            u.scheme != "https"
            and not (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"))
        )
    ):
        raise ValueError("Use HTTPS or an explicit loopback server without embedded credentials.")
    return url


def routes():
    enabled = {}
    for name, (url, key) in ROUTES.items():
        models = [x.strip() for x in os.getenv(f"VOICES_{name.upper()}_MODELS", "").split(",") if x.strip()]
        if models and ((url and os.getenv(key)) or (not url and os.getenv("VOICES_COMPATIBLE_URL"))):
            enabled[name] = models
    return enabled


def capabilities(provider, model):
    options = json.loads(os.getenv("VOICES_MODEL_OPTIONS") or "{}").get(f"{provider}/{model}", {})

    def limit(key, default):
        n = options.get(key, default)
        return n if type(n) is int and 0 < n <= 10_000_000 else default

    return dict(
        images=options.get("images", provider != "compatible") is True,
        tools=options.get("tools", True) is True,
        context=limit("context", 32768),
        output=limit("output", 4096),
        cache=options.get("cache") is True and provider == "anthropic",
        levels=(
            ["low", "medium", "high"] if options.get("reasoning") is True and provider != "anthropic" else []
        ),
        fallback=options.get("fallback") if options.get("fallback") in routes().get(provider, []) else None,
    )


def _messages(messages, claude):
    result = []
    for m in messages:
        role, text = m["role"], m.get("content", "")
        if role == "tool":
            if claude:
                if not result or result[-1]["role"] != "user":
                    result.append({"role": "user", "content": []})
                result[-1]["content"].append(
                    {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": text}
                )
            else:
                result.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": text})
            continue
        item = {"role": role, "content": text}
        blocks = [{"type": "text", "text": text}] if text else []
        for image in m.get("images", []):
            from browser_checks import validate_image

            mime = validate_image(image)
            blocks.append(
                {"type": "image", "source": {"type": "base64", "media_type": mime, "data": image}}
                if claude
                else {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image}"}}
            )
        for c in m.get("tool_calls", []):
            fn = c["function"]
            if claude:
                blocks.append(
                    {"type": "tool_use", "id": c["id"], "name": fn["name"], "input": fn["arguments"]}
                )
            else:
                item.setdefault("tool_calls", []).append(
                    {
                        "type": "function",
                        "id": c["id"],
                        "function": {"name": fn["name"], "arguments": json.dumps(fn["arguments"])},
                    }
                )
        if claude or m.get("images"):
            item["content"] = blocks
        result.append(item)
    return result


def _payload(provider, model, options, system, messages, tools, output, thinking):
    claude = provider == "anthropic"
    if (
        tools
        and not options["tools"]
        or thinking
        and thinking not in options["levels"]
        or (any(m.get("images") for m in messages) and not options["images"])
    ):
        raise ProviderError(provider, "unsupported capability")
    body = dict(model=model, stream=True, messages=_messages(messages, claude))
    output = min(output, options["output"])
    if claude:
        body.update(
            max_tokens=output,
            system=(
                [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
                if options["cache"]
                else system
            ),
        )
        if tools:
            body["tools"] = [
                dict(name=t["name"], description=t["description"], input_schema=t["parameters"])
                for t in tools
            ]
    else:
        body["messages"].insert(0, {"role": "system", "content": system})
        body["max_completion_tokens" if provider == "openai" else "max_tokens"] = output
        body["stream_options"] = {"include_usage": True}
        if thinking:
            body["reasoning_effort"] = thinking
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
    return body


def _parse(provider, stream, emit, checkpoint):
    from providers import ModelTurn

    chunks, calls, counts = [], {}, {}
    finish = None
    size = 0
    for line in stream:
        checkpoint()
        size += len(line)
        if size > 8_000_000:
            raise ProviderError(provider, "response too large")
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if raw == "[DONE]":
            break
        event = json.loads(raw)
        if "error" in event:
            raise ProviderError(provider, "stream error")
        text = ""
        if provider == "anthropic":
            counts.update(event.get("message", {}).get("usage") or {})
            counts.update(event.get("usage") or {})
            index = event.get("index", 0)
            block = event.get("content_block", {})
            delta = event.get("delta", {})
            if block.get("type") == "tool_use":
                calls[index] = dict(id=block["id"], name=block["name"], arguments="")
            if "partial_json" in delta:
                calls[index]["arguments"] += delta["partial_json"]
            text = delta.get("text", "")
            finish = delta.get("stop_reason") or finish
        else:
            counts.update(event.get("usage") or {})
            for choice in event.get("choices", []):
                finish = choice.get("finish_reason") or finish
                delta = choice.get("delta") or {}
                text += delta.get("content") or ""
                for part in delta.get("tool_calls", []):
                    c = calls.setdefault(part["index"], dict(id="", name="", arguments=""))
                    c["id"] += part.get("id") or ""
                    for key in ("name", "arguments"):
                        c[key] += (part.get("function") or {}).get(key) or ""
        if text:
            emit("text", {"text": text})
            chunks.append(text)
    if finish not in ("tool_calls", "tool_use", "stop", "end_turn", "stop_sequence", "length", "max_tokens"):
        raise ProviderError(provider, "incomplete or blocked response")
    truncated = finish in ("length", "max_tokens")
    message = dict(role="assistant", content="".join(chunks))
    inputs = counts.get("input_tokens", counts.get("prompt_tokens"))
    outputs = counts.get("output_tokens", counts.get("completion_tokens"))
    usage = None
    if type(inputs) is int and type(outputs) is int and min(inputs, outputs) >= 0:
        inputs += counts.get("cache_read_input_tokens", 0) + counts.get("cache_creation_input_tokens", 0)
        usage = dict(input=inputs, output=outputs, total=inputs + outputs)
    if truncated and calls:
        return ModelTurn(message, [], usage, True, True)
    for c in calls.values():
        c["arguments"] = json.loads(c["arguments"] or "{}")
        if not c["id"] or not c["name"] or not isinstance(c["arguments"], dict):
            raise ProviderError(provider, "invalid tool call")
        message.setdefault("tool_calls", []).append(
            {"id": c["id"], "function": {"name": c["name"], "arguments": c["arguments"]}}
        )
    if not calls and finish in ("tool_calls", "tool_use"):
        raise ProviderError(provider, "missing tool call")
    return ModelTurn(message, list(calls.values()), usage, truncated)


def request(provider, model, system, messages, tools, emit, checkpoint, output, thinking, timeout):
    import httpx

    if model not in routes().get(provider, []):
        raise ProviderError(provider, "route disabled")
    base, key = ROUTES[provider]
    token = os.getenv(key)
    base = check_endpoint(base or os.getenv("VOICES_COMPATIBLE_URL", "")).rstrip("/")
    claude = provider == "anthropic"
    headers = (
        {"anthropic-version": "2023-06-01", "x-api-key": token}
        if claude
        else ({"Authorization": "Bearer " + token} if token else {})
    )
    url = base + ("/messages" if claude else "/chat/completions")
    options = capabilities(provider, model)
    fallback = options["fallback"]
    try:
        with httpx.Client(timeout=timeout or 60, trust_env=False) as client:
            for target in (model, fallback):
                checkpoint()
                caps = capabilities(provider, target)
                if target != model:
                    if caps["context"] < options["context"]:
                        raise ProviderError(provider, "fallback context too small")
                    emit(
                        "notice", {"message": f"Using configured {provider} fallback {target} for this turn."}
                    )
                body = _payload(provider, target, caps, system, messages, tools, output, thinking)
                with client.stream("POST", url, headers=headers, json=body) as response:
                    if (
                        target == model
                        and fallback
                        and fallback != model
                        and response.status_code in (429, 503)
                    ):
                        continue
                    if response.status_code != 200:
                        raise ProviderError(provider, response.status_code)
                    return _parse(provider, response.iter_lines(), emit, checkpoint)
    except httpx.HTTPError as exc:
        raise ProviderError(provider, "transport error") from exc
    except (json.JSONDecodeError, TypeError, KeyError, AttributeError) as exc:
        raise ProviderError(provider, "invalid response") from exc
