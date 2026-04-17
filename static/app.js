const messagesEl = document.getElementById("messages");
const formEl = document.getElementById("chatForm");
const promptEl = document.getElementById("prompt");
const statusEl = document.getElementById("status");
const healthBtn = document.getElementById("healthBtn");
const themeBtn = document.getElementById("themeBtn");
const clearBtn = document.getElementById("clearBtn");
const fileSearchEl = document.getElementById("fileSearch");
const fileListEl = document.getElementById("fileList");
const refreshFilesBtn = document.getElementById("refreshFilesBtn");
const addContextBtn = document.getElementById("addContextBtn");
const previewFileBtn = document.getElementById("previewFileBtn");
const openInEditorBtn = document.getElementById("openInEditorBtn");
const saveFileBtn = document.getElementById("saveFileBtn");
const fileEditorEl = document.getElementById("fileEditor");
const commandInputEl = document.getElementById("commandInput");
const runCommandBtn = document.getElementById("runCommandBtn");
const commandOutputEl = document.getElementById("commandOutput");

const CHAT_STORAGE_KEY = "scalixcode_chat_messages_v1";
const THEME_STORAGE_KEY = "scalixcode_theme_v1";
const SYSTEM_PROMPT =
  "You are a senior coding agent. Provide concise, practical coding help. Prefer step-by-step fixes, mention edge cases, and provide runnable code.";

const messages = [
  {
    role: "system",
    content: SYSTEM_PROMPT,
  },
];

function setStatus(text, isError = false) {
  statusEl.textContent = text;
  statusEl.classList.toggle("error", isError);
}

function appendMessage(role, content) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = content;

  if (role === "assistant") {
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "copy-btn";
    copyBtn.textContent = "Copy";
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(content);
        setStatus("Copied response.");
      } catch (_err) {
        setStatus("Clipboard copy failed.", true);
      }
    });
    div.appendChild(copyBtn);
  }

  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function persistMessages() {
  const visibleMessages = messages.filter((msg) => msg.role !== "system");
  localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(visibleMessages));
}

function loadMessagesFromStorage() {
  const raw = localStorage.getItem(CHAT_STORAGE_KEY);
  if (!raw) {
    appendMessage("assistant", "ScalixCode UI is ready. Ask me any coding task.");
    return;
  }

  try {
    const stored = JSON.parse(raw);
    if (!Array.isArray(stored)) {
      throw new Error("Invalid chat history");
    }
    for (const item of stored) {
      if (!item || !item.role || !item.content) continue;
      messages.push({ role: item.role, content: item.content });
      appendMessage(item.role, item.content);
    }
    setStatus("Chat history restored.");
  } catch (_err) {
    appendMessage("assistant", "ScalixCode UI is ready. Ask me any coding task.");
  }
}

function applySavedTheme() {
  const saved = localStorage.getItem(THEME_STORAGE_KEY);
  if (saved === "alt") {
    document.body.classList.add("theme-alt");
  }
}

function toggleTheme() {
  const isAlt = document.body.classList.toggle("theme-alt");
  localStorage.setItem(THEME_STORAGE_KEY, isAlt ? "alt" : "default");
}

function clearChat() {
  messagesEl.innerHTML = "";
  messages.length = 0;
  messages.push({ role: "system", content: SYSTEM_PROMPT });
  localStorage.removeItem(CHAT_STORAGE_KEY);
  appendMessage("assistant", "Chat cleared. Ready for a new task.");
  setStatus("Cleared.");
}

function selectedFilePath() {
  return fileListEl.value || "";
}

