# Optional model routes and read tools

Ollama stays local. The model menu only shows configured additional routes. Put keys and comma-separated model IDs in the app's private .env file using .env.example as a template and restart Voices. The compatible base URL must include the API prefix (typically /v1). Use HTTPS or loopback. The compatible endpoint must support streamed Chat Completions, including stream_options.include_usage. Anthropic uses Messages. OpenAI uses Chat Completions.

The picker shows configured capabilities. Voices does not send probe prompts. Configure model limits in VOICES_MODEL_OPTIONS. Defaults for additional routes are 32,768 context and 4,096 output tokens. Disable tools on chat-only models and images on text-only ones. Enable reasoning levels only on models supporting low, medium and high. Enabling cache on Anthropic marks the system prompt for ephemeral caching. A fallback is optional, must be on the same configured route and only runs after a 429 or 503 before any streamed text. A provider may charge for a request before reporting usage. The budget check occurs between requests.

## Search and MCP

Set BRAVE_SEARCH_API_KEY to enable web_search. To authorize a trusted MCP HTTP server, create memory/integrations.json under the Voices app directory. Use the exact configured project path. Example for Windows

```json
{
  "C:\\work\\demo": {
    "servers": {
      "docs": {
        "url": "https://docs.example.org/mcp",
        "tools": ["search"],
        "token_env": "VOICES_MCP_DOCS_TOKEN"
      }
    }
  }
}
```

Set that token variable in the private environment or omit token_env for anonymous access. Remove a server or tool from the file to revoke future access, including pending approvals. Only allow trusted endpoints. A server can misrepresent its read-only annotations. Inspect the actual query, destination and arguments before approving. Each network action requires an interactive, one-time decision. Search and MCP are disabled for headless and Docker tasks. Results are untrusted data sent to the selected model.

MCP support covers protocol 2025-06-18, a fresh Streamable HTTP session per action, JSON or single-line SSE events, up to five discovery pages and an explicit tool allowlist with readOnlyHint. No OAuth negotiation, remote write tools, stdio launch or redirects. The cooperative deadline is 15 seconds with five-second network timeouts.
