# Voices

Voices is a local web app for chat and coding tasks. It uses Ollama on your computer by default. It also supports Gemini and [optional OpenAI, Anthropic and compatible endpoints](INTEGRATIONS.md).

Voices runs project tools and stores tasks on your computer. When you select Gemini, it sends your prompt, recent history for that conversation and project (including turns from other providers), the selected voice, any enabled project context, and tool results used by that task to Google.

Other configured endpoints receive the corresponding selected task data. Selecting an external model can share project contents, memory notes, screenshots and images with its operator. Keep keys in the private app environment.

## Projects and tasks

- **Projects** shows each folder by name. Use the new chat button beside a folder to start a conversation there. The **⋯** menu opens the folder in File Explorer on Windows or removes it from Voices. Removing a project keeps its files and chats. You can still find those chats in **Recent** and re-add the same folder to group them again.
- **Recent** lists conversations across folders. Opening a chat loads ten turns at a time. Rename, pin, archive and restore from the chat controls. To switch projects, start fresh or copy the last request into an editable draft.
- Git edit conversations keep a private checkout. Follow-up reads see the same edits. Review changes before applying to your main checkout. An old turn is a checkpoint. If Voices detects a conflict, inspect the checkout and refresh the comparison. Archive preserves work. Discard releases a workspace.
- Use **Steer now** for a correction, **Queue next** for a follow-up, and **Stop** to interrupt. Pending questions and approvals are separate. **Memory** controls explicit personal, project and chat notes. Switching providers preserves conversation history. Start a new chat to keep earlier turns private.
- Use the project menu to enable **Delegate work**. Research, test inspection and review specialists are read-only. Up to two writers each receive one visible UTF-8 file and instructions. They share the parent budget and propose ordered edits or full rewrites in private temporary folders. Voices checks Python, JSON and TOML syntax before review. Review each diff separately. The merge refuses a changed base revision. The main agent remains responsible for tests.
- **Jobs** shows active and recent tasks and chat-owned processes. Local commands run with your account's permissions. Local process input is line-based. Docker sessions support logs and stop. A process whose identity cannot be confirmed after a restart is marked interrupted.
- **Jobs → Schedules** runs Ollama or Gemini workflows with only file listing, reading, glob and grep. Selecting Gemini sends task data to Google and enables Flex by default. Each job has a required interval and run count, a five-minute allowance and a 16,000-token threshold per run. A final model call can overshoot. First execution is after one interval. Missed intervals coalesce on launch. A stopped schedule prevents future runs. Stop an active task separately. Reuse a workflow in the selected project by loading it into the form.
- **Jobs → Diagnostics** shows recent local timing, budget, approval and verification metadata. Traces default to 14 days. Select the erase option and apply it to remove traces and disable future recording. This does not delete chats, task events or the schedule audit records. See [task limits and usage](#task-limits-and-usage) for pricing overrides.

### Checks and policy

Put an ordered array in the project's .voices/checks.json, for example

```json
[
  {"name":"Lint","command":"python -m ruff check .","paths":["*.py"]},
  {"name":"Tests","command":"python -m unittest"}
]
```

Existing .voices/verify.txt remains supported. Commands still go through runner permissions. Browser checks require a local, approved loopback URL and an installed Edge browser on Windows or Playwright Chromium on other platforms. Checks can click, fill, press keys, select options, wait for visibility and expect text. WebSockets must use the approved host and port. Independent review includes checks, commits, file names, diffstat and up to 96,000 characters of the pending patch. Review omitted, incomplete and binary files separately.

The private memory/integrations.json file described in [Integrations](INTEGRATIONS.md) also accepts a hooks object under a project entry. For example, `"hooks":{"before":{"deny":["start_process"],"audit":["run_command"]},"after":{"audit":["write_file"]}}`. These declarative hooks can deny a main task tool or record an event. They cannot grant access, execute scripts or sandbox a local command.

### Data and testing

The first migration backs up the old SQLite task database alongside it with the suffix .before-chats-v1. Keep this private. To roll back, close Voices, preserve the current database including any journal files in a separate location, restore that backup as memory/tasks.sqlite3 and use the previous app revision. Newer turns are only in the preserved database. Keep private worktrees until all changes are accounted for.

Run `python -m unittest`, `node --check templates/scripts.js` and `python -m evals.run --output report.json` in the virtual environment. Set VOICES_BROWSER_TEST=1 to include the browser interaction test. Run `python benchmark_startup.py` for disposable first-navigation and reload tests with Ollama unavailable. Those timings exclude native window and server initialization. See [implementation status](IMPLEMENTATION_PLAN.md) for test coverage and remaining limits.

## Set up

Run the PowerShell commands from the checkout that contains `server.py`. Use Python 3.12 and Git. If the Windows Python launcher is unavailable, run `-m venv .venv` with the full path to your Python 3.12 executable.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Choose a chat provider. Use a model that supports tools for project tasks.

- **Ollama** works without a `.env`. Start Ollama locally and run `ollama pull llama3.1:8b`.
- **Gemini** uses `.env` in the checkout. Open **Settings** to enter your API key and a comma-separated list of model IDs available to your API project. For terminal setup, copy `.env.example` to `.env` and edit `GEMINI_API_KEY` and `VOICES_GEMINI_MODELS`. Keep the key out of Git.

With project context enabled, Git worktrees use local AST and BM25 search over the current checkout. Other folders fall back to it when the optional Ollama index has no usable match. For embeddings, run `ollama pull nomic-embed-text`. Python navigation reuses up to two filtered snapshots and closes servers after 90 seconds idle. For local image analysis, run `ollama pull minicpm-v`. Images go to Gemini only when you select Gemini.

```powershell
.\.venv\Scripts\python.exe server.py
```

Open [Voices](http://127.0.0.1:5500). Flask serves the HTML, CSS and JavaScript directly on the local address. The server validates the request host and any supplied origin. Requests that change state, including image uploads, require the current launch token. Reload the page after restarting Voices.

The numeric settings are optional. Leave `VOICES_MAX_OUTPUT_TOKENS` and `VOICES_CONTEXT_TOKENS` blank to use the provider defaults in the table below. Leave `VOICES_MAX_CONTEXT_CHARS` blank for no extra character cap, `VOICES_GEMINI_THINKING` blank to use the model's setting, and `VOICES_ENV_PASSTHROUGH` blank to pass only the built-in environment variables. For a lower starting budget on Gemini, set `VOICES_MAX_TOTAL_TOKENS=100000`. The budget is checked between model responses and can be exceeded by the last response.

## Desktop app

On Windows, install the requirements into the checkout's `.venv` and use the Microsoft Edge WebView2 Runtime. From the checkout, launch Voices with PowerShell.

```powershell
.\.venv\Scripts\python.exe desktop.py
```

Use `pythonw.exe` in place of `python.exe` to launch without a console. To install a **Voices** shortcut in your Start Menu, run the following. Add `-Desktop` for a desktop shortcut as well.

```powershell
.\scripts\install_shortcut.ps1
```

**Browse…** in the desktop **Add project** form opens a Windows folder picker. Voices uses the same settings and storage in the checkout, and logs desktop errors to `memory/desktop.log`. Each checkout allows one desktop window. The browser and CLI entry points still work independently. Run one mode at a time when working with the same task database.

## Settings

Open **Settings** in the header or press **Ctrl+,** in the browser or desktop app. Save updates the checkout's `.env` and reloads the model list. New tasks use the updated limits. Reset a field and save to restore its default. To remove a stored Gemini key, choose **Clear key** and save. The CLI reads the same `.env` when launched.

When a Gemini model is selected, use **Thinking** beside the model picker to choose the effort for new tasks. The available levels depend on the model. **Default** uses the Settings value or Gemini's own default.

## Development handoff

Start with the [offline checks](#check-changes). Use the current checkout or a commit that includes the work you're handing off. A fresh clone contains the committed revision. Keep the original machine's `.env`, `goals.json` and `memory/` local. Configure providers and register project paths on the receiving machine.

| Area | Start here |
| --- | --- |
| Browser and API | [`templates/index.html`](templates/index.html), [`templates/scripts.js`](templates/scripts.js) and [`templates/style.css`](templates/style.css) implement the UI. [`server.py`](server.py) serves it and streams task activity through `/api/tasks/<id>/events`. |
| Task lifecycle | [`server.py`](server.py) and [`voices_cli.py`](voices_cli.py) share request preparation in [`task_request.py`](task_request.py) and the SQLite-backed task engine in [`tasks.py`](tasks.py). [`task_runtime.py`](task_runtime.py) handles model turns, usage and context compaction. |
| Models and skills | [`providers.py`](providers.py) routes Ollama, Gemini and configured external models. [`prompts.py`](prompts.py) builds task prompts. [`skills.py`](skills.py) discovers skills and loads guidance on demand. |
| Project tools and permissions | [`task_tools.py`](task_tools.py) defines the tools. [`project_paths.py`](project_paths.py) controls file visibility. [`command_policy.py`](command_policy.py) handles approvals, [`command_runners.py`](command_runners.py) runs commands, and [`worktrees.py`](worktrees.py) manages Git checkouts and review. |
| Project index and verification | [`context.py`](context.py) and [`memory.py`](memory.py) handle indexed context and embeddings. Root-level `test_*.py` files cover individual modules and end-to-end flows. [`evals/cases.py`](evals/cases.py) defines replay fixtures. |

## Add a project

Open the project picker, choose **Add project**, enter the absolute path to an existing folder, and submit. The project appears in the picker. Select it when you're ready to use it. Repeated submissions reuse the existing entry. Registration errors appear in the form without disturbing your current task.

On Windows, the project menu opens the selected folder in VS Code, File Explorer, or a terminal. **View diff** can open the task worktree. Click a file path in a response or diff list to open it in VS Code. Shift-click it to reveal it in Explorer. Install VS Code's command-line launcher on `PATH` to use its open action.

Voices stores registrations in the local `goals.json`. Use `goals.example.json` as a template to add optional keywords and a profile under `knowledge`. If `goals.json` is absent, Voices reads legacy `projects.json` and preserves its entries when you add a new project. A malformed registry must be repaired before registration can resume.

Use **General chat** for a conversation without project tools. Add a Markdown file named `p_<voice>.md` under `profiles` to add an option to the **Voice** menu.

Structured file tools, Git views and indexed context hide credential files, private directories, links and junctions. Only the three environment templates `.env.example`, `.env.sample` and `.env.template` are visible. Top-level generated folders such as `build` are hidden. A nested `build` is visible unless Git ignores it. When Git is unavailable, the name and path protections still apply and nested source folders remain visible. Approved local shell commands run with the permissions described below.

## Run a task

1. Select a project, provider, and model. **Read only** offers `list_files`, paged `read_file`, `glob`, `grep`, `git_status`, `git_diff`, `git_log`, `git_show`, and `update_plan`. **Edit files** adds `edit_file`, `multi_edit`, `apply_patch`, `write_file`, `delete_file`, and `run_command`.
2. Enter a request. Git edit tasks start in a private worktree from the recorded commit. Open task activity to inspect tool calls, command output, and diffs. Voices tracks file reads and revisions per task. Read an existing file before editing or overwriting it. `multi_edit` applies its replacements in order and saves only when every edit matches. `edit_file` can match changes in indentation or trailing whitespace and shows nearby lines when the text differs. `apply_patch` accepts exact unified diff hunks for one existing file and uses the same read, revision and undo tracking.
3. Review commands in the approval card. **Approve once** authorizes the action. **Allow for this task** saves a command prefix until the task ends. **Always allow** saves the shown prefix for this project. Use **Command rules** to review and remove saved prefixes. In local Git edit worktrees, **Command rules** also controls automatic approval of recognized tests, lint, builds and read-only Git checks. It starts enabled per project. Disable it before working with untrusted projects because tests and package scripts can run project code with your account permissions. Deletion always requires approval.
4. Use **Stop** to cancel and **Continue** to resume a cancelled or interrupted task. Round, time, and task-token limits interrupt work and Continue grants a fresh allowance. If a prior command or edit may have run before an interruption, Voices reports the uncertainty and asks the model to inspect the current state.
5. For finished Git edit tasks, open **View diff** and decide whether to apply, keep, or discard the worktree. Use **Undo file changes** on legacy and non-Git tasks to restore changes recorded by their file tools. Voices checks recorded revisions before restoring files.

Shell commands start in the task's execution folder and run with your account permissions. An approved local command can still access other folders on your computer. Ambiguous quoting, redirects, pipes, inline execution, package installation, network commands, history rewrites and outside paths require approval. Remembered rules match whole tokens, are stored in `memory/permissions.json`, and only apply to the selected project or task. The environment allowlist keeps ordinary toolchain settings. To add one, set `VOICES_ENV_PASSTHROUGH` to comma-separated variable names. Names containing `KEY`, `TOKEN`, `SECRET`, or `PASSWORD` are always dropped.

For project tasks, Voices reads `AGENTS.md` from the Git root down to the selected folder. At each level it falls back to `GEMINI.md`, then `CLAUDE.md`. Closer instructions take precedence over parent instructions. User requests and built-in permission checks take precedence over project instructions. The task plan updates in place as work advances.

Voices opens with the new-chat composer centered. The sidebar loads 30 recent conversation previews at a time. Use **Show older chats** or search across saved prompts and project names. Expand a conversation to see its turns, then select a turn to load its messages and activity. **New chat** starts another conversation. Refreshing the page reconnects to an active task.

The local task database is `memory/tasks.sqlite3`. The project index is under `memory/chroma`.

For a supported Gemini model, turn on **Flex (50% off)** next to the model picker to use Google's discounted inference tier. The browser tab remembers the toggle, and each new task uses the setting at send time. You can change it between turns in the same conversation. Voices allows up to 15 minutes per Flex attempt and retries HTTP 429 and 503 up to four times on Flex. Time spent on Flex requests and retry waits is excluded from the task's normal execution budget.

## Project verification

For an edit task, Voices looks for `.voices/verify.txt` in the selected project. Put one test or lint command on a single line, such as `python -m unittest discover`. In Git projects, commit the file before starting the task so it is available in the task worktree. Without an explicit command, Voices looks for npm test or lint scripts, pytest configuration, a `tests/` folder with Python tests, or root-level Python tests alongside `requirements.txt`.

After edits or shell activity that could change files, Voices runs the selected check before completing the task. It uses the selected command runner and the usual approval rules. It sends failures back so the model can fix the code and try again. An unresolved or declined check interrupts the task. Use **Continue** to resume it. In the CLI, use an approved command prefix for a trusted check that needs to run without interaction.

Structured edits return syntax diagnostics for Python, TOML and standard JSON. If calls repeat or the model repeatedly makes no progress, Voices sends feedback and can interrupt the task early. When Ollama returns a malformed or cut-off tool call, Voices asks it to retry with valid JSON.

## Select a command runner

Open **Command runner** in the project menu. **Local** uses the desktop account. **Docker** needs a running local Docker daemon, a Git edit task with an eligible private worktree, and the full image ID of an installed Linux image with /bin/sh. Use `docker image ls --no-trunc` to find an image ID. Voices uses that exact image and does not pull images. An unavailable Docker runner reports an error so you can retry or change the project configuration.

Docker receives the selected task folder at /workspace as a writable mount. The worktree Git pointer is masked when mounting the checkout root. Voices rejects links, special files and protected files within the mount. The container uses an unprivileged user, a read-only root filesystem, /tmp and the configured CPU, memory, process and time limits. Networking is disabled by default. Only enable bridge networking if you want approved commands to use it.

Local `&&` and `||` chains run automatically only when every segment is authorized. For example, `ruff check . && python -m unittest` qualifies under the worktree setting. Direct folder edits have no automatic worktree checks. In an offline Docker runner, Voices can remember the exact approved command, including eligible && and || chains. Denied segments take precedence. Changed runner settings invalidate the previous approval. The CLI honors the configured runner and defaults to rejecting commands requiring an interactive decision.

## Project notes and task handoffs

Open **Project notes** in the project menu to maintain up to 2,000 characters of project context. Web tasks receive the note as reference material. The current request and repository instructions take precedence. Approval comes from the normal policy.

Follow-up requests in the same project and conversation can see prior handoffs within the conversation history budget. Handoffs show recorded paths, command exit codes and the current worktree review state. Check the current checkout before relying on earlier changes.

## Delegate project research

Open **Read-only explorers** in the project menu and enable the feature before sending a task. Choose an explorer from the lead model's provider. Otherwise Voices uses the configured Gemini helper when available, then the lead model. Explorers share the task checkout and service tier. They can search and read code and Git history. The lead owns edits, commands, verification and the final answer.

Voices reserves part of the task token budget before starting explorations and includes reported explorer usage in the task totals. Each explorer's activity shows its model, tier, report and separate usage. Treat explorer reports as reference material and verify consequential findings.

## Skills

Put personal skills in `skills/<name>/SKILL.md` in the Voices application folder or project skills in `.voices/skills/<name>/SKILL.md` under the selected project. A project skill takes precedence over a personal skill with the same name.

```markdown
---
name: release-check
description: Verify the release checklist.
---
Review the changelog and run the release checks documented by the project.
```

The name must match the folder and use up to 64 lowercase letters, digits, or hyphens, starting with a letter or digit. In project tasks with skills available, Voices lists skill names and descriptions in the system prompt. The lead model can call `use_skill` in either permission mode to read `SKILL.md` or a supporting `.md` or `.txt` file inside the skill folder. User requests, project instructions and built-in approval checks take precedence. Git edit tasks see project skills from the recorded commit, so commit project skill changes before testing them in **Edit files**.

## Fetch documentation

For project tasks, approve the displayed HTTPS URL once or allow its origin for the rest of the task. A new redirect origin requires its own approval. The fetch accepts public destinations and supported text, with up to three redirects, 15 seconds of network time and a 2 MiB response cap. Returned content is labeled untrusted. The CLI rejects fetches that require approval.

## Review Git edits

The task worktree starts at the selected repository's committed HEAD. Uncommitted origin files, its index, ignored dependencies and origin index excerpts stay out of the task checkout. If the selected project is a subdirectory, structured tools remain scoped to that folder. Install any missing dependencies in the task checkout through the normal approval flow. **Continue** reuses the worktree after a stop or interruption.

**View diff** shows the base, tip, changed files, commits and paged patch. **Apply to checkout** checks the displayed revisions and requires a clean original branch and index. If HEAD moved, reopen the review to see the current revision and run a new conflict check. A successful apply leaves a single staged, uncommitted patch. Binary changes and changes outside the selected folder or involving protected paths require manual handling.

**Keep branch** retains the branch and its worktree. **Discard** removes both after confirmation. Use **Clean up task worktrees** in the project menu to preview older completed or failed worktrees. Active, resumable and explicitly kept tasks are excluded. If a checkout moved or an interrupted operation cannot be reconciled, the review asks for manual inspection.

## Task limits and usage

Gemini streams answers on Standard and Flex. Expand **Thought process** to read available thought summaries separately. Voices freezes initial instructions, project hints and selected history for prefix caching. Later reads and edits supersede the initial snapshot. Steering arrives in order and survives compaction.

The footer shows the cached share of reported input and estimated USD when rates are known. Voices prices thinking at the output rate, discounts cached input and halves the estimate for Gemini Flex. Family estimates use [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing). Override them for your model. Storage, external tools and independent reviews are outside the task estimate.

The usage footer shows cumulative input, output, and cached tokens when the provider reports them, plus elapsed execution time, rounds, and the current context estimate. Context management drops older conversation exchanges, clears old tool results from the model request, and can request a handoff summary. Full tool results remain available in the activity history. A **Context compacted** notice appears when a summary replaces earlier messages.

| Environment setting | Default |
| --- | --- |
| `VOICES_GEMINI_HELPER_MODEL` | Blank uses the lead model. Set a configured Gemini ID for compaction, default explorers, writers and independent review. Helpers inherit the selected tier. |
| `VOICES_GEMINI_EXPLICIT_CACHE` | `off`. A positive token threshold such as `32768` enables 15-minute explicit caching of large system and tool prefixes on Standard. Unsupported requests fall back to ordinary generation. Storage fees may apply. |
| `VOICES_PRICES` | Optional JSON such as `{"gemini/example":[2,8,0.2]}` for input, output and cached input USD per million tokens. A two-rate override prices cached input at 25% of the input rate. Ollama defaults to zero. |
| `VOICES_MAX_ROUNDS` | 100 model rounds per run |
| `VOICES_MAX_SECONDS` | 1800 seconds per run, excluding approval and Flex waits |
| `VOICES_MAX_OUTPUT_TOKENS` | Gemini 32768, clamped to the discovered output limit. Ollama 4096 |
| `VOICES_MAX_TOOL_CHARS` | 30000 characters per result sent to the model |
| `VOICES_CONTEXT_TOKENS` | Gemini up to 200000, capped by the model. Ollama uses `VOICES_OLLAMA_NUM_CTX` |
| `VOICES_MAX_CONTEXT_CHARS` | Unset. Set a legacy hard character cap |
| `VOICES_MAX_TOTAL_TOKENS` | 4000000 non-cached input, output, and thinking tokens per run. Set 0 to disable |
| `VOICES_GEMINI_THINKING` | Model default. Set `low`, `medium`, `high`, or an integer where supported |
| `VOICES_OLLAMA_NUM_CTX` | 16384 |

## Check changes

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m evals.run --output "$env:TEMP\voices-offline.json"
node --check templates/scripts.js
```

The tests and scripted evals run without Ollama or Gemini credentials. Keep Git on PATH for the Git-backed tests and evals. The HTTP smoke test exercises real Git and test commands against a temporary fixture, using a free local port when available and Flask's test client in restricted environments. The JavaScript syntax check requires Node.js.

## Run from the terminal

```powershell
.\.venv\Scripts\python.exe voices_cli.py run --project C:\Code\my-project --provider ollama --model llama3.1:8b --mode edit --prompt "Fix the failing test" --max-total-tokens 20000 --json result.json
```

The CLI uses the web task engine with a private database and permission store per invocation. Git edit tasks retain review state in `memory/headless`. Use `.\.venv\Scripts\python.exe voices_cli.py review TASK_ID view` with the task ID printed by the run to inspect the checkpoint. Pass the displayed revisions to `review TASK_ID apply --tip TIP --head ORIGIN_HEAD`, use `keep --tip TIP` to retain the branch, or use `discard --tip TIP --confirm` to remove it. You can give the CLI an existing folder directly. Use `--tier flex` with Gemini when the model supports it. Use `--no-context` to skip optional indexed context for a registered project. Logs go to stderr, the final answer goes to stdout, and `--json` saves the outcome, usage and events. Treat that file as local task history because events can contain project excerpts and command output.

The CLI rejects actions that require approval. For trusted local Git edit tasks, pass `--auto-approve-worktree` (alias `--worktree-auto`) to opt into automatic checks for that run. For a command you trust, pass a whole-token prefix such as `--auto-approve-prefix "python -m unittest"`. The grant applies to that invocation, respects saved project deny rules, and cannot approve the file deletion tool or recognized deleting commands. Test modules and other granted programs run with your local account. Exit codes are `0` for a completed task, `1` for a task failure, `2` for invalid arguments or output errors, `3` for a task interrupted by its limits, and `130` for cancellation.

## Replay and compare evals

```powershell
.\.venv\Scripts\python.exe -m evals.run --output offline-a.json
.\.venv\Scripts\python.exe -m evals.run --output offline-b.json
.\.venv\Scripts\python.exe -m evals.compare offline-a.json offline-b.json
```

The 20 offline cases include `compound-check-retest`, `worktree-symbol-refactor` and `cache-stable-steering`. These three scripted fixtures check private Git edits, command approvals, symbol navigation, steering and usage without cloud calls.

Use `--list` to list cases, pass `--case NAME` for each case to run, and set `--repeats` to repeat them on fresh fixtures. The default scripted provider exercises real task tools and the verifier offline. Eval runs use their fixture verifier in place of the project verification gate. Use `--case skill-guidance --case untrusted-project-skill` to replay the skill-loading and approval cases. Reports record the verifier outcome separately from task completion, along with case revision, task rounds, tool counts, latency and usage. A token category is `null` if any model turn omitted it. A dirty harness revision carries a `+dirty` suffix. Comparison pairs repeats with the same fixture revision and marks missing pairs and incompatible verifier modes.

Headless tasks omit interactive-only tools, deletion, and commands without a grant. Plain eval fixtures also omit Git tools. The scripted documentation lookup and test–fix–retest cases retain their specific grants. Approval rules still apply if a model requests a hidden tool.

Use `--max-rounds` for task rounds and `--max-output-tokens` for the maximum output of each model call. Reports include a per-call trace with offered tool counts, requested tool names, token usage and truncation. They record tool failure categories and the task stop reason without including arguments, prompts or raw errors.

With exploration off, `--suite-token-budget` shares an allowance across cases and repeats. Each task can use up to the lesser of the remaining allowance and `--max-total-tokens`. This additional check counts raw provider totals including cached input. Before a request, Voices reserves estimated input plus a margin and limits output to the remaining space. After edits it can use the last affordable turn to give a short answer without tools. Missing totals or an incomplete request trace stop the suite. Input estimates can differ from actual usage, so leave a margin below a spending limit.

Run a capped live eval only when you want model-quality measurements.

```powershell
.\.venv\Scripts\python.exe -m evals.run --case boundary-bug --provider ollama --model llama3.1:8b --max-total-tokens 10000 --timeout 120 --yes --output live.json
```

Gemini runs require your configured model and credentials. Set `--tier flex` or `--seed` when supported by your provider and model. The run prints the configured token exposure before inference. A provider turn can overshoot the cap, and missing usage cannot be counted. The task has a wall-clock limit per fixture. Use `--trust-project-code` to enable behavioral oracles and the live test–fix–retest case. This runs edited fixture code with local account permissions, a scrubbed environment, and a separate verifier working directory. The default live verifier inspects file contents and Python structure without executing edited code, so a different but equivalent implementation may need the behavioral oracle. Offline replay runs the bundled retest fixture with its exact test command.

Eval exit codes are `0` when all tasks pass verification, `1` for any failed or inconclusive case, `2` for invalid arguments or output errors, and `130` for cancellation. Completed case records are saved after each run.

### Compare explorer configurations

To exercise explorers offline, run both configurations with the same budget and fixtures.

```powershell
.\.venv\Scripts\python.exe -m evals.run --exploration off --output explorers-off.json
.\.venv\Scripts\python.exe -m evals.run --exploration on --output explorers-on.json
.\.venv\Scripts\python.exe -m evals.compare explorers-off.json explorers-on.json
.\.venv\Scripts\python.exe -m evals.run --case documentation-lookup --output documentation.json
```

The replay exercises the task engine and reports per-model usage. Use the same lead model and settings in both configurations to compare live results. With `--exploration on`, use `--explorer-model` to select a model from the lead model's provider. The offline documentation case uses a fixture response in place of the network.

## Manual Gemini smoke test

Run this from the Voices checkout after setting up Python and configuring a Gemini model in `.env`. The scratch clone starts from the current commit, so commit the app changes you want in the fixture before cloning it.

```powershell
$voicesFixture = Join-Path $env:TEMP ("voices-smoke-" + [guid]::NewGuid())
git clone --local . $voicesFixture
$voicesFixture
.\.venv\Scripts\python.exe server.py
```

Open http://127.0.0.1:5500 and use **Add project** to register the printed scratch path. Select the scratch project, an available Gemini model, and **Edit files**. Send:

> Find where task limits are defined and add a new `VOICES_FOO` env var with a unit test, then run the tests. Run the same test command a second time to verify the saved approval.

Expect a task plan, search and read activity, and successful edits without supplying a revision hash. Both test runs should show an **Auto-approved** badge with the worktree setting enabled. To test saved prefixes, disable that setting before starting and choose **Always allow** on the first run. The usage footer should show token counts, and the final answer should report both test results. Use **Command rules** to remove the saved prefix when finished.
