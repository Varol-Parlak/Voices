"""Model transport for Voices. Tool execution belongs to the task runner."""

import os
import json
import random
import time
from dataclasses import dataclass

import httpx
import ollama
from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODEL = "llama3.1:8b"
OLLAMA_URL = "http://127.0.0.1:11434"
FLEX_TIMEOUT_MS = 900_000
FLEX_MAX_RETRIES = 4
FLEX_RETRY_CODES = (429, 503)


@dataclass
class ModelTurn:
    message: dict
    calls: list[dict]


def model_catalog():
    try:
        local = [entry.model for entry in ollama.Client(host=OLLAMA_URL, timeout=3).list().models
                 if entry.model and not entry.model.endswith((":cloud", "-cloud"))
                 and "embed" not in entry.model and "minicpm" not in entry.model]
    except (OSError, ollama.ResponseError, httpx.HTTPError):
        local = []
    if not local:
        local = [DEFAULT_MODEL]
    gemini = [name.strip() for name in os.getenv("VOICES_GEMINI_MODELS", "").split(",")
              if name.strip()]
    return {"ollama": local, "gemini": gemini if os.getenv("GEMINI_API_KEY") else []}


def request_turn(provider, model, system, messages, tools, emit, checkpoint, max_output, *, flex=False):
    if provider == "gemini":
        return _gemini_turn(model, system, messages, tools, emit, checkpoint, max_output, flex=flex)
    if provider == "ollama":
        return _ollama_turn(model, system, messages, tools, emit, checkpoint, max_output)
    raise ValueError("Unknown model provider.")


def _ollama_turn(model, system, messages, tools, emit, checkpoint, max_output):
    client = ollama.Client(host=OLLAMA_URL, timeout=90)
    try:
        metadata = client.show(model)
        if model.endswith((":cloud", "-cloud")) or getattr(metadata, "remote_model", None):
            raise ValueError("Select an Ollama model installed locally.")
        if tools and "tools" not in (metadata.capabilities or []):
            raise ValueError(f"{model} does not support Ollama tools. Select a tool-capable model.")
        stream = client.chat(
            model=model, messages=[{"role": "system", "content": system}, *messages],
            tools=[{"type": "function", "function": tool} for tool in tools] or None,
            stream=True, options={"num_predict": max_output},
        )
        text = []
        thinking = []
        calls = []
        with stream:
            for chunk in stream:
                checkpoint()
                if chunk.message.content:
                    text.append(chunk.message.content)
                    emit("text", {"text": chunk.message.content})
                if chunk.message.thinking:
                    thinking.append(chunk.message.thinking)
                for call in chunk.message.tool_calls or []:
                    calls.append(call.model_dump(mode="json", exclude_none=True))
                if chunk.done_reason == "length":
                    raise ValueError("Model output limit reached.")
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
    return ModelTurn(message, [call["function"] for call in calls])


def _gemini_turn(model, system, messages, tools, emit, checkpoint, max_output, *, flex):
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
    if flex:
        if "service_tier" not in types.GenerateContentConfig.model_fields:
            raise ValueError("Gemini Flex requires google-genai 1.70 or newer. Update the requirements and restart Voices.")
        flex_options = {"service_tier": "flex", "http_options": {"timeout": FLEX_TIMEOUT_MS}}
    config = types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=max_output,
        tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        **flex_options,
    )
    contents = [types.Content.model_validate(item) for item in messages]
    attempts = 1 + (FLEX_MAX_RETRIES if flex else 0)
    timeout = FLEX_TIMEOUT_MS if flex else 90_000
    try:
        with genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout)) as client:
            for attempt in range(1, attempts + 1):
                checkpoint()
                if flex:
                    emit("flex_wait", {"message": f"Waiting in Gemini Flex queue (attempt {attempt}/{attempts})…"})
                try:
                    turn = _read_gemini_stream(client, model, contents, config, emit, checkpoint, flex)
                except errors.APIError as exc:
                    if not flex or exc.code not in FLEX_RETRY_CODES or attempt == attempts:
                        raise
                    delay = min(60, 5 * 2 ** (attempt - 1) + random.uniform(0, 5))
                    emit("flex_wait", {"message": f"Gemini Flex returned HTTP {exc.code}. "
                                       f"Retrying in {delay:.0f}s (attempt {attempt + 1}/{attempts})…"})
                    _wait_for_flex_retry(delay, checkpoint)
                    continue
                return turn
    except errors.APIError as exc:
        if flex and exc.code in FLEX_RETRY_CODES:
            raise ValueError(f"Gemini Flex is unavailable after {attempts} attempts (HTTP {exc.code}). "
                             "Try again later or turn off Flex for your next request.") from exc
        if exc.code == 429:
            raise ValueError("Gemini rate or quota limit reached. Check your Google API project.") from exc
        if exc.code in (401, 403):
            raise ValueError("Gemini credentials or model access were rejected.") from exc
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
    finished = False
    stream = client.models.generate_content_stream(model=model, contents=contents, config=config)
    for chunk in stream:
        checkpoint()
        for candidate in chunk.candidates or []:
            if candidate.finish_reason == "MAX_TOKENS":
                raise ValueError("Model output limit reached.")
            if candidate.finish_reason and candidate.finish_reason not in ("STOP", "FINISH_REASON_UNSPECIFIED"):
                raise ValueError(f"Gemini stopped with {candidate.finish_reason}.")
            finished = finished or candidate.finish_reason == "STOP"
            for part in candidate.content.parts or [] if candidate.content else []:
                parts.append(part)
                if not flex and part.text and not part.thought:
                    emit("text", {"text": part.text})
                if part.function_call:
                    calls.append(part.function_call.model_dump(mode="json", exclude_none=True))
    checkpoint()
    if not parts:
        raise ValueError("Gemini returned no response.")
    if flex and not finished:
        raise ValueError("Gemini Flex ended before returning a complete response.")
    message = types.Content(role="model", parts=parts).model_dump(mode="json", exclude_none=True)
    if flex:
        emit("flex_wait", {"message": ""})
        text = "".join(part.text for part in parts if part.text and not part.thought)
        if text:
            emit("text", {"text": text})
    return ModelTurn(message, calls)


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
    return [{"role": "tool", "tool_name": call["name"], "content": json.dumps(result)}
            for call, result in zip(calls, results, strict=True)]
