"use strict";

const byId = id => document.getElementById(id);
const appLayout = byId("appLayout");
const composer = byId("composer");
const composerBox = byId("composerBox");
const chat = byId("chatInner");
const chatArea = byId("chatArea");
const msgInput = byId("msgInput");
const sendBtn = byId("sendBtn");
const statusEl = byId("status");
const statusBar = byId("statusBar");
const errorEl = byId("error");
const imageUpload = byId("imageUpload");
const historySearch = byId("historySearch");
const clearSearch = byId("clearSearch");
const addProjectDialog = byId("addProjectDialog");
const reviewDialog = byId("reviewDialog");
const cleanupDialog = byId("cleanupDialog");
let displayedReview = null;
let cleanupSelection = null;

const terminal = new Set(["completed", "failed", "cancelled", "interrupted"]);
const activeStatuses = new Set(["queued", "running", "waiting", "question", "cancelling"]);
const statusLabel = {
  queued: "Queued",
  running: "Thinking",
  waiting: "Waiting for approval",
  question: "Waiting for your answer",
  cancelling: "Stopping",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Stopped",
  interrupted: "Interrupted",
};
const voiceDescriptions = {
  friend: "Casual, direct, technical depth",
  teacher: "Senior mentor, thorough & Socratic",
};
const pendingSubmission = "voices-pending-submission";
const flexPreference = "voices-gemini-flex";

let conversation = crypto.randomUUID();
let taskId = null;
let viewedTask = null;
let source = null;
let answerWrap = null;
let thinkingTrace = null;
let answerRaw = "";
let renderPending = false;
let scrollPending = false;
let approval = null;
let commandOutput = null;
let planWidget = null;
let options = null;
let busy = false;
let currentStatus = "";
let flexWaitMessage = "";
let conversations = null;
let historyRequest = 0;
let searchTimer;
let searchQuery = "";
let attachedFile = null;
let attachmentUrl = null;
let uploadAbort = null;


const persistedUiState = (() => {
  try {
    const raw = document.querySelector('meta[name="voices-ui-state"]')?.content;
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
})();

const state = {
  provider: "ollama",
  model: "",
  flex: typeof persistedUiState.flex === "boolean"
    ? persistedUiState.flex
    : sessionStorage.getItem(flexPreference) === "1",
  exploration: false,
  explorerModel: "",
  explorerProvider: "",
  project: "",
  voice: "",
  mode: "read",
  useContext: true,
};

function createSvg(tag, attrs, children = []) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) {
    el.setAttribute(key, value);
  }
  for (const child of children) el.append(child);
  return el;
}

function checkSvg() {
  const path = createSvg("path", { d: "M20 6 9 17l-5-5" });
  return createSvg("svg", {
    class: "popover-check",
    width: "14",
    height: "14",
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "2.4",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  }, [path]);
}

function chevronSvg() {
  const path = createSvg("path", { d: "m6 9 6 6 6-6" });
  return createSvg("svg", {
    class: "step-chevron",
    width: "14",
    height: "14",
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "2",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  }, [path]);
}

function copyIconSvg() {
  const rect = createSvg("rect", { x: "9", y: "9", width: "13", height: "13", rx: "2" });
  const path = createSvg("path", { d: "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" });
  return createSvg("svg", {
    width: "12",
    height: "12",
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "2",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  }, [rect, path]);
}

const launchToken = document.querySelector('meta[name="voices-token"]').content;

