"""Model transport for Voices. Tool execution belongs to the task runner."""

import hashlib
import os
import json
import random
import time
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit

from dotenv import load_dotenv

from external_models import ROUTES, routes, capabilities
from skills import PINNED_TEXT_LIMIT, pinned_start

load_dotenv()

DEFAULT_MODEL = "llama3.1:8b"
OLLAMA_URL = "http://127.0.0.1:11434"
FLEX_TIMEOUT_MS = 900_000
FLEX_MAX_RETRIES = 4
FLEX_RETRY_CODES = (429, 503)
PINNED = {"use_skill"}


@dataclass
class ModelTurn:
    message: dict
    calls: list[dict]
    usage: dict | None = None
    truncated: bool = False
    partial_call: bool = False


def _local_models():
    # The picker only needs model names. Keep SDK initialization off the startup path.
    try:
        with closing(HTTPConnection(urlsplit(OLLAMA_URL).netloc, timeout=1)) as connection:
            connection.request("GET", "/api/tags")
            with connection.getresponse() as response:
                if response.status != 200:
                    return []
                data = json.load(response)
    except (OSError, HTTPException, ValueError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return []
    names = (entry.get("model") for entry in data["models"] if isinstance(entry, dict))
    return [name for name in names if isinstance(name, str) and name
            and not name.endswith((":cloud", "-cloud")) and "embed" not in name and "minicpm" not in name]


def model_catalog():
    local = _local_models() or [DEFAULT_MODEL]
    gemini = [name.strip() for name in os.getenv("VOICES_GEMINI_MODELS", "").split(",")
              if name.strip()]
    return {"ollama": local, "gemini": gemini if os.getenv("GEMINI_API_KEY") else [], **routes()}


def helper_model(data):
    if data["provider"] == "gemini":
        choice = os.getenv("VOICES_GEMINI_HELPER_MODEL", "").strip()
        if choice and choice in model_catalog()["gemini"]:
            return choice
    return data["model"]


def request_turn(provider, model, system, messages, tools, emit, checkpoint, max_output, *, flex=False,
                 num_ctx=16384, thinking=None, seed=None, request_timeout=None, cache_state=None):
    if provider == "gemini":
        return _gemini_turn(model, system, messages, tools, emit, checkpoint, max_output, flex=flex,
                            thinking=thinking, seed=seed, request_timeout=request_timeout, cache_state=cache_state)
    if provider == "ollama":
        return _ollama_turn(model, system, messages, tools, emit, checkpoint, max_output,
                            num_ctx=num_ctx, seed=seed, request_timeout=request_timeout)
    if provider in ROUTES:
        from external_models import request
        return request(provider,model,system,messages,tools,emit,checkpoint,max_output,thinking,request_timeout)
    raise ValueError("Unknown model provider.")


def _ollama_turn(model, system, messages, tools, emit, checkpoint, max_output, *, num_ctx=16384, seed=None,
                 request_timeout=None):
    import httpx
    import ollama
    from pydantic import ValidationError

    client = ollama.Client(host=OLLAMA_URL, timeout=request_timeout or 90)
    text, thinking, calls = [], [], []
    usage = None
    truncated = partial_call = False
    try:
        metadata = client.show(model)
        if model.endswith((":cloud", "-cloud")) or getattr(metadata, "remote_model", None):
            raise ValueError("Select an Ollama model installed locally.")
        if tools and "tools" not in (metadata.capabilities or []):
            raise ValueError(f"{model} does not support Ollama tools. Select a tool-capable model.")
        stream = client.chat(
            model=model, messages=[{"role": "system", "content": system}, *messages],
            tools=[{"type": "function", "function": tool} for tool in tools] or None,
            stream=True, options={"num_predict": max_output, "num_ctx": num_ctx,
                                  **({"seed": seed} if seed is not None else {})},
        )
        with closing(stream):
            for chunk in stream:
                checkpoint()
                if getattr(chunk, "done", False):
                    usage = normalized_usage(chunk, {"input": "prompt_eval_count", "output": "eval_count"})
                if chunk.message.content:
                    text.append(chunk.message.content)
                    emit("text", {"text": chunk.message.content})
                if chunk.message.thinking:
                    thinking.append(chunk.message.thinking)
                for call in chunk.message.tool_calls or []:
                    calls.append(call.model_dump(mode="json", exclude_none=True))
                truncated |= getattr(chunk, "done_reason", None) == "length"
    except (ValidationError, json.JSONDecodeError):
        # The SDK validates each streamed packet before yielding it.
        partial_call = True
    except (OSError, httpx.HTTPError) as exc:
        raise ValueError("Could not reach local Ollama. Start Ollama and try again.") from exc
    except ollama.ResponseError as exc:
        if exc.status_code == 404:
            raise ValueError("The selected Ollama model is unavailable. Pull it locally and refresh options.") from exc
        raise ValueError("Ollama rejected the request. Check the model and its tool support.") from exc
    message = {"role": "assistant", "content": "".join(text)}
    if calls:
        message["tool_calls"] = calls
        if thinking:
            message["thinking"] = "".join(thinking)
    return ModelTurn(message, [call["function"] for call in calls], usage,
                     truncated or partial_call, partial_call)


def cached_prefix(client, model, config, state):
    threshold = os.getenv("VOICES_GEMINI_EXPLICIT_CACHE", "")
    if state is None or not threshold.isdecimal() or len(threshold) > 10 or not int(threshold):
        return None
    from google.genai import types
    from google.genai.errors import APIError
    import httpx

    prefix = config.model_dump_json(include={"system_instruction", "tools"}, exclude_none=True)
    if len(prefix) < int(threshold) * 3.5:
        return None
    signature = hashlib.sha256((model + prefix).encode()).hexdigest()
    if state.get("signature") == signature and state.get("expires", 0) > time.time():
        return state.get("name")
    state.clear()
    state.update(signature=signature, expires=time.time() + 900)
    try:
        entry = client.caches.create(model=model, config=types.CreateCachedContentConfig(
            system_instruction=config.system_instruction, tools=config.tools, ttl="900s"))
        if entry.name:
            state["name"] = entry.name
    except (APIError, httpx.HTTPError, OSError, AttributeError, TypeError, ValueError):
        # Some models and API projects support only implicit caching.
        pass
    return state.get("name")


def _gemini_turn(model, system, messages, tools, emit, checkpoint, max_output, *, flex, thinking=None, seed=None,
                 request_timeout=None, cache_state=None):
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise ValueError("Set GEMINI_API_KEY on the server to use Gemini.")
    from google import genai
    from google.genai import errors, types

    declarations = [
        types.FunctionDeclaration(name=tool["name"], description=tool["description"],
                                  parameters_json_schema=tool["parameters"])
        for tool in tools
    ]
    flex_options = {}
    timeout = int(request_timeout * 1000) if request_timeout else FLEX_TIMEOUT_MS if flex else 90_000
    if flex:
        if "service_tier" not in types.GenerateContentConfig.model_fields:
            raise ValueError("Gemini Flex requires google-genai 1.70 or newer. Update the requirements and restart Voices.")
        flex_options = {"service_tier": "flex", "http_options": {"timeout": timeout}}
    _, _, supports_thinking = model_limits("gemini", model)
    thinking_options = {}
    if supports_thinking is not False:
        if thinking is not None:
            field = "thinking_level" if isinstance(thinking, str) else "thinking_budget"
            thinking_options[field] = thinking.upper() if isinstance(thinking, str) else thinking
        if "include_thoughts" in types.ThinkingConfig.model_fields:
            thinking_options["include_thoughts"] = True
        if thinking_options:
            flex_options["thinking_config"] = types.ThinkingConfig(**thinking_options)
    config = types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=max_output,
        tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        **({"seed": seed} if seed is not None else {}),
        **flex_options,
    )
    contents = [types.Content.model_validate(item) for item in messages]
    deadline = time.monotonic() + request_timeout if request_timeout else None
    attempts = 1 + (FLEX_MAX_RETRIES if flex else 0)
    try:
        with genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout)) as client:
            cached = None if flex else cached_prefix(client, model, config, cache_state)
            attempt = 1
            while True:
                checkpoint()
                current = config
                if deadline and flex:
                    remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
                    current = config.model_copy(update={"http_options": types.HttpOptions(timeout=remaining_ms)})
                if cached:
                    current = config.model_copy(update={
                        "system_instruction": None, "tools": None, "cached_content": cached})
                if flex:
                    emit("flex_wait", {"message": f"Waiting in Gemini Flex queue (attempt {attempt}/{attempts})…"})
                try:
                    return _read_gemini_stream(client, model, contents, current, emit, checkpoint, flex)
                except errors.APIError as exc:
                    if exc.code == 400 and thinking_options.pop("include_thoughts", False):
                        options = types.ThinkingConfig(**thinking_options) if thinking_options else None
                        config = config.model_copy(update={"thinking_config": options})
                        continue
                    if cached and exc.code in (400, 403, 404, 410):
                        cache_state.pop("name", None)
                        cached = None
                        continue
                    if not flex or exc.code not in FLEX_RETRY_CODES or attempt == attempts:
                        raise
                    delay = min(60, 5 * 2 ** (attempt - 1) + random.uniform(0, 5))
                    emit("stream_reset", {})
                    emit("flex_wait", {"message": f"Gemini Flex returned HTTP {exc.code}. "
                                       f"Retrying in {delay:.0f}s (attempt {attempt + 1}/{attempts})…"})
                    _wait_for_flex_retry(delay, checkpoint)
                    attempt += 1
    except errors.APIError as exc:
        if flex and exc.code in FLEX_RETRY_CODES:
            raise ValueError(f"Gemini Flex is unavailable after {attempts} attempts (HTTP {exc.code}). "
                             "Try again later or turn off Flex for your next request.") from exc
        if exc.code == 429:
            raise ValueError("Gemini rate or quota limit reached. Check your Google API project.") from exc
        if exc.code in (401, 403):
            raise ValueError("Gemini credentials or model access were rejected.") from exc
        if exc.code == 400 and "thinking_config" in flex_options:
            raise ValueError("Gemini rejected the thinking setting. Choose a level supported by this model.") from exc
        if flex and exc.code in (400, 404):
            raise ValueError(f"Gemini rejected the Flex request (HTTP {exc.code}). "
                             "Check whether the model and API project support Flex and any requested tools.") from exc
        if exc.code in (400, 404) and tools:
            raise ValueError("Gemini rejected the model or tool request. Check model access and function calling support.") from exc
        raise ValueError(f"Gemini rejected the request (HTTP {exc.code}). Check model access and configuration.") from exc