async function loadFiles(query = "") {
  try {
    const params = new URLSearchParams({ limit: "100" });
    if (query) params.set("q", query);
    const res = await fetch(`/api/files?${params.toString()}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to fetch files");

    fileListEl.innerHTML = "";
    for (const path of data.files) {
      const option = document.createElement("option");
      option.value = path;
      option.textContent = path;
      fileListEl.appendChild(option);
    }
    setStatus(`Loaded ${data.files.length} files.`);
  } catch (err) {
    setStatus(err.message, true);
  }
}

async function readFile(path) {
  const params = new URLSearchParams({ path });
  const res = await fetch(`/api/read-file?${params.toString()}`);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Failed to read file");
  return data;
}

async function addFileContextToChat() {
  const path = selectedFilePath();
  if (!path) {
    setStatus("Select a file first.", true);
    return;
  }

  try {
    setStatus(`Reading ${path}...`);
    const data = await readFile(path);
    const clipped = data.content.length > 12000 ? `${data.content.slice(0, 12000)}\n...[truncated]` : data.content;
    const contextMessage = `Context file: ${path}\n\n\`\`\`\n${clipped}\n\`\`\``;
    messages.push({ role: "user", content: contextMessage });
    appendMessage("user", `[File Context Added] ${path}`);
    persistMessages();
    setStatus(`Added ${path} as context.`);
  } catch (err) {
    setStatus(err.message, true);
  }
}

async function previewFile() {
  const path = selectedFilePath();
  if (!path) {
    setStatus("Select a file first.", true);
    return;
  }

  try {
    const data = await readFile(path);
    const preview = data.content.length > 4000 ? `${data.content.slice(0, 4000)}\n...[truncated]` : data.content;
    commandOutputEl.textContent = `# ${path}\n\n${preview}`;
    setStatus(`Previewed ${path}.`);
  } catch (err) {
    setStatus(err.message, true);
  }
}

async function openSelectedFileInEditor() {
  const path = selectedFilePath();
  if (!path) {
    setStatus("Select a file first.", true);
    return;
  }
  try {
    setStatus(`Opening ${path}...`);
    const data = await readFile(path);
    fileEditorEl.value = data.content;
    setStatus(`Opened ${path} in editor.`);
  } catch (err) {
    setStatus(err.message, true);
  }
}

async function saveSelectedFileFromEditor() {
  const path = selectedFilePath();
  if (!path) {
    setStatus("Select a file first.", true);
    return;
  }
  const content = fileEditorEl.value;
  try {
    setStatus(`Saving ${path}...`);
    const res = await fetch("/api/write-file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, content }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Save failed");
    setStatus(`Saved ${path}. Backup created server-side.`);
  } catch (err) {
    setStatus(err.message, true);
  }
}

async function runCommand() {
  const command = commandInputEl.value.trim();
  if (!command) {
    setStatus("Enter a command first.", true);
    return;
  }

  setStatus(`Running command: ${command}`);
  commandOutputEl.textContent = "Running...";

  try {
    const res = await fetch("/api/run-command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ command }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Command failed");

    commandOutputEl.textContent = [
      `Exit code: ${data.exit_code}`,
      "",
      data.stdout ? `STDOUT:\n${data.stdout}` : "STDOUT:\n<empty>",
      "",
      data.stderr ? `STDERR:\n${data.stderr}` : "STDERR:\n<empty>",
    ].join("\n");
    setStatus("Command completed.");
  } catch (err) {
    commandOutputEl.textContent = String(err.message || err);
    setStatus(err.message, true);
  }
}

async function sendChat() {
  const userText = promptEl.value.trim();
  if (!userText) return;

  promptEl.value = "";
  appendMessage("user", userText);
  messages.push({ role: "user", content: userText });
  setStatus("Thinking...");

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages }),
    });
    const data = await res.json();

    if (!res.ok) {
      throw new Error(data.error || "Request failed");
    }

    appendMessage("assistant", data.answer);
    messages.push({ role: "assistant", content: data.answer });
    persistMessages();
    setStatus("Ready");
  } catch (err) {
    setStatus(err.message, true);
  }
}

async function checkHealth() {
  setStatus("Checking API...");
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    if (!res.ok || !data.ok) {
      throw new Error(data.message || "Health check failed");
    }
    setStatus(`Health OK: ${data.message}`);
  } catch (err) {
    setStatus(err.message, true);
  }
}

formEl.addEventListener("submit", async (event) => {
  event.preventDefault();
  await sendChat();
});

healthBtn.addEventListener("click", async () => {
  await checkHealth();
});

refreshFilesBtn.addEventListener("click", async () => {
  await loadFiles(fileSearchEl.value.trim());
});
addContextBtn.addEventListener("click", async () => {
  await addFileContextToChat();
});
previewFileBtn.addEventListener("click", async () => {
  await previewFile();
});
openInEditorBtn.addEventListener("click", async () => {
  await openSelectedFileInEditor();
});
saveFileBtn.addEventListener("click", async () => {
  await saveSelectedFileFromEditor();
});
runCommandBtn.addEventListener("click", async () => {
  await runCommand();
});
fileSearchEl.addEventListener("keydown", async (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    await loadFiles(fileSearchEl.value.trim());
  }
});
commandInputEl.addEventListener("keydown", async (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    await runCommand();
  }
});

themeBtn.addEventListener("click", toggleTheme);
clearBtn.addEventListener("click", clearChat);

applySavedTheme();
loadMessagesFromStorage();
loadFiles();