async function api(path, data, method = "POST") {
  const response = await fetch(path, data === undefined ? {} : {
    method,
    headers: { "Content-Type": "application/json", "X-Voices-Token": launchToken },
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

function saveUiState(patch) {
  Object.assign(persistedUiState, patch);
  api("/api/ui-state", patch, "PUT").catch(() => {});
}

function formatName(value) {
  return value.replaceAll("_", " ").replace(/\b\w/g, ch => ch.toUpperCase());
}

function projectName(path) {
  if (!path) return "";
  return path.split(/[\\/]/).filter(Boolean).pop() || path;
}

function relativeTime(ts) {
  if (!ts) return "";
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diff < 60) return "Just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
  const date = new Date(ts * 1000);
  const now = new Date();
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (date >= yesterday) return "Yesterday";
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function isTaskActive() {
  return activeStatuses.has(currentStatus) || Boolean(uploadAbort);
}

function syncSendStopButton() {
  const active = isTaskActive();
  byId("steering").hidden = !active || Boolean(uploadAbort) || currentStatus === "cancelling";
  sendBtn.classList.toggle("is-stop", active);
  if (active) {
    sendBtn.disabled = currentStatus === "cancelling";
    sendBtn.setAttribute("aria-label", "Stop task");
    sendBtn.title = "Stop task";
  } else {
    const hasContent = Boolean(msgInput.value.trim() || attachedFile);
    sendBtn.disabled = busy || !hasContent;
    sendBtn.setAttribute("aria-label", "Send message");
    sendBtn.title = "Send (Enter)";
  }
}

function syncStatusBar() {
  const continueHidden = byId("continueTask").hidden;
  const undoHidden = byId("undoTask").hidden;
  const hasStatus = Boolean(statusEl.textContent);
  statusBar.hidden = !hasStatus && continueHidden && undoHidden && byId("reviewTask").hidden;

  const badge = byId("headerStatusBadge");
  if (!currentStatus || currentStatus === "completed") {
    badge.hidden = true;
    badge.className = "header-status-badge";
  } else {
    badge.hidden = false;
    badge.textContent = statusLabel[currentStatus] || currentStatus;
    badge.className = "header-status-badge";
    if (currentStatus === "waiting") badge.classList.add("is-waiting");
    if (currentStatus === "failed") badge.classList.add("is-failed");
  }
  syncSendStopButton();
}

function updateStatus(value) {
  currentStatus = value || "";
  flexWaitMessage = "";
  statusEl.textContent = statusLabel[value] || value || "";
  byId("continueTask").hidden = !["cancelled", "interrupted"].includes(value);
  byId("undoTask").hidden = true;
  byId("reviewTask").hidden = true;
  syncStatusBar();
}

function updateUndoControls(task) {
  byId("undoTask").hidden = !task.undo_available;
  const worktree = task.review;
  byId("reviewTask").hidden = !worktree || !terminal.has(task.status);
  byId("reviewTask").textContent = worktree?.tip ? "View diff" : "Review worktree";
  if (task.undo_started || ["discarded", "attention"].includes(worktree?.state)) byId("continueTask").hidden = true;
  syncStatusBar();
}

function reasoningLevels() {
  return state.provider === "gemini" ? options?.gemini_thinking_levels?.[state.model] || []
    : options?.capabilities?.[state.provider]?.[state.model]?.levels || [];
}

function selectedThinkingLevel() {
  const choices = reasoningLevels();
  const saved = sessionStorage.getItem(`voices-thinking-${state.model}`);
  return choices.includes(saved) ? saved : "";
}

function renderThinkingPicker() {
  const picker = byId("thinkingPicker");
  picker.hidden = (state.provider !== "gemini" && !reasoningLevels().length) || !state.model;
  if (picker.hidden) return;

  const choices = reasoningLevels();
  const current = selectedThinkingLevel();
  const meter = byId("thinkingMeter");
  const bars = { minimal: 1, low: 1, medium: 2, high: 3 };
  [...meter.children].forEach((bar, index) => bar.classList.toggle("is-filled", index < (bars[current] || 0)));
  byId("thinkingLabel").textContent = `Thinking: ${current ? formatName(current) : "Default"}`;
  const menu = byId("thinkingMenu");
  menu.replaceChildren();
  for (const level of ["", ...choices]) {
    const hint = !level ? (choices.length ? "Use Settings or the model default" : "This model has no adjustable levels") : "";
    menu.append(createPopoverItem(level ? formatName(level) : "Default", hint, level === current, () => {
      sessionStorage.setItem(`voices-thinking-${state.model}`, level);
      renderThinkingPicker();
    }));
  }
}

function syncToolbarLabels() {
  byId("projectLabel").textContent = state.project ? projectName(state.project) : "General chat";
  byId("voiceLabel").textContent = state.voice ? formatName(state.voice) : "Default";
  byId("voicePickerBtn").classList.toggle("is-active", Boolean(state.voice));

  byId("providerLabel").textContent = ({gemini:"Gemini",ollama:"Ollama",openai:"OpenAI",anthropic:"Anthropic",compatible:"Compatible"})[state.provider];
  byId("modelLabel").textContent = state.model || "No model";
  const flexToggle = byId("flexToggle");
  const geminiSelected = state.provider === "gemini" && Boolean(state.model);
  flexToggle.disabled = !geminiSelected;
  flexToggle.setAttribute("aria-pressed", String(geminiSelected && state.flex));
  flexToggle.title = geminiSelected
    ? "Use Gemini Flex for the next request. Responses may take longer."
    : "Select a Gemini model to use Flex.";

  byId("permissionLabel").textContent = state.mode === "edit" ? "Edit files" : "Read only";
  byId("permissionPickerBtn").classList.toggle("is-edit", state.mode === "edit");

  const useContextBtn = byId("useContextBtn");
  useContextBtn.setAttribute("aria-pressed", String(state.useContext));
  useContextBtn.classList.toggle("is-dimmed", !state.project);

  byId("providerNote").textContent = state.provider === "gemini"
    ? options?.gemini_configured
      ? "Gemini receives the prompt, relevant chat history, enabled project context, and tool results."
      : "Set GEMINI_API_KEY and VOICES_GEMINI_MODELS on the server, then refresh options."
    : state.provider === "ollama" ? "Ollama processes this task locally on your computer."
    : "This endpoint receives messages, enabled context, images and tool results. Check the model before sending.";
}

function createPopoverItem(title, subtitle, selected, onClick, disabled = false) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "popover-item";
  btn.setAttribute("role", "menuitemradio");
  btn.setAttribute("aria-checked", String(selected));
  if (selected) btn.classList.add("is-selected");
  btn.disabled = disabled;

  const main = document.createElement("div");
  main.className = "popover-item-main";
  const titleEl = document.createElement("span");
  titleEl.className = "popover-item-title";
  titleEl.textContent = title;
  main.append(titleEl);
  if (subtitle) {
    const subEl = document.createElement("span");
    subEl.className = "popover-item-sub";
    subEl.textContent = subtitle;
    main.append(subEl);
  }
  btn.append(main, checkSvg());
  btn.addEventListener("click", () => {
    onClick();
    closeAllMenus();
  });
  return btn;
}

function switchProject(project) {
  if (!viewedTask) return newChat(project);
  const dialog = byId("switchProject");
  const current = viewedTask;
  dialog.returnValue = "cancel";
  byId("switchTitle").textContent = "New chat · " + (projectName(project) || "General");
  dialog.onclose = () => {
    if (current !== viewedTask || !["prompt","empty"].includes(dialog.returnValue)) return;
    newChat(project);
    setAttachedFile(null);
    msgInput.value = dialog.returnValue === "prompt" ? current.prompt : "";
    autoResizeInput();
    syncSendStopButton();
  };
  dialog.showModal();
}

function renderProjectMenu() {
  const menu = byId("projectMenu");
  menu.replaceChildren();
  const label = document.createElement("div");
  label.className = "popover-section-label";
  label.textContent = "Workspace";
  menu.append(label);

  menu.append(createPopoverItem("General chat", "No project folder tools", !state.project, () => {
    switchProject("");
  }));

  const paths = Object.keys(options?.projects || {});
  if (paths.length) {
    const div = document.createElement("div");
    div.className = "popover-divider";
    menu.append(div);
    for (const path of paths) {
      const item = createPopoverItem(projectName(path), "", state.project === path, () => {
        if (path !== state.project || viewedTask && viewedTask.project !== path) switchProject(path);
      });
      item.title = path;
      menu.append(item);
    }
  }
  if (state.project) {
    if (options.local_open) {
      const project = state.project;
      for (const [title, action] of [["Open in VS Code", "vscode"], ["Open in Explorer", "explorer"],
                                     ["Open Terminal", "terminal"]]) {
        const item = createPopoverItem(title, "", false, () => run(() =>
          api("/api/open-local", { project, action, target: "." })));
        item.setAttribute("role", "menuitem");
        item.removeAttribute("aria-checked");
        menu.append(item);
      }
    }
    const notes = createPopoverItem("Project notes", "", false, () => run(openProjectNote));
    notes.setAttribute("role", "menuitem");
    notes.removeAttribute("aria-checked");
    menu.append(notes);
    const runner = createPopoverItem("Command runner", "", false, () => run(openRunner));
    runner.setAttribute("role", "menuitem");
    runner.removeAttribute("aria-checked");
    menu.append(runner);
    const explorers = createPopoverItem("Delegate work", state.exploration ? "Enabled" : "Off", false,
                                        () => openExplorerSettings());
    explorers.setAttribute("role", "menuitem");
    explorers.removeAttribute("aria-checked");
    menu.append(explorers);
  }

  const add = createPopoverItem("Add project", "Register an existing folder", false, () => {
    byId("addProjectError").textContent = "";
    addProjectDialog.showModal();
    byId("addProjectPath").focus();
  });
  add.setAttribute("role", "menuitem");
  add.removeAttribute("aria-checked");
  menu.append(add);

  const cleanup = createPopoverItem("Clean up task worktrees", "", false, () => {
    cleanupSelection = null;
    byId("cleanupError").textContent = "";
    byId("cleanupPreview").textContent = "";
    byId("cleanupConfirm").hidden = true;
    cleanupDialog.showModal();
  });
  cleanup.setAttribute("role", "menuitem");
  cleanup.removeAttribute("aria-checked");
  menu.append(cleanup);
}

function renderVoiceMenu() {
  const menu = byId("voiceMenu");
  menu.replaceChildren();
  const label = document.createElement("div");
  label.className = "popover-section-label";
  label.textContent = "Persona";
  menu.append(label);

  menu.append(createPopoverItem("Default", "Standard Voices engineering assistant", !state.voice, () => {
    state.voice = "";
    syncAllMenusAndLabels();
  }));

  for (const name of options?.voices || []) {
    menu.append(createPopoverItem(
      formatName(name),
      voiceDescriptions[name] || "Custom voice persona",
      state.voice === name,
      () => {
        state.voice = name;
        syncAllMenusAndLabels();
      },
    ));
  }
}

function renderModelMenu() {
  const container = byId("modelMenuItems");
  container.replaceChildren();
  const catalog = options?.models || {};

  const groups = [
    { key: "ollama", heading: "Ollama · Local" },
    { key: "gemini", heading: "Gemini · Cloud" },
    ...[["openai","OpenAI · Cloud"],["anthropic","Anthropic · Cloud"],["compatible","Compatible · Configured endpoint"]]
      .filter(([key]) => catalog[key]?.length).map(([key,heading]) => ({key,heading})),
  ];

  groups.forEach((group, idx) => {
    const list = catalog[group.key] || [];
    if (idx > 0) {
      const div = document.createElement("div");
      div.className = "popover-divider";
      container.append(div);
    }
    const heading = document.createElement("div");
    heading.className = "popover-section-label";
    heading.textContent = group.heading;
    container.append(heading);

    if (!list.length) {
      const empty = document.createElement("div");
      empty.className = "popover-note";
      empty.style.padding = "4px 9px 6px";
      empty.textContent = group.key === "gemini"
        ? "Not configured (set GEMINI_API_KEY & VOICES_GEMINI_MODELS)"
        : "No local models detected";
      container.append(empty);
      return;
    }

    for (const modelName of list) {
      const selected = state.provider === group.key && state.model === modelName;
      const caps = options?.capabilities?.[group.key]?.[modelName];
      const detail = caps ? [caps.tools ? "Tools" : "Chat only", caps.images ? "Images" : "Text only",
        caps.context + " context", caps.fallback && "Fallback " + caps.fallback].filter(Boolean).join(" · ") : null;
      container.append(createPopoverItem(modelName, detail, selected, () => {
        state.provider = group.key;
        state.model = modelName;
        syncAllMenusAndLabels();
      }));
    }
  });
}

function renderPermissionMenu() {
  const menu = byId("permissionMenu");
  menu.replaceChildren();
  const label = document.createElement("div");
  label.className = "popover-section-label";
  label.textContent = "Tool Permissions";
  menu.append(label);

  menu.append(createPopoverItem(
    "Read only",
    "Inspect files without modifying workspace",
    state.mode === "read",
    () => {
      state.mode = "read";
      syncAllMenusAndLabels();
    },
  ));

  const hasProject = Boolean(state.project);
  menu.append(createPopoverItem(
    "Edit files",
    hasProject ? "Allow file edits & approved commands" : "Select a project first",
    state.mode === "edit",
    () => {
      state.mode = "edit";
      syncAllMenusAndLabels();
    },
    !hasProject,
  ));
}

function syncAllMenusAndLabels() {
  byId("commandRulesBtn").hidden = !state.project;
  syncToolbarLabels();
  renderProjectMenu();
  renderVoiceMenu();
  renderModelMenu();
  renderThinkingPicker();
  renderPermissionMenu();
}

const menuPairs = [
  ["projectPickerBtn", "projectMenu"],
  ["voicePickerBtn", "voiceMenu"],
  ["modelPickerBtn", "modelMenu"],
  ["thinkingPickerBtn", "thinkingMenu"],
  ["permissionPickerBtn", "permissionMenu"],
];

function closeAllMenus() {
  for (const [btnId, menuId] of menuPairs) {
    byId(btnId).setAttribute("aria-expanded", "false");
    byId(menuId).hidden = true;
  }
}

function toggleMenu(btnId, menuId) {
  const menu = byId(menuId);
  const btn = byId(btnId);
  const opening = menu.hidden;
  closeAllMenus();
  if (!opening) return;

  menu.hidden = false;
  btn.setAttribute("aria-expanded", "true");
  menu.style.maxHeight = "";
  const available = btn.getBoundingClientRect().top - 20;
  if (menu.offsetHeight > available) menu.style.maxHeight = `${Math.max(80, available)}px`;
  menu.style.transform = "";
  const rect = menu.getBoundingClientRect();
  if (rect.right > window.innerWidth - 12) {
    menu.style.transform = `translateX(${window.innerWidth - 12 - rect.right}px)`;
  } else if (rect.left < 12) {
    menu.style.transform = `translateX(${12 - rect.left}px)`;
  }
}

async function loadOptions() {
  const refreshBtn = byId("refreshOptions");
  refreshBtn.classList.add("is-spinning");
  try {
    const initial = !options;
    options = await api("/api/options");
    if (initial && viewedTask) selectTaskOptions(viewedTask);
    if (state.project && !Object.hasOwn(options.projects, state.project)) {
      state.project = "";
      if (state.mode === "edit") state.mode = "read";
    }
    if (state.voice && !options.voices.includes(state.voice)) {
      state.voice = "";
    }
    const available = options.models[state.provider] || [];
    if (!available.includes(state.model)) {
      if (available.length) {
        state.model = available[0];
      } else {
        state.model = "";
      }
    }
    syncAllMenusAndLabels();
    renderTasks();
  } finally {
    refreshBtn.classList.remove("is-spinning");
  }
}

function fileScope() {
  if (!options?.local_open) return null;
  if (viewedTask?.id === taskId && viewedTask?.project) return { task_id: viewedTask.id };
  return !taskId && state.project ? { project: state.project } : null;
}

function fileLink(target, label, scope, line, error = errorEl) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "file-link";
  button.textContent = label;
  button.title = "Open in VS Code. Shift-click to reveal in Explorer.";
  button.addEventListener("click", async event => {
    error.textContent = "";
    try {
      const action = event.shiftKey ? "explorer" : "vscode";
      await api("/api/open-local", { ...scope, target, action, line: action === "vscode" ? line : undefined });
    } catch (failure) {
      error.textContent = failure.message;
    }
  });
  return button;
}

function appendFileReferences(container, text, scope = fileScope()) {
  if (!scope) {
    container.append(document.createTextNode(text));
    return;
  }
  const pattern = /[a-z][a-z0-9+.-]*:\/\/[^\s<>]+|(?<![\w./\\:@%+-])((?:[\w.-]+[/\\])*[\w-]+(?:\.[\w-]+)*\.[a-z][\w-]{0,15})(?::([1-9]\d{0,9}))?(?![\w/\\:@-])/gi;
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    if (!match[1]) continue;
    container.append(document.createTextNode(text.slice(cursor, match.index)),
                     fileLink(match[1], match[0], scope, match[2] ? Number(match[2]) : undefined));
    cursor = match.index + match[0].length;
  }
  container.append(document.createTextNode(text.slice(cursor)));
}

/* Safe XSS-free Markdown Renderer */
function renderInline(text) {
  const frag = document.createDocumentFragment();
  const tokenRegex = /(`[^`\n]+`|\*\*[^*\n]+\*\*|~~[^~\n]+~~|\*[^*\n]+\*|\[[^\]\n]+\]\((https?:\/\/[^\s)]+)\))/g;
  let lastIndex = 0;
  let match;
  while ((match = tokenRegex.exec(text)) !== null) {
    if (match.index > lastIndex) {
      appendFileReferences(frag, text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("`")) {
      const code = document.createElement("code");
      code.className = "inline-code";
      const value = token.slice(1, -1);
      const filename = /^((?:[\w .-]+[/\\])*[\w .-]+\.[a-z][\w-]{0,15})(?::([1-9]\d{0,9}))?$/i.exec(value);
      const scope = fileScope();
      if (scope && filename) {
        code.append(fileLink(filename[1], value, scope, filename[2] ? Number(filename[2]) : undefined));
      } else {
        code.textContent = value;
      }
      frag.append(code);
    } else if (token.startsWith("**")) {
      const strong = document.createElement("strong");
      strong.append(renderInline(token.slice(2, -2)));
      frag.append(strong);
    } else if (token.startsWith("~~")) {
      const del = document.createElement("del");
      del.append(renderInline(token.slice(2, -2)));
      frag.append(del);
    } else if (token.startsWith("*")) {
      const em = document.createElement("em");
      em.append(renderInline(token.slice(1, -1)));
      frag.append(em);
    } else if (token.startsWith("[")) {
      const closeBracket = token.indexOf("](");
      const label = token.slice(1, closeBracket);
      const href = match[2];
      const link = document.createElement("a");
      link.href = href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = label;
      frag.append(link);
    }
    lastIndex = tokenRegex.lastIndex;
  }
  if (lastIndex < text.length) {
    appendFileReferences(frag, text.slice(lastIndex));
  }
  return frag;
}

function attachCopyHandler(btn, getText) {
  btn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(getText());
      const span = btn.querySelector("span");
      if (span) {
        const orig = span.textContent;
        span.textContent = "Copied";
        setTimeout(() => { span.textContent = orig; }, 1400);
      }
    } catch {
      // Clipboard unavailable in restricted contexts.
    }
  });
}

function buildCodeBlock(lang, codeText) {
  const wrapper = document.createElement("div");
  wrapper.className = "code-block";

  const header = document.createElement("div");
  header.className = "code-block-header";
  const langEl = document.createElement("span");
  langEl.textContent = lang || "code";

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "code-copy-btn";
  const copyLabel = document.createElement("span");
  copyLabel.textContent = "Copy";
  copyBtn.append(copyIconSvg(), copyLabel);
  attachCopyHandler(copyBtn, () => codeText);

  header.append(langEl, copyBtn);
  const pre = document.createElement("pre");
  const code = document.createElement("code");
  code.textContent = codeText;
  pre.append(code);
  wrapper.append(header, pre);
  return wrapper;
}

