# Voices

Voices is a local web app for chat and coding tasks. It uses Ollama on your computer by default. You can also select Gemini for model responses.

Voices runs project tools and stores tasks on your computer. When you select Gemini, it sends your prompt, recent history for that project and provider, the selected voice, any enabled project context, and tool results used by that task to Google.

## Set up

Use Python 3.12, Git, and Ollama. Start Ollama, then pull a chat model.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull llama3.1:8b
ollama pull nomic-embed-text
.\.venv\Scripts\python.exe server.py
```

Open http://127.0.0.1:5500. If the Windows Python launcher is unavailable, use the full path to Python 3.12 instead of the first command.

Use a model that supports tools for project work. The embedding model is required for project search. Install `minicpm-v` with Ollama if you want to send images. Image analysis uses Ollama.

To enable Gemini, add the settings in `.env.example` to your local `.env`. Use a Gemini API key and a list of Gemini model IDs available to your API project. Restart Voices. Keep the key out of Git.

## Add a project

Add an entry in `goals.json` with the folder path and an optional profile under `knowledge`. For example:

```json
{
  "my_project": {
    "keywords": ["my project"],
    "folders": ["C:/Code/my-project"],
    "profile": ""
  }
}
```

Click **Refresh options** in Voices to see the folder. Use **General chat** for a conversation without project tools. Add a Markdown file named `p_<voice>.md` under `profiles` to add an option to the **Voice** menu.

## Run a task

1. Select a project, provider, and model. Choose **Read only** for project inspection. Choose **Edit files** to modify files and request approval for commands or deletions.
2. Enter a request. Open the task activity to see tool calls, command output, and file diffs.
3. Review requests to delete a file or run a shell command. **Approve once** authorizes the specific action. Shell commands run with your account permissions and start in the selected project. On Windows, Voices uses a Job Object to stop the command and its children.
4. Use **Stop** to cancel and **Continue** to resume a cancelled or interrupted task. If Voices cannot tell whether a previous tool ran, the task records that uncertainty and asks the model to inspect the current state.
5. Use **Undo file changes** on a finished task to restore files recorded by its file tools. Voices checks each file for later changes before restoring any file. Changes made by shell commands and file edits recorded before this feature require manual review.

The sidebar groups saved tasks by conversation. Opening Voices again lets you reopen those tasks. **New chat** starts a separate conversation. The local task database is `memory/tasks.sqlite3`. The project index is under `memory/chroma`.

For a supported Gemini model, turn on **Flex (50% off)** next to the model picker to use Google's discounted inference tier. The browser tab remembers the toggle, and each new task uses the setting at send time. You can change it between turns in the same conversation. Voices allows up to 15 minutes per Flex attempt and retries HTTP 429 and 503 up to four times on Flex. Time spent on Flex requests and retry waits is excluded from the task's normal execution budget.

You can change task limits with `VOICES_MAX_SECONDS`, `VOICES_MAX_ROUNDS`, `VOICES_MAX_OUTPUT_TOKENS`, `VOICES_MAX_TOOL_CHARS`, and `VOICES_MAX_CONTEXT_CHARS` in `.env`. Time spent waiting for approval does not count toward the execution limit. Continue after cancellation or interruption starts a fresh timer. Voices drops older chat exchanges first when it reaches the context budget and keeps the current tool conversation intact.

## Check changes

```powershell
.\.venv\Scripts\python.exe -m unittest -v test_voices
node --check templates/scripts.js
```

The automated tests use mocked model responses and do not consume Gemini credits.
