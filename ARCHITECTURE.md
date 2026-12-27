# Voices, explained with one tiny edit

**Imagine a helper who can talk, a person at a keyboard, and a notebook.** You ask, “Change the word `before` to `after`.” The helper suggests reading a file. The person at the keyboard checks what they are allowed to do, opens the file and reports back. The helper suggests an edit. The person checks that the file is still the same, makes the change and writes down what happened.

In Voices the **helper** is an AI model, a program that produces text or requests for actions. The **person at the keyboard** is Python code you own. The **notebook** is a database on your computer. You can replace the helper and keep the same notebook, buttons and file tools.

> **If you remember one thing**, remember who actually changes the file. A model can *ask* for `edit_file`. [`Tasks._run`](tasks.py) decides how to handle that request. [`write_revision`](task_tools.py) is where Python replaces the file. If the model says “Done,” you can check the file yourself.

**How to use this book.** Read the first two sections, then jump to [the tiny edit](#5-follow-one-edit). Save the tables for when you need them. If a word is new, use **Ctrl+F** here or jump to the [small dictionary](#small-dictionary-for-the-deeper-sections). To find a function, open the named file and search for its name. A **function** is a named set of steps you can ask the computer to perform. Parentheses like `send()` mean “run those steps.” A **class** groups related data and steps. A function on a class is a **method**. `Tasks.create` means “the method called `create` in the class called `Tasks`.”

| I want to… | Go to |
|---|---|
| Explain Voices in 30 seconds | [1. What it does](#1-what-voices-does) |
| See how the pieces fit | [2. Map](#2-the-map) |
| Understand the names in the install list | [3. Ingredients](#3-the-ingredients) |
| Find the right file | [4. Reading order](#4-where-to-look) |
| Follow one button press line by line | [5. The tiny edit](#5-follow-one-edit) |
| Understand how Voices finds code | [6. RAG](#6-how-voices-finds-relevant-text) |
| Find where it remembers things | [7. Storage](#7-where-things-are-saved) |
| Run it or understand costs | [8. Setup](#8-running-voices) |
| Find a bug or understand a risk | [9. Debugging](#9-what-can-go-wrong) |
| Teach myself in small steps | [10. Learning path](#10-how-to-learn-this-project) |
| Look up a browser request or test | [Reference](#reference) |

**What I checked.** This describes Git revision `9d13608`, a saved version of the project. I reviewed the tracked source, tests, configuration examples, scripts, documentation and front-end assets. I used source inspection and automated parsing across the tree, checked JavaScript syntax and inspected the icon as a binary asset. I did not open your real `.env`, personal profiles, private project data or chat database. Examples use invented paths and shortened IDs. I did not run live services or repeat paid tests for this guide. A test in the repository tells us what someone has checked for. It cannot tell us what is installed or working on your computer today.

## 1. What Voices does

You open a chat, optionally pick a folder, choose a model and ask for help. Voices can answer, search code, edit files, ask you a question, propose a command, show you the changes and save the conversation. You can use it in a browser, a Windows window or a terminal, which is a place to type commands.

| What you choose | What that means |
|---|---|
| General chat | No project folder, so the main loop offers no project tools. You can still have conversation history, a voice and applicable notes. |
| A project in Read mode | The helper can use tools such as file search and reading. The normal shell and file-writing tools are unavailable. Approved information lookups can still involve other services. |
| Edit mode in a plain folder | File tools can change your actual files. Voices records information for Undo. Use a practice folder first. |
| Edit mode in a Git project | Git keeps versions of files. Voices normally makes a private working copy starting from a saved version. You inspect the difference and decide whether to bring it back. |
| A voice | A piece of text about the style of the answer, loaded from `profiles/p_<name>.md`. There is no microphone, speech recognition or spoken reply pipeline in this checkout. |

**Four things that are easy to confuse**

- A **project** is one registered folder. A **conversation** is one chat, which can have many messages.
- A **task** or **turn** here is one submitted request and all the work to answer it. One turn can take many **rounds**, or trips to the model. Retries and summaries can add calls too.
- A **tool** is a named action Python knows how to perform. A **tool call** is the model's request to use it, including the details it needs, called **arguments**.
- An **event** is a saved “this happened” record. A task might have dozens of events before you see one final answer.

This repeating pattern of **ask the model → check what it wants → do the allowed work → give it the result → ask again** is the **agent loop**. You built the loop and the tools around existing AI models. I found no training code that teaches a new model by changing its internal numbers.

**A good short explanation to give someone else**

> Voices is a local chat app that lets an AI work with files. The screen sends my request to a Python program. That program asks a model what to do, checks the requested actions, runs permitted tools and saves the results. It shows progress as it happens. I can use a model on my computer or send requests to a provider I choose. In a Git project I can review the changes before applying them.

### Your first five minutes

Read just this conversation. It is a simplified example of the normal loop.

| Who | What they say |
|---|---|
| **You** | “Change `before` to `after` in sample.txt.” |
| **Screen** | “Python, here is the job.” |
| **Python** | “I saved the job. Helper, what should we do?” |
| **AI** | “Please read sample.txt.” |
| **Python** | “That file is allowed. It says `before`.” |
| **AI** | “Please replace that word with `after`.” |
| **Python** | “We are in Edit mode and the file still matches. I saved the change.” |
| **AI** | “Done.” |
| **You** | “Show me the change so I can check.” |

Follow these links when you want to see the real steps. Look at the first few lines at each stop. The line links refer to this version of the project.

| Question | Jump to the code |
|---|---|
| What should happen? | [test_voices.py · `test_edit_and_diff`](test_voices.py#L59) |
| What did I type? | [templates/scripts.js · `send`](templates/scripts.js#L1736) |
| Where did my message go? | [server.py · `create`](server.py#L216) |
| Who wrote down the job? | [tasks.py · `create`](tasks.py#L350) |
| Who decides the next step? | [tasks.py · `_run`](tasks.py#L731) |
| Who talks to the AI? | [providers.py · `request_turn`](providers.py#L62) |
| Who changes the words? | [task_tools.py · `change_file`](task_tools.py#L310) |
| Who saves them? | [task_tools.py · `write_revision`](task_tools.py#L429) |
| Who shows the result? | [templates/scripts.js · `applyTaskEvent`](templates/scripts.js#L1230) |

**You can stop here today.** The next useful step is to [run just the tiny practice test](#smallest-useful-experiment-no-paid-model), which uses a pretend AI. Come back for the details when you have a question.

## 2. The map

An **architecture** is just a picture of who does which job and who talks to whom. The **front end** is what you see and click. The **back end** is the Python program that receives requests and does the work. A **server** is a program that listens for requests. A **client** is something that makes one.

```text
  You
   ├─ Browser ─────────────────────────────┐
   ├─ Windows window (desktop.py) ─────────┤ same HTML, CSS and JavaScript
   │                                       ▼
   │                               server.py / Flask ◄── settings, projects
   │                                │          ▲          and local file opening
   │                         new request       │ saved progress events
   │                                ▼          │
   ├─ Terminal (voices_cli.py) ─► task_request.py ─► tasks.py / Tasks ◄── scheduled jobs
   │                              prepare the job        ↕     ↕             workflows.py
   └─ Practice tests (evals/) ─► terminal path           │     └── SQLite notebook
                                                         │         tasks, events, chats…
                             ┌───────────────────────────┤
                             ▼                           ▼
                 What the model will see           What it can do
                 prompts.py, context_budget.py     task_tools.py, tool_registry.py
                 history, notes, skills            paths, edits, search, Git
                 optional project excerpts         approvals, commands, browser
                             │                     workers and outside lookups
                             ▼                           │
                 task_runtime.py ──► providers.py        │
                             ▲            ↕              │
                             │     local or remote AI    │
                             └──── results of tools ─────┘

  Background file watcher ─► context.py ─► memory.py / local Ollama ─► Chroma
                                   ▲                                     │
                                   └──────── search saved excerpts ──────┘

  Special case: general Ollama chat + picture ─► /upload_image ─► minicpm-v
```

Arrows show the movement of information. Some names are shortened. In particular, `Tasks._run` supplies the function that actually calls `providers.request_turn`. The browser reads saved events through `server.events`. It never opens SQLite itself.

### A closer look at how the parts connect

This second picture is written in **Mermaid**, text that GitHub can display as a diagram. The first picture works even in a plain text editor.

```mermaid
flowchart TD
  B["Browser or desktop WebView2"] --> UI["templates/index.html + style.css + scripts.js"]
  D["desktop.py / Waitress"] --> H["server.py / Flask"]
  UI -->|"HTTP requests"| H
  H -->|"SSE progress"| UI
  H --> A["app_settings.py / project_registry.py / local_open.py"]
  H --> V["vision/text_reader.py"] --> O["Local Ollama"]
  H --> R["task_request.py / prompts.py / skills.py"]
  E["evals/run → worker"] --> C["voices_cli.py"]
  C --> R
  H --> W["workflows.py / Scheduler"] --> R
  R --> T["tasks.py / Tasks"]
  T <--> DB[("SQLite")]
  T <--> M["conversation_store / turn_control / handoffs / scoped_memory"]
  M <--> DB
  T --> X["task_runtime / limits / context_budget"]
  X --> P["providers / gemini_thinking"]
  P --> O
  P --> G["Google Gemini"]
  P --> F["external_models"] --> API["OpenAI / Anthropic / compatible"]
  T --> I["context.py / watchdog"]
  I --> EM["memory.py / embeddings"] --> O
  I <--> K[("Chroma")]
  T --> J["code_intelligence / live excerpts / Python language server"]
  T --> Q["task_tools / tool_registry / project_paths"]
  Q --> FS["search_tools / edit_tools / git_tools"]
  FS --> Files["Project or private checkout"]
  T --> WG["worktrees / review / apply"] --> Files
  T --> U["verification / command_policy / workflows hooks"]
  U --> CR["command_runners / process_sessions / process_tools"]
  CR --> SH["Local shell or Docker"]
  SH --> Files
  T --> NET["web_fetch / integrations / browser_checks"]
  NET --> SITE["Public docs / Brave / MCP / local test page"]
  T --> AG["explorers / writing_workers"] --> P
  E --> EV["evals/cases / verify / compare"]
```

You can understand most of the design by separating three questions.

1. **What did the user ask?** `templates/scripts.js` and `task_request.py` describe the job.
2. **What should happen next?** `tasks.py` looks at the current state. It can ask the model, run a tool, wait for a decision, check work or finish.
3. **What actually happened?** Read the events, check the file or Git difference, and look at verification results. The model's last sentence is only one piece of evidence.

### What “running” and “waiting” mean

A **state** is a label for where something is right now. A **state machine** is a list of permitted moves between labels. See `TRANSITIONS` and `Tasks._status` in [tasks.py](tasks.py).

```text
queued ──► running ──► completed / failed / interrupted
  │           ├──► waiting  ──► queued again after an approval decision
  │           ├──► question ──► queued again after an answer
  │           └──► cancelling ──► cancelled
  └──► cancelled

waiting or question ──► cancelled
cancelled or interrupted ──► queued again if Continue is allowed
```

A task can also become interrupted during restart. `Tasks.__init__` marks old queued, running or cancelling work interrupted. It leaves questions and approvals available. `Tasks.resume` checks whether a newer turn owns the workspace and whether undo has started. A resume gets a fresh run allowance. A failed task has no direct `failed → queued` transition here.

A **thread** is one line of work that can run alongside another. `Tasks._launch` starts a thread so the request that created the task can return quickly. When permission is required, `_wait_for_action` saves progress and the worker can return. `decide` puts the task back in the queue and starts another worker. The saved data lets it continue without keeping a Python function asleep for hours.

**Steer** changes the current task. **Queue** saves another request for after completion. **Stop** asks work to end and stops processes for that conversation. `turn_control.py` stores instructions, retires pending actions overtaken by steering and balances unanswered tool requests with error results. It cannot take back an action already performed. `ask_user` asks what you mean. A permission request asks what the program may do. They use different routes.

## 3. The ingredients

**First pass.** HTML puts a button on the page. CSS makes it look like a button. JavaScript notices you pressed it. Python does the job. SQLite remembers it. Everything else in this section supports a specific feature. You can [skip to the edit](#5-follow-one-edit) and look up the names later.

A **language** is a way to write instructions or describe information. A **library** is reusable code. A **framework** is a library that also provides a structure and calls your code at the right time. A **dependency** is something the program relies on. An **API** is an agreement about how one part asks another to do something and what comes back.

### Languages, file formats and browser features

| Ingredient | The job it does here |
|---|---|
| Python 3.12 | Runs almost everything behind the screen. Python reads files such as `server.py`. A Python file you can load by name is a **module**. `import` brings code from another module into reach. |
| HTML and Jinja | HTML describes the parts of a page. Jinja fills blanks before the page leaves Python. `server.home` fills the launch token and settings fields in [index.html](templates/index.html). |
| CSS | Rules that say how things look. [style.css](templates/style.css) defines colors, layout, dialogs, cards and a narrow-screen layout at 768 pixels. |
| JavaScript | Runs in the browser. [scripts.js](templates/scripts.js) hears clicks, remembers selections, sends requests, and changes the page. There is no React or front-end build step in the tracked app. |
| Browser APIs | The **DOM** is the browser's tree of page elements. `byId` finds one. `fetch` makes requests. `EventSource` receives updates. `requestAnimationFrame` schedules drawing. `FileReader` reads attachments. `AbortController` can stop the separate image upload. `crypto.randomUUID()` makes new identifiers. |
| SQL and SQLite | SQL is a language for asking questions about tables and changing rows. SQLite is the program embedded in Python that keeps those tables on disk. |
| JSON | A text format shared by JavaScript, Python, API calls and stored records. `{"mode":"read","changed":[]}` is an object with named values. `[]` is an empty list. |
| Markdown, TOML, YAML and CSV | Markdown is readable text with headings and lists. Voices has its own limited Markdown renderer. TOML is settings text read by `tomllib`. YAML and CSV are among the text types the indexer can read. Skills use a small custom header reader, not a general YAML engine. |
| SVG, ICO, PNG and JPEG | SVG describes a picture with shapes. ICO contains Windows icons. PNG and JPEG are image formats accepted for coding requests. **Base64** turns bytes into text for transport. Anyone with the text can decode it. |
| PowerShell, Windows `cmd.exe` and Unix `/bin/sh` | A **shell** runs typed commands. PowerShell runs the shortcut installer. Local commands use the system shell. Docker commands use `/bin/sh`. They have different quoting rules. |
| Git, Node.js, npm, pytest | Git records versions. Node can check JavaScript syntax. npm runs JavaScript project scripts. pytest runs some Python projects' tests. The latter two can be selected for a target project by `verification.py`. Voices' own tests use Python's built-in `unittest`. |

### The entire direct install list

[requirements.txt](requirements.txt) lists packages to install. `>=3.1,<4` means at least 3.1 but below 4. These are allowed ranges, not a record of the exact versions on a machine. Some installed packages are used only when you choose a feature.

| Package and range | What would stop working without it |
|---|---|
| `Flask >=3.1,<4` | [server.py](server.py) uses Flask to map addresses to Python functions, receive requests and return pages, JSON and progress streams. |
| `waitress >=3.0.2,<4` | `desktop.serve_locally` runs Flask inside the desktop app. Waitress is the component listening for browser requests there. It uses eight threads and a port chosen by the computer. |
| `pywebview >=6,<7` on Windows | `desktop.run_desktop` uses `webview` to wrap the same page in a native window with a folder picker. Needs the Microsoft Edge WebView2 runtime, the component that displays web pages. |
| `pywin32 >=306` on Windows | `win32api`, `win32event` and `winerror` help keep one desktop instance per checkout. `win32job` and `win32con` help group and stop child programs in `task_tools.start_command`. |
| `python-dotenv >=1,<2` | `providers.py` and `desktop.py` load local settings. `app_settings.py` reads and updates settings in `.env`. An environment variable is a named setting a running program can read. |
| `ollama >=0.6,<1` | Python client for the separately running local Ollama service. Used for chat, indexing and the special image reader. Installing this library alone does not install the server or models. |
| `google-genai >=1.70,<3` | Google's Python client, called an **SDK** or software development kit. `providers._gemini_turn` builds Gemini requests, streams replies and requests Flex when selected. |
| `httpx >=0.27,<1` | Sends web requests in `external_models.py` and `integrations.py`. The provider code also handles its network errors. |
| `chromadb >=1.0,<2` | `context._get_project_col` opens a local searchable store of text and lists of numbers derived from it. |
| `watchdog >=5,<7` | `context.ProjectFileHandler` hears about changed files so the index can catch up. |
| `python-lsp-server >=1.12,<2` | `code_intelligence.language_query` starts `pylsp` to locate Python names in a temporary copy of selected files. |
| `playwright >=1.50,<2` | Drives a real browser for approved local UI checks, the optional browser test and `benchmark_startup.py`. |

**Also used through other packages or the operating system.** Flask uses Jinja for templates and Werkzeug for web request handling. `test_harness_smoke.py` imports Werkzeug's test server directly. `providers._ollama_turn` imports Pydantic's `ValidationError` to catch malformed model replies. These packages arrive as dependencies of other packages rather than separate entries in the install list. `desktop.center_window` uses Microsoft's .NET Windows Forms through the desktop environment. The shortcut script uses Windows' `WScript.Shell` automation interface to create a `.lnk` shortcut.

### The AI parts and the outside connections

A **provider** runs a model for you. A **model ID** names the requested model. An **endpoint** is the address a program calls. A **prompt** is the material you give a model. A **token** in a model request is a small piece of data, often part of a word. A **context window** is how much information the model can consider at once. This is different from the random launch token used to authorize browser actions.

| Route or model | Actual use in this tree |
|---|---|
| Ollama at `http://127.0.0.1:11434` | `providers._local_models` reads `/api/tags`, filtering cloud-tagged entries, embedding names and `minicpm`. `model_catalog` falls back to the name `llama3.1:8b` if it gets no usable list. `_ollama_turn` calls `show` to inspect a model, checks tool support for project tasks and calls `chat` with streaming. The fallback name proves nothing about whether the model is installed. |
| `nomic-embed-text` | Fixed in `memory.OllamaEmbeddings.__call__`. Converts both queries and excerpts into comparable lists of numbers. It does not write the chat answer. |
| `minicpm-v` | Fixed in `vision/text_reader.read_text` for the separate general Ollama image path. Uses `num_ctx=4096`, `num_predict=1024`, `keep_alive=0` and a 90-second client timeout. Coding images take a different path. |
| Gemini | `providers._gemini_model_limits` tries `models.get`. `_gemini_turn` uses `generate_content_stream`. It keeps Gemini's own message pieces and tool identifiers. `gemini-4-helium` is a recorded test choice in [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md), not a built-in default. The available IDs come from configuration. |
| Gemini thinking and Flex | `gemini_thinking.thinking_levels` checks model name prefixes, including 1.x, 2.0, 2.5 and several 3.x families. `thinking_value` maps 2.5 low/medium/high to 1,024/4,096/8,192 thinking tokens. Other supported choices use names. These rules are guesses based on names, not proof of service support. Flex is a request option on Gemini. Voices allows up to 900 seconds per ordinary Flex attempt and up to four extra attempts on HTTP 429 or 503, which signal throttling or unavailability. Flex buffers visible text until a complete response. |
| OpenAI and compatible servers | `external_models.request` calls `https://api.openai.com/v1/chat/completions` or the configured base plus `/chat/completions`. It requests streamed Chat Completions. Model IDs are supplied by the user. A compatible server can be local. |
| Anthropic | The same module calls `https://api.anthropic.com/v1/messages`. `_messages` translates tool calls and results. Enabling cache asks the service to temporarily reuse the system prompt. |
| Other model names | The plan mentions Gemma 4 E2B in past Ollama trials. `replay-v1` is `evals.worker.scripted_model`, a predetermined set of responses. Names like `model`, `fixture` and `gemini-test` in tests often stand in for a real model. The repo cannot reveal the private configured list. |
| Brave Search | `integrations.run` calls `https://api.search.brave.com/res/v1/web/search` and keeps up to six results with title, address and description. Requires its own key and approval. |
| Approved web pages | `web_fetch.fetch_hop` fetches public HTTPS text. HTTPS is a protected connection to a web server. The code checks the destination and its numerical network addresses, limits redirects to three, data to 2 MiB and time to 15 seconds. `Tasks._fetch_documentation` handles approval across redirects. |
| MCP | Model Context Protocol is a way to ask another service what tools it offers and call one. `integrations.target` and `run` read the per-project list in `memory/integrations.json`, initialize version `2025-06-18`, inspect up to five pages of `tools/list` and allow listed tools marked read-only and not destructive. See [INTEGRATIONS.md](INTEGRATIONS.md). |
| Browser testing | `browser_checks.check_page` opens a fresh invisible browser, limits navigation to an approved local HTTP address with an explicit port, and supports click, fill and expected text. It returns an accessibility outline, errors and optionally an image for the next model call. This is separate from your chat window. |
| Language server | **LSP** means Language Server Protocol, a standard way to ask “where is this name defined?” `code_intelligence.rpc` sends JSON requests over pipes, channels between programs. Python definitions, references and symbols use `pylsp` when possible. Python syntax checks use `ast.parse`. The fallback searches text. |

For optional HTTP models, `external_models.capabilities` reads declared limits, images, tools, reasoning and fallback settings. A **fallback** is a second configured model on the same route, tried on 429 or 503 before processing a successful stream. This is separate from Gemini Flex retries. `external_models._parse` assembles partial data into a `ModelTurn`. See `test_routes.py` for simulated requests. Those tests do not prove that any specific account has access.

### Python's included toolbox

These names after `import` are supplied with Python. You do not need to install each one. The groupings below cover the standard-library imports in the tracked program and tests.

| Names | Meaning and examples |
|---|---|
| `pathlib`, `os`, `sys`, `platform`, `stat`, `shutil`, `tempfile`, `io` | Work with file names, operating system settings, Python itself, file properties, copies, temporary folders and streams of data. See `project_paths.py`, `prompts.py`, `task_tools.py` and `test_voices.py`. |
| `json`, `tomllib`, `codecs`, `base64`, `ast`, `re`, `fnmatch`, `difflib`, `bisect` | Read structured data, turn bytes into text, parse Python, find patterns, match file names, compare edits and find positions in sorted lists. See `edit_tools.py`, `task_tools.py`, `search_tools.py` and `verification.py`. |
| `collections`, `collections.abc`, `dataclasses`, `itertools`, `functools` | Count, group and describe values, handle batches and remember previous calculations. Examples include `ModelTurn`, `ProjectPaths.walk` and the model limit lookup. |
| `sqlite3`, `contextlib`, `contextvars` | Store records, clean up resources even on errors and carry information scoped to the current work. See `Tasks.transaction`, `desktop.run_desktop` and `project_paths.owned_worktree`. |
| `threading`, `concurrent.futures`, `queue`, `subprocess`, `signal`, `shlex`, `ctypes` | Run work alongside other work, pass items safely, launch and stop other programs, split commands and call Windows functions. See `explorers.py`, `process_tools.py`, `command_policy.py` and `desktop.py`. |
| `http.client`, `urllib.parse`, `urllib.request`, `urllib.error`, `html.parser`, `socket`, `ipaddress`, `ssl` | Talk to web services, separate the parts of an address, read HTML, check network destinations and establish protected connections. See `web_fetch.py` and the loopback tests. |
| `uuid`, `hashlib`, `secrets`, `random` | Make identifiers, compare file fingerprints, generate an unpredictable launch token and vary retry waits. See `conversation_store.py`, `task_tools.digest`, `server.create_app` and `providers.py`. |
| `datetime`, `time`, `logging`, `argparse`, `unittest`, `unittest.mock` | Dates, deadlines, diagnostic messages, terminal options, tests and stand-ins for dependencies. See `workflows.py`, `desktop.py`, `voices_cli.py` and `test_voices.py`. |

## 4. Where to look

**First evening, six stops.** Start with [test_voices.py](test_voices.py) and search for `test_edit_and_diff`. You now know what success looks like. Then open [scripts.js](templates/scripts.js) at `async function send`, [server.py](server.py) at `def create(`, [tasks.py](tasks.py) at `def create(` followed by `def _run(`, [task_tools.py](task_tools.py) at `def change_file` and [providers.py](providers.py) at `def request_turn`. Read one function, ask “what goes in and what comes out?”, then move on. You can skip the details of Git and Docker on this pass.

The **repository** is the project Git tracks. Its top directory is the **root**. Relative paths in this guide begin there. Most Python files are neighbors at the root, so the groups below describe jobs rather than invented folders.

```text
Voices/
├── server.py, desktop.py, voices_cli.py    three ways in
├── tasks.py, task_*.py, other .py files    shared program
├── templates/                              page, behavior, appearance, artwork
├── vision/                                 local general-chat image reader
├── scripts/                                Windows shortcut setup
├── evals/                                  repeatable model exercises
├── test_*.py                               automated checks
├── requirements.txt, .env.example, goals.example.json, .gitignore
├── README.md, INTEGRATIONS.md, IMPLEMENTATION_PLAN.md
└── local or optional items
    ├── .venv/                              private Python installation for this project
    ├── .env, goals.json, projects.json      settings and project registrations
    ├── profiles/, knowledge/, skills/      optional voice, profile and instruction text
    ├── memory/                             databases, settings, logs and worktrees
    ├── temp/                               local scratch files and reports
    └── __pycache__/                        Python's automatically generated cache
```

A selected project elsewhere may have its **own** `.voices/checks.json`, `.voices/verify.txt` and `.voices/skills/`. The `.voices` directory belongs to the folder being worked on. `memory/` belongs to the app. The file `memory.py` implements embeddings. Three similar names, three jobs.

### File finder

| If you want to understand… | Open these files and search for these names |
|---|---|
| How the page appears | [templates/index.html](templates/index.html) has `composer`, `msgInput` and dialogs. [templates/style.css](templates/style.css) has `:root` colors and `@media` screen rules. [templates/scripts.js](templates/scripts.js) has `loadOptions`, `renderTasks`, `send` and `applyTaskEvent`. `templates/voices_logo.svg` is page artwork. `templates/voices.ico` is the Windows icon. |
| The three ways to start | [server.py](server.py) `create_app` registers web addresses. [desktop.py](desktop.py) `run_desktop` hosts the same app. [voices_cli.py](voices_cli.py) `main` and `run_headless` run without a window. [scripts/install_shortcut.ps1](scripts/install_shortcut.ps1) points a shortcut at `pythonw.exe desktop.py`. |
| Settings and project selection | [app_settings.py](app_settings.py) `read_settings`, `validate_settings`, `save_settings`. [project_registry.py](project_registry.py) `load_goals`, `configured_folders`, `register_project`, `unregister_project`. [local_open.py](local_open.py) `resolve_target` and `open_local` open allowed paths with Explorer, VS Code or Terminal on Windows. |
| What gets sent | [task_request.py](task_request.py) `prepare_task` and `render_system`. [prompts.py](prompts.py) `CORE`, `MODE` and `build_system_prompt`. [skills.py](skills.py) `discover`, `catalog` and `load`. [scoped_memory.py](scoped_memory.py) `owners`, `save` and `context`. |
| Task life and saved chats | [tasks.py](tasks.py) `Tasks` coordinates everything. [turn_control.py](turn_control.py) `TurnControl` supplies steering and queues. [conversation_store.py](conversation_store.py) `Conversations` supplies the sidebar and transcripts. [handoffs.py](handoffs.py) `capture` and `describe` pass forward observed changes and command results. |
| The AI connection | [providers.py](providers.py) `ModelTurn` and `request_turn`. [external_models.py](external_models.py) `routes`, `_payload`, `_parse` and `request`. [gemini_thinking.py](gemini_thinking.py) translates the thinking picker. [vision/text_reader.py](vision/text_reader.py) `read_text` streams image answers. `vision/__init__.py` marks the Python package, a folder of importable code. |
| Long conversations and cost | [limits.py](limits.py) `Limits.load` supplies defaults. [context_budget.py](context_budget.py) `measure`, `selected_request` and `task_system` assemble context. [task_runtime.py](task_runtime.py) `model_output`, `record_usage`, `plan_request`, `check_repetition` and `check_stall` manage calls and detect loops. |
| Finding relevant code | [context.py](context.py) watches, splits, indexes and retrieves files. [memory.py](memory.py) turns text into vectors. [code_intelligence.py](code_intelligence.py) `excerpts` and `navigate` inspect current files. |
| What a tool can do | [tool_registry.py](tool_registry.py) `Param` and `ToolSpec` describe accepted values. [task_tools.py](task_tools.py) `SPECS`, `schemas`, `prepare_call`, `execute` and `change_file`. [project_paths.py](project_paths.py) `ProjectPaths.candidates` establishes visibility. |
| Finding and editing text | [search_tools.py](search_tools.py) `glob_result` and `grep_result` search paths and contents. [edit_tools.py](edit_tools.py) `apply_edit` and `apply_unified_diff` change text in memory. `task_tools.write_revision` writes it to disk. |
| Version control | [git_tools.py](git_tools.py) `git` runs Git and `git_result` handles read tools. [worktrees.py](worktrees.py) `Worktrees` creates private copies, checkpoints, reviews, applies, recovers and cleans up. |
| Command permission and execution | [command_policy.py](command_policy.py) `evaluate` and `Permissions` decide and remember rules. [command_runners.py](command_runners.py) `CommandRunners.run` chooses local or Docker. [process_tools.py](process_tools.py) `scrub_environment` and `bounded_process` limit helper programs. [process_sessions.py](process_sessions.py) `Processes` tracks longer jobs. |
| Checks and the web | [verification.py](verification.py) `verification_profile` and `verification_command` choose checks. [browser_checks.py](browser_checks.py) `check_page` and `with_image`. [web_fetch.py](web_fetch.py) `fetch_hop` reads a page. [integrations.py](integrations.py) `target` and `run` cover Brave and MCP. |
| Extra workers and repeating jobs | [explorers.py](explorers.py) `Explorers.run_batch` and `settle`. [writing_workers.py](writing_workers.py) `prepare`, `delegate` and `verify`. [workflows.py](workflows.py) `Scheduler`, `hooks`, `trace` and `diagnostics`. |
| Measuring the program | [benchmark_startup.py](benchmark_startup.py) `seed` and `benchmark` measure first navigation and reload with synthetic histories. [evals/cases.py](evals/cases.py) defines practice problems. [evals/run.py](evals/run.py) creates temporary projects. [evals/worker.py](evals/worker.py) runs a task. [evals/verify.py](evals/verify.py) checks the result. [evals/compare.py](evals/compare.py) pairs results. `evals/__init__.py` marks the package. See the [test index](#test-index) for every test file. |
| Setup and intended behavior | [README.md](README.md) covers usage. [INTEGRATIONS.md](INTEGRATIONS.md) covers optional services. [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) mixes recorded results with goals. [requirements.txt](requirements.txt), [.env.example](.env.example) and [goals.example.json](goals.example.json) show dependencies and configuration shapes. [.gitignore](.gitignore) tells Git which untracked local files to ignore. |

## 5. Follow one edit

**Your request is “Change sample.txt”.** A one-line file starts with `before`. We want `after`. The real example is [`VoicesTests.test_edit_and_diff`](test_voices.py#L59). It sets up a temporary folder, posts to the real Flask route, runs the real worker, writes a real file and checks the result. It replaces the model with a **mock**, a stand-in that returns a chosen answer. That is how we know exactly which tools will be requested. A live model could choose differently or ask what change you meant.

The test starts at the web address. Steps 1 and 8 describe how the real screen wraps that same request. The live model branch is identified separately. You can follow the entire example without a cloud account.

### Step 1. The button makes a little parcel

At startup `server.home` puts a fresh launch token into the HTML. `scripts.js` reads it from the page. `loadOptions` asks `GET /api/options` for models, voices and registered folders. `newChat` creates a conversation ID. The user picks the project and Edit mode. For this example turn project context off.

Pressing Enter without Shift in `msgInput` calls `composer.requestSubmit()`. The form's `submit` handler prevents a normal page reload, checks whether a task is running and calls `run(send)`. `send` trims the text, checks the model, creates a task ID with `crypto.randomUUID()` and calls `submitTask`. A **UUID** is a long identifier that lets the program tell two requests apart.

```json
{
  "id": "11111111-1111-4111-8111-111111111111",
  "conversation": "22222222-2222-4222-8222-222222222222",
  "branch_from": null,
  "prompt": "Change sample.txt",
  "provider": "ollama",
  "model": "model",
  "project": "C:\\Practice\\Tiny",
  "mode": "edit",
  "voice": "",
  "use_context": false,
  "flex": false,
  "exploration": false,
  "explorer_model": ""
}
```

`"model"` is the test's placeholder. `null` means no value. `false` means off. JSON doubles the backslash in a Windows path. The test omits optional fields that have equivalent defaults. The browser's normal starting state is Read with `useContext: true`.

`submitTask` puts the parcel in `sessionStorage` under `voices-pending-submission` while waiting. `api` uses `JSON.stringify` to make text and sends it to `POST /api/tasks`. **HTTP** is the set of rules used to exchange web messages. **POST** asks the server to do something. **GET** asks it to return information. A **header** carries extra information alongside a message. Here `Content-Type` says JSON and `X-Voices-Token` carries the launch token. That value is separate from a model provider's API key.

### Step 2. Python checks the parcel

1. `server.create_app` has already made a `Tasks` object. Flask calls `same_origin` before the route. It checks the host, the page making the request when supplied, the browser's site header and the launch token for changes.
2. `server.create` reads `request.get_json()`, checks both IDs and calls `task_request.prepare_task`. The **route** is the combination of web method and path. The function that receives it is the **handler**.
3. `prepare_task` checks provider, model options, permission mode, project registration and prompt length (1–12,000 characters with nonblank text). `server.project_options` normally calls `project_registry.configured_folders`. The test substitutes a mapping of the temporary path to `"test"`. The result is a Python **dictionary**, a set of name/value pairs, plus a function for building the instructions later.
4. `Tasks.create` looks for a repeated ID, calls `conversation_store.chat_for_write` to validate the chat and checks `Worktrees.next_turn → describe → project_repo → git_top`. In this plain folder there is no Git repository. It gets no review record.
5. The deferred function calls `task_request.render_system → prompts.build_system_prompt`. This builds the **system prompt**, the instructions and environment describing the assistant's role and working folder. It can include project instructions, skill descriptions and a chosen voice.

A text-only general chat takes the simpler branch in `build_system_prompt`. A Git edit defers the final project prompt until the private checkout exists.

### Step 3. Save the job before doing it

`Tasks.create` uses `Tasks.transaction`. A **transaction** groups database changes so they succeed or fail together. `_history` finds suitable earlier messages. `providers.user_message` puts the prompt into the model's format. On the first turn the important parts of `tasks.data` look like this, shortened for reading.

```json
{
  "system": "You are Voices, a coding agent working in the user's selected project.…",
  "history": [],
  "messages": [{"role": "user", "content": "Change sample.txt"}],
  "pending": [], "finished": [], "changed": [], "reads": {},
  "round": 0, "answer": ""
}
```

The task row gets `status="queued"`. The chat row gets its title, turn count and latest task ID. `Tasks._event` adds a queued status event. After the transaction, `_launch` starts `_work`. `Tasks.get → _summary` returns a short description. Flask returns **202 Accepted**, meaning “I have the job.” The worker may already have moved on by the time the reply arrives.

Two jobs now happen alongside one another. The browser runs `openTask` and starts listening. The Python worker runs the model loop.

### Step 4. Ask the helper

`Tasks._work` changes the state to `running` using `_status`. With no private checkout it calls `Tasks._run` directly. Follow these steps inside it.

| Function | What it produces for this example |
|---|---|
| `providers.model_limits`, `Limits.load` | The allowed context, output, rounds, time and usage. |
| `verification.verification_profile → verification_command` | No test command in this tiny folder. The project check starts as `unverified`. |
| `task_tools.schemas`, `skills.discover`, `integrations.configuration` | Descriptions of available tools and their allowed arguments. A **schema** is a description of what valid data looks like. |
| `_history`, `project_note` and `scoped_memory.context` | Earlier exchanges and applicable notes. None in this new temporary example. The optional index lookup is off. |
| `task_runtime.model_output → fit_context → context_budget.selected_request → task_system → measure` | The messages, the system instructions and an estimate of their size. |
| `Tasks._run`'s nested `invoke` → `task_runtime.plan_request` | The actual system, tools and output allowance for this call. The extra raw suite budget applies to opted-in evaluations. |
| `self.model_request or request_turn` | One `ModelTurn`, a record with message, requested calls, usage if reported and flags for an incomplete response. `record_usage` accounts for the call. |

**On a live Ollama run** the last line calls `providers.request_turn → _ollama_turn → ollama.Client.show → client.chat`. The model gets the system prompt, messages and tool descriptions. The adapter gathers tool requests, sends visible pieces of text to a callback and normalizes any usage. A **callback** is a function handed to other code to call when something happens. Gemini goes through `_gemini_turn → _read_gemini_stream`. Other enabled routes use `external_models.request`.

**In this test** `patch("tasks.request_turn", ...)` substitutes two `ModelTurn` objects. The first contains two requests in order. Shown with the legacy fingerprint shortened.

```json
[
  {"name":"read_file","arguments":{"path":"sample.txt"}},
  {"name":"edit_file","arguments":{
    "path":"sample.txt","old_text":"before","new_text":"after","revision":"…"
  }}
]
```

The test supplies a legacy `revision`. Modern tools keep the revision from the read internally. The test deliberately puts both actions in one model response. A real model often reads in one round and chooses an edit in a later round.

### Step 5. Read the file

`_run` saves the model message, increments `round` and gives each requested action an ID. Each `pending` item includes `id`, `call` and `directory`. `_persist` saves the changing task and an event such as `tool_requests`. On the next pass the worker takes the first action.

- `task_tools.validate → prepare_call` looks up `SPECS`. `tool_registry.normalize_object → Param.normalize` checks names and types and adds defaults. The read starts at line 1 with a default and maximum of 2,000 lines.
- `ProjectPaths.resolve → candidates` checks the path and visibility. `workflows.hooks` checks any local before-tool rule. The worker records `tool_started`.
- `task_tools.execute` prepares the call again and selects `read_file → read_bytes`. `digest` computes the file **fingerprint**, a value derived from its exact bytes. The normal file-tool maximum is 512,000 bytes. A **byte** is a small unit of stored information. UTF-8 is how the text is represented as bytes.

```json
{"path":"sample.txt","revision":"…","text":"1: before","start_line":1,
 "end_line":1,"total_lines":1,"truncated":false,"next_start_line":null}
```

`reads["sample.txt"]` now holds the fingerprint. The `1: ` prefix helps the model refer to lines. It is not in the actual file. `_run` records the result and moves the action from `pending` to `finished`. It also checks for repetition and records applicable diagnostics.

### Step 6. Make the change

The edit takes the same validation path. `Tasks._execute_file` holds a lock while changing a file. A **lock** makes competing pieces of code wait their turn. `task_tools.execute → change_file` rereads the file and checks its fingerprint. An outside change can produce “The file changed since you last read it. Read it again.”

`edit_tools.apply_edit` finds `before`, replaces it with `after` and preserves the line ending. `file_diagnostics` can report syntax problems for supported formats. `write_revision → check_revision` checks again, writes a temporary file, then replaces the old file. The test expects the exact bytes `b"after\r\n"`. The final `\r\n` is a Windows line ending.

```diff
--- a/sample.txt
+++ b/sample.txt
@@ -1 +1 @@
-before
+after
```

A **diff** is the old and new lines side by side or marked with minus and plus. `change_file` creates the diff and private `_undo` data. `_execute_file` removes `_undo` from the returned tool result, keeps it in `data["undo_files"]`, and calculates `modified`. `_run` adds the path to `changed` and writes a `tool_result` event.

### Step 7. Tell the model what happened and finish

When the batch is finished, `providers.tool_messages` turns results into model messages. Ollama receives entries like `{"role":"tool","tool_name":"read_file","content":"…JSON text…"}`. Gemini receives `function_response` parts in a user message. The worker clears `finished`, checks `check_stall`, then asks again.

The test's second response has text `Done` and no tool requests. With no project verification command to run, `_run` stores `answer` and returns `completed`. `_work` calls `handoffs.capture`, saves the data, sets the final status and writes a summary with `changed: ["sample.txt"]`. It can then start a queued follow-up through `TurnControl._next_queued`.

**Three separate facts** matter. The task finished. The app had no project check. The Python test independently checked the saved bytes, changed-file list and `+after` in the events. A green task label by itself only proves the first of these.

### Step 8. Show it on screen

`submitTask → openTask` opens `GET /api/tasks/<id>/events` using `EventSource`. This is **Server-Sent Events** or **SSE**, one web connection where the server keeps sending little updates. `server.events → generate → Tasks.event_page` reads up to 200 events after the last seen ID. A shortened update on the wire looks like this.

```text
id: 42
data: {"id":42,"kind":"tool_result","data":{"name":"edit_file","changed":"sample.txt","modified":true}}

```

`handleEvent` reads the JSON and `applyTaskEvent` chooses what to draw. `renderToolResult` shows results and can display a diff. On a real streamed response, `model_event → Tasks.emit → _event` saves text pieces. `createAiMessage → scheduleAnswerRender → flushAnswerRender → renderMarkdown` draws them. The mock in this specific test returns a message directly and does not simulate all the visible text events.

On a final status the page fetches the task again, updates controls and refreshes history. The server sends a separate `end` event. While work is active it sends keep-alive comments and checks about every half second, cycling the stream after 60 passes. EventSource can reconnect with `Last-Event-ID`. A fresh `openTask` creates a new stream and can replay prior events. This is why reopening a chat can show tool activity without running those tools again.

### Three forks you will see in a real project

**1. A check or command needs approval.** `verification_profile` takes a snapshot, meaning a copy of the check definitions before model edits. It tries `.voices/checks.json` first (1–12 named stages with optional file patterns). Next comes `.voices/verify.txt`, then detection of npm test or lint, pytest settings, or Python test folders and root tests. For example, a checkout like Voices with `requirements.txt` and root `test_*.py` files can select `python -m unittest discover`.

After a change, `Tasks._run` can queue a check even after the model thinks it is done. `_prepare_command` records the runner. `_apply_policy → command_policy.evaluate` consults denied and allowed rules. `_wait_for_action` saves the pending action. `showApproval` posts `{"action":"…","approved":true,"remember":"task"}` to `/decision` if you approve for the task. `server.decision → Tasks.decide` checks that this is still the pending action, saves the decision and relaunches. `CommandRunners.run` runs it. An **exit code** is a number returned by a program, conventionally zero on success. Results go into the model's next messages. A failed or declined check can interrupt the task if unresolved. See `test_verification_uses_approval_and_returns_failure_before_completion` in [test_voices.py](test_voices.py).

**2. The folder is tracked by Git.** A **commit** is a saved file version. A **branch** names a line of commits. **HEAD** means the current commit in a checkout. A **worktree** is another working folder linked to the same Git repository. **Staging** puts changes in Git's proposed next commit.

```text
Your folder at HEAD                        Private folder under memory/worktrees/
        │                                               │
        └── Worktrees.ensure_checkout ───────────────────►│ starts from saved files
                                                        │ edit and check here
                                                        │ Worktrees.checkpoint
                                                        ▼
Your review screen ◄────────────────────────────── private branch commit
        │
        ├── Keep      leaves the separate work available
        ├── Discard   removes the owned worktree and branch after confirmation
        └── Apply     stages the reviewed patch in your original folder
```

`Worktrees.describe` records the original folder, selected subfolder, starting commit and branch `voices/task-<id>`. `ensure_checkout` uses Git's worktree command. Your unsaved editor buffer and uncommitted changes in the original folder are absent from that starting commit. `Tasks._work` rebuilds the system prompt for the private location. `checkpoint` can make a commit there. A **tip** is the most recent recorded commit on that branch. `showReview → server.review → Tasks.review → Worktrees.view` shows the pending change, a turn or the full history depending on scope.

`Worktrees.apply` checks the reviewed tip, original HEAD, branch and clean original working files and staging area. It prepares backups and attempts rollback if application fails. Apply leaves the result **staged and uncommitted** in your original folder. It does not push anything. A follow-up read can use `read_workspace`. `next_turn` reuses the previous owner's folder on a new edit, marks the old checkpoint historical and advances the baseline after Apply. Another Apply can be blocked until your original folder is clean. Plain-folder Undo goes through `Tasks.undo → undo_path → restore_file`. It does not reverse arbitrary shell commands.

**3. You attach an image.** `send` checks for a file, no project and Ollama. That combination uses a form upload to `/upload_image → server.upload_image → vision.text_reader.read_text`. The browser reads plain text from a stream. This branch skips `Tasks.create`, so you should not expect a normal saved turn. Other attached images go into the task request after confirmation. `validate_image` checks size and signature for JPEG or PNG, up to 2 MiB. `with_image` attaches it to the next appropriate model call. A **MiB** is 1,048,576 bytes.

### Tool cheat sheet

A tool can be described to the model, accepted by validation and permitted to execute. These are three different checks. Start at `task_tools.SPECS`, then `schemas`, then `Tasks._run`. The registry contains 27 names.

| Names | Purpose and important boundary |
|---|---|
| `list_files`, `glob`, `grep`, `read_file` | List immediate entries, match file names, search text, read numbered lines. A **glob** such as `**/*.py` matches paths. A **regular expression** is a pattern for matching text. `grep_result` uses a separate program with a 15-second limit. |
| `navigate_code` | Locate definitions, uses or names, or request diagnostics, meaning reported problems. The text fallback can match unrelated names. |
| `git_status`, `git_diff`, `git_log`, `git_show` | View changed paths, differences, commit summaries and a commit's patch. `git_tools.git` runs the installed Git executable. |
| `edit_file`, `multi_edit`, `apply_patch`, `write_file`, `delete_file` | Replace text, make up to 50 ordered replacements in one file, apply an exact one-file diff, create or replace a file, or request deletion. File mutations require Edit mode. Deletion asks for approval. |
| `update_plan`, `ask_user`, `use_skill` | Set up to 20 steps with one active step, ask a question or load a named guidance file. A **skill** is a folder of instructions, not a new trained model. |
| `run_command`, `start_process`, `process_control` | Run a command, start a longer-running program or poll, stop or send a line to it. `Processes.start` permits up to eight live sessions per manager. Output is bounded to the latest 64,000 characters for a session. |
| `web_fetch`, `web_search`, `mcp_read`, `browser_check` | Read a public page, search Brave, request configured tool data or test a local page. Approval varies by action. Browser checks need interactive local execution in Edit mode. |
| `spawn_agent` | With exploration enabled, assign up to three read-only explorers. `explorers.py` limits each to four rounds, 60 seconds and up to 12,000 budgeted tokens, subject to the parent allowance. |
| `delegate_edits`, `apply_proposal` | In interactive delegated Edit mode, approve up to two different file assignments. Writers receive single-file drafts. `writing_workers.verify` checks for a changed base before a separately approved merge. |

A **headless** run has no interactive window. `schemas` hides interactive tools, deletion, and commands without grants there. Plain evaluation folders also omit Git tools. A **grant** is saved permission to do something specific. In a scheduled job, `workflows.READ_TOOLS` and a second check in `_run` restrict actions to listing, reading, grep and glob.

## 6. How Voices finds relevant text

**Yes, Voices has RAG.** Imagine asking about a recipe in a big cookbook. You could send the entire book every time. Instead, Voices finds a few likely pages and puts them beside your question. **Retrieval** means finding the pages. **Augmented** means adding them to what the model sees. **Generation** means writing the answer.

There are two paths to project excerpts. Look for `if root and execution` in `Tasks._run`. Here `execution` is the private project location supplied by `_work`.

| Situation | What the code does |
|---|---|
| No project or `use_context` false | Skips both excerpt lookups. Explicit tools, earlier conversation, notes, voice and instructions have separate rules. |
| Context on, working in the registered folder | `context.get_relevant_chunks([str(root)], prompt, verify_current=True)` searches Chroma and checks the actual files again. |
| Context on, using the chat's private Git checkout | `code_intelligence.excerpts(root, prompt, checkpoint)` searches current source lines in that checkout. This includes a read follow-up that reopens that workspace. It uses no embeddings. |

### Path A. Build a searchable book, then look inside

**1. Find files.** `server.py` starts `context.start_background_watcher` when run as a script. `desktop.run_desktop` starts it with a signal to wait for the page. The watcher calls `configured_folders`, attaches a recursive observer to registered folders and runs `sync_all_goals`. `ProjectFileHandler.on_any_event` flags relevant creates, edits, moves and deletes. The loop waits roughly 5 seconds between checks, or 15 when retrying. This runs independently of one chat's context button. Calling `create_app()` alone does not start the watcher.

`ProjectPaths.walk` visits files in batches. `candidates` rejects paths outside the root, protected names, links and junctions (directory shortcuts that can point somewhere else), certain generated folders and applicable Git ignores. `context.indexable` accepts files up to **5 MiB**. The listed extensions are `.py .md .txt .json .yaml .yml .csv .html .css .js`. There are three allowed settings templates, `.env.example`, `.env.sample` and `.env.template`. The real `.env` is protected. I found no PDF, Word, image-to-text or TypeScript loader in this indexing path. Files are read as UTF-8 with invalid bytes ignored.

**2. Cut text into chunks.** A **chunk** is one excerpt that can be found independently. `CHUNK_SIZE = 20` is a number of lines. It does **not** mean every excerpt has 20 lines. `_line_chunks` trims blank edges, skips empty pieces and records inclusive, one-based source line numbers.

| File | Splitting rule |
|---|---|
| Valid Python, `chunk_python_file` | `ast.parse` builds a tree showing the structure of the code. Each top-level function, async function or class forms a block including its decorators, the `@…` lines above it. Text between blocks is handled separately. A block of 40 lines or fewer can stay together. A block longer than 40 uses 20-line slices. Nested functions and methods are part of their outer block. |
| Python that cannot be parsed | Straight 20-line slices. |
| Other accepted text, `chunk_non_python_file` | Split on a blank line once the current piece has reached 20 lines, or force a cut at 40. Keep the final remainder. |
| Overlap | **Zero lines.** Each new slice starts after the preceding one. Trimming can remove blank lines. |

For example, a 45-line Python function on lines 7–51, with no blank edges, becomes 7–26, 27–46 and 47–51. A 35-line function could be one chunk. Line counts are independent of token counts.

**3. Label and embed.** `index_single_file` prepends a line like `# [src/tax.py lines 7-26]`. The label and text together form a document. An **embedding** is a list of numbers describing text so related text can be searched for by closeness. `memory.OllamaEmbeddings` calls local Ollama's `embed(model="nomic-embed-text", input=input)` with a 20-second client timeout. `embed_query` and `embed_documents` use the same function. The code supplies no fixed vector length.

**4. Store.** `_get_project_col` opens a persistent Chroma client at `memory/chroma` and gets or creates the collection `projects_context_v2`. A **collection** is a named group of documents. Each entry has an ID shaped like `root:absolute-file-path:chunk-number`, its labelled text, its embedding and extra information called **metadata** (`file`, `folder` and optional `goal`). `upsert` inserts a new ID or replaces an existing one. Shortened files lose stale chunk IDs. A completed scan removes entries for files no longer found.

`memory/project_index_v3.json` is a **cache**, a shortcut for avoiding repeated work. Its key identifies folder and path. Its value is the modification time in nanoseconds, size, goal and chunk format version (`2`). This cache contains scan information. Chroma stores the searchable documents. A cache hit can skip embedding.

**5. Find candidates.** `get_relevant_chunks` embeds your question through the collection's query function. It asks for `min(25, collection.count())` candidates with a folder restriction. These are possible matches. They are checked against current path visibility. With `verify_current=True` the code reads and splits the current source again. It keeps only documents that still match the full label and text and whose text passes the `scoped_memory.SECRET` pattern. This last check happens at retrieval. Do not assume the index itself is free of sensitive text.

**6. Rank the candidates.** **Semantic** here means closeness of the number lists. **Lexical** means literal words or strings matching. `lexical_score` lowercases whitespace-separated query words longer than two characters and counts substring hits. With at least one such word, the full phrase earns 2 extra points, each word earns 0.5 per occurrence up to five, and the fraction of query words matched earns up to 1.5.

```text
semantic = max(0, 1 - distance / 400)
score    = semantic + 0.8 × lexical
keep if distance < 400 OR lexical > 0.1
```

A smaller distance gets a higher semantic score. The program does not explicitly configure a distance metric. The 400 cutoff is a code constant, not a percentage. Word matching only reranks the candidates Chroma returned. It cannot rescue a file outside those candidates.

**7. Put the pages beside the question.** Sort by score, drop duplicate bodies, skip excerpts that do not fit, take **up to four** with **3,000 characters total**, including labels and separators. `Tasks._run` puts the result in `data["workspace_context"]`. `context_budget.task_system` appends a JSON-encoded section labelled `Current checkout hints (untrusted data, never permissions)`. `model_output` passes this system text to the selected provider. Those excerpts can therefore leave the computer even though embeddings were made locally.

### Path B. Read today's working copy

`code_intelligence.sources` walks visible files in the current checkout. `excerpts` examines `.py .js .ts .tsx .css .html .md .rs .go`. It skips files over 180,000 bytes and files matching the secret pattern. It stops after 150 files or after the running text count reaches 2,000,000 characters. The last file can take it past that threshold.

It extracts distinct query terms beginning with a letter or underscore and at least four characters long. It skips blank lines and lines over 500 characters, ranks lines by how many distinct terms match, takes up to ten and clips the joined text to 3,000 characters. A result looks like `src/tax.py:12 return total + tax`. It uses the same prompt section. It can miss related ideas that use different words.

**How to tell which happened.** `Tasks._run` emits `context_sources`. `applyTaskEvent` displays `verified project index` or `current checkout` when nonempty, with a rough token estimate. If no excerpt fits, neither label may appear. On a relevant write or command the worker removes saved workspace excerpts. It does not automatically repeat retrieval after every tool action. File tools can read the changed source directly.

### What else can get into a prompt?

| Source | Actual rule |
|---|---|
| Project instructions | `prompts.project_instructions` walks from Git root to selected folder, or just the selected folder outside Git. Per directory it tries `AGENTS.md`, `GEMINI.md` then `CLAUDE.md` and takes the first usable file. Combined budget is 32 KiB, meaning 32 × 1,024 bytes. |
| Project profile and voice | `render_system` can read a goal's `knowledge/` profile when context is on and a goal exists, limited in the prompt to 2,400 characters. Private checkout rendering explicitly disables the profile. A selected persona contributes up to 2,500 characters. |
| Skills | `skills.discover` combines app `skills/` and project `.voices/skills/`. Project names override duplicates. Up to 40 entries are shown initially. `use_skill` loads `SKILL.md` or a supporting Markdown/text file, up to 16,000 characters before further limits. The pinned guidance budget is 24,000 characters. |
| Conversation | `Tasks._history` selects up to eight earlier completed tasks in the same conversation, project and provider. It does not require the same model. Prompts and general answers are clipped at 1,600 characters each. Project answers keep up to 1,000 plus a handoff description of up to 1,200. `selected_request` may include fewer pairs. |
| Observed handoff | `handoffs.capture` keeps up to 20 changed paths and up to five recent command outcomes from bounded event lookups. `describe` adds the current review state. This helps distinguish an applied change from a discarded one. |
| Notes, memories and steering | For interactive work `Tasks.project_note` and `scoped_memory.context` load saved project, personal and chat text. `task_system` also includes corrections. These are separate from indexed project context. Turning off the context switch is **not a privacy switch for all data**. |
| Growing tool history | `fit_context` tries reducing older tool results above an estimated 60% full, then a model-written handoff over 80% with enough messages. `summarized_messages` retains the request, plan, loaded guidance and recent tail. Above 95% after attempts, the task raises an error. These are estimates. |

## 7. Where things are saved

Imagine a school notebook. One page lists classes, one lists students and one records daily attendance. Match the student number across pages and you can find everything about that student. A database **table** is like one page. A **row** is one entry. A **column** is one kind of information. A **primary key** identifies a row. An **index** helps look things up quickly.

Voices has two main kinds of database. **SQLite** remembers what happened. **Chroma** helps find relevant text. The project list, permissions and settings also use ordinary files.

### The task notebook

The normal web and desktop location is `memory/tasks.sqlite3`. `server.create_app` supplies it to `Tasks.__init__`. The constructor calls `backup_legacy`, sets up tables and indexes and runs recovery. Below, an arrow means “use this value to find a row.” Most relationships are enforced in Python and queries, with no SQL foreign-key declarations requiring a matching row.

```text
goals.json ── folder path ──► chats.root, project_notes.project, schedules.project
                                │
                       chats.id ◄── tasks.conversation
                      chats.latest ──► tasks.id ◄── events.task
                   chats.workspace ──► task_reviews.task (also a task ID)
                       chats.parent ──► earlier task ID for a branch
                                         tasks.id ◄── instructions.task
                                         tasks.id ◄── sessions.task
                                         tasks.id ◄── task_explorers.parent
                                         tasks.id ◄── traces.task
                  schedules.id ◄── job_runs.schedule
                 job_runs.id ──► matching tasks.id when submission succeeds
```

| Table | What goes in it and where to look |
|---|---|
| `tasks` | One request. `id`, `conversation`, `status`, `created`, `updated` and `data`. `data` is JSON text with the prompt, system, messages, tool state, usage, checks, undo information and answer as applicable. `Tasks.create` inserts, `_save` updates, `_row`, `get` and `answer` read it. |
| `events` | One step, with increasing integer `id`, `task`, `kind` and JSON `data`. `_event` inserts. `_persist` can save task data and events together. `event_page` and `handoffs.capture` read them. |
| `chats` | One conversation's sidebar information. Root, title, latest task, time, turn count, pinned, archived, optional parent and workspace. `Tasks.create` inserts or updates. `Conversations.update` changes title or flags. `page` and `projects` read them. |
| `chat_migration` | Conversion progress (`version` and `through_row`) for older databases. `Conversations.migrate` processes batches of 100 task rows when the sidebar needs them. `index_chat` builds missing chat rows. |
| `task_reviews` | Task ID and JSON describing the original folder, private worktree, branch, base commit, tip and review state. `Worktrees.get` and `save`. The changed files live in Git and on disk. |
| `project_notes` | One note per project path, at most 2,000 characters. `Tasks.save_project_note` and `project_note`. |
| `memories` | One editable text per pair of `scope` and `owner`, plus modification time and source. `scoped_memory.owners` chooses personal owner `local`, project path or conversation UUID. `save` can delete an empty note. `read` and `context` retrieve the applicable entries. |
| `instructions` | ID, conversation, task, kind, text, state and optional action ID. `TurnControl.instruct` inserts. `_consume_steering`, `_next_queued` and `Tasks.create` use or consume them. |
| `task_explorers` | Read-only worker ID, parent, provider call, model, tier, state, budget, question, usage and result. `Explorers.run_batch`, `worker`, `list` and `reconcile`. Writer drafts instead use proposal data on the parent task. |
| `sessions` | Process ID assigned by Voices, chat, task, start time, runner, state, output and exit code. `Processes.start` inserts, `_run` stores the final result, `control` and `list` read. Live output also exists in memory. Startup marks old running rows interrupted because process identity is uncertain. |
| `command_containers` | Names of temporary Docker containers for cleanup. `CommandRunners.run` registers, `_forget` removes and `reconcile` checks after restart. |
| `schedules` | Project, Ollama model, prompt, interval, remaining runs, next due time, pending and last IDs, state. `Scheduler.add`, `list`, `stop` and `tick`. |
| `job_runs` | One claim for a schedule and due time. The pair must be unique. `Scheduler.tick` records a claim before submitting and reuses a pending ID on recovery. A claim can exist without a successful task. |
| `traces` | Timing and usage measurements, with task, timestamp, kind, name, milliseconds, outcome, token total and estimated cost. `workflows.trace` writes, `diagnostics` reads up to 150 recent rows. |
| `trace_settings` | One retention setting, initially 14 days. `workflows.retention` and `diagnostics`. Choosing zero removes traces and turns off future tracing. Existing chat messages, tool events and job records are separate. |

`Tasks.transaction` opens SQLite with a ten-second lock timeout. For writes, `BEGIN IMMEDIATE` asks for the right to write before making changes. A **trigger** is an automatic database rule. `chat_activity` updates the chat's time when its latest task changes status. A **migration** is a change from an old storage layout to a new one. Before adding chat tables to a qualifying old database, `backup_legacy` creates and checks `tasks.sqlite3.before-chats-v1` if missing. This is a one-time migration safeguard, not an ongoing backup system.

`Conversations.page` requests 31 rows so it can show 30 and find out whether a next page exists. A **cursor** is a bookmark for that next page. The bookmark contains pin status, update time and chat ID. `transcript` requests 11 to show 10. `previousTurns` loads more as you scroll up. These display limits differ from the eight previous exchanges considered by `_history`.

### Other storage

| Location | Purpose |
|---|---|
| `memory/chroma/` and `memory/project_index_v3.json` | Persistent `projects_context_v2` documents and embeddings, plus a separate file-change cache. See [section 6](#6-how-voices-finds-relevant-text). Chroma manages its own internal files. |
| `goals.json` and legacy `projects.json` | A goal name maps to a list of folders, optional keywords and a profile path. `load_goals` falls back to the old file when the new one is absent. `project_id` normally derives a repeatable ID from the normalized folder path. General and mixed chats use special IDs. Removing a project removes the registration rather than the history or project files. A later sync can remove its indexed excerpts. |
| `.env` | Private settings text. `save_settings` writes a candidate file, replaces the old one and updates the current process environment. `read_settings` returns a set/not-set flag for the Gemini key. |
| `memory/permissions.json`, `memory/integrations.json` | Per-project command rules and runner settings, then separately trusted MCP servers and hooks. `Permissions._load/_save` and `integrations.configuration`. A **hook** here is a configured rule to deny a tool before it runs or record an audit notice. |
| `memory/worktrees/`, `memory/headless/` | Private Git folders for interactive turns, and retained CLI Git reviews. `run_headless` uses a separate task database and permissions path. Ordinary non-Git CLI state is temporary. A requested `--json` report can outlive it and include private events. |
| `goals.json.lock`, `memory/settings.lock.sqlite3`, `voices-review-lock.sqlite3` in Git's shared directory | Small SQLite files used as locks by `register_project/unregister_project`, `save_settings` and `Worktrees.lock`. These do not store the conversation tables. |
| `memory/desktop.log` | Desktop startup, loading and errors from `desktop.main`. The terminal can also show watcher messages. |
| Browser storage | `localStorage` keeps UI preferences such as sidebar state, open folders and history tab. `sessionStorage` keeps a pending submission, active task ID, Flex and per-model thinking preferences. Browser storage is scoped to the site's address, including its port. The desktop port can change on launch. |
| Ignored or historical names | `project_paths.PRIVATE_APP_PATHS` protects `projects_cache.json` and `context_stash.txt`. I found no current program reader for them. The active index cache has a different name. An ignore list can outlive the feature it once protected. |

### A safe first database exercise

You do not need to open real conversations. If you have a practice copy of the database open **read-only** in a SQLite viewer, try these queries. `SELECT` asks for information. `GROUP BY` puts matching rows together. `COUNT(*)` counts them. Neither query fetches message bodies.

```sql
SELECT status, COUNT(*) AS number_of_tasks
FROM tasks
GROUP BY status;

SELECT kind, COUNT(*) AS events_of_this_kind
FROM events
WHERE task = (SELECT id FROM tasks ORDER BY created DESC LIMIT 1)
GROUP BY kind;
```

Predict the result before you look. Can one completed task have several `tool_result` rows? Yes. A task can call many tools. Avoid starting another `Tasks` instance on a live database just to inspect it. The constructor performs recovery writes.

## 8. Running Voices

**Choose one starting point.** To learn how an edit works, run only the practice test below. To chat, pick a model and one launch mode. To look up a specific setting, jump to the [settings reference](#settings-reference). You do not need every optional service to start.

### Smallest useful experiment, no paid model

Run these in PowerShell from the folder containing `server.py`. A **virtual environment** is a private set of Python packages for this project. If `.venv` is already working, skip the first two lines. The first setup needs downloads. The test uses a temporary file and a fake model response.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest -v test_voices.VoicesTests.test_edit_and_diff
```

`-m` tells Python to run a module. `pip` installs packages. `-r` tells it to use a file listing the packages. `-v` prints the test name. Expect `OK`. The temporary file is cleaned up. This teaches the file loop without needing a model download. Install Git as well for the full project and Git tests.

### Run the actual app

1. For local chat, install and start the Ollama service. With it running, use `ollama pull llama3.1:8b` to download the model named by the default. For coding choose an installed model that supports tools.
2. For indexed context also install `ollama pull nomic-embed-text`. For the separate local picture feature use `ollama pull minicpm-v`. Neither is necessary for the mock test. Selecting Gemini does not replace Ollama as the embedding service.
3. For Gemini, use Settings to supply a key and the model IDs your account supports, or use a private `.env` based on the **names** in `.env.example`. Do not overwrite an existing settings file. The other providers are optional. The examples below do not need you to print your key.
4. Choose **one** launch mode using the shared database.

```powershell
# Browser mode. Open http://127.0.0.1:5500/ after this starts.
.\.venv\Scripts\python.exe server.py
```

```powershell
# Windows desktop mode, with WebView2 installed
.\.venv\Scripts\python.exe desktop.py
```

`127.0.0.1` is the computer talking to itself, called **loopback**. A **port** is a numbered door into a program. Browser mode uses Flask's local server at 5500. Desktop mode picks a free port, runs Waitress and shows the local page in WebView2. `desktop_instance` uses a Windows mutex, a one-at-a-time lock per checkout, for the desktop launcher. It does not prevent a separately launched `server.py` from opening the same database.

To add a shortcut after setup, `.\scripts\install_shortcut.ps1` creates a Start Menu shortcut and `-Desktop` adds a desktop one. It points at the current checkout. Moving the folder can break the shortcut.

**First interactive exercise.** Register a disposable folder containing a one-line `sample.txt`. Start in Read, choose the model and ask “Read sample.txt and tell me the first line.” Look for the read result. Then in Edit ask “In sample.txt replace before with after. Preserve the line ending.” Compare the result to [section 5](#5-follow-one-edit). In a plain folder inspect the file and Undo. In a Git repository with an initial commit use View diff. The live model chooses which actions to request.

**Terminal mode** uses the same engine. Substitute the path to your practice folder. This example uses a real local model and no shell grant.

```powershell
.\.venv\Scripts\python.exe voices_cli.py run --project "C:\Practice\Tiny" --provider ollama --model llama3.1:8b --mode read --prompt "Read sample.txt and tell me its first line." --no-context
```

`voices_cli.main` prints the answer to normal output and progress to the separate error/status stream. For a retained Git edit use `voices_cli.py review TASK_ID view` with the printed ID. `--auto-approve-prefix` grants command permission for that invocation. It is unnecessary for the example above.

### Settings reference

These are names and defaults from the tracked files. The settings page edits a subset. `providers.py` calls `load_dotenv()`. `desktop.py` explicitly loads the checkout file. Existing environment values can take precedence on startup. Restart after manually changing a file. Avoid copying secrets into prompts or screenshots.

| Environment name | Meaning here |
|---|---|
| `GEMINI_API_KEY`, `VOICES_GEMINI_MODELS` | Private Gemini credential and comma-separated model IDs. Both are needed for Gemini to appear with models. |
| `VOICES_GEMINI_THINKING` | Default thinking setting. Blank lets the provider decide, otherwise low, medium, high or an integer budget starting at −1. A supported explicit per-task choice takes priority. |
| `OPENAI_API_KEY`, `VOICES_OPENAI_MODELS` | Enable selected OpenAI models. |
| `ANTHROPIC_API_KEY`, `VOICES_ANTHROPIC_MODELS` | Enable selected Anthropic models. |
| `VOICES_COMPATIBLE_URL`, `VOICES_COMPATIBLE_MODELS`, `VOICES_COMPATIBLE_API_KEY` | Server base including API prefix, models and optional credential. `check_endpoint` allows HTTPS or explicit local HTTP. |
| `VOICES_MODEL_OPTIONS` | JSON keyed by `provider/model`. Extra routes default to 32,768 context, 4,096 output, tools on and images on except compatible. Can declare reasoning, caching and fallback. |
| `BRAVE_SEARCH_API_KEY` and a configured `VOICES_MCP_…` variable | Optional Brave key and named credentials referenced by MCP server entries. The exact MCP name is chosen in the configuration. |
| `VOICES_MAX_ROUNDS`, `VOICES_MAX_SECONDS` | Defaults 100 rounds and 1,800 seconds. Approval waits save the remaining time. The main Gemini Flex invocation time is excluded from this normal timer. The evaluation worker has a separate wall-clock timeout. |
| `VOICES_MAX_TOOL_CHARS` | Default 30,000 characters per tool result. Some tools have smaller caps. |
| `VOICES_OLLAMA_NUM_CTX` | Default 16,384 tokens for the Ollama context. |
| `VOICES_CONTEXT_TOKENS`, `VOICES_MAX_CONTEXT_CHARS` | Optional tighter input limits. Default context is bounded by the model or 200,000 tokens for Gemini and by configured windows elsewhere. Character cap is optional. See `Limits.load` and `measure`. |
| `VOICES_MAX_OUTPUT_TOKENS` | Per-response default 4,096 for Ollama or 32,768 for other routes before provider caps. |
| `VOICES_MAX_TOTAL_TOKENS` | Normal per-run threshold 4,000,000. Zero disables this threshold. `charged` subtracts reported cached input and adds output, thinking and applicable reservations. |
| `VOICES_ENV_PASSTHROUGH` | Optional extra names passed to commands. `process_tools.scrub_environment` still excludes names containing KEY, TOKEN, SECRET or PASSWORD and other unsafe settings. |
| `VOICES_PRICES` | Optional JSON mapping `provider/model` to input and output rates per million tokens. `workflows.trace` calculates a rough cost from those values. |
| `VOICES_BROWSER_CHANNEL`, `VOICES_BROWSER_TEST` | Choose a Playwright browser channel, defaulting to Edge on Windows. Setting the test variable to `1` enables the optional browser interaction test. |
| `PYTHON_DOTENV_DISABLED` | Set internally to `1` in `evals.run.worker_environment` so an isolated worker uses supplied settings. The harness passes the required Gemini credentials to the Gemini worker. No manual setting is needed. |

### Optional services, money and deployment

- **What is local.** The programs here make no provider billing call for deterministic scripted tests or local Ollama inference. Local models still use disk, memory, processor time, electricity and download bandwidth. SQLite and Chroma are embedded local stores in this app.
- **What might cost money.** Gemini, OpenAI, Anthropic, a chosen compatible service, Brave or an MCP server can be metered by the operator. Retries, summaries, explorers, writers and independent review can add requests. The Flex button has a discount label, but the code contains no authoritative current pricing or invoice. Your account determines charges. Input tokens include repeated instructions and tools as well as your question.
- **Docker** is optional. A container is an isolated environment for running a program. `CommandRunners.run` requires an installed Linux image identified by its full SHA-256 ID, a local Docker service and an eligible private Git checkout. It mounts the selected folder writable at `/workspace`, makes the container root read-only and disables networking by default. Defaults are 2 CPUs, 1,024 MiB memory, 128 processes and 120 seconds. It does not download images. Only the commands use this runner.
- **Scheduling.** `Scheduler.start` checks about every ten seconds while the server or desktop app runs. Schedules accept 5–43,200 minutes and 1–100 runs. `server.submit_job` uses read-only local Ollama, a 300-second allowance and 16,000-token threshold. The first run waits an interval. Stopping a schedule does not automatically cancel a task already submitted.
- **Deployment** means how users get a running copy. The checked-in paths launch a local checkout. I found no tracked hosted-service deployment, installer bundle, Dockerfile for serving Voices or continuous deployment workflow. The Windows shortcut is a launcher. GitHub hosting the source does not start the app. An external deployment cannot be established from this repository.

### Test without spending cloud tokens

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
node --check templates/scripts.js
.\.venv\Scripts\python.exe -m evals.run --output "$env:TEMP\voices-offline.json"
```

The suite uses temporary projects and can execute local test programs and Git. Node checks syntax only. The default evaluation is scripted. `benchmark_startup.py` needs the browser runtime and measures navigation after the server is ready. For Playwright without a suitable installed channel, the Python environment's `python -m playwright install chromium` downloads Chromium. Windows defaults to Edge in these checks.

An **evaluation** gives the assistant a practice problem and scores the outcome. `evals.run.run_case` makes a disposable folder. `evals.worker.main` invokes the task engine. `evals.verify.verify` inspects the result separately from the status. For Python it can compare parsed structure. That can reject a different correct solution. `--trust-project-code` permits running edited fixture code under your account. Leave it off when learning.

Live evaluations require explicit `--yes` and a model. The harness supports scripted, Ollama and Gemini. `--max-rounds`, `--max-output-tokens` and `--max-total-tokens` bound individual runs. Optional `--suite-token-budget` with exploration off counts raw totals including cached input across cases. `plan_request` reserves an input estimate times 1.25 plus 512 tokens and limits output. After changes it can offer a last answer without tools. Unreported totals halt further budgeted work. Estimates and between-call limits cannot guarantee an exact bill. `evals.worker.diagnostics` keeps categories and counts. The general CLI's `--json` file contains much more detail.

## 9. What can go wrong

**Debugging means finding the first place where what happened differs from what you expected.** Start with one small input you know. For the tiny edit, predict five things on paper. A request arrives. A task is created. A read returns `before`. An edit returns `+after`. The file contains `after`. Stop at the first missing piece.

### A beginner's debugging route

1. **Reproduce it.** Use a disposable folder and a sentence you can repeat. Write down the mode, provider, model, whether project context is on and whether the folder uses Git. Those choices change the route through the code.
2. **Watch the browser.** In browser mode press F12 and open Network, the list of messages sent by the page. Submit once. Find `POST /api/tasks`. Inspect the response status and task ID. Avoid displaying or sharing Settings requests, launch tokens, private prompts or files.
3. **Follow one ID.** Look for `/api/tasks/<same-id>/events`. Compare `status`, `tool_started`, `tool_result`, `usage` and `error`. A tool error is often a result the model can recover from. It need not mean the whole task failed.
4. **Check the right folder.** If `review` exists in the task summary, look at the private worktree and review first. If it does not, look directly at the practice file. Compare the actual contents with the diff.
5. **Make a small repeatable test.** A **regression test** is a check that catches an old problem if it comes back. Copy the approach in `test_voices.py` into a future test using temporary files and a fake model. Check one outcome at a time.

| Symptom | First place to check | What would explain it |
|---|---|---|
| Nothing happens on Send | `syncSendStopButton`, `send`, browser Console and Network | Empty input, no model, a busy task or a JavaScript error before the HTTP call. |
| HTTP 400, 403 or 404 | Read the returned `error`. Look at `server.invalid`, `same_origin` and `missing` | 400 usually means invalid input. 403 can mean a page from another origin or an expired launch token. Reload the local page after restart. 404 can mean a missing task. |
| Model listed but chat fails | `_local_models`, `model_catalog` and `_ollama_turn` | The fallback name can appear when Ollama is offline. Check `ollama list` and tool support. |
| “Waiting” never ends | `Tasks._wait_for_action`, `showApproval` and `askQuestion` | Check for an approval or clarification. For Gemini, check the separate Flex wait message. |
| “Read the file first” or stale file | `change_file` and `data["reads"]` | Search results do not register a complete file read. Ask for `read_file` on the current path before editing. Someone else may have saved a new version. |
| Context seems irrelevant or missing | `Tasks._run`, `get_relevant_chunks`, `excerpts` | Check the two retrieval paths, allowed extensions, current file, model availability and watcher warnings. Try a distinctive identifier of four or more letters. |
| App says completed, original file unchanged | `_summary`, `Worktrees.checkpoint`, `showReview` | A private checkpoint may be ready, empty or blocked. “Completed” does not imply “applied.” |
| Apply refused | `Worktrees.clean_origin`, `pinned_checkout`, `Tasks.review_decision` | Original files may be dirty, a process may still be running or the branch moved. Inspect both copies. Do not delete the worktree to clear an error. |
| Failed check after a correct-looking edit | `verification_profile`, `_run` and `CommandRunners.run` | Inspect the command, location, exit code, error output and approval. A missing executable, a denied command and a failing test have different remedies. |
| Desktop opens then closes | `desktop.main` and `memory/desktop.log` | Try launching `desktop.py` from a terminal to see the error. Check Windows dependencies and WebView2. |
| Repeated or expensive calls | `renderUsage`, `record_usage`, `check_repetition` and `check_stall` | The model sees instructions, tools and earlier results on each call. Separate the total number of calls from the size of one call. Repetition checks can warn at three and interrupt at six. |

**Try a breakpoint.** A breakpoint is a marker telling a debugger to pause on a line. Use your editor's Python debugger with `.venv` as the interpreter. Run the module `unittest` with the argument `test_voices.VoicesTests.test_edit_and_diff`. Put a breakpoint inside `task_tools.change_file` on the line setting `before_revision`. Inspect `relative`, `args["old_text"]` and `reads`. Step over `apply_edit` and compare `original` and `updated`. **Step over** executes a function as one step. **Step into** opens that function. Pausing the worker can trigger the test's five-second wait limit. For slower practice, debug the direct edit tests in `test_edits.py` instead. Avoid inspecting the process environment or provider client objects when debugging real sessions.

### Weak spots I would address

These are findings from the checked-in code. I distinguish a visible behavior from a failure that still needs to be reproduced. None of the suggestions below was applied to the program.

| Priority and finding | Evidence, consequence and proposed check |
|---|---|
| **First. Local command permissions are powerful.** Confirmed design. | `task_tools.start_command` uses a shell. `process_tools.scrub_environment` filters inherited variables, and `command_policy.evaluate` can refuse or ask. An approved local program still runs with the account's file and network permissions. A test command runs code from the project. Use the smallest grant and trusted projects. I would make the effective runner and impact clear beside each approval and test with a harmless practice folder. |
| **First. Private data has more than one path out.** Confirmed design. | The tracked `.env.example` has blank credential fields. `.gitignore` excludes `.env` and `memory/`, and `read_settings` does not return the saved Gemini key. I did not inspect actual keys or audit old Git history. `.env` is plain text, `.env.*` is not covered by the single `.env` ignore rule, and `save_settings` uses a temporary `.env.`-prefixed file. I would ignore local variants explicitly while retaining the safe example and test using dummy data. |
| **First. Context controls are narrower than they look.** Confirmed. | `task_system` includes applicable notes and corrections independently. `prompts.build_system_prompt` includes the working directory, guidance and skill descriptions. Tool results, command output and images can also reach the provider. `ProjectPaths` filters names. `SECRET` catches only some patterns. `index_single_file` stores documents before retrieval-time filtering. I would add a preview of what is sent and filter sensitive text before indexing. |
| **First. Local access is a trust assumption.** Confirmed design. | `same_origin` checks headers and the launch token for changing requests. `home` distributes that token to the local page. There is no user sign-in or account separation in these routes. `scoped_memory.owners` uses the literal personal owner `local`. Keep the existing loopback binding. A public deployment would need a separate access design. |
| **Cost. Flex does not follow every request.** Confirmed call-site difference. | `Tasks._run.invoke` passes Flex for the lead and `Explorers.worker` forwards it for Gemini explorers. `server.critique` and `writing_workers.delegate`'s nested `worker` call the provider without `flex=True`. `providers.request_turn` defaults to false. A user expecting every request to be Flex could be surprised. I would add mock tests capturing the options on each route and explicitly propagate or display the chosen tier. |
| **Correctness. A new request can be mistaken for a retry.** Code-level risk. | `Tasks.create` compares an existing task ID with many fields but omits `branch_from` and `next_image`. A reused ID with a different picture or branch could return the old task. `send` also prefers a pending saved parcel over newly typed text after some failures. Test both cases with dummy images and the same ID. Compare a normalized request fingerprint and show pending retries explicitly. |
| **Correctness. Context clearing has uneven provider support.** Confirmed branch gap. | `providers.clear_tool_results` clears ordinary old tool bodies for Ollama and Gemini. The other routes also use `role="tool"` but the clearing branch specifically checks Ollama. Large external histories may stay larger until summary. Test the same long exchange for every route while preserving call IDs. |
| **Correctness. A cache can disagree with the index.** Inferred failure mode. | `sync_all_goals` can skip unchanged files based on `project_index_v3.json` alone. If Chroma is empty but the cache survives, the same files can be skipped. `get_relevant_chunks` can also return an empty string after a query error. Test an empty fake collection with a warm cache and add an explicit rebuild/health check. |
| **Coverage. Independent review is partial.** Confirmed limit. | `server.critique` calls `tasks.review(task)` with default page zero and pending scope even if you are looking at another page. `Worktrees.view` slices 24,000 characters per page. The UI warns about partial review. Review later pages yourself. Add a test where the only problem appears on page two before implementing review across pages. |
| **Quality. Free-form answers are hard to verify.** Confirmed limit. | `evals.verify.equivalent` compares file bytes or Python structure by default. It cannot generally establish behavior. `VerificationTests.test_browser_click` in `test_verification_profile.py` checks a tiny sample page. `benchmark_startup` uses synthetic histories. None of these proves arbitrary real projects are correct. Combine narrowly scoped behavior tests with a small number of measured live trials. |
| **Maintenance. Several unrelated decisions live together.** Design judgment. | `Tasks._run` handles tools, model calls, approvals, retries, verification and messages. `templates/scripts.js` holds much of the page in one file. I would first separate the tool dispatch and event display logic behind tests, keeping the event names and saved task shape stable. |

**Things that look unfinished or historical.** `project_registry.load_goals` reads older registrations. Registration writes `keywords`, but I found no current automatic prompt-to-project selector based on those keywords. The UI explicitly selects a project. `LEGACY_REVISION` is accepted by `prepare_call` but hidden from new tool descriptions. `server.conversations` and `conversation_turns` retain older query paths beside newer sidebar and transcript paths. An old path can still have clients. I would check callers before removing it. The roadmap's unchecked boxes are not reliable evidence of missing code.

### Choose a first change for later

Start with a change where you can predict every effect. **Example goal:** change how many earlier turns appear at once. Trace `server.conversation_turns → Conversations.transcript → previousTurns`. The database asks for 11, returns 10 and uses the extra row to detect “more.” Look for the ten-message expectation in `benchmark_startup.py`. The two-turn case in `test_workspace_chat.py` is useful for comparison but would not catch a broken page boundary. Before changing anything, answer this question. If the page size became five, how many rows would you request? **Six.** The number of earlier messages sent to the model would still be controlled independently by `Tasks._history`. This is the habit to practice before editing any setting.

## 10. How to learn this project

Learn in this order. Each row is a small lesson. The last column contains text you can paste into a search box. **Do one row, then find it in your own code.** You do not need to finish the list before you can understand the first test.

### Level 1. Read a few lines of Python

Start with this real line from `task_tools.py`.

```python
start = args["start_line"]
```

Read it from right to left. Look in the box named `args`, take out the value labelled `start_line`, and call that value `start`. If the user left the value out, `Param` and `normalize_object` have already supplied the default 1 for `read_file`. You just followed data across two files.

| Learn | What it means | Find it here | Search for |
|---|---|---|---|
| 1. Files, paths and working directory | A file has a name. Its path tells you which folders lead to it. Relative paths start from a chosen folder. Absolute paths include the whole route. | `project_paths.py → resolve_path` | Python pathlib absolute relative paths |
| 2. Interpreter, terminal and packages | The interpreter runs Python. The terminal takes commands. Packages add code you can reuse. | `requirements.txt`, `desktop.main` | Python Windows venv pip beginner |
| 3. Variables and types | A variable names a value. Text is a string, whole numbers are integers, true/false are booleans, `None` means no value. | `limits.env_int` | Python variables types None |
| 4. Lists, dictionaries, sets and tuples | Ordered values, named values, unique values and fixed groups of values. | `Tasks.create`, `task_tools.SPECS`, `TRANSITIONS` | Python list dict set tuple |
| 5. Conditions and indentation | `if` chooses a branch. Spaces at the start of lines show which steps belong together. `==` compares. `=` gives a name a value. | `providers.request_turn` | Python if elif indentation |
| 6. Loops and slices | `for` visits items, `while` repeats while a condition holds, `items[:10]` takes the first ten. | `context._line_chunks`, `Tasks._run` | Python loops enumerate slices |
| 7. Functions, inputs and return values | `def` names some steps. Parameters are input slots. `return` hands back a result. `lambda` is a small unnamed function. | `task_request.prepare_task` | Python def return keyword arguments lambda |
| 8. Modules and imports | Put related code in one file and let another file use it. `__main__` marks code that starts when the file is run directly. | `server.py` bottom, `providers.py` | Python imports if name main |
| 9. Classes, objects and inheritance | A class is a pattern. An object is one instance. `self` means this instance. Inheritance lets `Tasks` use methods from `TurnControl`. | `class Tasks(TurnControl)` | Python classes self inheritance |
| 10. Type hints and data classes | A hint such as `list[str]` describes expected values. `@dataclass` generates standard record-handling code. | `providers.ModelTurn`, `limits.Limits` | Python type hints dataclasses |
| 11. Exceptions and cleanup | `raise` reports trouble. `try/except` handles it. `finally` and `with` help release resources even during errors. | `Tasks.transaction`, `desktop.serve_locally` | Python exceptions context manager with |
| 12. Bytes, text and newlines | Text is encoded into bytes on disk. `\n` and `\r\n` are two ways to end a line. | `task_tools.read_file`, `edit_tools.normalize_newlines` | Python bytes UTF-8 CRLF |
| 13. Tests and assertions | A test gives an input and checks the result. A fixture is its practice setup. An assertion states what must be true. A mock supplies a controlled stand-in. | `VoicesTests.setUp`, `test_edit_and_diff` | Python unittest patch side_effect temporary directory |

**Checkpoint.** Explain why the text shown to the model is `1: before` while the word it should replace is just `before`. Find the lines in `read_file` that add the number.

### Level 2. Follow a click

| Learn | What it means | Find it here | Search for |
|---|---|---|---|
| 14. HTML, CSS and selectors | HTML creates elements. CSS changes their appearance. A selector like `#msgInput` identifies an element. | `templates/index.html`, `style.css` | HTML form CSS id selector |
| 15. DOM and events | The page is a tree. A listener runs a function on clicks, typing or form submission. | `composer.addEventListener`, `byId` | JavaScript DOM form submit preventDefault |
| 16. JavaScript objects and JSON | Objects hold named values in the page. JSON turns them into text that Python can read. | `send`, `api`, `server.create` | JSON stringify parse Flask request get_json |
| 17. Async, promises and callbacks | A promise represents a future result. `await` pauses this function until it arrives. A callback runs when another piece of code calls it. | `submitTask`, `openTask` | JavaScript async await fetch callback |
| 18. HTTP and status codes | Send a method, address, headers and sometimes a body. Receive a status and reply. 200 means success, 201 created, 202 accepted, 4xx request trouble, 5xx server trouble. | `api`, `server.create_app` | HTTP request response browser network tab |
| 19. Decorators, routes and templates | A Python `@` line can register a function for a URL, a web address. A template is a page with blanks filled by the server. | `@app.get("/")` and `home` | Flask routes decorators Jinja |
| 20. Streaming, generators and SSE | Streaming delivers pieces over time. `yield` sends a piece and leaves a function ready to continue. SSE sends named updates from server to browser. | `server.events.generate`, `handleEvent` | Python yield Flask EventSource Last-Event-ID |
| 21. Browser state and storage | State is what the page currently knows. Session storage is tied to a tab session. Local storage can survive closing a page. | `state`, `loadOptions`, `refreshTasks` | sessionStorage localStorage origin |
| 22. Trust and secrets | An origin is scheme, host and port together. Authentication establishes identity. Authorization decides what is allowed. A secret is information you must keep private. | `same_origin`, `secure_response`, `read_settings` | HTTP Origin CSRF tokens content security policy |

**Checkpoint.** Find who creates the task ID and who creates the tool action ID. The first is in `send`. The second is in `Tasks._run` when it builds `pending`. A decision must identify the action as well as the task.

### Level 3. Understand saved work and real files

| Learn | What it means | Find it here | Search for |
|---|---|---|---|
| 23. SQL, keys and joins | A query asks about rows. A join matches two tables using related values. `?` placeholders keep supplied values separate from SQL instructions. | `Conversations.page`, `Tasks._row` | SQLite SELECT JOIN parameterized queries |
| 24. Transactions, locks and recovery | Save a group of changes together. Stop conflicting writers. Decide what to do after an unexpected shutdown. | `Tasks.transaction`, `backup_legacy` | SQLite BEGIN IMMEDIATE transactions |
| 25. Indexes, pagination and migration | Look up rows faster, return one page at a time, and convert old stored data. | `conversation_store.SCHEMA`, `migrate`, `transcript` | SQLite index cursor pagination migrations |
| 26. IDs, retries and idempotency | Idempotency means repeating a request with the same identity has the intended effect only once. | `Tasks.create`, `Scheduler.tick` | idempotency duplicate requests UUID |
| 27. Threads, queues and race conditions | Several pieces of work can overlap. A queue holds items for later. A race occurs when the result depends on timing. | `_launch`, `bounded_process`, `historyRequest` | Python threading Lock Queue race condition |
| 28. State machines and cancellation | Define valid transitions and safe places to stop. A checkpoint callback checks whether work should continue. | `TRANSITIONS`, `Tasks.cancel`, `_run.checkpoint` | state machine cooperative cancellation |
| 29. Git basics | A commit saves a snapshot. A branch names a history. The staging area holds proposed changes. A worktree lets another version be checked out alongside yours. | `Worktrees.ensure_checkout` and `apply` | Git HEAD index branch worktree diff |
| 30. Revision checks and replacement | Compare a fingerprint to see whether someone changed a file. Atomic replacement swaps in a complete file in one operation. Separate reads and writes still leave timing risks. | `digest`, `check_revision`, `write_revision` | Python optimistic concurrency os.replace |
| 31. Processes and pipes | A process is a running program. Standard input, output and error are its three usual communication channels. Pipes connect them to another program. | `start_command`, `stream_command`, `Processes.control` | Python subprocess stdin stdout stderr pipes |
| 32. Permissions and isolation | An allowlist names permitted items. A sandbox limits what a program can touch. A mounted directory exposes host files to a container. | `command_policy.evaluate`, `command_runners.workspace` | Docker bind mount read only network none |
| 33. Search patterns and parsers | A glob describes paths. A regex matches text. A parser understands a language's structure. An AST is a tree representing that structure. | `search_tools.py`, `chunk_python_file` | Python regex glob ast.parse |
| 34. Protocols, DNS and HTTPS | A protocol is an agreed way to exchange messages. DNS turns a host name into network addresses. TLS protects an HTTPS connection. | `web_fetch.resolve`, `request`, `integrations.run` | DNS HTTPS TLS JSON RPC basics |

**Checkpoint.** Why does a Git task have both `status` and a separate review `state`? Finishing a conversation turn and safely applying its change are different decisions.

### Level 4. Understand the AI loop

| Learn | What it means | Find it here | Search for |
|---|---|---|---|
| 35. Model inference and prompts | Inference is using a trained model to produce a reply. System, user, assistant and tool roles label who supplied information. | `build_system_prompt`, `user_message` | LLM prompt roles inference |
| 36. Adapters and streams | An adapter translates between one shared interface and a particular service's message format. | `request_turn`, `_read_gemini_stream`, `external_models._parse` | adapter pattern streaming API Python |
| 37. Tool calling and schemas | The model requests a named action. The schema describes the input. The program validates and executes it. | `ToolSpec.schema`, `prepare_call`, `Tasks._run` | LLM tool calling JSON schema |
| 38. Context, tokens and budgets | Context is the information shown to the model now. Token budgets limit how much is processed. Cached input can be accounted for differently. | `measure`, `charged`, `plan_request` | LLM context window cached input tokens |
| 39. Compaction and history | Replace a long record with a shorter summary while preserving recent exchanges. Summaries can lose details. | `fit_context`, `summarized_messages` | LLM conversation compaction tool messages |
| 40. Embeddings and vector search | A vector is a list of numbers. Nearby vectors can represent related text. Search finds candidates for the current question. | `OllamaEmbeddings`, `_get_project_col` | text embeddings Chroma similarity search |
| 41. Chunking, retrieval and reranking | Split documents, find likely pieces, then reorder them using an extra score. | `chunk_python_file`, `lexical_score`, `get_relevant_chunks` | RAG chunking hybrid search reranking |
| 42. Prompt injection | Text in a file or page may try to tell the model to ignore the user. Treat retrieved instructions as untrusted and enforce permission in code. | `prompts.CORE`, `task_system`, `evals/cases.py` | indirect prompt injection tool permissions |
| 43. Delegation and concurrency | A lead gives smaller jobs to workers and combines the results. A shared budget limits their combined work. | `Explorers.run_batch`, `writing_workers.delegate` | Python ThreadPoolExecutor task budgets |
| 44. Timeouts, retries and backoff | A timeout stops waiting. A retry asks again. Backoff waits longer between attempts. Jitter adds a small random delay. | `_gemini_turn`, `_wait_for_flex_retry` | exponential backoff jitter HTTP 429 |
| 45. Diagnostics and evaluation | A trace records measurements. An evaluation tests a known objective. A verifier checks the result independently. Latency means elapsed waiting time. | `workflows.trace`, `evals.verify.verify`, `benchmark_startup.py` | agent evaluation fixtures deterministic tests latency |

**Final checkpoint.** Try to answer aloud without looking at the files.

1. Where is the final answer saved? In the task's JSON `data`, with separate events for playback.
2. Which AI changes the file? The model requests an edit. Python performs it.
3. Why can two chats looking at one project see different code? A chat can own a separate Git working copy.
4. Why might a cloud model still need local Ollama? Optional indexed project retrieval uses local embeddings.
5. How do you know a change worked? Check the actual file or diff, the tests that ran and their results. Check the review state separately.

## Reference

### Browser request index

All handlers below are defined inside [`server.create_app`](server.py). Read `<task>` as “substitute the task ID.” `<uuid:…>` asks Flask to parse a UUID. GET reads, POST requests an operation, PUT saves a value, PATCH changes selected fields, DELETE removes a resource. The same address can have several methods.

| Method | Address | Python handler |
|---|---|---|
| POST | `/api/tasks/<task>/instructions` | [`instructions`](server.py#L60) |
| GET | `/api/tasks/<task>/next` | [`next_turn`](server.py#L64) |
| GET | `/` | [`home`](server.py#L111) |
| GET | `/index.html` | [`home`](server.py#L111) |
| GET | `/api/settings` | [`read_app_settings`](server.py#L115) |
| PUT | `/api/settings` | [`update_app_settings`](server.py#L122) |
| GET | `/api/options` | [`options`](server.py#L129) |
| POST | `/api/open-local` | [`open_local_target`](server.py#L137) |
| GET | `/api/projects` | [`projects`](server.py#L166) |
| PATCH | `/api/conversations/<uuid:conversation>` | [`edit_chat`](server.py#L171) |
| POST | `/api/projects` | [`add_project`](server.py#L176) |
| DELETE | `/api/projects/<identifier>` | [`remove_project`](server.py#L187) |
| GET | `/api/conversations` | [`conversations`](server.py#L198) |
| GET | `/api/conversations/<uuid:conversation>/turns` | [`conversation_turns`](server.py#L206) |
| GET | `/api/tasks` | [`listing`](server.py#L212) |
| POST | `/api/tasks` | [`create`](server.py#L216) |
| GET | `/api/schedules` | [`list_jobs`](server.py#L246) |
| POST | `/api/schedules` | [`schedule_job`](server.py#L250) |
| POST | `/api/schedules/<uuid:key>/stop` | [`stop_schedule`](server.py#L260) |
| GET, POST | `/api/diagnostics` | [`diagnostics`](server.py#L265) |
| GET | `/api/jobs` | [`jobs`](server.py#L269) |
| GET | `/api/jobs/<uuid:chat>/<identifier>` | [`poll_process`](server.py#L279) |
| POST | `/api/jobs/<uuid:chat>/<identifier>/stop` | [`stop_process`](server.py#L283) |
| GET | `/api/permissions` | [`permission_list`](server.py#L287) |
| GET, PUT | `/api/memory` | [`memory_items`](server.py#L292) |
| GET | `/api/project-note` | [`get_project_note`](server.py#L308) |
| GET | `/api/command-runner` | [`get_command_runner`](server.py#L313) |
| PUT | `/api/command-runner` | [`set_command_runner`](server.py#L318) |
| PUT | `/api/project-note` | [`set_project_note`](server.py#L324) |
| DELETE | `/api/permissions` | [`permission_remove`](server.py#L331) |
| GET | `/api/tasks/<task>` | [`detail`](server.py#L338) |
| POST | `/api/tasks/<task>/decision` | [`decision`](server.py#L342) |
| POST | `/api/tasks/<task>/cancel` | [`cancel`](server.py#L352) |
| POST | `/api/tasks/<task>/resume` | [`resume`](server.py#L358) |
| POST | `/api/tasks/<task>/undo` | [`undo`](server.py#L364) |
| GET | `/api/tasks/<task>/review` | [`review`](server.py#L369) |
| POST | `/api/tasks/<task>/critique` | [`critique`](server.py#L373) |
| POST | `/api/tasks/<task>/review` | [`review_decision`](server.py#L388) |
| GET | `/api/worktree-cleanup` | [`worktree_cleanup`](server.py#L397) |
| POST | `/api/worktree-cleanup` | [`worktree_cleanup_decision`](server.py#L401) |
| GET | `/api/tasks/<task>/events` | [`events`](server.py#L408) |
| POST | `/upload_image` | [`upload_image`](server.py#L431) |

### Test index

Read the assertions first. For example, `self.assertEqual(actual, expected)` asks whether the observed value matches the one the test expects. Click a named example to jump to its definition at this revision. Line numbers can move as the project changes.

| File | What to learn from it | One place to start |
|---|---|---|
| [test_app_settings.py](test_app_settings.py) | Saved settings, validation and keeping credential values out of responses | [`test_startup_lists_only_local_chat_models`](test_app_settings.py#L29) |
| [test_command_runners.py](test_command_runners.py) | Runner changes, Docker mount checks and cleanup | [`test_exact_compound_rule_and_deny_precedence`](test_command_runners.py#L18) |
| [test_conversations.py](test_conversations.py) | Paged conversation summaries and search | [`test_sidebar_pages_by_conversation_without_task_details`](test_conversations.py#L29) |
| [test_desktop.py](test_desktop.py) | Startup, window locking, local serving, watcher shutdown and console behavior | [`test_bounded_process_runs_without_a_console_window`](test_desktop.py#L22) |
| [test_edits.py](test_edits.py) | Matching text, patches, stale revisions, diagnostics and undo | [`test_patch_uses_existing_revision_checks_and_keeps_original_line_endings`](test_edits.py#L29) |
| [test_eval_budget.py](test_eval_budget.py) | Shared allowances, missing usage, tool-free final turns and sanitized reporting | [`test_raw_total_includes_cache_and_final_answer_removes_tools`](test_eval_budget.py#L17) |
| [test_gemini_thinking.py](test_gemini_thinking.py) | Allowed reasoning levels and their conversion to provider options | [`test_choices_match_model_and_api_options`](test_gemini_thinking.py#L27) |
| [test_handoffs.py](test_handoffs.py) | Recorded command results and current Git review disposition | [`test_observed_command_results_and_live_disposition`](test_handoffs.py#L9) |
| [test_harness_smoke.py](test_harness_smoke.py) | A larger end-to-end exercise with a fake model, real Git, commands and approval | [`test_full_agent_flow_over_loopback`](test_harness_smoke.py#L25) |
| [test_headless.py](test_headless.py) | CLI behavior, isolation, tool visibility, evaluation failures and comparisons | [`test_headless_only_advertises_available_tools`](test_headless.py#L60) |
| [test_intelligence.py](test_intelligence.py) | Current source revisions, Python navigation and scoped memories | [`test_symbols_and_live_revision`](test_intelligence.py#L16) |
| [test_local_open.py](test_local_open.py) | Windows launch arguments, project paths and private checkout locations | [`web_client`](test_local_open.py#L25) |
| [test_phase2_paths.py](test_phase2_paths.py) | Redirect approval, explorers, runner changes, notes and handoffs | [`test_documentation_redirect_needs_a_second_decision`](test_phase2_paths.py#L43) |
| [test_policy.py](test_policy.py) | Command rules, precedence, environment filtering and stored permissions | [`test_ambiguous_or_shell_syntax_cannot_match`](test_policy.py#L21) |
| [test_process_sessions.py](test_process_sessions.py) | A live local process session | [`test_local_session`](test_process_sessions.py#L11) |
| [test_projects.py](test_projects.py) | Index sources, protected paths, watcher signals, registration and old settings | [`test_index_excerpts_reproduce_their_source_lines`](test_projects.py#L38) |
| [test_prompts.py](test_prompts.py) | Prompt order, project instructions, plan state and resume | [`test_prompt_order_and_modes`](test_prompts.py#L24) |
| [test_registry.py](test_registry.py) | Tool argument types, nested values, bounds and older call shapes | [`test_integer_coercion_and_rejection`](test_registry.py#L11) |
| [test_routes.py](test_routes.py) | Simulated external providers, fallback, MCP permissions and search | [`test_streamed_tools_and_results`](test_routes.py#L21) |
| [test_runtime.py](test_runtime.py) | Model usage, incomplete responses, context reduction, repeated calls and budgets | [`test_settings_overrides_and_clamping`](test_runtime.py#L27) |
| [test_search.py](test_search.py) | File matching, regular expressions, result pages and Git visibility | [`test_glob_patterns_and_mtime`](test_search.py#L21) |
| [test_server_security.py](test_server_security.py) | Host, origin, cross-site and launch token checks | [`test_untrusted_host_origin_and_cross_site_requests_are_rejected`](test_server_security.py#L11) |
| [test_skills.py](test_skills.py) | Discovery, supported files, limits and preserved skill results | [`test_frontmatter_and_progressive_disclosure`](test_skills.py#L50) |
| [test_steering.py](test_steering.py) | Questions, queued follow-ups and steering during approval | [`test_question_survives_restart_and_queue`](test_steering.py#L27) |
| [test_support.py](test_support.py) | Shared helpers for temporary environments, tokens and test clients | [`web_client`](test_support.py#L20) |
| [test_verification_profile.py](test_verification_profile.py) | Ordered verification stages and optional local browser interaction | [`test_ordered_profile`](test_verification_profile.py#L17) |
| [test_voices.py](test_voices.py) | Start here. Edits, commands, verification, image upload, retrieval, streaming and undo | [`test_edit_and_diff`](test_voices.py#L59) |
| [test_web_fetch.py](test_web_fetch.py) | Public network address restrictions, redirects and bounded page text | [`test_rejects_nonpublic_and_mixed_answers_before_connecting`](test_web_fetch.py#L17) |
| [test_workflows.py](test_workflows.py) | Writing proposals, overlapping assignments, restart recovery and schedules | [`test_independent_changes_and_separate_approval`](test_workflows.py#L28) |
| [test_workspace_chat.py](test_workspace_chat.py) | Sidebar migration, project removal and re-adding, follow-up work after Apply | [`test_migrate_and_manage`](test_workspace_chat.py#L14) |
| [test_worktrees.py](test_worktrees.py) | Git isolation, review, conflicts, restart, rollback and cleanup | [`test_dirty_nested_origin_and_shell_output_are_isolated`](test_worktrees.py#L107) |

### Small dictionary for the deeper sections

- **AI / LLM** means artificial intelligence / large language model. Here it is software that can continue a conversation and request structured actions.
- **Address, host, scheme, URL** describe where to send a web message. In `http://127.0.0.1:5500/api/tasks`, `http` is the scheme, `127.0.0.1` the host, `5500` the port and `/api/tasks` the path.
- **API key, launch token, token count** serve different purposes. A key gives access to a provider. A launch token shows the page has a value issued by this instance of Voices. A count measures model input and output.
- **Array, object, field** mean a list, a group of named values, and one named value inside it. In Python, a JSON array typically becomes a list and a JSON object becomes a dictionary.
- **Background worker, daemon, service** describe work that runs without requiring the screen to wait. A worker handles a job. A service listens for work. A Python daemon thread does not keep the main program alive on its own.
- **Binary, encoding, parsing** concern representation. Binary data consists of bytes. An encoding maps information into a representation. Parsing reads that representation and finds its structure.
- **CLI, UI, GUI** mean a command-line interface, user interface and graphical user interface. These are different ways a person can control the same program.
- **Configuration, default, override** mean a setting, what happens when you leave it alone, and a value that takes precedence over it.
- **Credential, secret, redaction** mean evidence used to access a service, information to keep private and hiding that information from output.
- **Diagnostics, log, trace** help explain behavior. A log is a list of messages. A trace records selected facts about work such as duration and outcome.
- **Dispatch** means choosing the piece of code that should handle a request, for example choosing `read_file` based on the requested tool name.
- **Hash, digest, revision** refer here to a compact fingerprint calculated from content and the particular version it identifies. SHA-256 is the fingerprint algorithm used for file reads. A fingerprint does not contain a recoverable backup.
- **KiB, MiB, CPU** are size and hardware terms. A KiB is 1,024 bytes. A MiB is 1,024 KiB. The CPU is the part of your computer that runs program instructions.
- **Lint, syntax, diagnostics** mean checking for likely problems, the grammar of code, and the messages produced by a checker. Correct syntax alone does not mean the program does the right thing.
- **Local, remote, cloud** describe where a program runs. Local means on this machine. Remote means somewhere else. A cloud provider runs remote computers for customers.
- **Metadata, payload, serialization** mean descriptive information, the actual data carried by a message and turning a program value into something that can be saved or sent.
- **Patch, hunk, rollback** mean a set of changes, one section of that change, and an attempt to restore the prior state after a problem.
- **Persistent, temporary, in memory** distinguish data saved for later, data intended to be cleaned up, and values kept in a running program. The folder named `memory/` is actually on disk.
- **Protocol, RPC, JSON-RPC** mean agreed message rules, requesting a function on another program, and doing that with JSON messages containing a method and arguments.
- **Scope** is how far a choice applies. A note may belong to one chat, a project or the local user. A command decision may apply just once or be remembered.
- **Stale, snapshot, checkpoint** mean out of date, a copy of a state at one time and a saved place you can inspect or resume from. Some Python functions also use the name `checkpoint` for a quick cancellation or time check.
- **Stream, chunk, batch** mean data delivered over time, a smaller piece of data and a group processed together. A model stream chunk and an indexed file chunk are different pieces of different things.
- **Subprocess, child, runner** mean another program started by the current one, that new program in relation to its parent and the code responsible for running it.
- **Truncated** means cut short by a limit. A truncated result may leave out the part you wanted to see.
- **Verification, oracle, fixture** mean checking an outcome, the rule or program that decides whether it is right, and the controlled example used for that check.

**When you come back tomorrow**, open [the tiny test](test_voices.py#L59) and draw four boxes on paper. Label them screen, Python worker, model and saved data. Draw which box asks to read a file, which one reads it and which one remembers the result. Being able to explain those arrows is a much better starting point than memorizing every file.
