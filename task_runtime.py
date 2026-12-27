"""Model requests, accounting and context maintenance for an active task."""

import hashlib
import json
import time
from dataclasses import dataclass

from context_budget import (SUMMARY_SYSTEM, clear_old, measure, selected_request,
                            summarized_messages, summary_request, task_system)
from limits import LimitReached
from pricing import add_cost
from providers import message_text, user_message

USAGE_KEYS = ("input", "output", "thoughts", "cached", "total")


def charged(usage):
    return (max(0, usage.get("input", 0) - usage.get("cached", 0)) + usage.get("output", 0)
            + usage.get("thoughts", 0) + usage.get("reservation_charge", 0))


@dataclass(frozen=True)
class RequestPlan:
    system: str
    tools: list
    output: int
    final_only: bool = False


def raw_remaining(data):
    usage = data.get("usage", {})
    if usage.get("observations", {}).get("total", 0) != usage.get("turns", 0):
        raise LimitReached("Missing provider token usage.")
    return data["raw_token_budget"] - usage.get("total", 0)


def plan_request(data, limits, system, messages, tools):
    """Reserve raw input and output before every budgeted call, including retries and summaries."""
    if data.get("raw_token_budget") is None:
        return RequestPlan(system, tools, limits.output)
    usage = data.get("usage", {})
    remaining = raw_remaining(data)

    def reserve(prompt, declarations):
        # Leave room for provider framing and estimation error. Cache hits still count.
        estimate = measure(prompt, messages, declarations, limits, usage).tokens
        return estimate * 5 // 4 + 512

    required = reserve(system, tools)
    final_only = False
    if tools and data.get("changed") and system != SUMMARY_SYSTEM:
        final_system = system + ("\n\nGive a brief final report now. State any unfinished work and "
                                 "unrun checks explicitly. No further tools are available.")
        final_cost = reserve(final_system, [])
        if (remaining < required + limits.output + final_cost + 512
                or data["round"] + 1 >= limits.rounds):
            system, tools, required, final_only = final_system, [], final_cost, True
    output = min(limits.output, remaining - required)
    if output < min(256, limits.output):
        raise LimitReached("Insufficient token budget for another request.")
    return RequestPlan(system, tools, output, final_only)


def check_token_limit(data, limits):
    if data.get("raw_token_budget") is not None and raw_remaining(data) < 0:
        raise LimitReached("Raw token budget exceeded.")
    consumed = charged(data.get("usage", {})) - data.get("run_token_start", 0)
    if limits.total and consumed >= limits.total:
        raise LimitReached("Task token budget reached.")


def record_usage(data, turn, size, limits, emit, elapsed, *, calibrate=True):
    usage = data.setdefault("usage", {})
    observed = turn.usage or {}
    usage["reported"] = usage.get("reported", False) or bool(observed)
    if data["provider"] in ("openai","anthropic","compatible") and not observed:
        usage["reservation_charge"] = usage.get("reservation_charge",0) + size.tokens + limits.output
    observations = usage.setdefault("observations", {})
    model = data.get("model", "")
    if not calibrate:
        model = data.get("helper_model", model)
        lead = data.setdefault("summary_usage", {})
    else:
        lead = data.setdefault("lead_usage", {})
    lead_observations = lead.setdefault("observations", {})
    lead["turns"] = lead.get("turns", 0) + 1
    for key in USAGE_KEYS:
        usage[key] = usage.get(key, 0) + observed.get(key, 0)
        lead[key] = lead.get(key, 0) + observed.get(key, 0)
        if key in observed:
            observations[key] = observations.get(key, 0) + 1
            lead_observations[key] = lead_observations.get(key, 0) + 1
    if calibrate and observed.get("input", 0):
        usage["last_input"] = observed["input"]
        usage["last_chars"] = size.chars
    data["model_turns"] = data.get("model_turns", 0) + 1
    usage["turns"] = data["model_turns"]
    flex = data.get("flex", False)
    add_cost(usage, data["provider"], model, observed, flex)
    emit("usage", {"cost_usd": usage["cost_usd"], "cache_hit_ratio": usage["cache_hit_ratio"],
                   "flex": flex, "round": data["round"], "turn": data["model_turns"],
                   "total": {key: usage[key] for key in USAGE_KEYS}, "reported": usage["reported"],
                   "context": {"used": observed.get("input") or size.tokens, "window": limits.context},
                   "elapsed": round(elapsed, 1)})


def fit_context(data, limits, tools, invoke, emit, persist, elapsed):
    messages, size = selected_request(data, limits, tools)
    if not size.exceeds(0.72):
        data.pop("clearing_active", None)
    elif not data.get("clearing_active") and len(data["messages"]) > 1:
        previous = data["messages"]
        clear_old(data, limits, tools, keep_last=3)
        if data["messages"] is not previous:
            data["clearing_active"] = True
            persist()
        messages, size = selected_request(data, limits, tools)
    if size.exceeds(0.80) and len(data["messages"]) > 2:
        old_size = size
        try:
            summary_messages = summary_request(data, limits)
            turn = invoke(SUMMARY_SYSTEM, summary_messages, [], lambda *_: None)
            size = measure(SUMMARY_SYSTEM, summary_messages, [], limits, data.get("usage", {}))
            record_usage(data, turn, size, limits, emit, elapsed(), calibrate=False)
            summary = message_text(data["provider"], turn.message)
            if not summary.strip() or turn.truncated:
                raise ValueError("No complete handoff summary was returned.")
        except (ValueError, OSError):
            clear_old(data, limits, tools, 2)
        else:
            data["messages"] = summarized_messages(data, summary)
            data["history"] = []
            data["selected_history"] = []
            data.pop("clearing_active", None)
            data["cleared_upto"] = 0
            data["compactions"] = data.get("compactions", 0) + 1
            for key in ("last_input", "last_chars"):
                data.get("usage", {}).pop(key, None)
            messages, size = selected_request(data, limits, tools)
            emit("notice", {"message": f"Context compacted: ~{old_size.tokens} -> ~{size.tokens} tokens."})
        persist()
        messages, size = selected_request(data, limits, tools)
        check_token_limit(data, limits)
    if size.exceeds(0.95):
        raise ValueError("Task reached 95% of its context window after compaction. Start a narrower follow-up.")
    return messages, size


