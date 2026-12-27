# Voices implementation plan

**Status, 17 December 2026** All seven phases have local implementations. The original release criteria below remain a checklist for further validation. See [usage and rollback](README.md) and [provider setup](INTEGRATIONS.md).

| Area | Delivered | Limits |
| --- | --- | --- |
| Projects | Indexed folder counts, paged chats and transcripts, management, conversation workspaces, branch and review | Reconnect the original directory or register a new folder. Changing project can copy the last request. Old independent checkouts retain their reviews. |
| Control | Steering, questions, queued turns and restart recovery | A command already dispatched can have side effects. |
| Processes | Local line input, job logs, tree stop, Docker runner integration | No full terminal emulation. Docker daemon unavailable for a live trial. |
| Checks | Project stages, approved browser steps, image input, independent review | Browser state lasts one check. Review covers 96,000 patch characters and flags incomplete or omitted files. |
| Context | Scoped memory, workspace excerpts, current-file verification, Python LSP | Bounded source snapshots, text fallback for other languages. Project and conversation boundaries persist across provider switches. |
| Providers | Streamed HTTP adapters, declared capabilities, bounded approved search and MCP reads | Simulated HTTP contracts tested. No live cloud credentials used. |
| Delegation | Read specialists, two isolated file workers, read-only schedules, policy hooks, traces | Desktop or server must be running. Hooks are declarative. Price estimates use family defaults or user overrides. |

### Gemini daily-driver sprint