function renderBlocks(text, target) {
  const lines = text.split("\n");
  let i = 0;
  let paragraph = [];

  const flushParagraph = () => {
    if (!paragraph.length) return;
    const p = document.createElement("p");
    paragraph.forEach((line, idx) => {
      if (idx > 0) p.append(document.createElement("br"));
      p.append(renderInline(line));
    });
    target.append(p);
    paragraph = [];
  };

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      flushParagraph();
      i++;
      continue;
    }

    const headingMatch = /^(#{1,4})\s+(.+)$/.exec(trimmed);
    if (headingMatch) {
      flushParagraph();
      const h = document.createElement(`h${headingMatch[1].length}`);
      h.append(renderInline(headingMatch[2]));
      target.append(h);
      i++;
      continue;
    }

    if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
      flushParagraph();
      target.append(document.createElement("hr"));
      i++;
      continue;
    }

    if (trimmed.startsWith("> ")) {
      flushParagraph();
      const quote = document.createElement("blockquote");
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith("> ")) {
        quoteLines.push(lines[i].trim().slice(2));
        i++;
      }
      renderBlocks(quoteLines.join("\n"), quote);
      target.append(quote);
      continue;
    }

    if (/^[-*]\s+/.test(trimmed)) {
      flushParagraph();
      const ul = document.createElement("ul");
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        const li = document.createElement("li");
        li.append(renderInline(lines[i].trim().replace(/^[-*]\s+/, "")));
        ul.append(li);
        i++;
      }
      target.append(ul);
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      flushParagraph();
      const ol = document.createElement("ol");
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        const li = document.createElement("li");
        li.append(renderInline(lines[i].trim().replace(/^\d+\.\s+/, "")));
        ol.append(li);
        i++;
      }
      target.append(ol);
      continue;
    }

    paragraph.push(line);
    i++;
  }
  flushParagraph();
}

function renderMarkdown(text) {
  const frag = document.createDocumentFragment();
  const normalized = text.replace(/\r\n/g, "\n");
  const fenceRegex = /```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g;
  let lastIndex = 0;
  let match;

  while ((match = fenceRegex.exec(normalized)) !== null) {
    if (match.index > lastIndex) {
      renderBlocks(normalized.slice(lastIndex, match.index), frag);
    }
    frag.append(buildCodeBlock(match[1], match[2].replace(/\n$/, "")));
    lastIndex = fenceRegex.lastIndex;
  }

  const tail = normalized.slice(lastIndex);
  // Handle unclosed streaming fence gracefully
  const unclosed = /^([\s\S]*?)```([a-zA-Z0-9_+-]*)\n([\s\S]*)$/.exec(tail);
  if (unclosed) {
    if (unclosed[1]) renderBlocks(unclosed[1], frag);
    frag.append(buildCodeBlock(unclosed[2], unclosed[3]));
  } else if (tail) {
    renderBlocks(tail, frag);
  }
  return frag;
}

function scrollToBottom() {
  if (scrollPending) return;
  scrollPending = true;
  requestAnimationFrame(() => {
    scrollPending = false;
    chatArea.scrollTop = chatArea.scrollHeight;
  });
}

function addUserMessage(text) {
  chat.querySelector(".welcome-hero")?.remove();
  const node = document.createElement("div");
  node.className = "msg msg-user";
  node.textContent = text;
  chat.append(node);
  scrollToBottom();
  return node;
}

function createAiMessage() {
  chat.querySelector(".welcome-hero")?.remove();
  const wrap = document.createElement("div");
  wrap.className = "msg-ai-wrap";

  const body = document.createElement("div");
  body.className = "msg msg-ai";

  const actions = document.createElement("div");
  actions.className = "msg-actions";
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "msg-action-btn";
  const copyText = document.createElement("span");
  copyText.textContent = "Copy";
  copyBtn.append(copyIconSvg(), copyText);
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(wrap.dataset.raw || body.textContent || "");
      copyText.textContent = "Copied";
      setTimeout(() => { copyText.textContent = "Copy"; }, 1400);
    } catch {
      // Clipboard unavailable.
    }
  });
  actions.append(copyBtn);

  wrap.append(body, actions);
  chat.append(wrap);
  scrollToBottom();
  return wrap;
}

function scheduleAnswerRender() {
  if (renderPending || !answerWrap) return;
  renderPending = true;
  requestAnimationFrame(() => {
    renderPending = false;
    flushAnswerRender();
  });
}

function flushAnswerRender() {
  if (!answerWrap || answerWrap.dataset.raw === answerRaw) return;
  const body = answerWrap.querySelector(".msg-ai");
  answerWrap.dataset.raw = answerRaw;
  body.replaceChildren(renderMarkdown(answerRaw));
  scrollToBottom();
}

function addNotice(message, isError = false) {
  chat.querySelector(".welcome-hero")?.remove();
  const card = document.createElement("div");
  card.className = isError ? "notice-card is-error" : "notice-card";
  card.textContent = message;
  chat.append(card);
  scrollToBottom();
}

function renderDiff(diffText) {
  const container = document.createElement("div");
  container.className = "diff-view";
  const scope = fileScope();
  for (const line of diffText.split("\n")) {
    const row = document.createElement("div");
    row.className = "diff-line";
    if (line.startsWith("+++") || line.startsWith("---")) row.classList.add("diff-meta");
    else if (line.startsWith("+")) row.classList.add("diff-add");
    else if (line.startsWith("-")) row.classList.add("diff-del");
    else if (line.startsWith("@@")) row.classList.add("diff-hunk");
    const file = /^(\+\+\+ b\/)([^\t]+)(\t.*)?$/.exec(line);
    if (scope && file) {
      row.append(file[1], fileLink(file[2], file[2], scope), file[3] || "");
    } else {
      row.textContent = line;
    }
    container.append(row);
  }
  return container;
}

function addStepCard(title, content, { open = false, badge = "", badgeKind = "", isDiff = false,
                                    fileReferences = false } = {}) {
  chat.querySelector(".welcome-hero")?.remove();
  const card = document.createElement("details");
  card.className = "step-card";
  card.open = open;

  const summary = document.createElement("summary");
  const titleSpan = document.createElement("span");
  titleSpan.textContent = title;
  summary.append(titleSpan);

  if (badge) {
    const badgeEl = document.createElement("span");
    badgeEl.className = `step-badge ${badgeKind}`.trim();
    badgeEl.textContent = badge;
    summary.append(badgeEl);
  }
  summary.append(chevronSvg());

  const body = document.createElement("div");
  body.className = "step-card-body";
  let pre = null;
  if (isDiff) {
    body.append(renderDiff(content));
  } else {
    pre = document.createElement("pre");
    if (fileReferences) appendFileReferences(pre, content);
    else pre.textContent = content;
    body.append(pre);
  }

  card.append(summary, body);
  chat.append(card);
  scrollToBottom();
  return [card, pre];
}

function showApproval(action, id) {
  approval?.remove();
  const call = action.call;
  if (!call || typeof call.name !== "string" || !action.id) return;
  const card = document.createElement("div");
  card.className = "approval-card";

  const header = document.createElement("div");
  header.className = "approval-header";
  const title = document.createElement("span");
  title.className = "approval-title";
  title.textContent = action.verification ? "Approve project verification?" : `Approve ${call.name.replaceAll("_", " ")}?`;
  const dir = document.createElement("span");
  dir.className = "approval-dir";
  dir.textContent = action.directory;
  header.append(title, dir);

  const pre = document.createElement("pre");
  const args = call.args || call.arguments || {};
  pre.textContent = call.name === "run_command" ? args.command
    : call.name === "web_fetch" ? action.fetch_url : JSON.stringify(args, null, 2);
  if (action.preview) pre.textContent = action.preview;
  if (action.destination) pre.textContent = action.destination.url + "\n" + pre.textContent;
  card.append(header, pre);

  if (["run_command","start_process","process_control"].includes(call.name)) {
    const caution = document.createElement("p");
    caution.className = "approval-caution";
    const runner = action.runner;
    caution.textContent = runner?.kind === "docker"
      ? `Docker · writable task folder at /workspace · network ${runner.network ? "bridge" : "off"} · ${runner.cpu} CPUs · ${runner.memory} MiB · ${runner.pids} processes · ${runner.timeout}s`
      : "Local · runs with your account permissions and network access.";
    if (runner?.kind === "docker") {
      const image = document.createElement("code");
      image.textContent = runner.image;
      caution.append(document.createElement("br"), image);
    }
    card.append(caution);
    if (Array.isArray(action.risk) && action.risk.length) {
      const risks = document.createElement("div");
      risks.className = "approval-risks";
      for (const risk of action.risk.filter(value => typeof value === "string")) {
        const badge = document.createElement("span");
        badge.textContent = risk;
        risks.append(badge);
      }
      card.append(risks);
    }
  }

  const btns = document.createElement("div");
  btns.className = "approval-buttons";
  const choices = [["Approve once", true, null]];
  const suggestion = action.suggested_rule?.label;
  if (call.name === "run_command" && typeof suggestion === "string" && suggestion) {
    choices.push(["Allow for this task", true, "task"], [`Always allow ${suggestion}`, true, "project"]);
  }
  if (call.name === "web_fetch") choices.push(["Allow this origin for this task", true, "origin"]);
  choices.push(["Reject", false, null]);
  for (const [label, approved, remember] of choices) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = approved ? "btn-approve" : "btn-reject";
    button.textContent = label;
    button.addEventListener("click", () => run(() =>
      api(`/api/tasks/${id}/decision`, { action: action.id, approved, ...(remember ? { remember } : {}) })));
    btns.append(button);
  }
  card.append(btns);
  chat.append(card);
  scrollToBottom();
  approval = card;
}

function renderPlan(plan) {
  if (!Array.isArray(plan) || !plan.length) return;
  if (!planWidget) {
    planWidget = document.createElement("section");
    planWidget.className = "task-plan";
    const title = document.createElement("h3");
    title.textContent = "Task plan";
    planWidget.append(title, document.createElement("ol"));
    chat.append(planWidget);
  }
  const list = planWidget.querySelector("ol");
  list.replaceChildren();
  const labels = { pending: "Pending", in_progress: "In progress", completed: "Completed" };
  for (const item of plan) {
    if (!item || typeof item.step !== "string" || !Object.hasOwn(labels, item.status)) continue;
    const row = document.createElement("li");
    row.dataset.state = item.status;
    const label = document.createElement("span");
    label.textContent = item.step;
    const status = document.createElement("span");
    status.className = "plan-state";
    status.textContent = labels[item.status];
    row.append(label, status);
    list.append(row);
  }
}

const quantity = value => typeof value === "number" && Number.isFinite(value) && value >= 0
  ? value.toLocaleString() : "—";

function renderUsage(data) {
  if (!data?.total || !data?.context) return;
  const { input, output, cached } = data.reported === false ? {} : data.total;
  const { used, window: capacity } = data.context;
  const elapsed = Number.isFinite(data.elapsed) ? ` · ${Math.round(data.elapsed)}s` : "";
  const cache = Number.isFinite(data.cache_hit_ratio)
    ? `Cache ${Math.round(data.cache_hit_ratio * 100)}%` : `${quantity(cached)} cached`;
  const cost = Number.isFinite(data.cost_usd) ? ` · ~$${data.cost_usd.toFixed(4)}` : "";
  byId("usageTotals").textContent = `Tokens ${quantity(input)} in · ${quantity(output)} out · ${cache}${cost}${data.flex ? " · Flex" : ""} · ${quantity(data.round)} rounds${elapsed}`;
  byId("contextQuantity").textContent = `${quantity(used)} / ${quantity(capacity)}`;
  const meter = byId("contextMeter");
  meter.hidden = !(Number.isFinite(capacity) && capacity > 0 && Number.isFinite(used));
  if (!meter.hidden) {
    meter.max = capacity;
    meter.value = Math.min(used, capacity);
  }
  byId("taskUsage").hidden = false;
}

const explorerCards = new Map();