def model_output(data, limits, tools, invoke, emit, persist, elapsed):
    answer = []
    thought = ""
    last_flush = 0
    remaining = 16384

    def flush():
        nonlocal thought, last_flush
        if thought:
            emit("thought", {"text": thought})
            last_flush = time.monotonic()
            thought = ""

    def model_event(kind, payload):
        nonlocal thought, remaining
        if kind == "thought":
            chunk = payload["text"].encode()[:remaining]
            remaining -= len(chunk)
            thought += chunk.decode(errors="ignore")
            if time.monotonic() - last_flush >= 0.25:
                flush()
            return
        flush()
        if kind == "stream_reset":
            del answer[start:]
            remaining = 16384
        if kind == "text":
            answer.append(payload["text"])
        emit(kind, payload)

    if not data.get("output_retries"):
        emit("turn", {})
    while True:
        messages, size = fit_context(data, limits, tools, invoke, emit, persist, elapsed)
        start = len(answer)
        try:
            turn = invoke(task_system(data), messages, tools, model_event)
        finally:
            flush()
        record_usage(data, turn, size, limits, emit, elapsed())
        # Complete calls remain usable if surrounding prose was cut off.
        current_text = "".join(answer[start:]) or message_text(data["provider"], turn.message)
        if data.pop("final_only", False) and (turn.calls or turn.truncated or not current_text.strip()):
            raise LimitReached("Incomplete budget-limited final answer.")
        if turn.calls or (not turn.truncated and current_text.strip()):
            data.pop("output_retries", None)
            return turn, "".join(answer) or message_text(data["provider"], turn.message)
        retries = data.get("output_retries", 0)
        if retries >= 3:
            thoughts = (turn.usage or {}).get("thoughts", 0)
            raise LimitReached(f"Model output remained incomplete after 3 retries ({thoughts} thinking tokens in the last response).")
        data["output_retries"] = retries + 1
        if message_text(data["provider"], turn.message):
            data["messages"].append(turn.message)
        if turn.partial_call:
            nudge = "Your tool call was malformed or cut off. Retry with a valid JSON object and smaller arguments."
        elif turn.truncated:
            nudge = "Your output was cut off at the token limit. Continue from where you stopped."
        else:
            nudge = "Your response was empty. Make a concrete next tool call or provide a final answer."
        data["messages"].append(user_message(data["provider"], nudge))
        persist()
        check_token_limit(data, limits)


def check_repetition(data, name, args, result):
    def fingerprint(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    identity = [fingerprint([name, args]), fingerprint(result)]
    history = data.setdefault("recent_calls", [])
    history.append(identity)
    del history[:-12]
    consecutive = 0
    for previous_call, _ in reversed(history):
        if previous_call != identity[0]:
            break
        consecutive += 1
    if result.get("modified") and not result.get("warning"):
        return False
    occurrences = consecutive
    if result.get("error") or result.get("reverted") or name in {
        "list_files", "read_file", "glob", "grep", "git_status", "git_diff", "git_log", "git_show",
    }:
        occurrences = max(occurrences, history.count(identity))
    if occurrences == 3:
        result["warning"] = "This tool call keeps repeating without progress. Change your approach."
    return occurrences >= 6


def check_stall(data, finished):
    for item in finished:
        result = item["result"]
        if (result.get("error") or result.get("warning") or result.get("diagnostics")
                or result.get("plan_changed") is False or result.get("exit_code", 0) != 0):
            continue
        if result.get("modified") or "changed" not in result:
            data["stalled_rounds"] = 0
            return None
    rounds = data.get("stalled_rounds", 0) + 1
    data["stalled_rounds"] = rounds
    if rounds >= 6:
        raise LimitReached("Six consecutive tool rounds made no progress.")
    if rounds == 3:
        return "The last three tool rounds made no progress. Re-read the relevant state or try a different approach."
    return None


class CommandOutput:
    def __init__(self, limit):
        self.head_limit = limit // 4
        self.tail_limit = limit - self.head_limit
        self.head = []
        self.tail = []
        self.head_size = self.tail_size = self.total = 0

    def add(self, stream, text):
        self.total += len(text)
        head = text[:max(0, self.head_limit - self.head_size)]
        if head:
            self.head.append((stream, head))
            self.head_size += len(head)
        tail = text[len(head):]
        if tail:
            self.tail.append((stream, tail))
            self.tail_size += len(tail)
        while self.tail_size > self.tail_limit:
            label, chunk = self.tail[0]
            cut = min(len(chunk), self.tail_size - self.tail_limit)
            self.tail_size -= cut
            if cut == len(chunk):
                self.tail.pop(0)
            else:
                self.tail[0] = (label, chunk[cut:])

    def result(self):
        output = {"stdout": [], "stderr": []}
        omitted = self.total - self.head_size - self.tail_size
        for stream, text in self.head:
            output[stream].append(text)
        if omitted:
            label = self.tail[0][0] if self.tail else "stdout"
            output[label].append(f"\n[... {omitted} characters omitted ...]\n")
        for stream, text in self.tail:
            output[stream].append(text)
        return {stream: "".join(chunks) for stream, chunks in output.items()}, bool(omitted)