- Local Git worktrees can auto-approve recognized checks. Each conditional segment needs authorization. Headless runs opt in with `--auto-approve-worktree`. Scripts retain account permissions.
- Gemini keeps its request prefix stable, streams Flex answers and separate thought summaries, and reports cache share and estimated USD. `VOICES_PRICES` overrides rates. `VOICES_GEMINI_EXPLICIT_CACHE` enables optional Standard-tier caching.
- `VOICES_GEMINI_HELPER_MODEL` routes summaries, default explorers, writers and critique. Read-only schedules support Gemini with Flex enabled by default alongside existing Ollama schedules.
- AST/BM25 search works without Ollama on filtered checkout files. Python navigation reuses bounded snapshots. Workers propose ordered edits, and browser checks support same-origin live reload.
- The offline suite has 20 scenarios. The additions exercise compound retesting, a cross-file worktree rename and cache-stable steering. Gemini responses are simulated. See the [sprint checklist](SPRINT_PLAN.md) and [settings](README.md#task-limits-and-usage).

### Recorded release checks

The earlier scripted baseline had 17 scenarios. The Edge benchmark covers empty history, 500 chats and a 500-turn chat, including keyboard expansion, search, lazy history and collapsed sidebar requests. The native Windows smoke test used a separate temporary database and measured the window center within one pixel of the display work area. No system reboot was performed. The final hidden WebView run showed the window at 1.51 s and loaded the document at 3.03 s with ten seeded chats and a stubbed watcher. These are synthetic measurements. The final Python suite passed 155 tests with one optional browser test skipped and then passed separately in Edge. JavaScript syntax and all 17 scripted scenarios passed.

| History | Composer first / reload (ms) | Sidebar first / reload (ms) | Transferred first / reload (bytes) |
| --- | --- | --- | --- |
| Empty | 1135 / 69 | 1300 / 94 | 324250 / 33717 |
| 500 chats | 949 / 39 | 1068 / 74 | 324256 / 33723 |
| 500 turns | 442 / 44 | 578 / 72 | 324254 / 33721 |

These are single observations from Edge with an already running server. Each navigation recorded six resource entries and zero transcript or individual task requests. Timing varies with load and cache state.

Live Ollama trials used the isolated repository-search fixture, two repeats per setting and a 120-second per-task timeout. Llama 3.1 8B at a 12,000-token threshold failed both verifications without tools. Gemma 4 E2B reached the same threshold twice before editing. At 32,000 tokens Gemma passed both independent verifications, using 18,676 and 15,792 tokens in 20.1 and 20.8 seconds. These trials exercised one fixture without manual intervention. They do not establish a general completion rate.

### Gemini Helium live checks and next changes, 25 December 2026

At `cc975a2`, two disposable fixtures used `gemini-4-helium` on Flex with delegation off. The normal headless task engine ran with a temporary measurement wrapper and a 1,024-token output limit per request. Neither run executed model-edited code. The verifier checked the full file inventory, untouched files, and expected text or Python syntax trees.

| Fixture | Verified edits | Task status | Calls | Input | Output | Thinking | Total | Seconds |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `dependent-replacements` | Pass | Completed | 3 | 10,140 | 213 | 175 | 10,528 | 13.2 |
| `cross-file-rename` | Pass | Interrupted | 4 | 14,539 | 334 | 238 | 15,111 | 37.2 |

The config edit took one read and one multi-edit. For the rename, Helium located both files, read them, edited both, then searched again and requested a shell command. The headless runner rejected the ungranted command. The wrapper stopped before a fifth call because its estimate would exceed the 20,000-token allowance for that fixture. The model never had a chance to respond to the denial. Count this as one completed task out of two. The two correct file outcomes give no evidence about runtime behavior or general success rates.

Across seven calls, input accounted for 24,679 of 25,639 reported tokens (96.3%). Five responses reported 7,111 cached tokens combined. Two omitted cache usage. The totals include cached input and do not represent a bill. The wrapper used task thresholds of 12,500 and 19,000 respectively, with round limits of four and five. Voices normally subtracts reported cache hits for its threshold and checks between responses.

#### Implemented changes for the rerun

1. **Filter tools.** Headless tasks advertise tools based on runner capabilities and grants. These plain-directory fixtures now offer ten tools. The model receives explicit instructions to inspect edits and disclose unrun checks when shell access is unavailable. Permission checks still run.
2. **Reserve room for the answer.** An optional shared budget counts raw provider totals separately from the existing cache-adjusted allowance. Before each call, Voices reserves estimated input plus a margin and limits output. After changes it can request a tool-free final answer. Missing usage stops further spending.
3. **Record diagnostics.** The runner accepts round and output limits and records per-call token counts, tool names, failure categories and stop reasons. Reports omit prompts, arguments and raw provider errors.

#### Rerun results

All 164 Python tests, the JavaScript syntax check and all 17 offline scenarios passed before the live run. Both original fixture revisions ran once on Helium Flex with exploration off, a shared allowance of 26,000 raw tokens, a per-task maximum of 17,500, five rounds, 1,024 output tokens per call and a 180-second timeout. The allowance left room for estimation error below the 30,000-token target.

| Fixture | Verified edits | Task status | Calls | Input | Output | Thinking | Total | Seconds |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `dependent-replacements` | Pass | Completed | 4 | 9,844 | 246 | 170 | 10,260 | 60.7 |
| `cross-file-rename` | Pass | Completed | 4 | 8,966 | 535 | 447 | 9,948 | 40.0 |

Helium reread the config after editing. The rename used the reserved final turn with no tools after editing both files. Neither run attempted a shell command or recorded a tool error. Both passed independent file checks. The harness did not execute the edited code or retain the final prose for review.

Together the runs used 20,208 tokens, down 5,431 (21.2%). Mean input per call fell from 3,526 to 2,351 tokens. Combined elapsed time increased from 50.4 to 100.7 seconds. The rerun reported no cache counts. These single observations with different budget settings cannot isolate the effect of individual changes or establish typical latency.

## What the first release should feel like

Open Voices to a centered new chat. In the left sidebar, switch between **Projects** and **Recent**. Projects is the default when folders exist. Remember the last tab, collapsed sidebar and expanded folders. The counts below are examples.

```text
Voices                         «
+ New chat
Search chats and projects…

  Projects         Recent
  + Add project

  ▾ Voices                  10  +
      Speed up startup          ⋯
      Organize project chats    ⋯
      Fix the test runner       ⋯
      … seven more chats
  ▸ Portfolio                4  +
  ▸ Game engine              2  +
  ▸ General chats            6  +
```

- A folder represents one registered project directory. A count means distinct, unarchived conversations. Ten turns in one conversation count as one chat. Include projects with zero chats.
- The chevron expands the chat list. The plus button starts a fresh conversation in that project with its name visible in the composer. The top **New chat** opens a general chat. **Add project** reuses the existing folder picker. None of these actions grants edit permission.
- Select a chat to see its transcript in order, starting with the newest turns. Load earlier messages on scroll, keeping the reading position stable. Open detailed tool activity, approvals and diffs per turn. Reconnect to an active turn without replaying every previous event.
- Show pinned chats first, then recent activity. Support rename, pin, archive and restore. Keep archived chats accessible. Disambiguate projects with the same name using their parent folders. A missing folder keeps its chats visible with a reconnect action.
- Search all projects and saved prompts, with an optional filter for the current folder. **Recent** keeps the existing chronological view. Both tabs refer to the same conversations.
- Keep the sidebar usable with a keyboard, visible focus, labeled buttons and a mobile drawer. Opening a folder never changes the active conversation.

## Core design

| Record | Owns | Lifetime |
| --- | --- | --- |
| Project | Stable ID, display name, registered root, notes and settings | Across conversations |
| Conversation | Project ID or general, title, pinned and archived state, activity time, optional parent turn | One independent chat |
| Workspace | Conversation ID, repository identity, selected subfolder, base, current tip, last applied revision and state | From the first edit until explicit release |
| Turn | Existing task ID, prompt, provider, model, status, usage, checkpoint and verification outcome | One request and its retries |
| Event | Existing ordered task events plus steering, questions, decisions and process updates | Replayable activity |

Project chats share approved project guidance. They have separate transcripts, plans, pending approvals, working changes and processes. Never include the other nine chats in the model input merely because they belong to Voices.

### Migration and compatibility

1. Keep the existing project registration flow and canonical path checks in `project_registry.py`. Give each registered root a stable ID. Bind a moved folder only after confirming its identity. Never transfer shell grants automatically to a replacement path.
2. Add versioned SQLite metadata alongside `tasks`, `events` and `task_reviews`. Preserve existing conversation and task IDs. Back up the database with SQLite's backup API before migration. Test on a copy first.
3. Backfill metadata in resumable batches outside the first paint. Use existing conversation IDs. Put unassigned chats in **General**. Keep a conversation that spans multiple project roots intact under **Multiple projects**. Show each turn's original root and require a project choice to branch into a new edit workspace. Keep unknown paths read-only until reconnected.
4. Maintain metadata in the same transaction as task creation and status changes. Index project, archive state, activity time and conversation ID. Store compact previews separately from task JSON. Use a stable activity-time and ID cursor for paging.
5. Keep existing API and CLI behavior during rollout. Read through the legacy history path during backfill. Preserve old task worktrees and reviews until explicitly released. Test restart during migration, rerunning the migration and recovery from a backup.

### Initial API and UI changes

| Interface | Behavior |
| --- | --- |
| `GET /api/projects` | Return project IDs, labels, availability, last activity and chat counts in one summary request. |
| `GET /api/conversations` | Add optional project, archive and cursor filters. Preserve search, existing offset clients and the 30-preview page size. |
| `PATCH /api/conversations/<id>` | Validate and save rename, pin, archive and restore actions. |
| `GET /api/conversations/<id>/turns` | Support paged transcript summaries and lazy access to individual turn details. |
| `POST /api/tasks` | Validate conversation ownership, resolve the workspace and deduplicate retries. Preserve the existing launch token and origin checks. |
| `templates/index.html`, `scripts.js`, `style.css` | Add the tab switch, expandable folders, chat menus, scoped composer, transcript and loading/error states. Ignore stale responses after navigation. |

The centered composer must appear before history queries finish. A collapsed sidebar makes zero history requests. Opening Projects fetches counts once. Expanding Voices fetches only its page of previews. Opening a chat fetches only its visible turns and active stream. Load no model SDK, embeddings or browser automation runtime just to show the sidebar.

## Build order

### 1. Projects and persistent workspaces

- [ ] **1A.** Add the metadata migration and tests, then project counts, filters and sidebar navigation. Ship this independently of changes to Git execution.
- [ ] **1B.** Build the paged transcript, per-turn activity and chat management. Changing the project of an established chat starts a separate chat with explicit context selection.
- [ ] **1C.** Move Git workspace ownership from task to conversation in `tasks.py` and `worktrees.py`. Acquire one writer lease per workspace. Validate root, branch and tip on reopen. Use that workspace for both read and edit follow-ups. Keep non-Git revision checks and undo.
- [ ] **1D.** Record immutable turn checkpoints. Review either the latest turn or the cumulative changes. After Apply, keep the conversation on its current tip, track the applied baseline and avoid applying old changes twice. If the original checkout diverges, show the conflict and offer a fresh comparison. Preserve unrelated user edits. Never silently reset, commit or discard the user's checkout.
- [ ] **1E.** Add branching from a checkpoint, explicit workspace release and cleanup previews. Archive preserves work. Recovery and cleanup must respect open conversations, processes and outstanding reviews.

**Pass when** ten Voices chats remain ten after restart. Chat A edits a file, applies it without committing, then reads and edits the updated file on a follow-up. Chat B cannot see A's private changes. A second apply either applies just the new changes safely or explains a conflict. A crash, duplicate submit or stale review cannot lose or duplicate changes.

### 2. Steering and resumable task control

- [ ] Add **Steer now**, **Queue next**, **Stop** and **Continue**. Store user instructions in order with unique IDs. Show which instructions have been received and consumed.
- [ ] Before the next tool action, reconcile steering with the active plan. Invalidate obsolete pending writes and approvals. Never claim an already executed action was cancelled.
- [ ] Add a waiting-for-answer state with choices and free text, separate from permission requests. Recover unanswered questions after restart.

**Pass when** a user changes the requested design halfway through an edit and the agent follows the correction without losing prior work or executing superseded changes.

### 3. Safer execution and persistent terminals

- [ ] Keep the current Docker runner and approval checks. Add enforced filesystem and network boundaries for unattended execution. Make unrestricted local execution explicit. Show the effective runner, permitted paths and network access.
- [ ] Add workspace-owned process sessions with start, poll, input, stop, exit status, bounded logs, timeouts and process-tree cleanup. Apply the same policy to interactive input and background commands.
- [ ] Add a jobs panel with running, waiting, failed and finished states. On restart, reconcile process identity before reconnecting. Report uncertainty if a previous side effect cannot be confirmed.

**Pass when** a development server keeps running during edits, its logs are available on demand, and Stop cleans up its descendants. Test denied paths, restricted network access and separation between chats.

### 4. Verification, browser tools and review

- [ ] Extend `verification.py` from one command to an ordered project profile with changed-file checks, lint, types, tests and builds. Keep `.voices/verify.txt` working. Record skipped, unavailable, failed and passing checks separately.
- [ ] Add an on-demand Playwright session with isolated browser state, navigation, interactions, accessibility snapshots, screenshots, console errors and network failures. Support desktop and mobile sizes. Keep external side effects subject to approval.
- [ ] Give the coding model access to selected screenshots and user images when supported. Add an independent read-only review of the diff against the request, with findings tied to files, lines and test evidence.

**Pass when** a deliberately broken interaction fails a browser check even if unit tests pass, then passes after repair. A task with no applicable checks reports that it was unverified.

### 5. Context, memory and code intelligence

- [ ] Separate active task state, conversation decisions, project guidance and opt-in user preferences. Keep sources, timestamps, edit/delete controls and explicit scope. Preserve requirements and unresolved issues through compaction and provider changes.
- [ ] Build retrieval against the active workspace revision, including current edits. Reject stale or cross-workspace excerpts. Add language-server definitions, references, symbols and diagnostics with text-search fallback.
- [ ] Show what context was used and its token cost. Keep credentials, protected paths and unrelated chat content out of retrieval.

**Pass when** a long conversation remembers a prior constraint after compression and finds a newly renamed symbol in the correct workspace.

### 6. Model providers and external tools

- [ ] Preserve Ollama and Gemini. Add adapters for OpenAI, Anthropic and compatible endpoints behind a shared contract for streaming, tool calls, images, structured errors, cancellation and usage.
- [ ] Add capability detection, reasoning settings, optional caching, explicit model routing, budgets and fallback rules. Never silently move local material to a cloud model.
- [ ] Add web search alongside approved URL fetching. Support scoped MCP servers, tool discovery, authentication, deadlines and revocation. Treat retrieved content as untrusted. Start with read-only tools.

**Pass when** the same fixture runs through each supported adapter, missing capabilities are visible, and external writes or provider changes cannot bypass user policy.

### 7. Delegation, automations and diagnostics

- [ ] Extend read-only explorers into specialist research, testing and review roles. Introduce writing agents only with isolated workspaces, explicit file ownership, shared budgets, cancellation and conflict review.
- [ ] Add scheduled jobs, reusable workflows and pre/post-tool hooks. Require explicit schedules, stopping conditions, permission scopes and audit records. Prevent duplicate execution after restart.
- [ ] Add local traces for model latency, tool duration, retries, approvals, cost, context loss and verification failures. Redact sensitive values and provide retention controls.

**Pass when** two workers can complete independent changes, overlapping changes require review, and a recurring job can recover without repeating a completed action.

## Release checks for every phase

- Run the Python suite, JavaScript syntax check and scripted evals. Add regression cases with each feature. Keep the 20 scripted scenarios as the baseline.
- Add real-model trials on disposable repositories with fixed budgets and repeated runs. Measure independently verified completion, regressions, human interventions, time and token cost. Report scripted and live results separately.
- Measure cold and warm desktop startup separately. Track window shown, composer usable, sidebar ready, requests and bytes. Exercise empty history, 500 conversations, a very long chat and unavailable Ollama. Compare against the same machine and fixture before each release.
- Test interruption, restart, duplicate requests, permission denial, unavailable dependencies and corrupted or missing workspace state. Preserve old data and provide a rollback path before enabling a new storage format by default.

**First implementation milestone** Deliver 1A with ten sample Voices conversations, a second project, general chats and mixed legacy history. Verify counts, search, adding a chat, restart, keyboard navigation and lazy loading before changing workspace ownership.