function renderExplorer(data) {
  if (!data.id) return;
  let entry = explorerCards.get(data.id);
  if (!entry) {
    const card = document.createElement("details");
    card.className = "tool-card";
    const title = document.createElement("summary");
    const text = document.createElement("pre");
    card.append(title, text);
    chat.append(card);
    entry = { title, text };
    explorerCards.set(data.id, entry);
  }
  if (data.status === "running" && entry.text.dataset.finished === "true") return;
  entry.title.textContent = `Explorer · ${data.model} · ${data.status}`;
  const usage = data.usage;
  const tokens = usage?.turns
    ? `
Reported tokens: ${quantity(usage.input)} input, ${quantity(usage.output)} output, ${quantity(usage.thoughts)} thinking, ${quantity(usage.cached)} cached.`
    : "";
  const time = Number.isFinite(data.latency) ? `
Time: ${data.latency}s` : "";
  entry.text.textContent = `${data.question || ""}${time}${tokens}

${data.report || data.error || ""}`;
  entry.text.dataset.finished = String(data.status !== "running");
}

function renderToolResult(data) {
  let badge = "";
  let badgeKind = "";
  if (data.error) {
    badge = "error";
    badgeKind = "is-err";
  } else if (data.exit_code !== undefined) {
    badge = `exit ${data.exit_code}`;
    badgeKind = data.exit_code === 0 ? "is-ok" : "is-err";
  } else if (data.changed) {
    badge = "updated";
    badgeKind = "is-ok";
  } else if (typeof data.count === "number") {
    badge = `${quantity(data.count)} ${data.name === "grep" ? "matches" : "files"}`;
  }
  let text = data.error || data.diff || data.text;
  if (data.name === "run_command" && !text) {
    text = [data.stdout, data.stderr].filter(Boolean).join("\n") || "No command output.";
  } else if (!text && Array.isArray(data.entries)) {
    text = data.entries.map(entry => typeof entry === "string" ? entry : `${entry?.status || ""} ${entry?.path || ""}`)
      .join("\n") || "No entries.";
  } else if (!text && Array.isArray(data.counts)) {
    text = data.counts.map(entry => `${entry?.path || ""}: ${quantity(entry?.count)}`).join("\n") || "No matches.";
  } else if (!text && (Array.isArray(data.files) || Array.isArray(data.lines))) {
    text = (data.files || data.lines).join("\n") || (data.name === "grep" ? "No matches." : "No files.");
  }
  if (!text) text = data.name === "git_diff" || data.name === "git_show" ? "No visible changes." : JSON.stringify(data, null, 2);
  const [card] = addStepCard(
    `${formatName(data.name)} result`, text,
    { open: Boolean(data.diff && data.changed), badge, badgeKind, isDiff: Boolean(data.diff), fileReferences: true },
  );
  if (data.diagnostics?.length) {
    const diagnostics = document.createElement("p");
    diagnostics.className = "tool-result-note";
    diagnostics.textContent = data.diagnostics.map(item =>
      [item.line && `Line ${item.line}`, item.message].filter(Boolean).join(": ")
    ).join("\n");
    card.querySelector(".step-card-body").append(diagnostics);
  }
  if (data.truncated || data.warning) {
    const details = document.createElement("p");
    details.className = "tool-result-note";
    const remaining = data.next_start_line ? `Continue from line ${data.next_start_line}.`
      : data.next_offset != null ? `Next offset ${data.next_offset}.` : "";
    const hint = data.name === "glob" || data.name === "grep" ? "Results truncated. Narrow your search." : "Output truncated.";
    details.textContent = [data.truncated && (data.hint || hint), remaining, data.warning].filter(Boolean).join(" ");
    card.querySelector(".step-card-body").append(details);
  }
}

function handleEvent(event, id) {
  try {
    const { kind, data } = JSON.parse(event.data) || {};
    if (typeof kind === "string" && data && typeof data === "object") applyTaskEvent(kind, data, id);
  } catch {
    // A malformed or newer event must not interrupt the remaining stream.
  }
}

async function giveInstruction(id,kind,text,action) {
  if (!text.trim()) throw new Error("Enter a message first.");
  await api("/api/tasks/"+id+"/instructions",{id:crypto.randomUUID(),kind,text,action});
}

for (const kind of ["steer","queue"]) byId(kind).onclick = () => run(async () => {
  const text = msgInput.value;
  const id = taskId;
  await giveInstruction(id,kind,text);
  if (id === taskId && msgInput.value === text) {
    msgInput.value = "";
    autoResizeInput();
  }
});

function askQuestion(data,id) {
  approval?.remove();
  const args = data.call.args || data.call.arguments;
  approval = element("div","approval-card");
  const input = element("input","chat-name");
  input.placeholder = "Your answer";
  approval.append(element("p","",args.question));
  const answer = text => giveInstruction(id,"answer",text,data.id);
  for (const choice of args.choices || []) approval.append(actionButton(choice,choice,()=>answer(choice)));
  approval.append(input, actionButton("Answer","Send answer",()=>answer(input.value)));
  chat.append(approval);
}

function applyTaskEvent(kind, data, id) {
  switch (kind) {
    case "explorer":
      renderExplorer(data);
      break;
    case "thought":
      if (!thinkingTrace) {
        thinkingTrace = element("details", "thinking-trace");
        thinkingTrace.append(element("summary", "", "Thinking…"), element("div", ""));
        chat.insertBefore(thinkingTrace, answerWrap);
      }
      thinkingTrace.lastElementChild.textContent += data.text;
      break;
    case "stream_reset":
      answerWrap?.remove();
      thinkingTrace?.remove();
      // Fall through to start a clean attempt.
    case "turn":
      thinkingTrace = null;
      flushAnswerRender();
      answerWrap = null;
      answerRaw = "";
      break;
    case "text":
      if (!answerWrap) {
        answerWrap = createAiMessage();
        answerRaw = "";
      }
      answerRaw += data.text;
      scheduleAnswerRender();
      break;
    case "status":
      if (thinkingTrace && terminal.has(data.status)) thinkingTrace.firstElementChild.textContent = "Thought process";
      flushAnswerRender();
      updateStatus(data.status);
      if (data.status !== "waiting") {
        approval?.remove();
        approval = null;
      }
      if (terminal.has(data.status)) {
        if (terminal.has(viewedTask?.status)) {
          // A saved task already includes its final controls. Replaying its
          // events must not re-fetch the task and the entire sidebar.
          updateUndoControls(viewedTask);
          break;
        }
        run(async () => {
          const task = await api(`/api/tasks/${id}`);
          if (taskId === id) {
            viewedTask = task;
            if (terminal.has(task.status)) sessionStorage.removeItem("voices-task");
            updateUndoControls(task);
          }
          await refreshTasks();
          if (task.status === "completed" && taskId === id) {
            for (let attempt = 0; attempt < 10 && taskId === id; attempt++) {
              const next = await api("/api/tasks/"+id+"/next");
              if (taskId !== id) break;
              if (next.id && next.id !== id) {
                await openTask(next.id);
                break;
              }
              if (!next.pending) break;
              await new Promise(resolve => setTimeout(resolve,200));
            }
          }
        });
      }
      break;
    case "flex_wait":
      if (currentStatus === "running") {
        flexWaitMessage = data.message;
        statusEl.textContent = flexWaitMessage || statusLabel.running;
      }
      break;
    case "context_sources":
      addNotice("Context · " + data.sources.map(s => s.source + " ~" + s.tokens + " tokens").join(" · "));
      break;
    case "question":
      askQuestion(data,id);
      break;
    case "instruction":
      if (data.state === "received" || data.kind === "answer") {
        addNotice((data.kind === "queue" ? "Queued · " : "You · ") + data.text,false);
      } else addNotice("Updated instructions applied.",false);
      break;
    case "approval":
      showApproval(data, id);
      break;
    case "plan":
      renderPlan(data.plan);
      break;
    case "usage":
      if (thinkingTrace) thinkingTrace.firstElementChild.textContent = "Thought process";
      renderUsage(data);
      break;
    case "tool_started":
      if (typeof data.call?.name !== "string") break;
      commandOutput = null;
      addStepCard(
        `Running ${data.call.name.replaceAll("_", " ")}`,
        JSON.stringify(data.call.args || data.call.arguments, null, 2),
        { badge: data.auto?.reason ? `Auto-approved: ${data.auto.reason}` : "", badgeKind: "is-ok" },
      );
      break;
    case "tool_result":
      if (typeof data.name === "string" && (data.name !== "update_plan" || data.error)) renderToolResult(data);
      break;
    case "command_output":
      if (!commandOutput) [, commandOutput] = addStepCard("Command output", "", { open: true });
      commandOutput.append(document.createTextNode(`[${data.stream}] ${data.text}`));
      break;
    case "error":
      addNotice(data.message, true);
      break;
    case "notice":
      addNotice(data.message, false);
      break;
    case "summary":
      if (Array.isArray(data.changed) && data.changed.length) {
        addStepCard("Files changed", data.changed.join("\n"), { fileReferences: true });
      }
      break;
    case "undo":
      addNotice(`Undid changes to ${data.path}.`, false);
      break;
  }
  scrollToBottom();
}

function selectTaskOptions(task) {
  state.provider = task.provider;
  const list = options.models[state.provider] || [];
  state.model = list.includes(task.model) ? task.model : (list[0] || task.model);
  state.project = Object.hasOwn(options.projects, task.project) ? task.project : "";
  state.mode = state.project ? (task.mode || "read") : "read";
  state.voice = (task.voice && options.voices.includes(task.voice)) ? task.voice : "";
  if (typeof task.use_context === "boolean") state.useContext = task.use_context;
  state.exploration = task.exploration === true;
  state.explorerModel = task.explorer_model || "";
  state.explorerProvider = task.provider;
}

async function openTask(id, submitted = null, activityOnly = false) {
  branchFrom = null;
  source?.close();
  source = null;
  taskId = id;
  const task = submitted || await api(`/api/tasks/${id}`);
  if (taskId !== id) return;
  viewedTask = task;
  conversation = task.conversation;
  if (terminal.has(task.status)) sessionStorage.removeItem("voices-task");
  else sessionStorage.setItem("voices-task", id);

  if (options) {
    selectTaskOptions(task);
    syncAllMenusAndLabels();
  }

  byId("chatTitle").textContent = task.prompt.split("\n")[0].slice(0, 80) || "Conversation";
  chat.replaceChildren();
  thinkingTrace = answerWrap = approval = commandOutput = planWidget = null;
  explorerCards.clear();
  byId("taskUsage").hidden = true;
  answerRaw = "";
  addUserMessage(task.prompt);
  for (const child of task.explorers || []) renderExplorer({ ...child, ...child.result });
  updateStatus(task.status);
  updateUndoControls(task);
  renderTasks();

  if (!activityOnly) run(() => previousTurns(task, null, true));
  const feed = new EventSource(`/api/tasks/${id}/events`);
  source = feed;
  feed.onmessage = event => { if (source === feed) handleEvent(event, id); };
  feed.addEventListener("end", () => {
    if (source === feed) flushAnswerRender();
    feed.close();
  });
  feed.onerror = () => {
    if (flexWaitMessage || terminal.has(currentStatus)) return;
    if (source === feed && !terminal.has(task.status)) statusEl.textContent = "Reconnecting…";
  };
}

function getBucketLabel(ts) {
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000;
  const startOfYesterday = startOfToday - 86400;
  const startOfWeek = startOfToday - 6 * 86400;
  if (ts >= startOfToday) return "Today";
  if (ts >= startOfYesterday) return "Yesterday";
  if (ts >= startOfWeek) return "Previous 7 days";
  return "Older";
}

let historyTab = persistedUiState.history_tab ?? localStorage.getItem("history-tab");
const foldersOpen = new Set(
  Array.isArray(persistedUiState.folders_open)
    ? persistedUiState.folders_open
    : JSON.parse(localStorage.getItem("folders-open") || "[]")
);
let projectGroups = [];
let archived = false;
let branchFrom = null;

function element(tag, cls, text) {
  const el = document.createElement(tag);
  el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
}

function actionButton(text, label, action, cls = "history-action") {
  const button = element("button", cls, text);
  button.type = "button";
  button.title = label;
  button.setAttribute("aria-label", label);
  button.addEventListener("click", () => run(action));
  return button;
}

