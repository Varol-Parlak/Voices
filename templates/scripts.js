"use strict";

const byId = id => document.getElementById(id);
const composer = byId("composer");
const chat = byId("chatInner");
const provider = byId("provider");
const model = byId("model");
const project = byId("project");
const status = byId("status");
const error = byId("error");
const imageUpload = byId("imageUpload");
const terminal = new Set(["completed", "failed", "cancelled", "interrupted"]);
const statusLabel = {waiting: "Waiting for approval"};
const pendingSubmission = "voices-pending-submission";
let conversation = sessionStorage.getItem("voices-conversation") || crypto.randomUUID();
let taskId = null;
let source = null;
let answer = null;
let approval = null;
let commandOutput = null;
let options = null;
let busy = false;

async function api(path, data) {
  const response = await fetch(path, data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(data),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const failure = new Error(payload.error || `Request failed (${response.status}).`);
    failure.status = response.status;
    throw failure;
  }
  return payload;
}

function updateModels() {
  const previous = model.value;
  model.replaceChildren();
  for (const name of options?.models[provider.value] || []) {
    model.add(new Option(name, name));
  }
  if ([...model.options].some(option => option.value === previous)) model.value = previous;
  byId("providerNote").textContent = provider.value === "gemini"
    ? options?.gemini_configured
      ? "Gemini receives the prompt, relevant chat history, enabled project context, and tool results."
      : "Set GEMINI_API_KEY and VOICES_GEMINI_MODELS on the server, then refresh options."
    : "Ollama processes this task on your computer.";
}

async function loadOptions() {
  options = await api("/api/options");
  const previousProject = project.value;
  const voice = byId("voice");
  const previousVoice = voice.value;
  project.replaceChildren(new Option("General chat", ""));
  for (const [path, goal] of Object.entries(options.projects)) {
    project.add(new Option(`${goal.replaceAll("_", " ")} · ${path}`, path));
  }
  if (Object.hasOwn(options.projects, previousProject)) project.value = previousProject;
  voice.replaceChildren(new Option("Default", ""));
  for (const name of options.voices) voice.add(new Option(name, name));
  if (options.voices.includes(previousVoice)) voice.value = previousVoice;
  updateModels();
}

function addMessage(text, kind = "ai", tag = "div") {
  const node = document.createElement(tag);
  node.className = `msg msg-${kind} task-message`;
  node.textContent = text;
  chat.append(node);
  scroll();
  return node;
}

function scroll() {
  const area = byId("chatArea");
  area.scrollTop = area.scrollHeight;
}

function details(title, text, open = false) {
  const node = document.createElement("details");
  node.className = "task-detail";
  node.open = open;
  const summary = document.createElement("summary");
  summary.textContent = title;
  const pre = document.createElement("pre");
  pre.textContent = text;
  node.append(summary, pre);
  chat.append(node);
  scroll();
  return [node, pre];
}

function updateStatus(value) {
  status.textContent = statusLabel[value] || value;
  byId("stopTask").hidden = !["queued", "running", "waiting"].includes(value);
  byId("continueTask").hidden = !["cancelled", "interrupted"].includes(value);
  byId("undoTask").hidden = true;
}

function updateUndoControls(task) {
  byId("undoTask").hidden = !task.undo_available;
  if (task.undo_started) byId("continueTask").hidden = true;
}

function showApproval(action, id) {
  approval?.remove();
  const call = action.call;
  const [node] = details(
    `Approve ${call.name.replaceAll("_", " ")}?`,
    `${action.directory}\n${JSON.stringify(call.args || call.arguments, null, 2)}`, true,
  );
  if (call.name === "run_command") {
    const caution = document.createElement("p");
    caution.textContent = "The working directory sets the starting location. This command runs with your account permissions.";
    node.append(caution);
  }
  for (const approved of [true, false]) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "new-chat-btn";
    button.textContent = approved ? "Approve once" : "Reject";
    button.addEventListener("click", () => run(() =>
      api(`/api/tasks/${id}/decision`, {action: action.id, approved})));
    node.append(button);
  }
  approval = node;
}

function handleEvent(event, id) {
  const {kind, data} = JSON.parse(event.data);
  switch (kind) {
    case "turn":
      answer = null;
      break;
    case "text":
      answer ||= addMessage("");
      answer.append(document.createTextNode(data.text));
      break;
    case "status":
      updateStatus(data.status);
      if (data.status !== "waiting") {
        approval?.remove();
        approval = null;
      }
      if (terminal.has(data.status)) {
        run(async () => {
          const task = await api(`/api/tasks/${id}`);
          if (taskId === id) updateUndoControls(task);
          await refreshTasks();
        });
      }
      break;
    case "approval":
      showApproval(data, id);
      break;
    case "tool_started":
      commandOutput = null;
      details(data.call.name, JSON.stringify(data.call.args || data.call.arguments, null, 2));
      break;
    case "tool_result":
      details(
        data.exit_code === undefined ? `${data.name} result` : `${data.name} · exit ${data.exit_code}`,
        data.diff || JSON.stringify(data, null, 2), Boolean(data.diff),
      );
      break;
    case "command_output":
      if (!commandOutput) [, commandOutput] = details("Command output", "", true);
      commandOutput.append(document.createTextNode(`[${data.stream}] ${data.text}`));
      break;
    case "error":
    case "notice":
      addMessage(data.message);
      break;
    case "summary":
      if (data.changed.length) details("Files changed by this task", data.changed.join("\n"));
      break;
    case "undo":
      addMessage(`Undid changes to ${data.path}.`);
      break;
  }
  scroll();
}

