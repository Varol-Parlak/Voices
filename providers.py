"""Model transport for Voices. Tool execution belongs to the task runner."""

import os
import json
from dataclasses import dataclass

import httpx
import ollama
from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODEL = "llama3.1:8b"
OLLAMA_URL = "http://127.0.0.1:11434"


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


def request_turn(provider, model, system, messages, tools, emit, checkpoint, max_output):
    adapter = {"ollama": _ollama_turn, "gemini": _gemini_turn}.get(provider)
    if adapter is None:
        raise ValueError("Unknown model provider.")
    return adapter(model, system, messages, tools, emit, checkpoint, max_output)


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


def _gemini_turn(model, system, messages, tools, emit, checkpoint, max_output):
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
    config = types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=max_output,
        tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    # Keep all native parts, including thought signatures, for subsequent tool rounds.
    parts = []
    calls = []
    try:
        with genai.Client(api_key=key, http_options=types.HttpOptions(timeout=90000)) as client:
            for chunk in client.models.generate_content_stream(
                model=model, contents=[types.Content.model_validate(item) for item in messages],
                config=config,
            ):
                checkpoint()
                for candidate in chunk.candidates or []:
                    if candidate.finish_reason == "MAX_TOKENS":
                        raise ValueError("Model output limit reached.")
                    if candidate.finish_reason and candidate.finish_reason not in ("STOP", "FINISH_REASON_UNSPECIFIED"):
                        raise ValueError(f"Gemini stopped with {candidate.finish_reason}.")
                    for part in candidate.content.parts or [] if candidate.content else []:
                        parts.append(part)
                        if part.text and not part.thought:
                            emit("text", {"text": part.text})
                        if part.function_call:
                            calls.append(part.function_call.model_dump(mode="json", exclude_none=True))
    except errors.APIError as exc:
        if exc.code == 429:
            raise ValueError("Gemini rate or quota limit reached. Check your Google API project.") from exc
        if exc.code in (401, 403):
            raise ValueError("Gemini credentials or model access were rejected.") from exc
        if exc.code in (400, 404) and tools:
            raise ValueError("Gemini rejected the model or tool request. Check model access and function calling support.") from exc
        raise ValueError(f"Gemini rejected the request (HTTP {exc.code}). Check model access and configuration.") from exc
    if not parts:
        raise ValueError("Gemini returned no response.")
    message = types.Content(role="model", parts=parts).model_dump(mode="json", exclude_none=True)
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
