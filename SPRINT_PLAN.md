# Voices — Gemini Daily-Driver Sprint Plan

## Objective & Context

Transform **Voices** into a fast, low-friction, token-efficient daily-driver coding harness optimized for **Gemini API (Standard + Flex 50% off)** while preserving full offline testability, local Ollama compatibility, zero-build vanilla frontend speed, and strict security boundaries.

This plan is structured in **five self-contained, ROI-ordered phases (Phase 1 → Phase 5)**. Execute them sequentially. **After completing and verifying each phase, update the checkboxes in this file and commit directly to `main`** so that every completed phase is immediately durable and shippable even if the session ends early.

---

## Global Invariants & Guardrails (Read Before Editing)

1. **Never break offline verification.** Every phase MUST pass all three gates before committing:
   - `.\.venv\Scripts\python.exe -m unittest discover -v`
   - `.\.venv\Scripts\python.exe -m evals.run --output "$env:TEMP\voices-sprint-eval.json"`
   - `node --check templates/scripts.js`
   *(If `.venv` is absent on the current machine, use `python` on `PATH`.)*
2. **Preserve zero-build frontend & fast startup.** Keep `templates/index.html`, `templates/scripts.js`, and `templates/style.css` dependency-free, CSP-compliant (`default-src 'self'`), and off the critical startup path (`loadHistory` stays deferred; no model SDKs imported on Flask startup).
3. **Preserve security & worktree isolation.**
   - Never weaken `ProjectPaths`, protected-file filtering (`.env`, credentials, symlinks/junctions), launch-token CSRF checks (`X-Voices-Token`), or `owned_worktree` boundaries.
   - Shell commands with redirection/pipes/subshells (`&|;<>(){}$%^!\`` — except explicitly validated `&&` and `||` segment chains), inline code execution (`-c`, `-e`, `/c`, `--eval`, `-Command`), file deletion, package installation, history rewriting, network access, or paths outside the project (`..`, rooted paths) MUST continue requiring interactive approval.
   - Specifically: `echo fixture > shell.txt` in `test_worktrees.py` (`test_dirty_nested_origin_and_shell_output_are_isolated`) MUST still enter `waiting` state!
4. **Keep SQLite migrations backward-compatible.** Any new columns or tables must use `CREATE TABLE IF NOT EXISTS` or safe `ALTER TABLE` checks without breaking existing `memory/tasks.sqlite3` databases.

---

## Phase 1: Hands-Off Git Worktree Execution & Compound Command Policy

### Why First
Right now `command_policy.py` only auto-approves `cd`/`pwd`, and refuses local `cmd1 && cmd2` chains even when both commands are already allowed. On Gemini Flex (where rounds queue for 20–90s), pausing for manual approval on every `unittest`, `pytest`, `ruff`, or `node --check` inside an isolated Git worktree ruins unattended coding runs.

### Implementation Tasks
- [x] **1.1 Local compound command support (`command_policy.py`)**:
  - In `evaluate()`, allow multi-segment `&&` and `||` chains (`segments(command, windows)`) on the local runner when:
    1. No segment matches any project `deny` rule,
    2. No segment uses `inline_invocation(argv)` or triggers any `risk_flags(segment_text)`, and
    3. **Every** segment is individually authorized (by a saved `project`/`task` prefix rule, `working_directory_command`, or the new worktree safe-command policy below).
  - Update `suggest_rule()` / `runner_rule()` or keep single-command prefix suggestions clear; when a compound command has 1 unapproved segment, still return `"ask"` cleanly.