async function openTask(id) {
  source?.close();
  source = null;
  taskId = id;
  const task = await api(`/api/tasks/${id}`);
  if (taskId !== id) return;
  conversation = task.conversation;
  sessionStorage.setItem("voices-conversation", conversation);
  sessionStorage.setItem("voices-task", id);
  if (options) {
    provider.value = task.provider;
    updateModels();
    if ([...model.options].some(option => option.value === task.model)) model.value = task.model;
    if (!task.project || Object.hasOwn(options.projects, task.project)) project.value = task.project;
    byId("permission").value = task.mode;
  }
  chat.replaceChildren();
  answer = approval = commandOutput = null;
  addMessage(task.prompt, "user");
  updateStatus(task.status);
  updateUndoControls(task);
  const feed = new EventSource(`/api/tasks/${id}/events`);
  source = feed;
  feed.onmessage = event => { if (source === feed) handleEvent(event, id); };
  feed.addEventListener("end", () => feed.close());
  feed.onerror = () => {
    if (source === feed && !terminal.has(task.status)) status.textContent = "Reconnecting…";
  };
}

async function refreshTasks() {
  const tasks = await api("/api/tasks");
  const container = byId("savedTasks");
  container.replaceChildren();
  const groups = new Map();
  for (const task of tasks) {
    if (!groups.has(task.conversation)) groups.set(task.conversation, []);
    groups.get(task.conversation).push(task);
  }
  for (const tasksInChat of groups.values()) {
    const group = document.createElement("details");
    group.open = tasksInChat[0].conversation === conversation;
    const label = document.createElement("summary");
    label.textContent = tasksInChat.at(-1).prompt.slice(0, 64);
    group.append(label);
    for (const task of tasksInChat) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "new-chat-btn";
      button.textContent = `${task.prompt.slice(0, 48)} · ${statusLabel[task.status] || task.status}`;
      button.addEventListener("click", () => run(() => openTask(task.id)));
      group.append(button);
    }
    container.append(group);
  }
}

async function run(fn) {
  error.textContent = "";
  try {
    await fn();
  } catch (failure) {
    error.textContent = failure.message;
  }
}

async function submitTask(payload) {
  sessionStorage.setItem(pendingSubmission, JSON.stringify(payload));
  let task;
  try {
    task = await api("/api/tasks", payload);
  } catch (failure) {
    if (failure.status >= 400 && failure.status < 500) {
      sessionStorage.removeItem(pendingSubmission);
    }
    throw failure;
  }
  sessionStorage.setItem("voices-task", task.id);
  sessionStorage.removeItem(pendingSubmission);
  await openTask(task.id);
  await refreshTasks();
}

async function send() {
  const prompt = byId("msgInput").value.trim();
  const file = imageUpload.files[0];
  if (busy || (!prompt && !file)) return;
  busy = true;
  byId("sendBtn").disabled = true;
  try {
    if (file) {
      const body = new FormData();
      body.append("prompt", prompt);
      body.append("file", file);
      const response = await fetch("/upload_image", {method: "POST", body});
      if (!response.ok) throw new Error("Image upload failed.");
      addMessage(prompt || "Describe this image.", "user");
      const result = addMessage("");
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        result.append(document.createTextNode(value));
        scroll();
      }
      imageUpload.value = "";
    } else {
      const pending = sessionStorage.getItem(pendingSubmission);
      await submitTask(pending ? JSON.parse(pending) : {
        id: crypto.randomUUID(), conversation, prompt, provider: provider.value, model: model.value,
        project: project.value, mode: byId("permission").value, voice: byId("voice").value,
        use_context: byId("useContext").checked,
      });
    }
    byId("msgInput").value = "";
  } finally {
    busy = false;
    byId("sendBtn").disabled = false;
  }
}

composer.addEventListener("submit", event => {
  event.preventDefault();
  run(send);
});
byId("msgInput").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    composer.requestSubmit();
  }
});
provider.addEventListener("change", updateModels);
byId("refreshOptions").addEventListener("click", () => run(loadOptions));
byId("stopTask").addEventListener("click", () => run(() => api(`/api/tasks/${taskId}/cancel`, {})));
byId("continueTask").addEventListener("click", () => run(async () => {
  const id = taskId;
  await api(`/api/tasks/${id}/resume`, {});
  await openTask(id);
}));
byId("undoTask").addEventListener("click", () => run(async () => {
  const id = taskId;
  if (!window.confirm("Undo this task’s file tool changes? Files created by the task will be removed.")) return;
  const button = byId("undoTask");
  button.disabled = true;
  try {
    const result = await api(`/api/tasks/${id}/undo`, {});
    if (taskId !== id) return;
    await openTask(id);
    if (result.error) throw new Error(result.error);
  } finally {
    button.disabled = false;
  }
}));
byId("newChat").addEventListener("click", () => {
  source?.close();
  source = null;
  taskId = null;
  conversation = crypto.randomUUID();
  sessionStorage.setItem("voices-conversation", conversation);
  sessionStorage.removeItem("voices-task");
  chat.replaceChildren();
  updateStatus("");
  run(refreshTasks);
});
run(async () => {
  await Promise.all([loadOptions(), refreshTasks()]);
  const pending = sessionStorage.getItem(pendingSubmission);
  if (pending) {
    await submitTask(JSON.parse(pending));
    return;
  }
  const saved = sessionStorage.getItem("voices-task");
  if (saved) await openTask(saved);
});
