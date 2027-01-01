import json
from test_support import mock_environment
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx

from external_models import ProviderError, check_endpoint, ROUTES, capabilities
from integrations import run, target
from providers import clear_tool_results, request_turn, tool_messages
from task_tools import schemas


def mock_http(handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return patch("httpx.Client", return_value=client)


class Routes(unittest.TestCase):
    def test_streamed_tools_and_results(self):
        for p, (_, key) in ROUTES.items():
            with self.subTest(provider=p), mock_environment(
                {
                    key: "private",
                    f"VOICES_{p.upper()}_MODELS": "model",
                    "VOICES_COMPATIBLE_URL": "http://127.0.0.1:8123/v1",
                    "VOICES_MODEL_OPTIONS": "{}",
                },
            ):
                events = (
                    [
                        {"message": {"usage": {"input_tokens": 12}}},
                        {"delta": {"text": "test"}},
                        {"index": 0, "content_block": {"type": "tool_use", "id": "ref", "name": "read_file"}},
                        {"index": 0, "delta": {"partial_json": '{"path":"a"}'}},
                        {"delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 8}},
                    ]
                    if p == "anthropic"
                    else [
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "content": "test",
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "ref",
                                                "function": {"name": "read_file", "arguments": '{"path":'},
                                            }
                                        ],
                                    }
                                }
                            ]
                        },
                        {
                            "choices": [
                                {
                                    "finish_reason": "tool_calls",
                                    "delta": {
                                        "tool_calls": [{"index": 0, "function": {"arguments": '"a"}'}}]
                                    },
                                }
                            ]
                        },
                        {"usage": {"prompt_tokens": 12, "completion_tokens": 8}},
                    ]
                )
                posted = []

                def handler(r):
                    posted.append(json.loads(r.content))
                    return httpx.Response(
                        200, text="".join("data: " + json.dumps(e) + "\n\n" for e in events)
                    )

                output = []

                def send(msg):
                    with mock_http(handler):
                        return request_turn(
                            p,
                            "model",
                            "system",
                            msg,
                            schemas("read"),
                            lambda k, v: output.append(v),
                            lambda: None,
                            200,
                        )

                turn = send([])
                self.assertEqual(turn.calls, [dict(id="ref", name="read_file", arguments={"path": "a"})])
                self.assertEqual(turn.usage["total"], 20)
                self.assertEqual(output, [dict(text="test")])
                send([turn.message, *tool_messages(p, turn.calls, [{"ok": True}])])
                self.assertIn("ref", json.dumps(posted[1]["messages"][-1]))
                self.assertNotIn("private", json.dumps(posted))

    @mock_environment(
        {
            "OPENAI_API_KEY": "private",
            "VOICES_OPENAI_MODELS": "primary,backup",
            "VOICES_MODEL_OPTIONS": '{"openai/primary":{"fallback":"backup","reasoning":true}}',
        },
    )
    def test_fallback_only_before_stream(self):
        seen = []

        def fail(r):
            seen.append(json.loads(r.content)["model"])
            return httpx.Response(429, text="private")

        with mock_http(fail), self.assertRaises(ProviderError) as caught:
            request_turn("openai", "primary", "test", [], [], lambda *_: None, lambda: None, 128)
        self.assertEqual(seen, ["primary", "backup"])
        self.assertNotIn("private", str(caught.exception))
        self.assertIn("low", capabilities("openai", "primary")["levels"])
        with self.assertRaises(ValueError):
            check_endpoint("http://invalid.example/v1")

    @mock_environment({"VOICES_MCP_DOCS_TOKEN": "private"})
    def test_scope_auth_revocation_and_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cfg = folder / "integrations.json"
            cfg.write_text(
                json.dumps(
                    {
                        "project": {
                            "servers": {
                                "docs": {
                                    "tools": ["search", "delete"],
                                    "url": "https://example.org/mcp",
                                    "token_env": "VOICES_MCP_DOCS_TOKEN",
                                }
                            }
                        }
                    }
                )
            )
            args = dict(server="docs", tool="search", arguments="{}")
            approval = target(folder, "project", "mcp_read", args)
            with self.assertRaises(ValueError):
                target(folder, "other", "mcp_read", args)
            calls = []

            def handler(r):
                self.assertEqual(r.headers["authorization"], "Bearer private")
                cmd = json.loads(r.content)
                if "id" not in cmd:
                    return httpx.Response(202)
                if cmd["method"] == "tools/call":
                    calls.append(cmd["params"]["name"])
                data = {
                    1: dict(protocolVersion="2025-06-18"),
                    2: dict(
                        tools=[dict(name="search", annotations={"readOnlyHint": True}), dict(name="delete")]
                    ),
                    7: {"found": 1},
                }
                return httpx.Response(200, json=dict(id=cmd["id"], result=data[cmd["id"]]))

            def invoke():
                with mock_http(handler):
                    return run(folder, "project", "mcp_read", args, approval, lambda: None, 500)

            self.assertIn("found", invoke()["untrusted_external_data"])
            args["tool"] = "delete"
            with self.assertRaises(ValueError):
                invoke()
            cfg.write_text("{}")
            with self.assertRaises(ValueError):
                invoke()
            self.assertEqual(calls, ["search"])

    @mock_environment({"BRAVE_SEARCH_API_KEY": "fake"})
    def test_search_redacts_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = {"query": "voices"}
            approved = target(Path(tmp), "p", "web_search", args)
            with mock_http(lambda r: httpx.Response(200, json={"web": {"results": [{"title": "News"}]}})):
                data = run(Path(tmp), "p", "web_search", args, approved, lambda: None, 400)
                self.assertIn("News", data["untrusted_external_data"])
                self.assertNotIn("fake", str(data))

    def test_clear_tool_results_preserves_call_ids_and_pinned_skills(self):
        for p in ROUTES:
            with self.subTest(provider=p):
                messages = [
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "c1", "function": {"name": "read_file", "arguments": {"path": "a.py"}}},
                        {"id": "c2", "function": {"name": "use_skill", "arguments": {"name": "demo"}}},
                    ]},
                    {"role": "tool", "tool_name": "read_file", "tool_call_id": "c1",
                     "content": json.dumps({"text": "old body"})},
                    {"role": "tool", "tool_name": "use_skill", "tool_call_id": "c2",
                     "content": json.dumps({"skill": "demo", "text": "keep skill"})},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "c3", "function": {"name": "grep", "arguments": {"pattern": "foo"}}},
                    ]},
                    {"role": "tool", "tool_name": "grep", "tool_call_id": "c3",
                     "content": json.dumps({"files": ["a.py"]})},
                ]
                cleared, upto = clear_tool_results(p, messages, 0, keep_last=1)
                self.assertEqual(upto, 3)
                self.assertTrue(json.loads(cleared[1]["content"])["cleared"])
                self.assertEqual(cleared[1]["tool_call_id"], "c1")
                self.assertEqual(cleared[1]["tool_name"], "read_file")
                self.assertEqual(json.loads(cleared[2]["content"]), {"skill": "demo", "text": "keep skill"})
                self.assertEqual(cleared[2]["tool_call_id"], "c2")
                self.assertEqual(json.loads(cleared[4]["content"]), {"files": ["a.py"]})
                self.assertEqual(cleared[4]["tool_call_id"], "c3")