function newProjectChatButton(group) {
  const button = actionButton("", "New chat in " + group.label, () => newChat(group.root),
    "folder-icon-btn");
  button.append(createSvg("svg", {
    width: "15", height: "15", viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  }, [createSvg("path", {
    d: "M12 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-6M10 14l.5-3.5L18 3l3 3-7.5 7.5L10 14Z",
  })]));
  return button;
}

function projectActions(group) {
  const menu = element("div", "project-actions-menu");
  menu.setAttribute("popover", "auto");
  const button = actionButton("⋯", "Project actions for " + group.label, closeAllMenus, "folder-icon-btn");
  button.popoverTargetElement = menu;
  menu.addEventListener("toggle", event => {
    if (event.newState !== "open") return;
    const rect = button.getBoundingClientRect();
    menu.style.left = `${Math.max(8, rect.right - menu.offsetWidth)}px`;
    const below = rect.bottom + 4;
    const top = below + menu.offsetHeight <= window.innerHeight - 8
      ? below : Math.max(8, rect.top - menu.offsetHeight - 4);
    menu.style.top = `${top}px`;
    menu.querySelector("button:not(:disabled)")?.focus({preventScroll: true});
  });
  menu.addEventListener("keydown", event => {
    if (event.key === "Escape") event.stopPropagation();
  });
  const openButton = actionButton("Open in File Explorer", "Open in File Explorer", () => {
    menu.hidePopover();
    return api("/api/open-local", { project: group.root, action: "explorer", target: "." });
  });
  openButton.disabled = !group.available || !options?.local_open;
  menu.append(openButton, actionButton("Remove project", "Remove project", async () => {
    menu.hidePopover();
    if (!window.confirm(`Remove ${group.label} from Voices? Your files and conversation history will be kept.`)) return;
    await api("/api/projects/" + group.id, {}, "DELETE");
    if (options) delete options.projects[group.root];
    if (state.project === group.root) {
      state.project = "";
      state.mode = "read";
      branchFrom = null;
    }
    if (options) syncAllMenusAndLabels();
    await refreshTasks();
  }));
  return [button, menu];
}

function renderTasks() {
  if (!conversations) return;
  const list = byId("savedTasks");
  const focus = list.contains(document.activeElement) && document.activeElement.dataset.key;
  list.replaceChildren();
  for (const tab of ["Projects", "Recent"]) {
    byId("tab" + tab).setAttribute("aria-pressed", String(historyTab === tab));
  }
  byId("showArchive").textContent = archived ? "Show active" : "Archived";
  if (historyTab === "Projects" && !searchQuery.trim()) {
    for (const group of projectGroups) {
      const row = element("div", "folder-row");
      const open = foldersOpen.has(group.id);
      const toggle = actionButton((open ? "▾  " : "▸  ") + group.label, group.label, async () => {
        if (open) foldersOpen.delete(group.id);
        else foldersOpen.add(group.id);
        localStorage.setItem("folders-open", JSON.stringify([...foldersOpen]));
        saveUiState({ folders_open: [...foldersOpen] });
        renderTasks();
        if (!open && !group.page) await fetchGroup(group);
      }, "folder-name");
      toggle.dataset.key = group.id;
      toggle.title = group.root || group.label;
      toggle.setAttribute("aria-expanded", open);
      row.append(toggle, element("small", "folder-count", group.count));
      if (group.available) {
        row.append(newProjectChatButton(group));
      } else if (group.id !== "mixed") {
        row.append(actionButton("↗", "Reconnect original folder", () => addProjectDialog.showModal()));
      }
      if (group.root && group.id !== "mixed") row.append(...projectActions(group));
      list.append(row);
      if (open) {
        const body = element("div", "folder-chats");
        if (group.page) renderChatRows(body, group.page, group);
        else body.append(element("small", "history-empty", "Loading…"));
        list.append(body);
      }
    }
  } else {
    renderChatRows(list, conversations);
  }
  if (focus) list.querySelector('[data-key="' + CSS.escape(focus) + '"]')?.focus({preventScroll:true});
}

function renderChatRows(list, page, group = null) {
  if (!page.items.length) list.append(element("div", "history-empty", "No chats here yet."));
  let heading = "";
  for (const item of page.items) {
    const bucket = item.pinned ? "Pinned" : getBucketLabel(item.updated);
    if (!group && heading !== bucket) {
      heading = bucket;
      list.append(element("div", "history-group-title", bucket));
    }
    const row = element("div", "conv-row-wrap" + (item.conversation === conversation ? " is-active" : ""));
    const button = actionButton("", item.title, () => {
      closeMobileSidebar();
      return openTask(item.id);
    }, "conv-row");
    button.dataset.key = item.conversation;
    const line = element("div", "conv-title-line");
    line.append(element("span", "status-dot " + item.status),
      element("span", "conv-title", (item.pinned ? "★ " : "") + item.title.split("\n")[0]));
    const meta = [!group && projectName(item.project), item.turns + (item.turns === 1 ? " turn" : " turns"),
                  relativeTime(item.updated)].filter(Boolean);
    button.append(line, element("span", "conv-meta", meta.join(" · ")));
    row.append(button, actionButton("⋯", "Manage " + item.title, () => manageChat(item)));
    list.append(row);
  }
  if (page.more) list.append(actionButton("Show older chats", "Show older chats",
    () => group ? fetchGroup(group, true) : refreshTasks(true), "action-pill-btn"));
}

function manageChat(item) {
  const dialog = byId("manageChat");
  const update = async changes => {
    await api("/api/conversations/" + item.conversation, changes, "PATCH");
    dialog.close();
    await refreshTasks();
  };
  const input = element("input", "chat-name");
  input.value = item.title;
  input.maxLength = 120;
  input.setAttribute("aria-label", "Conversation name");
  dialog.replaceChildren(element("h2", "", "Manage chat"), input,
    actionButton("Rename", "Rename", () => update({title:input.value})),
    actionButton(item.pinned ? "Unpin" : "Pin", "Toggle pin", () => update({pinned:!item.pinned})),
    actionButton(archived ? "Restore" : "Archive", "Toggle archive", () => update({archived:!archived})),
    actionButton("Close", "Close", () => dialog.close()));
  dialog.showModal();
}

async function getPage(project, previous) {
  const params = new URLSearchParams({sidebar:"1", archived: archived ? "1" : "0", q:searchQuery.trim()});
  if (project) params.set("project", project);
  if (previous?.cursor) params.set("cursor", previous.cursor);
  const page = await api("/api/conversations?" + params);
  if (previous) page.items = previous.items.concat(page.items);
  return page;
}

async function fetchGroup(group, append = false) {
  const generation = historyRequest;
  const previous = group.page;
  const page = await getPage(group.id, append ? previous : null);
  if (generation !== historyRequest || group.page !== previous) return;
  group.page = page;
  renderTasks();
}

async function refreshTasks(append = false) {
  const request = ++historyRequest;
  if (window.matchMedia("(max-width: 768px)").matches
    ? !appLayout.classList.contains("mobile-sidebar-open")
    : appLayout.classList.contains("sidebar-collapsed")) {
    conversations = null;
    return;
  }
  if (historyTab !== "Recent" && !searchQuery.trim()) {
    const groups = await api("/api/projects?archived=" + Number(archived));
    if (request !== historyRequest) return;
    projectGroups = groups;
    historyTab ||= groups.some(g => g.root) ? "Projects" : "Recent";
    if (historyTab === "Projects") {
      conversations = {items:[]};
      renderTasks();
      await Promise.all(groups.filter(g => foldersOpen.has(g.id)).map(g => fetchGroup(g)));
      return;
    }
  }
  const page = await getPage("", append ? conversations : null);
  if (request !== historyRequest) return;
  conversations = page;
  renderTasks();
}

for (const tab of ["Projects", "Recent"]) byId("tab" + tab).onclick = () => {
  historyTab = tab;
  localStorage.setItem("history-tab", tab);
  saveUiState({ history_tab: tab });
  searchQuery = historySearch.value = "";
  clearSearch.hidden = true;
  run(refreshTasks);
};
byId("sidebarAddProject").onclick = () => addProjectDialog.showModal();
byId("showArchive").onclick = () => { archived = !archived; run(refreshTasks); };

async function previousTurns(task, before, initial = false) {
  const params = new URLSearchParams({transcript:"1"});
  if (before) params.set("before", before);
  const page = await api("/api/conversations/" + task.conversation + "/turns?" + params);
  if (taskId !== task.id || !page.items.length) return;
  const earlier = document.createDocumentFragment();
  if (page.more) {
    const load = actionButton("Earlier messages", "Earlier messages", async () => {
      load.disabled = true;
      try {
        await previousTurns(task, page.items[0].seq);
        load.remove();
      } finally { load.disabled = false; }
    });
    load.id = "earlier";
    earlier.append(load);
  }
  for (const t of page.items) {
    if (t.id === task.id) break;
    const prompt = element("div", "msg msg-user", t.prompt);
    const answer = element("div", "msg msg-ai", t.answer || statusLabel[t.status]);
    earlier.append(prompt, answer, actionButton("Activity · " + (t.project || "General"),
      "Open turn activity", () => openTask(t.id, null, true)));
  }
  const height = chatArea.scrollHeight;
  chat.prepend(earlier);
  if (initial) scrollToBottom();
  else chatArea.scrollBy({top:chatArea.scrollHeight - height,behavior:"instant"});
}

chatArea.addEventListener("scroll", () => {
  if (chatArea.scrollTop < 30) byId("earlier")?.click();
});

async function run(fn) {
  errorEl.textContent = "";
  try {
    await fn();
  } catch (failure) {
    errorEl.textContent = failure.message;
  }
}

function readPendingSubmission() {
  const raw = sessionStorage.getItem(pendingSubmission);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && typeof parsed.id === "string") return parsed;
  } catch {
    // Ignore corrupt saved submission.
  }
  sessionStorage.removeItem(pendingSubmission);
  return null;
}

function syncPendingRetryBanner() {
  const banner = byId("pendingRetry");
  if (!banner) return;
  const pending = readPendingSubmission();
  if (!pending) {
    banner.hidden = true;
    byId("pendingRetryText").textContent = "";
    return;
  }
  const text = typeof pending.prompt === "string" ? pending.prompt.replace(/\s+/g, " ").trim() : "";
  const preview = text.length > 60 ? `${text.slice(0, 60)}…` : (text || "Unsent request");
  byId("pendingRetryText").textContent = `Unsent message: ${preview}`;
  banner.hidden = false;
}

async function submitTask(payload) {
  sessionStorage.setItem(pendingSubmission, JSON.stringify(payload));
  syncPendingRetryBanner();
  let task;
  try {
    task = await api("/api/tasks", payload);
  } catch (failure) {
    if (failure.status >= 400 && failure.status < 500) {
      sessionStorage.removeItem(pendingSubmission);
    }
    syncPendingRetryBanner();
    throw failure;
  }
  sessionStorage.setItem("voices-task", task.id);
  sessionStorage.removeItem(pendingSubmission);
  syncPendingRetryBanner();
  branchFrom = null;
  await openTask(task.id, task);
  await refreshTasks();
}

function showEmptyChat() {
  planWidget = null;
  byId("taskUsage").hidden = true;
  byId("chatTitle").textContent = "New chat";
  chat.replaceChildren(byId("emptyChat").content.cloneNode(true));
}

function autoResizeInput() {
  msgInput.style.height = "auto";
  msgInput.style.height = `${Math.min(msgInput.scrollHeight, window.innerHeight * 0.28)}px`;
}

function setAttachedFile(file) {
  if (attachmentUrl) {
    URL.revokeObjectURL(attachmentUrl);
    attachmentUrl = null;
  }
  attachedFile = file || null;
  const preview = byId("attachment");
  if (!attachedFile) {
    imageUpload.value = "";
    preview.hidden = true;
    byId("attachmentName").textContent = "";
    byId("attachmentMeta").textContent = "";
    byId("attachmentThumb").removeAttribute("src");
  } else {
    attachmentUrl = URL.createObjectURL(attachedFile);
    byId("attachmentThumb").src = attachmentUrl;
    byId("attachmentName").textContent = attachedFile.name || "Pasted image";
    byId("attachmentMeta").textContent = formatBytes(attachedFile.size);
    preview.hidden = false;
  }
  syncSendStopButton();
}