def _wait_for_flex_retry(delay, checkpoint):
    end = time.monotonic() + delay
    while (remaining := end - time.monotonic()) > 0:
        checkpoint()
        time.sleep(min(0.25, remaining))


def _read_gemini_stream(client, model, contents, config, emit, checkpoint, flex):
    from google.genai import types

    # Keep native parts, including thought signatures, for subsequent tool rounds.
    parts = []
    calls = []
    waiting = flex
    finished = truncated = partial_call = False
    usage = None
    stream = client.models.generate_content_stream(model=model, contents=contents, config=config)
    for chunk in stream:
        checkpoint()
        metadata = getattr(chunk, "usage_metadata", None)
        if metadata is not None:
            usage = normalized_usage(metadata, {
                "input": "prompt_token_count", "output": "candidates_token_count",
                "thoughts": "thoughts_token_count", "cached": "cached_content_token_count",
                "total": "total_token_count",
            })
            tool_input = getattr(metadata, "tool_use_prompt_token_count", None)
            if type(tool_input) is int and tool_input >= 0:
                usage["input"] += tool_input
        for candidate in chunk.candidates or []:
            truncated |= candidate.finish_reason == "MAX_TOKENS"
            if candidate.finish_reason and candidate.finish_reason not in ("STOP", "FINISH_REASON_UNSPECIFIED", "MAX_TOKENS"):
                raise ValueError(f"Gemini stopped with {candidate.finish_reason}.")
            finished = finished or candidate.finish_reason == "STOP"
            for part in candidate.content.parts or [] if candidate.content else []:
                function = part.function_call
                if waiting and (part.text or function):
                    emit("flex_wait", {"message": ""})
                    waiting = False
                if function and (not function.name or getattr(function, "will_continue", False)
                                 or getattr(function, "partial_args", None)
                                 or truncated and function.args is None):
                    partial_call = True
                    continue
                parts.append(part)
                if part.text:
                    emit("thought" if part.thought else "text", {"text": part.text})
                if function:
                    call = function.model_dump(mode="json", exclude_none=True)
                    call.setdefault("args", {})
                    calls.append(call)
    checkpoint()
    if not parts and not (truncated or partial_call):
        raise ValueError("Gemini returned no response.")
    if flex and not (finished or truncated or partial_call):
        raise ValueError("Gemini Flex ended before returning a complete response.")
    message = types.Content(role="model", parts=parts).model_dump(mode="json", exclude_none=True)
    return ModelTurn(message, calls, usage, truncated or partial_call, partial_call)