- [x] **1.2 Hands-off Git worktree safe-command allowlist (`command_policy.py`, `tasks.py`)**:
  - Add `worktree_safe_command(command, windows=None)` in `command_policy.py`:
    - Must parse cleanly through `tokenize(command, windows)` (which automatically rejects `<`, `>`, `|`, `;`, `$`, backticks, quotes with trailing backslashes, and unprintable chars).
    - Must have `not risk_flags(command)`, `not inline_invocation(argv)`, and `argv[0].casefold() not in DONT_REMEMBER`.
    - Must reject any argument starting with `..`, `/`, `\`, `~`, or drive letters (`^[A-Za-z]:`), and reject destructive/mutating flags.
    - Authorize non-destructive developer verification & inspection commands when running inside an **owned Git task worktree** (`checkout is not None` and `worktree_auto` is enabled):
      - Python module runners: `python` / `python3` / `py` followed by `-m` and a safe verification module in `{"unittest", "pytest", "ruff", "mypy", "flake8", "py_compile", "compileall", "doctest", "coverage", "evals.run", "evals.compare"}` (never `-c`, `-i`, `pip`, `venv`, `http.server`, or arbitrary script files).
      - Direct test/lint/type tools: `pytest`, `ruff` (`check`, `format --check`, `version`), `mypy`, `pyright`, `flake8`, `black` (only with `--check` / `--diff`), `isort` (only with `--check` / `--check-only` / `--diff`), `eslint`, `tsc` (only with `--noEmit`), `vitest` (with `run`), `jest`.
      - Node syntax check: `node` when `argv[1] == "--check"` and remaining args are relative file paths.
      - Package script checks: `npm`, `pnpm`, `yarn` for `test`, `run test`, `run lint`, `run check`, `run typecheck`, `run build`.
      - Rust / Go / .NET checks: `cargo` (`test`, `check`, `clippy`), `go` (`test`, `vet`, `build`), `dotnet` (`test`, `build`).
      - Read-only Git inspection: `git` with subcommand in `{"status", "diff", "log", "show", "rev-parse"}`.
  - Add per-project `worktree_auto` boolean to `Permissions` (`memory/permissions.json`), defaulting to **`True`** for Git worktree executions (`checkout is not None` and `runner["kind"] == "local"`), and **`False`** for non-worktree direct folder edits and `headless` runs (unless `--worktree-auto` is explicitly passed in `voices_cli.py`).
  - Pass `worktree=bool(checkout is not None and not data.get("headless"))` (or explicit CLI flag) into `_apply_policy()` -> `evaluate()` and into `start_process` policy checks in `tasks.py`, recording `auto={"reason": "built-in: safe worktree check"}` when matched.
- [x] **1.3 UI toggle & CLI flag (`server.py`, `templates/index.html`, `templates/scripts.js`, `voices_cli.py`)**:
  - Expose `worktree_auto` in `GET /api/permissions` and add `PUT /api/permissions/settings` (or extend `/api/permissions`) so the **Command rules** dialog includes a checkbox: `"Auto-approve non-destructive test, lint, and build commands in Git worktrees"` (checked by default).
  - Add `--auto-approve-worktree` to `voices_cli.py run` so headless CLI runs in Git edit worktrees can opt into the same hands-off test/lint policy.
- [x] **1.4 Tests**:
  - Add unit tests covering: local `cmd1 && cmd2` auto-approval when both match rules, rejection when one segment is unapproved or denied, worktree auto-approval of `python -m unittest discover`, `pytest -q`, `node --check app.js`, `ruff check . && python -m unittest`, and mandatory `"ask"` on `echo fixture > shell.txt`, `python -c "..."`, `pip install foo`, `rm file.txt`, `git reset --hard`, and non-worktree tasks.

**Commit after Phase 1 passes all gates:**
`git commit -am "Auto-approve safe worktree checks and compound allowed commands"`

---

## Phase 2: Gemini Prefix-Cache Stability, Explicit Caching & Accurate Flex/Thinking Cost Engine

### Why Second
Live Gemini benchmarks in `IMPLEMENTATION_PLAN.md` showed **96.3% of tokens are input tokens** and **0 cache hits on reruns**. The root cause is in `context_budget.py` and `tasks.py`: Voices mutates `system_instruction` and index-0 `messages` mid-task, invalidating Gemini's prefix cache on every edit, steering event, and context trim. In addition, `writing_workers.py` and `/critique` drop the `flex` flag (billing 2x Standard price), and `workflows.py` miscalculates Gemini USD costs.

### Implementation Tasks
- [x] **2.1 Make `system_instruction` & message-0 prefix immutable within a task run (`context_budget.py`, `tasks.py`, `task_runtime.py`)**:
  - Stop mutating `system_instruction` mid-task in `task_system(data)`:
    - Keep `data["system"]` + static mode/headless/exploration instructions fixed for the entire run.
    - Move `memory`, `project_note`, and initial `workspace_context` out of the mutable `task_system()` tail and freeze them once at task start into a single structured prefix block attached cleanly before/with the initial user turn (or freeze `initial_system_context` once on round 0 and **stop popping `workspace_context` in `tasks.py:1037-1038`**; instead tell the model in the frozen header that initial checkout hints are a round-0 snapshot superseded by subsequent reads/edits).
    - Stop appending `data["corrections"]` into `system_instruction` (`context_budget.py:72-73`); `steering` messages are already appended chronologically as user messages in `tasks.py:1122-1125` (preserve `data["corrections"]` only inside `summary_request()` / `summarized_messages()` during compaction so steering constraints survive 80% compaction!).
  - Freeze `selected_history` once when round 0 starts (`data["selected_history"]`) instead of re-slicing `history` dynamically on every round in `selected_request()`. Only drop `selected_history` when an actual compaction step occurs.
  - Add hysteresis to `clear_old()` in `task_runtime.py:99-104`: trigger tool-result clearing at `size.exceeds(0.72)` and clear down to `keep_last=3` in one discrete step (instead of triggering at `0.60` with `keep_last=6` and mutating one older message on every subsequent turn).
- [x] **2.2 Cross-provider conversation history (`tasks.py`)**:
  - In `Tasks._history()` (`tasks.py:329-348`), remove `AND json_extract(data, '$.provider') = ?` so switching models or providers mid-conversation (e.g., Gemini Pro -> Gemini Flash -> Ollama) preserves prior turn prompts, answers, and worktree handoffs via `user_message(provider, ...)`.
- [x] **2.3 Fix silent Flex 2x billing bug in sub-calls (`writing_workers.py`, `server.py`)**:
  - In `writing_workers.py:88-90`, pass `flex=True` (and extended Flex timeout) when `provider == "gemini" and data.get("flex")`.
  - In `server.py` `/api/tasks/<task>/critique`, pass `flex=bool(row.get("flex"))` when `provider == "gemini"`.
- [x] **2.4 Accurate Gemini/Flex/Cached/Thinking USD pricing & live UI HUD (`pricing.py`, `workflows.py`, `app_settings.py`, `tasks.py`, `templates/scripts.js`)**:
  - Create a small `pricing.py` module used by both `workflows.trace()` and task `usage` events:
    - Support `VOICES_PRICES` JSON mapping `"provider/model"` to `[input_per_1m, output_per_1m]` or `[input_per_1m, output_per_1m, cached_input_per_1m]`.
    - Provide sensible built-in fallback USD rates per 1M tokens for common Gemini model families (`flash-lite`, `flash`, `pro`) when `VOICES_PRICES` does not override them, and `0.0` for `ollama/*`.
    - Compute Gemini cost accurately:
      - `uncached_input = max(0, input - cached)`
      - `cached_rate = rates[2] if len(rates) >= 3 else rates[0] * 0.25`
      - `billed_output = output + thoughts` *(Gemini bills thinking tokens at the output rate)*
      - `tier_multiplier = 0.5 if (provider == "gemini" and flex) else 1.0`
      - `cost_usd = ((uncached_input * rates[0]) + (cached * cached_rate) + (billed_output * rates[1])) / 1_000_000 * tier_multiplier`
  - Add `VOICES_PRICES` to `SETTINGS_SECTIONS` in `app_settings.py` (validated as valid JSON object mapping string keys to 2- or 3-number arrays).
  - Include cumulative `cost_usd` and `cache_hit_ratio` (`cached / input` when `input > 0`) in `usage` events and task summaries, and display them concisely in `#usageTotals` in `templates/scripts.js` (e.g., `Cache 68% · ~$0.0042 · Flex`).
- [x] **2.5 Optional Gemini explicit context caching (`providers.py`, `app_settings.py`)**:
  - Add `VOICES_GEMINI_EXPLICIT_CACHE` (`off` by default, or integer minimum token estimate such as `32768`) in `app_settings.py`.
  - When enabled on Standard tier and the frozen `system_instruction` + `tools` payload exceeds the threshold, attempt `client.caches.create` (reusing the cache handle across rounds of the same task with a short 15-minute TTL) and fall back transparently to normal `system_instruction` + `tools` if the model, tier (e.g., Flex), or API project rejects explicit caching.
- [x] **2.6 Tests**:
  - Add tests proving: `system_instruction` and prefix messages remain byte-identical across multi-round edit + command + steering turns; steering constraints survive 80% compaction; `_history` works across provider switches; `pricing.py` accurately accounts for `cached`, `thoughts`, and `flex=True`; `writing_workers` and `/critique` forward `flex=True`.

**Commit after Phase 2 passes all gates:**
`git commit -am "Stabilize Gemini prefix caching, fix Flex sub-call billing, and add accurate cost tracking"`

---

## Phase 3: Gemini Flex Live Streaming, Collapsible Thinking UI & Tiered Helper-Model Routing

### Why Third
Currently on Gemini Flex (`providers.py:239, 251-255`), Voices suppresses all streamed text until completion and discards `part.thought` on both Standard and Flex. Also, cheap auxiliary jobs (compaction summaries, explorers, file workers, patch critiques, and scheduled workflows) either burn expensive lead-model tokens or are hardcoded to local Ollama only.

### Implementation Tasks
- [x] **3.1 Live streaming on Flex & Gemini thought streaming (`providers.py`)**:
  - In `_read_gemini_stream()`:
    - Clear the `flex_wait` banner (`emit("flex_wait", {"message": ""})`) as soon as the **first** candidate text, thought, or tool call part arrives, and stream `emit("text", {"text": part.text})` live during Flex turns instead of buffering until stream end!
    - When `part.thought` is truthy and `part.text` is present, emit `emit("thought", {"text": part.text})` (do NOT mix thought text into `answer` or `message_text()`).
  - In `_gemini_turn()`:
    - When `supports_thinking is not False`, request thought summaries via `include_thoughts=True` on `types.ThinkingConfig` (if `types.ThinkingConfig.model_fields` includes `include_thoughts`). If Gemini returns HTTP 400 rejecting `thinking_config` / `include_thoughts`, retry once automatically without `include_thoughts` so custom/older Gemini model IDs never fail.
- [x] **3.2 Collapsible Thinking trace in Web/Desktop UI (`templates/scripts.js`, `templates/style.css`)**:
  - Handle `"thought"` SSE/replay events in `templates/scripts.js` by rendering a compact, collapsed-by-default `<details class="thinking-trace">` above the turn's response/tool steps (updating its `<summary>` while active, e.g. `Thinking…` -> `Thought process`, and appending streamed thought chunks safely via `textContent`).
  - Persist coalesced thought text per turn in task events (bounded to e.g. 16 KB per turn) so reloading a conversation preserves collapsible reasoning without bloating SQLite.
- [x] **3.3 Tiered Gemini Helper Model routing (`app_settings.py`, `tasks.py`, `task_runtime.py`, `explorers.py`, `writing_workers.py`, `server.py`)**:
  - Add `VOICES_GEMINI_HELPER_MODEL` to `app_settings.py` ("Gemini helper model", optional model ID from `VOICES_GEMINI_MODELS`, e.g., a Flash or Flash-Lite model).
  - When `provider == "gemini"` and `VOICES_GEMINI_HELPER_MODEL` is set and present in `model_catalog()["gemini"]`:
    1. Use the helper model for context compaction (`SUMMARY_SYSTEM` calls in `tasks.py` / `task_runtime.py`), running on Standard tier if the helper model differs or inheriting `flex` safely, recording usage under `model_usage` accurately.
    2. Default `explorer_model` to the helper model when the user hasn't picked a specific explorer model.
    3. Use the helper model in `writing_workers.py` (unless overridden) and in `/api/tasks/<task>/critique`.
- [x] **3.4 Allow Gemini (including Flex) in Scheduled Workflows & Multimodal Fallbacks (`server.py`, `workflows.py`, `templates/scripts.js`)**:
  - Upgrade `schedules` (`workflows.py` + `server.py` + `showWorkflows` in `templates/scripts.js`) to support `provider` (`"ollama"` or `"gemini"`) and `flex` (`0`/`1`, defaulting to `1` when Gemini is chosen!), migrating existing `schedules` rows cleanly (`ALTER TABLE schedules ADD COLUMN provider TEXT DEFAULT 'ollama'`, `ADD COLUMN flex INTEGER DEFAULT 0`). Keep the strict `READ_TOOLS` (`list_files`, `read_file`, `grep`, `glob`), 16,000-token cap, and 300s runtime cap!
  - In `server.py` `/upload_image`, if `GEMINI_API_KEY` and a configured Gemini model are available and local Ollama `minicpm-v` fails (or when `provider=gemini` is passed), allow fallback to Gemini multimodal only when explicitly requested by the selected provider (never silently send images to Gemini when the user has Ollama selected!).
- [x] **3.5 Tests**:
  - Test live Flex text & thought event streaming, automatic retry if `include_thoughts` is unsupported, helper-model routing for compaction/workers/critique, and Gemini Flex scheduled read-only workflows (including SQLite migration of existing `schedules` table).

**Commit after Phase 3 passes all gates:**
`git commit -am "Stream Gemini Flex and thinking traces and add helper-model routing and schedules"`

---

## Phase 4: Ollama-Free Worktree Repo Intelligence & Warm Code Navigation

### Why Fourth
Right now project indexing (`context.py` + `memory.py`) requires local Ollama (`nomic-embed-text`) and is completely disabled inside Git edit worktrees (`tasks.py:795-800`), where Voices falls back to `code_intelligence.excerpts()` — a naive single-line word-overlap scan. Meanwhile `navigate_code` (`code_intelligence.py:78-115`) copies 150 files to `%TEMP%` and cold-starts a new `pylsp` process on every call.

### Implementation Tasks
- [x] **4.1 Fast pure-Python AST + BM25 code retrieval & repo map (`code_intelligence.py`, `context.py`, `tasks.py`)**:
  - Upgrade `code_intelligence.excerpts(root, query, checkpoint)` into a genuine **AST-aware BM25 + symbol-boosted retriever**:
    - Chunk visible source files (`ProjectPaths(root, checkpoint)`, respecting `SECRET` filtering and `owned_worktree` isolation) into semantic blocks: Python AST functions/classes (`chunk_python_file` logic) and structural blocks for `.js`, `.ts`, `.tsx`, `.html`, `.css`, `.md`, `.rs`, `.go`, `.json`, `.toml`.
    - Score chunks with BM25 term weighting + exact identifier / symbol-definition / filename boosts (`camelCase` and `snake_case` aware tokenization).
    - Return top ranked code blocks (`# [path.py lines start-end]`) plus a compact top-files symbol outline within `MAX_EXCERPT_CHARS` (3,000 chars).
  - In `tasks.py:795-812`:
    - Use this upgraded AST+BM25 retriever for **all** Git worktree tasks (`execution is not None`).
    - For non-worktree tasks (`execution is None`), if Chroma/Ollama fails or Ollama is offline, silently fall back to `code_intelligence.excerpts(root, data["prompt"], checkpoint)` without emitting scary failure notices, recording `{"source": "local AST/BM25 index", ...}` in `context_sources`!
  - In `context.py`, avoid spinning up background Ollama Retry spam every 15s when Ollama is not running: back off cleanly when `127.0.0.1:11434` is unreachable.
- [x] **4.2 Warm, bounded `pylsp` session pool & richer symbol fallback (`code_intelligence.py`)**:
  - Replace per-call temp-copy + `pylsp` cold spawn with a lightweight thread-safe `LspPool` (max 2 cached workspace sessions, auto-closing after 90s idle and via `atexit`):
    - Run `pylsp` against a managed snapshot directory per active workspace root (updating only changed files by mtime/hash instead of rewriting all 150 files every call, and sending `textDocument/didOpen` or `didChange`), keeping strict `scrub_environment()` and `SECRET` checks so protected files never enter the snapshot!
    - Keep a 10s per-request timeout that kills and evicts a wedged server cleanly.
  - Upgrade the non-Python text fallback in `navigate()` for `.js`, `.ts`, `.tsx`, `.go`, `.rs` so `definition` prioritizes declaration patterns (`function X`, `class X`, `const/let/var X =`, `interface/type X`, `fn X`, `struct/enum X`, `func .* X`) ahead of call sites.
- [x] **4.3 Tests**:
  - Test AST+BM25 retrieval accuracy on multi-file Python/JS fixtures (verifying exact function blocks beat noisy prose mentions, `SECRET` files are excluded, and worktree edits are reflected while origin stays untouched), silent fallback when Ollama is offline, and warm `LspPool` reuse + eviction.

**Commit after Phase 4 passes all gates:**
`git commit -am "Add Ollama-free AST/BM25 worktree retrieval and warm LSP navigation"`

---

## Phase 5: Diff-Based Workers, Full-Patch Critique, HMR Browser Checks & Sprint Evals

### Why Fifth
Closes the remaining daily-driver token traps and review blind spots: `writing_workers.py` currently wastes thousands of output tokens rewriting whole files as JSON; "Review with model" (`critique`) stops at page 0 (24 KB); and `browser_check` breaks modern HMR dev servers by killing loopback WebSockets.

### Implementation Tasks
- [x] **5.1 Search/replace edit proposals in `writing_workers.py`**:
  - Change `writing_workers.SYSTEM` and `delegate()` so workers return compact JSON:
    `{"edits": [{"old_text": "...", "new_text": "...", "replace_all": false}]}` for existing files (while still accepting `{"content": "..."}` for new/empty files or full rewrites).
  - Apply edits in-memory using `edit_tools.apply_edit`, run syntax validation for `.py` (`ast.parse`), `.json` (`json.loads`), and `.toml` (`tomllib.loads`) before accepting a proposal (returning a clear worker error if syntax is broken), and store the resulting full content + unified diff preview so `apply_proposal` and conflict verification (`verify()`) continue working identically!
- [x] **5.2 Multi-page full-diff independent critique (`server.py`, `templates/scripts.js`)**:
  - Upgrade `POST /api/tasks/<task>/critique` (`server.py:372-386`) to iterate across review diff pages (`tasks.review(task, page=...)`) up to a 96,000-character patch budget (always including `diffstat`, `files`, `commits`, and `checks`), clearly listing any files omitted beyond 96 KB instead of silently stopping at page 0 (24 KB).
- [x] **5.3 Dev-server / HMR-compatible `browser_check` (`browser_checks.py`, `task_tools.py`)**:
  - In `browser_checks.py:44`, allow WebSocket connections whose URL matches `local_origin(ws_url) == origin` (so Vite, Next.js, and local live-reload apps work properly) while continuing to abort any cross-origin WebSocket!
  - Extend `browser_check` `steps` actions (`task_tools.py:134` & `browser_checks.py:53-63`) from `("click", "fill", "expect")` to `("click", "fill", "expect", "press", "select", "wait")` (`press` calls `locator.press(value)`, `select` calls `locator.select_option(value)`, `wait` waits for `locator.wait_for(state="visible")`).
- [x] **5.4 Scripted eval scenarios & documentation sync (`evals/cases.py`, `evals/scripted.py`, `evals/verify.py`, `README.md`, `IMPLEMENTATION_PLAN.md`)**:
  - Keep all 17 baseline scripted scenarios intact and passing, and add 3 new offline scripted scenarios (bringing baseline to 20):
    1. `compound-check-retest`: verifies multi-step edit + compound check verification flow.
    2. `worktree-symbol-refactor`: exercises `navigate_code` + multi-file `multi_edit` / `apply_patch`.
    3. `cache-stable-steering` (or unit/eval harness check): verifies multi-turn tool execution maintains stable system/prefix framing and accurate token/cost reporting.
  - Update `README.md` and `IMPLEMENTATION_PLAN.md` concisely to document the new hands-off Git worktree command policy, Gemini prefix-cache & cost HUD, Flex live streaming + thinking trace, `VOICES_GEMINI_HELPER_MODEL`, Gemini schedules, and Ollama-free AST/BM25 retrieval.

**Commit after Phase 5 passes all gates:**
`git commit -am "Upgrade diff-based workers, full-patch critique, browser checks, and eval suite"`

---

## Final Sprint Sign-Off Checklist

- [x] Tracked changes are clean (pre-existing untracked `ARCHITECTURE.md` left untouched by request) on `main` with 5 atomic commits (one per completed phase).
- [x] `.\.venv\Scripts\python.exe -m unittest discover -v` passes 100%.
- [x] `.\.venv\Scripts\python.exe -m evals.run --output "$env:TEMP\voices-final.json"` exits `0` with all cases passing.
- [x] `node --check templates/scripts.js` exits `0`.