async function cancelActiveWork() {
  if (uploadAbort) {
    uploadAbort.abort();
    return;
  }
  if (taskId) {
    await api(`/api/tasks/${taskId}/cancel`, {});
  }
}

async function send() {
  const prompt = msgInput.value.trim();
  const file = attachedFile;
  if (busy || (!prompt && !file)) return;
  busy = true;
  syncSendStopButton();
  try {
    if (file && !state.project && state.provider === "ollama") {
      const controller = new AbortController();
      uploadAbort = controller;
      syncSendStopButton();

      const body = new FormData();
      body.append("prompt", prompt);
      body.append("file", file);
      const userPrompt = prompt || "Describe this image.";
      byId("chatTitle").textContent = userPrompt.slice(0, 80);
      addUserMessage(userPrompt);
      msgInput.value = "";
      autoResizeInput();
      setAttachedFile(null);

      const aiWrap = createAiMessage();
      let raw = "";
      try {
        const response = await fetch("/upload_image", {
          method: "POST",
          headers: { "X-Voices-Token": launchToken },
          body,
          signal: controller.signal,
        });
        if (!response.ok) throw new Error("Image upload failed.");
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          raw += value;
          aiWrap.dataset.raw = raw;
          aiWrap.querySelector(".msg-ai").replaceChildren(renderMarkdown(raw));
          scrollToBottom();
        }
      } catch (err) {
        if (err.name === "AbortError") {
          addNotice("Image analysis stopped.", false);
        } else {
          throw err;
        }
      } finally {
        uploadAbort = null;
        syncSendStopButton();
      }
    } else {
      if (!state.model) {
        toggleMenu("modelPickerBtn", "modelMenu");
        throw new Error("Choose a provider with an available model.");
      }
      if (branchFrom && state.mode !== "edit") throw new Error("Select Edit files to branch from this checkpoint.");
      let image;
      if (file) {
        if (file.size > 2097152) throw new Error("Select an image under 2 MiB.");
        if (!window.confirm("Include this image in the coding request to " + state.provider + " / " + state.model + "?")) return;
        image = await new Promise((resolve,reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.onerror = reject;
          reader.readAsDataURL(file);
        });
      }
      sessionStorage.removeItem(pendingSubmission);
      syncPendingRetryBanner();
      await submitTask({
        id: crypto.randomUUID(),
        conversation,
        branch_from: branchFrom, image,
        prompt: prompt || "Inspect this image.",
        provider: state.provider,
        model: state.model,
        flex: state.provider === "gemini" && state.flex,
        thinking_level: selectedThinkingLevel() || undefined,
        exploration: Boolean(state.project && state.exploration),
        explorer_model: state.explorerProvider === state.provider ? state.explorerModel : "",
        project: state.project,
        mode: state.mode,
        voice: state.voice,
        use_context: state.useContext,
      });
      if (file) setAttachedFile(null);
      msgInput.value = "";
      autoResizeInput();
    }
  } finally {
    busy = false;
    syncSendStopButton();
  }
}

/* Sidebar Controls */
function setDesktopCollapsed(collapsed) {
  appLayout.classList.toggle("sidebar-collapsed", collapsed);
  localStorage.setItem("voices-sidebar-collapsed", collapsed ? "1" : "0");
  saveUiState({ sidebar_collapsed: collapsed });
}

function closeMobileSidebar() {
  appLayout.classList.remove("mobile-sidebar-open");
  byId("sidebarBackdrop").hidden = true;
}

byId("toggleSidebar").addEventListener("click", () => {
  if (window.matchMedia("(max-width: 768px)").matches) {
    closeMobileSidebar();
  } else {
    setDesktopCollapsed(true);
  }
});

byId("openSidebar").addEventListener("click", () => {
  if (window.matchMedia("(max-width: 768px)").matches) {
    appLayout.classList.add("mobile-sidebar-open");
    byId("sidebarBackdrop").hidden = false;
  } else {
    setDesktopCollapsed(false);
  }
  if (!conversations) run(refreshTasks);
});

byId("sidebarBackdrop").addEventListener("click", closeMobileSidebar);

const initialCollapsed = typeof persistedUiState.sidebar_collapsed === "boolean"
  ? persistedUiState.sidebar_collapsed
  : localStorage.getItem("voices-sidebar-collapsed") === "1";
if (initialCollapsed) {
  appLayout.classList.add("sidebar-collapsed");
}

window.matchMedia("(max-width: 768px)").addEventListener("change", event => {
  if (!event.matches && !conversations) run(refreshTasks);
});

const commandRulesDialog = byId("commandRulesDialog");

function renderRules(project, rules) {
  const list = byId("commandRulesList");
  list.replaceChildren();
  if (!Array.isArray(rules) || !rules.length) {
    const empty = document.createElement("li");
    empty.textContent = "No saved rules.";
    list.append(empty);
    return;
  }
  for (const rule of rules) {
    const row = document.createElement("li");
    const code = document.createElement("code");
    code.textContent = `${rule.kind === "deny" ? "Deny" : "Allow"}: ${rule.label}`;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "action-pill-btn";
    button.textContent = "Remove";
    button.setAttribute("aria-label", `Remove rule ${rule.label}`);
    button.addEventListener("click", async () => {
      button.disabled = true;
      byId("commandRulesError").textContent = "";
      try {
        const result = await api("/api/permissions", { project, id: rule.id }, "DELETE");
        if (commandRulesDialog.open) renderRules(project, result.rules);
      } catch (error) {
        byId("commandRulesError").textContent = error.message;
        button.disabled = false;
      }
    });
    row.append(code, button);
    list.append(row);
  }
}

byId("commandRulesBtn").addEventListener("click", () => run(async () => {
  const project = state.project;
  if (!project) return;
  const result = await api(`/api/permissions?${new URLSearchParams({ project })}`);
  if (state.project !== project || commandRulesDialog.open) return;
  byId("commandRulesProject").textContent = projectName(project);
  byId("commandRulesError").textContent = "";
  renderRules(project, result.rules);
  const auto = byId("worktreeAuto");
  auto.checked = result.worktree_auto;
  auto.disabled = false;
  auto.onchange = async () => {
    const enabled = auto.checked;
    auto.disabled = true;
    byId("commandRulesError").textContent = "";
    try {
      await api("/api/permissions/settings", {project, worktree_auto: enabled}, "PUT");
    } catch (error) {
      if (state.project === project) {
        auto.checked = !enabled;
        byId("commandRulesError").textContent = error.message;
      }
    } finally {
      auto.disabled = false;
    }
  };
  commandRulesDialog.showModal();
}));

const explorerDialog = byId("explorerDialog");

function openExplorerSettings() {
  const modelSelect = byId("explorerModel");
  const choices = options?.models?.[state.provider] || [];
  modelSelect.replaceChildren(new Option("Use configured helper or lead model", ""));
  for (const model of choices) modelSelect.add(new Option(model, model));
  modelSelect.value = state.explorerProvider === state.provider && choices.includes(state.explorerModel)
    ? state.explorerModel : "";
  byId("enableExplorers").checked = state.exploration;
  explorerDialog.showModal();
}

byId("closeExplorerSettings").addEventListener("click", () => explorerDialog.close());
byId("explorerForm").addEventListener("submit", event => {
  event.preventDefault();
  state.exploration = byId("enableExplorers").checked;
  state.explorerModel = byId("explorerModel").value;
  state.explorerProvider = state.provider;
  syncAllMenusAndLabels();
  explorerDialog.close();
});

const runnerDialog = byId("runnerDialog");
const runnerFields = { cpu: ["runnerCpu", 2], memory: ["runnerMemory", 1024],
                       pids: ["runnerPids", 128], timeout: ["runnerTimeout", 120] };

function syncRunnerFields() {
  const local = byId("runnerKind").value === "local";
  byId("dockerOptions").hidden = local;
  byId("dockerOptions").disabled = local;
}

async function openRunner() {
  const project = state.project;
  const result = await api(`/api/command-runner?${new URLSearchParams({ project })}`);
  if (state.project !== project || runnerDialog.open) return;
  runnerDialog.dataset.project = project;
  byId("runnerProject").textContent = projectName(project);
  byId("runnerKind").value = result.kind;
  byId("runnerImage").value = result.image ?? "";
  byId("runnerNetwork").checked = result.network === true;
  for (const [name, [id, defaultValue]] of Object.entries(runnerFields)) {
    byId(id).value = result[name] ?? defaultValue;
  }
  byId("runnerError").textContent = "";
  syncRunnerFields();
  runnerDialog.showModal();
}