def user_message(provider, text, role="user"):
    if provider == "gemini":
        return {"role": "model" if role == "assistant" else "user", "parts": [{"text": text}]}
    return {"role": role, "content": text}


def tool_messages(provider, calls, results):
    if provider == "gemini":
        parts = []
        for call, result in zip(calls, results, strict=True):
            response = {"name": call["name"], "response": result}
            if call.get("id"):
                response["id"] = call["id"]
            parts.append({"function_response": response})
        return [{"role": "user", "parts": parts}]
    return [{"role": "tool", "tool_name": call["name"], "content": json.dumps(result),
             **({"tool_call_id":call["id"]} if provider in ROUTES else {})}
            for call, result in zip(calls, results, strict=True)]


def normalized_usage(data, fields):
    values = {}
    for key, field in fields.items():
        value = getattr(data, field, None)
        if type(value) is int and value >= 0:
            values[key] = value
    components = {"input", "output"} | ({"thoughts"} if "thoughts" in fields else set())
    if components <= values.keys():
        values.setdefault("total", sum(values[key] for key in components))
    return values


def model_limits(provider, model):
    if provider in ROUTES:
        caps = capabilities(provider, model)
        return caps["context"], caps["output"], bool(caps["levels"])
    key = os.getenv("GEMINI_API_KEY")
    return _gemini_model_limits(model, key) if provider == "gemini" and key else (None, None, None)


@lru_cache(maxsize=64)
def _gemini_model_limits(model, key):
    import httpx
    from google import genai
    from google.genai import errors, types

    try:
        with genai.Client(api_key=key, http_options=types.HttpOptions(timeout=3000)) as client:
            found = client.models.get(model=model)
    except (errors.APIError, OSError, httpx.HTTPError, ValueError):
        return None, None, None

    def token_limit(field):
        value = getattr(found, field, None)
        return value if type(value) is int and value > 0 else None

    thinking = getattr(found, "thinking", None)
    return token_limit("input_token_limit"), token_limit("output_token_limit"), (
        thinking if type(thinking) is bool else None)


def message_text(provider, message):
    if provider == "gemini":
        return "".join(part.get("text") or "" for part in message.get("parts", []) if not part.get("thought"))
    return message.get("content") or ""


def clear_tool_results(provider, messages, upto, keep_last):
    model_role = "model" if provider == "gemini" else "assistant"

    def calls(message):
        if provider == "gemini":
            return [part["function_call"] for part in message.get("parts", []) if "function_call" in part]
        return [call.get("function", {}) for call in message.get("tool_calls", [])]

    rounds = [index for index, item in enumerate(messages) if item.get("role") == model_role and calls(item)]
    cut = rounds[-keep_last] if keep_last and len(rounds) > keep_last else len(messages) if not keep_last else upto
    if cut <= upto:
        return trim_pinned_results(provider, messages), upto
    output = list(messages)
    current = []
    index_in_round = 0
    for index in range(upto, cut):
        item = messages[index]
        if item.get("role") == model_role:
            current, index_in_round = calls(item), 0
        elif provider == "ollama" and item.get("role") == "tool":
            call = current[index_in_round] if index_in_round < len(current) else {}
            name = item.get("tool_name")
            if name not in PINNED:
                output[index] = {**item, "content": json.dumps(cleared_result(name, call))}
            index_in_round += 1
        elif provider == "gemini" and any("function_response" in part for part in item.get("parts", [])):
            parts = []
            for part in item["parts"]:
                if "function_response" in part:
                    response = part["function_response"]
                    call = current[index_in_round] if index_in_round < len(current) else {}
                    name = response.get("name")
                    if name not in PINNED:
                        part = {**part, "function_response": {**response, "response": cleared_result(name, call)}}
                    index_in_round += 1
                parts.append(part)
            output[index] = {**item, "parts": parts}
    return trim_pinned_results(provider, output), cut


def trim_pinned_results(provider, messages, limit=PINNED_TEXT_LIMIT):
    locations, results = [], []

    def track(index, part_index, result):
        if isinstance(result, dict) and isinstance(result.get("text"), str) and result["text"]:
            locations.append((index, part_index))
            results.append(result)

    for index, item in enumerate(messages):
        if provider == "gemini":
            for part_index, part in enumerate(item.get("parts", [])):
                response = part.get("function_response", {})
                if response.get("name") in PINNED:
                    track(index, part_index, response.get("response"))
        elif item.get("role") == "tool" and item.get("tool_name") in PINNED:
            try:
                result = json.loads(item.get("content", ""))
            except (TypeError, ValueError):
                continue
            track(index, None, result)

    start = pinned_start(results, limit)
    if not start:
        return messages
    output = list(messages)
    for (index, part_index), result in zip(locations[:start], results[:start], strict=True):
        call = {"args": {"name": result.get("skill"), "file": result.get("file")}}
        item = output[index]
        if part_index is None:
            replacement = cleared_result(item["tool_name"], call)
            output[index] = {**item, "content": json.dumps(replacement)}
        else:
            parts = list(item["parts"])
            part = parts[part_index]
            response = part["function_response"]
            parts[part_index] = {**part, "function_response": {
                **response, "response": cleared_result(response["name"], call),
            }}
            output[index] = {**item, "parts": parts}
    return output


def cleared_result(name, call):
    args = call.get("args", call.get("arguments", {}))
    if isinstance(args, dict):
        args = {key: value[:200] if isinstance(value, str) else value
                for key, value in args.items() if isinstance(value, (str, int, bool))}
    return {"cleared": True, "tool": name, "args": args,
            "note": "Old result cleared to save context. Re-run the tool if needed."}