byId("runnerKind").addEventListener("change", syncRunnerFields);
byId("closeRunner").addEventListener("click", () => runnerDialog.close());
byId("runnerForm").addEventListener("submit", async event => {
  event.preventDefault();
  const button = byId("saveRunner");
  const errorBox = byId("runnerError");
  const runner = { kind: byId("runnerKind").value };
  if (runner.kind === "docker") {
    runner.image = byId("runnerImage").value.trim();
    runner.network = byId("runnerNetwork").checked;
    for (const [name, [id]] of Object.entries(runnerFields)) runner[name] = byId(id).valueAsNumber;
  }
  button.disabled = true;
  errorBox.textContent = "";
  try {
    await api("/api/command-runner", { project: runnerDialog.dataset.project, runner }, "PUT");
    runnerDialog.close();
  } catch (error) {
    errorBox.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

const projectNoteDialog = byId("projectNoteDialog");

async function openProjectNote() {
  const project = state.project;
  const result = await api(`/api/project-note?${new URLSearchParams({ project })}`);
  if (state.project !== project || projectNoteDialog.open) return;
  projectNoteDialog.dataset.project = project;
  byId("projectNoteLabel").textContent = projectName(project);
  byId("projectNoteText").value = result.note;
  byId("projectNoteError").textContent = "";
  projectNoteDialog.showModal();
}

byId("closeProjectNote").addEventListener("click", () => projectNoteDialog.close());
byId("projectNoteForm").addEventListener("submit", async event => {
  event.preventDefault();
  const button = byId("saveProjectNote");
  const errorBox = byId("projectNoteError");
  button.disabled = true;
  errorBox.textContent = "";
  try {
    await api("/api/project-note", {
      project: projectNoteDialog.dataset.project,
      note: byId("projectNoteText").value,
    }, "PUT");
    projectNoteDialog.close();
  } catch (error) {
    errorBox.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

/* Event Bindings */
const settingsDialog = byId("settingsDialog");
const settingsForm = byId("settingsForm");
const geminiKeyInput = byId("settingsGeminiKey");
let settingsSnapshot = null;
let clearStoredKey = false;
let settingsSession = 0;

function fillSettings(snapshot) {
  settingsSnapshot = snapshot;
  for (const [name, value] of Object.entries(snapshot.values)) {
    settingsForm.elements.namedItem(name).value = value;
  }
  clearStoredKey = false;
  geminiKeyInput.value = "";
  geminiKeyInput.placeholder = snapshot.gemini_api_key_set ? "Enter a replacement key" : "Enter an API key";
  byId("clearGeminiKey").disabled = !snapshot.gemini_api_key_set;
  byId("settingsGeminiStatus").textContent = snapshot.gemini_api_key_set ? "An API key is configured." : "No API key is configured.";
}

async function openSettings() {
  if (document.querySelector("dialog[open]")) return;
  const session = ++settingsSession;
  const fields = byId("settingsFields");
  settingsSnapshot = null;
  settingsForm.reset();
  fields.disabled = byId("saveSettings").disabled = true;
  byId("settingsStatus").textContent = "Loading settings…";
  byId("settingsError").textContent = "";
  byId("settingsGeminiStatus").textContent = "";
  settingsDialog.showModal();
  try {
    const snapshot = await api("/api/settings");
    if (session !== settingsSession || !settingsDialog.open) return;
    fillSettings(snapshot);
    fields.disabled = byId("saveSettings").disabled = false;
    byId("settingsStatus").textContent = "";
  } catch (error) {
    if (session !== settingsSession || !settingsDialog.open) return;
    byId("settingsStatus").textContent = "";
    byId("settingsError").textContent = error.message;
  }
}

byId("openSettings").addEventListener("click", openSettings);
byId("closeSettings").addEventListener("click", () => settingsDialog.close());
settingsDialog.addEventListener("close", () => {
  settingsSession++;
  geminiKeyInput.value = "";
});
settingsForm.addEventListener("click", event => {
  const reset = event.target.closest("[data-reset-setting]");
  if (!reset) return;
  const input = settingsForm.elements.namedItem(reset.dataset.resetSetting);
  input.value = "";
  input.focus();
});
byId("clearGeminiKey").addEventListener("click", () => {
  clearStoredKey = true;
  geminiKeyInput.value = "";
  byId("settingsGeminiStatus").textContent = "The key will be removed when you save.";
});
geminiKeyInput.addEventListener("input", () => {
  clearStoredKey = false;
  byId("settingsGeminiStatus").textContent = geminiKeyInput.value.trim() ? "The new key will be used when you save."
    : settingsSnapshot?.gemini_api_key_set ? "An API key is configured." : "No API key is configured.";
});
settingsForm.addEventListener("submit", async event => {
  event.preventDefault();
  const save = byId("saveSettings");
  if (save.disabled || !settingsSnapshot) return;
  const session = settingsSession;
  const errorEl = byId("settingsError");
  const notice = byId("settingsStatus");
  const fields = byId("settingsFields");
  const changes = {};
  for (const [name, previous] of Object.entries(settingsSnapshot.values)) {
    const value = settingsForm.elements.namedItem(name).value.trim();
    if (value !== previous) changes[name] = value;
  }
  const newKey = geminiKeyInput.value.trim();
  if (newKey || clearStoredKey) changes.GEMINI_API_KEY = newKey;
  errorEl.textContent = "";
  notice.textContent = "Saving…";
  fields.disabled = save.disabled = true;
  try {
    const snapshot = await api("/api/settings", changes, "PUT");
    if (session === settingsSession && settingsDialog.open) {
      fillSettings(snapshot);
      notice.textContent = "Settings saved.";
    }
    try {
      await loadOptions();
    } catch {
      if (session === settingsSession && settingsDialog.open) notice.textContent = "Settings saved. Model list refresh failed.";
    }
  } catch (failure) {
    if (session === settingsSession && settingsDialog.open) {
      notice.textContent = "";
      errorEl.textContent = failure.message;
    }
  } finally {
    if (session === settingsSession && settingsDialog.open) fields.disabled = save.disabled = false;
  }
});

const browseProjectFolder = byId("browseProjectFolder");
function updateProjectFolderPicker() {
  browseProjectFolder.hidden = typeof window.pywebview?.api?.pick_project_folder !== "function";
}
window.addEventListener("pywebviewready", updateProjectFolderPicker);
updateProjectFolderPicker();
browseProjectFolder.addEventListener("click", async () => {
  const input = byId("addProjectPath");
  const error = byId("addProjectError");
  error.textContent = "";
  browseProjectFolder.disabled = true;
  try {
    const folder = await window.pywebview.api.pick_project_folder();
    if (folder) {
      input.value = folder;
      input.focus();
    }
  } catch {
    error.textContent = "Could not open the folder picker. Enter the path or check the desktop log.";
  } finally {
    browseProjectFolder.disabled = false;
  }
});
byId("closeAddProject").addEventListener("click", () => addProjectDialog.close());
byId("addProjectForm").addEventListener("submit", async event => {
  event.preventDefault();
  const button = byId("submitAddProject");
  if (button.disabled) return;
  const input = byId("addProjectPath");
  const error = byId("addProjectError");
  error.textContent = "";
  button.disabled = true;
  try {
    const { path, goal } = await api("/api/projects", { path: input.value });
    if (options) {
      options.projects[path] = goal;
      syncAllMenusAndLabels();
    } else {
      await loadOptions();
    }
    await refreshTasks();
    input.value = "";
    if (addProjectDialog.open) addProjectDialog.close();
  } catch (failure) {
    error.textContent = failure.message;
  } finally {
    button.disabled = false;
  }
});

composer.addEventListener("submit", event => {
  event.preventDefault();
  if (isTaskActive()) {
    run(cancelActiveWork);
    return;
  }
  run(send);
});

msgInput.addEventListener("input", () => {
  autoResizeInput();
  syncSendStopButton();
});

msgInput.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!isTaskActive() && !sendBtn.disabled) {
      composer.requestSubmit();
    }
  }
});

msgInput.addEventListener("paste", event => {
  const item = [...(event.clipboardData?.items || [])].find(entry => entry.type.startsWith("image/"));
  if (!item) return;
  const file = item.getAsFile();
  if (file) {
    event.preventDefault();
    setAttachedFile(file);
  }
});

composerBox.addEventListener("dragover", event => {
  if ([...(event.dataTransfer?.items || [])].some(item => item.type.startsWith("image/"))) {
    event.preventDefault();
    composerBox.classList.add("is-dragover");
  }
});

composerBox.addEventListener("dragleave", () => {
  composerBox.classList.remove("is-dragover");
});

composerBox.addEventListener("drop", event => {
  composerBox.classList.remove("is-dragover");
  const file = [...(event.dataTransfer?.files || [])].find(f => f.type.startsWith("image/"));
  if (file) {
    event.preventDefault();
    setAttachedFile(file);
  }
});

imageUpload.addEventListener("change", () => {
  const file = imageUpload.files[0];
  if (file) setAttachedFile(file);
});

byId("removeImage").addEventListener("click", () => {
  setAttachedFile(null);
  msgInput.focus();
});

for (const [btnId, menuId] of menuPairs) {
  byId(btnId).addEventListener("click", event => {
    event.stopPropagation();
    toggleMenu(btnId, menuId);
  });
}

document.addEventListener("click", event => {
  if (!event.target.closest(".popover-anchor")) {
    closeAllMenus();
  }
});

document.addEventListener("keydown", event => {
  if (event.ctrlKey && !event.altKey && !event.metaKey && event.key === ",") {
    event.preventDefault();
    openSettings();
  }
  if (event.key === "Escape") {
    closeAllMenus();
    closeMobileSidebar();
  }
});

byId("useContextBtn").addEventListener("click", () => {
  state.useContext = !state.useContext;
  syncToolbarLabels();
});

byId("refreshOptions").addEventListener("click", () => run(loadOptions));

byId("flexToggle").addEventListener("click", () => {
  state.flex = !state.flex;
  sessionStorage.setItem(flexPreference, state.flex ? "1" : "0");
  saveUiState({ flex: state.flex });
  syncToolbarLabels();
});

byId("retryPending").addEventListener("click", () => run(async () => {
  const pending = readPendingSubmission();
  if (!pending || busy) return;
  busy = true;
  syncSendStopButton();
  try {
    await submitTask(pending);
  } finally {
    busy = false;
    syncSendStopButton();
  }
}));

byId("discardPending").addEventListener("click", () => {
  sessionStorage.removeItem(pendingSubmission);
  syncPendingRetryBanner();
  errorEl.textContent = "";
});

historySearch.addEventListener("input", () => {
  searchQuery = historySearch.value;
  clearSearch.hidden = !searchQuery;
  ++historyRequest;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => run(refreshTasks), 200);
});

clearSearch.addEventListener("click", () => {
  historySearch.value = "";
  searchQuery = "";
  clearSearch.hidden = true;
  clearTimeout(searchTimer);
  run(refreshTasks);
  historySearch.focus();
});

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

async function showReview(id, page = 0) {
  const review = await api(`/api/tasks/${id}/review?${new URLSearchParams({page,scope:byId("reviewScope").value})}`);
  if (id !== taskId) return;
  displayedReview = {id, ...review};
  byId("reviewFindings").textContent = "";
  byId("reviewIndependent").disabled = !review.tip;
  const revisions = [
    `Branch ${review.branch}`, `Base ${review.base}`, `Task tip ${review.tip || "Pending checkpoint"}`,
  ];
  if (review.origin_head) revisions.push(`Origin HEAD ${review.origin_head}`);
  if (review.commits.length) revisions.push(`Commits\n${review.commits.join("\n")}`);
  if (review.diffstat) revisions.push(review.diffstat);
  byId("reviewDetails").textContent = revisions.join("\n\n");
  const canOpen = options?.local_open && review.has_worktree;
  const files = byId("reviewFiles");
  files.replaceChildren();
  for (const [label, paths] of [["Changed files", review.files], ["Binary files", review.binary]]) {
    if (!paths.length) continue;
    const list = document.createElement("pre");
    list.append(label);
    for (const path of paths) {
      list.append("\n", canOpen ? fileLink(path, path, { task_id: id, worktree: true }, undefined,
                                          byId("reviewError")) : path);
    }
    files.append(list);
  }
  byId("reviewOpenCode").hidden = !canOpen;
  byId("reviewOpenExplorer").hidden = !canOpen;
  byId("reviewMessage").textContent = review.truncated ? `${review.message} The preview is truncated.` : review.message;
  byId("reviewPatch").textContent = review.patch;
  byId("reviewPatch").hidden = !review.patch;
  byId("reviewPrevious").disabled = !review.page;
  byId("reviewNext").disabled = review.next_page === null;
  byId("reviewNext").textContent = review.next_page === null ? "Next page" : `Next page (${review.next_page + 1})`;
  byId("branchChat").disabled = !review.tip;
  byId("reviewApply").disabled = !review.can_apply;
  byId("reviewKeep").disabled = !["open", "ready", "kept", "empty", "blocked"].includes(review.state);
  byId("reviewDiscard").disabled = ["historical", "attention", "discarded", "applying", "discarding"].includes(review.state);
  byId("reviewError").textContent = "";
}

byId("reviewIndependent").onclick = async () => {
  const review = displayedReview;
  if (!window.confirm("Send the task request, checks, file and commit lists, diffstat and up to 96,000 characters of the pending patch to " +
      viewedTask.provider + " / " + review.review_model + " for an independent review?")) return;
  const out = byId("reviewFindings");
  out.textContent = "Reviewing…";
  try {
    const result = await api("/api/tasks/"+review.id+"/critique", {tip:review.tip, model:review.review_model});
    if (review !== displayedReview) return;
    const notes = [];
    if (result.partial) notes.push("Partial patch review");
    if (result.incomplete.length) notes.push("May be incomplete · " + result.incomplete.join(", "));
    if (result.omitted.length) notes.push("Omitted · " + result.omitted.join(", "));
    if (result.binary.length) notes.push("Binary contents unavailable · " + result.binary.join(", "));
    out.textContent = [...notes, result.text].join("\n\n");
  } catch (err) { out.textContent = err.message; }
};
byId("reviewScope").onchange = () => run(() => showReview(taskId));
byId("branchChat").onclick = () => {
  const from = taskId;
  reviewDialog.close();
  newChat(viewedTask.project);
  branchFrom = from;
  byId("chatTitle").textContent = "New branch · select Edit files to continue";
};
byId("reviewTask").addEventListener("click", () => run(async () => {
  byId("reviewScope").value = "pending";
  await showReview(taskId);
  if (displayedReview?.id === taskId && !reviewDialog.open) reviewDialog.showModal();
}));

for (const [control, action] of [["reviewOpenCode", "vscode"], ["reviewOpenExplorer", "explorer"]]) {
  byId(control).addEventListener("click", async () => {
    if (displayedReview?.id !== taskId) return;
    const error = byId("reviewError");
    error.textContent = "";
    try {
      await api("/api/open-local", { task_id: taskId, worktree: true, target: ".", action });
    } catch (failure) {
      error.textContent = failure.message;
    }
  });
}

for (const [control, direction] of [["reviewPrevious", -1], ["reviewNext", 1]]) {
  byId(control).addEventListener("click", () => run(async () => {
    const review = displayedReview;
    if (review) await showReview(review.id, review.page + direction);
  }));
}

for (const [control, action] of [["reviewApply", "apply"], ["reviewKeep", "keep"], ["reviewDiscard", "discard"]]) {
  byId(control).addEventListener("click", async () => {
    const review = displayedReview;
    if (!review || taskId !== review.id) return;
    if (action === "discard" && !window.confirm("Discard this task worktree and delete its task branch?")) return;
    const button = byId(control);
    button.disabled = true;
    try {
      await api(`/api/tasks/${review.id}/review`, {action, tip: review.tip, head: review.origin_head,
                                                confirmed: action === "discard"});
      await showReview(review.id);
      const task = await api(`/api/tasks/${review.id}`);
      if (taskId === review.id) updateUndoControls(task);
    } catch (error) {
      if (taskId === review.id) byId("reviewError").textContent = error.message;
      button.disabled = false;
    }
  });
}

byId("cleanupForm").addEventListener("submit", async event => {
  event.preventDefault();
  const days = Number(byId("cleanupDays").value);
  cleanupSelection = null;
  byId("cleanupConfirm").hidden = true;
  byId("cleanupError").textContent = "";
  try {
    const {candidates} = await api(`/api/worktree-cleanup?${new URLSearchParams({days})}`);
    cleanupSelection = {days, candidates};
    byId("cleanupPreview").textContent = candidates.map(entry => entry.branch).join("\n") || "No eligible worktrees.";
    byId("cleanupConfirm").hidden = !candidates.length;
  } catch (error) {
    byId("cleanupError").textContent = error.message;
  }
});

byId("cleanupConfirm").addEventListener("click", async () => {
  const selection = cleanupSelection;
  if (!selection || !window.confirm("Delete the listed worktrees and their task branches?")) return;
  cleanupSelection = null;
  byId("cleanupConfirm").hidden = true;
  try {
    const result = await api("/api/worktree-cleanup", {...selection, confirmed: true});
    byId("cleanupPreview").textContent = `Deleted ${result.removed.length} worktree(s).`;
    byId("cleanupError").textContent = result.errors.map(entry => entry.error).join("\n");
    await refreshTasks();
  } catch (error) {
    byId("cleanupError").textContent = error.message;
  }
});

byId("newChat").addEventListener("click", () => newChat());
function newChat(project = "") {
  branchFrom = null;
  state.project = project;
  state.mode = "read";
  if (options) syncAllMenusAndLabels();
  source?.close();
  source = null;
  taskId = null;
  viewedTask = null;
  answerWrap = null;
  answerRaw = "";
  conversation = crypto.randomUUID();
  sessionStorage.removeItem("voices-task");
  showEmptyChat();
  updateStatus("");
  closeMobileSidebar();
  renderTasks();
  msgInput.focus();
}

async function showMemory() {
  const panel = byId("memoryPanel");
  const context = {conversation,project:state.project};
  const records = await api("/api/memory?" + new URLSearchParams(context));
  if (conversation !== context.conversation) return;
  panel.replaceChildren(element("h2","","Memory"),
    element("p","","Saved notes are included with the selected model's next request. Leave blank to remove. Never store secrets."));
  for (const scope of ["conversation","project","personal"]) {
    if (scope === "project" && !context.project) continue;
    const entry = records.find(r => r.scope === scope);
    const area = element("textarea","chat-name");
    area.rows = 3;
    area.maxLength = 2000;
    area.value = entry?.body || "";
    const label = {personal:"Personal · all chats",conversation:"This conversation",project:"This project"}[scope];
    area.setAttribute("aria-label",label);
    const feedback = element("small","",entry ? "User · "+new Date(entry.modified*1000).toLocaleString() : "");
    panel.append(element("h3","",label),area,actionButton("Save","Save "+label,async () => {
      try {
        await api("/api/memory",{...context,scope,text:area.value},"PUT");
        feedback.textContent = area.value.trim() ? "Saved" : "Removed";
      } catch (error) { feedback.textContent = error.message; }
    }),feedback);
  }
  panel.append(actionButton("Close","Close memory",()=>panel.close()));
  panel.showModal();
}
byId("openMemory").onclick = () => run(showMemory);

async function showWorkflows(panel) {
  const jobs = await api("/api/schedules");
  panel.replaceChildren(element("h2","","Scheduled workflows"));
  const title = state.project ? projectName(state.project) : "Select a project";
  panel.append(element("p","",title + " · Read and search files · 16,000 tokens per run"));
  panel.append(element("p","","Runs while Voices is open. Missed intervals resume once on launch. Each run opens a separate chat."));
  const form = document.createElement("form");
  const prompt = document.createElement("textarea");
  prompt.placeholder = "What should Voices check?";
  prompt.maxLength = 4000;
  prompt.required = true;
  prompt.rows = 3;
  prompt.setAttribute("aria-label","Workflow instructions");
  const model = document.createElement("select");
  model.setAttribute("aria-label", "Scheduled model");
  const provider = document.createElement("select");
  provider.setAttribute("aria-label", "Scheduled provider");
  provider.add(new Option("Ollama", "ollama"));
  provider.add(new Option("Gemini · sends project data to Google", "gemini"));
  const tier = element("label", "", "Flex (50% off)");
  const flex = document.createElement("input");
  flex.type = "checkbox";
  tier.prepend(flex);
  function selectProvider() {
    const cloud = provider.value === "gemini";
    tier.hidden = !cloud;
    flex.checked = cloud;
    model.replaceChildren();
    for (const id of options?.models?.[provider.value] || []) model.add(new Option(id,id,false,id===state.model));
    save.disabled = !state.project || !model.value;
  }
  provider.onchange = selectProvider;
  function numberField(label,initial,max,min) {
    const input = document.createElement("input");
    input.type = "number";
    Object.assign(input,{min,max,value:initial,required:true});
    input.setAttribute("aria-label",label);
    return input;
  }
  const minutes = numberField("Every (minutes)",60,43200,5);
  const runs = numberField("Stop after (runs)",3,100,1);
  const save = element("button","btn-approve","Schedule read-only runs");
  save.type = "submit";
  selectProvider();
  form.className = "schedule-form";
  form.append(prompt,provider,model,tier);
  for (const input of [minutes,runs]) {
    const label = element("label","",input.getAttribute("aria-label"));
    label.append(input);
    form.append(label);
  }
  form.append(save);
  form.onsubmit = event => {
    event.preventDefault();
    save.disabled = true;
    run(async () => {
      try {
        await api("/api/schedules",{project:state.project,prompt:prompt.value,model:model.value,
          provider:provider.value,flex:flex.checked,minutes:minutes.valueAsNumber,runs:runs.valueAsNumber});
        await showWorkflows(panel);
      } finally {save.disabled = false;}
    });
  };
  panel.append(form);
  for (const job of jobs) {
    const next = job.state==="active" ? " · Next " + new Date(job.due*1000).toLocaleString() : "";
    panel.append(element("h3","",projectName(job.project)+" · "+job.state+" · "+job.provider+" / "+job.model+(job.flex ? " · Flex" : "")),
      element("p","",job.prompt),element("p","",job.remaining+" runs left"+next));
    panel.append(actionButton("Reuse","Load in this project",()=>{
      provider.value = job.provider;
      selectProvider();
      flex.checked = Boolean(job.flex);
      prompt.value=job.prompt;minutes.value=job.minutes;runs.value=Math.max(1,job.remaining);
      if ([...model.options].some(item=>item.value===job.model)) model.value=job.model;
      prompt.focus();
    }));
    if (job.outcome && job.outcome!=="unavailable") panel.append(actionButton("Last run · "+job.outcome,
      "Open latest task",()=>{panel.close();return openTask(job.last);}));
    if (job.outcome==="unavailable") panel.append(element("span","","Project or model unavailable"));
    if (job.state==="active") panel.append(actionButton("Stop schedule","Prevent future runs",async()=>{
      await api("/api/schedules/"+job.id+"/stop",{});await showWorkflows(panel);
    }));
  }
  panel.append(actionButton("Back","Back to jobs",showJobs),actionButton("Close","Close",()=>panel.close()));
}

async function showDiagnostics(panel) {
  const report=await api("/api/diagnostics");
  panel.replaceChildren(element("h2","","Local diagnostics"),element("p","","No prompts, file paths or tool arguments. Estimated USD costs use your configured rates."));
  const days=document.createElement("select");
  days.setAttribute("aria-label","Trace retention");
  for (const d of [0,1,7,14,30]) days.add(new Option(d ? "Keep "+d+(d===1 ? " day" : " days") : "Erase traces and disable",String(d),false,d===report.days));
  panel.append(days,actionButton("Apply","Apply retention",async()=>{
    await api("/api/diagnostics",{days:Number(days.value)});
    await showDiagnostics(panel);
  }),actionButton("Back","Back to jobs",showJobs),actionButton("Close","Close",()=>panel.close()));
  panel.append(element("pre","",report.entries.map(t=>[
    new Date(t.created*1000).toLocaleTimeString(),t.task.slice(0,8),t.kind,t.name,t.outcome,
    t.ms+" ms",t.tokens && t.tokens+" tok",t.cost!=null && "$"+t.cost.toFixed(5)
  ].filter(Boolean).join(" · ")).join("\n")||"No traces yet."));
}

async function showJobs() {
  const panel = byId("jobsPanel");
  const id = conversation;
  const {active,sessions,recent} = await api("/api/jobs?conversation=" + id);
  panel.replaceChildren(element("h2","","Jobs"),
    actionButton("Schedules","Scheduled workflows",()=>showWorkflows(panel)),
    actionButton("Diagnostics","Diagnostics and retention",()=>showDiagnostics(panel)),
    element("h3","","Active tasks"));
  if (!active.length) panel.append(element("p","","No active tasks."));
  for (const t of active) panel.append(actionButton(t.status + " · " + t.id.slice(0,8),"Open task",()=>{
    panel.close();
    return openTask(t.id);
  }));
  if (recent.length) panel.append(element("h3","","Recent tasks"));
  for (const t of recent) panel.append(actionButton(t.status + " · " + t.id.slice(0,8),"Open task",()=>{
    panel.close();
    return openTask(t.id);
  }));
  panel.append(element("h3","","Processes in this chat"));
  if (!sessions.length) panel.append(element("p","","No processes."));
  for (const job of sessions) {
    const runner = JSON.parse(job.runner);
    const path = "/api/jobs/" + id + "/" + job.id;
    const log = element("pre","","");
    const scope = runner.kind === "local" ? "Local · account permissions" :
      "Docker · /workspace · network " + (runner.network ? "on" : "off");
    panel.append(element("p","",scope + " · " + job.id.slice(0,8) + " · " + job.state),
      actionButton("Read log","Read log",async () => {log.textContent = (await api(path)).output;}));
    if (job.state === "running") panel.append(actionButton("Stop","Stop process",async () => {
      await api(path+"/stop",{});
      await showJobs();
    }));
    panel.append(log);
  }
  panel.append(actionButton("Refresh","Refresh jobs",showJobs),actionButton("Close","Close",()=>panel.close()));
  if (!panel.open) panel.showModal();
}
byId("openJobs").onclick = () => run(showJobs);

/* Initial Boot */
showEmptyChat();
syncSendStopButton();
if (window.matchMedia("(pointer: fine)").matches) msgInput.focus();
run(async () => {
  await loadOptions();
  syncPendingRetryBanner();
  const saved = sessionStorage.getItem("voices-task");
  if (saved) await openTask(saved);
});

// Give the new-chat screen priority and keep history off the startup path.
const loadHistory = () => {
  if (!historyRequest) run(refreshTasks);
};
if (window.requestIdleCallback) window.requestIdleCallback(loadHistory, { timeout: 500 });
else setTimeout(loadHistory, 0);
