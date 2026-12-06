"use strict";

const $ = (selector) => document.querySelector(selector);
const state = {sessionId: null, sessions: [], busy: false, abort: null, health: null, toastTimer: null, selectionVersion: 0};
const TOOL_NAMES = {query_weather: "查询目的地天气", get_weather_tips: "整理季节出行建议", search_places: "查找真实地点", plan_route: "规划出行路线", write_file: "保存旅行计划", list_files: "查看行程文件", knowledge_search: "检索你的旅行资料"};
const TOOL_ICONS = {query_weather: "weather", get_weather_tips: "weather", search_places: "pin", plan_route: "map", write_file: "file", list_files: "file", knowledge_search: "book"};
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[char]));

function safeURL(url) {
  if (typeof url !== "string") return null;
  if (/^\/api\/files\/[a-f0-9-]+\/[^?#]+$/i.test(url)) return url;
  try {
    const parsed = new URL(url);
    return ["https:", "http:"].includes(parsed.protocol) ? parsed.href : null;
  } catch { return null; }
}

function inlineMarkdown(text) {
  let value = escapeHTML(text);
  value = value.replace(/\[([^\]]+)\]\(([^\s)]+)\)/g, (_match, label, url) => {
    const decoded = url.replace(/&amp;/g, "&");
    const safe = safeURL(decoded);
    return safe ? `<a href="${escapeHTML(safe)}" target="_blank" rel="noopener noreferrer">${label}</a>` : label;
  });
  value = value.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  return value.replace(/`([^`\n]+)`/g, "<code>$1</code>");
}

function markdown(text) {
  let inCode = false, code = [], output = [];
  for (const line of String(text).split("\n")) {
    if (/^\s*```/.test(line)) {
      if (inCode) { output.push(`<pre><code>${escapeHTML(code.join("\n"))}</code></pre>`); code = []; }
      inCode = !inCode;
      continue;
    }
    if (inCode) { code.push(line); continue; }
    if (!line.trim()) { output.push("<div style=\"height:5px\"></div>"); continue; }
    let match;
    if ((match = line.match(/^(#{1,4})\s+(.+)$/))) {
      const level = Math.max(2, match[1].length);
      output.push(`<h${level}>${inlineMarkdown(match[2])}</h${level}>`);
    } else if ((match = line.match(/^\s*(?:[-*•]|(\d+)[.)、])\s+(.+)$/))) {
      output.push(`<div class="md-bullet"><span>${match[1] ? escapeHTML(match[1]) + "." : "•"}</span><span>${inlineMarkdown(match[2])}</span></div>`);
    } else if (line.startsWith("> ")) {
      output.push(`<blockquote>${inlineMarkdown(line.slice(2))}</blockquote>`);
    } else if (/^\s*[-*_]{3,}\s*$/.test(line)) {
      output.push("<hr style=\"border:0;border-top:1px solid #e8ecf4;margin:16px 0\">");
    } else { output.push(`<p>${inlineMarkdown(line)}</p>`); }
  }
  if (code.length) output.push(`<pre><code>${escapeHTML(code.join("\n"))}</code></pre>`);
  return output.join("");
}

function toast(message) {
  clearTimeout(state.toastTimer);
  $("#toast").textContent = message;
  $("#toast").classList.add("visible");
  state.toastTimer = setTimeout(() => $("#toast").classList.remove("visible"), 4200);
}

async function api(url, options = {}) {
  const headers = {...(options.body && !(options.body instanceof FormData) ? {"Content-Type": "application/json"} : {}), ...options.headers};
  const response = await fetch(url, {...options, headers});
  let body;
  try { body = await response.json(); } catch { throw new Error("服务没有返回有效结果，请检查连接后重试。"); }
  if (!response.ok) throw new Error(body.error?.message || `请求未完成（${response.status}）`);
  return body;
}

function setBusy(busy) {
  state.busy = busy;
  $("#message-input").disabled = busy;
  $("#send-button").hidden = busy;
  $("#stop-button").hidden = !busy;
  $("#new-session").disabled = busy;
  $("#send-button").disabled = busy || !$("#message-input").value.trim();
  document.querySelectorAll(".session-select,.session-delete").forEach((button) => { button.disabled = busy; });
}

function scrollBottom() {
  const container = $("#chat-scroll");
  container.scrollTop = container.scrollHeight;
}

function addMessage(role, text = "", pending = false) {
  $("#welcome").hidden = true;
  const node = document.createElement("article");
  node.className = `message ${role}`;
  node.innerHTML = `<div class="message-avatar">${role === "user" ? "我" : icon("compass")}</div><div class="message-body"><div class="message-label"><span>${role === "user" ? "你" : "行旅助手"}</span>${role === "assistant" ? '<button class="copy-button" type="button">复制内容</button>' : ""}</div><div class="tool-events"></div><div class="message-content"></div><div class="source-tags"></div></div>`;
  node._text = text;
  node.querySelector(".message-content").innerHTML = pending ? '<div class="typing"><i></i><i></i><i></i></div>' : markdown(text);
  node.querySelector(".copy-button")?.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(node._text); toast("已复制旅行建议"); } catch { toast("浏览器未授权剪贴板，请手动选择内容复制。"); }
  });
  $("#messages").appendChild(node);
  scrollBottom();
  return node;
}

function renderSessionList() {
  $("#session-count").textContent = state.sessions.length;
  const list = $("#session-list");
  list.replaceChildren();
  if (!state.sessions.length) { list.innerHTML = '<p class="subtle">新旅程，等你来开启</p>'; return; }
  for (const session of state.sessions) {
    const row = document.createElement("div");
    row.className = "session-row" + (session.id === state.sessionId ? " active" : "");
    row.innerHTML = `<button class="session-select" title="${escapeHTML(session.title)}">${icon("chat")}<span>${escapeHTML(session.title)}</span></button><button class="session-delete" aria-label="删除旅程 ${escapeHTML(session.title)}" title="删除旅程">${icon("trash")}</button>`;
    row.querySelector(".session-select").addEventListener("click", () => {
      if (!state.busy) selectSession(session.id).catch((error) => toast(error.message));
    });
    row.querySelector(".session-delete").addEventListener("click", async () => {
      if (state.busy || !window.confirm(`删除「${session.title}」及其对话和知识库资料？已导出的文件会保留在本地。`)) return;
      try {
        await api(`/api/sessions/${session.id}`, {method: "DELETE"});
        if (state.sessionId === session.id) state.sessionId = null;
        await refreshSessions();
        if (!state.sessionId) {
          if (state.sessions.length) await selectSession(state.sessions[0].id);
          else await createSession();
        }
        toast("旅程已删除");
      } catch (error) { toast(error.message); }
    });
    list.appendChild(row);
  }
  if (state.busy) setBusy(true);
}

async function refreshSessions() {
  const body = await api("/api/sessions");
  state.sessions = body.sessions;
  renderSessionList();
  const current = state.sessions.find((item) => item.id === state.sessionId);
  $("#current-title").textContent = current?.title || "新旅程";
}

function resetDestination() {
  $("#destination-name").textContent = "你的下一站";
  $("#destination-detail").textContent = "聊聊想去的地方，我们一起出发。";
}

function setReview(id) {
  state.reviewId = id || null;
  $("#review-actions").hidden = !id;
}

async function selectSession(id) {
  if (state.busy) return;
  const selectionVersion = ++state.selectionVersion;
  const session = await api(`/api/sessions/${id}`);
  if (selectionVersion !== state.selectionVersion || state.busy) return;
  state.sessionId = id;
  setReview(session.review_id);
  localStorage.setItem("xinglv-session", id);
  $("#messages").replaceChildren();
  $("#welcome").hidden = session.messages.length > 0;
  $("#current-title").textContent = session.title;
  $("#knowledge-results").replaceChildren();
  $("#document-list").replaceChildren();
  $("#file-list").replaceChildren();
  $("#documents-count").textContent = "正在加载…";
  $("#files-count").textContent = "0";
  $("#upload-status").textContent = "";
  resetDestination();
  for (const message of session.messages) addMessage(message.role, message.content);
  renderSessionList();
  $("#sidebar").classList.remove("open");
  await Promise.all([refreshDocuments(), refreshFiles()]);
  if (state.sessionId === id && !session.messages.length) $("#chat-scroll").scrollTop = 0;
}

async function createSession() {
  if (state.busy) return;
  const session = await api("/api/sessions", {method: "POST", body: JSON.stringify({title: "新旅程"})});
  await refreshSessions();
  await selectSession(session.id);
  $("#message-input").value = "";
  $("#message-input").focus();
}

function toolStart(node, data) {
  const detail = data.args?.city || data.args?.query || (data.args?.origin ? `${data.args.origin} → ${data.args.destination}` : data.args?.filename || "");
  const event = document.createElement("div");
  event.className = "tool-event working";
  event.dataset.tool = data.name;
  event.textContent = (TOOL_NAMES[data.name] || data.name) + (detail ? ` · ${String(detail).slice(0, 55)}` : "");
  node.querySelector(".tool-events").appendChild(event);
  scrollBottom();
}

function toolEnd(node, data) {
  const events = [...node.querySelectorAll(".tool-event.working")];
  const event = events.find((item) => item.dataset.tool === data.name);
  let payload;
  try { payload = JSON.parse(data.result); } catch { payload = null; }
  if (event) {
    event.classList.remove("working");
    const failed = payload?.ok === false;
    event.classList.toggle("failed", failed);
    event.innerHTML = icon(failed ? "chat" : "check") + escapeHTML((TOOL_NAMES[data.name] || data.name) + (failed ? " · 暂未取得结果" : " · 已完成"));
  }
  if (payload?.ok && data.name === "query_weather") {
    $("#destination-name").textContent = payload.city;
    $("#destination-detail").textContent = `${payload.current.condition} · ${payload.current.temperature_c}°C · 当地 ${payload.current.time.replace("T", " ")}`;
  } else if (payload?.ok && data.name === "plan_route") {
    $("#destination-name").textContent = `${payload.origin.name} → ${payload.destination.name}`;
    $("#destination-detail").textContent = `${payload.mode === "walking" ? "步行" : "驾车"}约 ${payload.distance_km} km · ${payload.duration_minutes} 分钟，不含实时交通`;
  }
  scrollBottom();
}

function renderSources(node, sources) {
  const container = node.querySelector(".source-tags");
  container.replaceChildren();
  const seen = new Set();
  for (const source of sources || []) {
    const key = source.url || source.document_id || source.title;
    if (seen.has(key)) continue;
    seen.add(key);
    const url = safeURL(source.url);
    const tag = document.createElement(url ? "a" : "span");
    tag.className = "source-tag";
    tag.textContent = source.citation ? `${source.citation} · ${source.title}` : source.title;
    if (url) { tag.href = url; tag.target = "_blank"; tag.rel = "noopener noreferrer"; }
    container.appendChild(tag);
  }
}

async function sendMessage(event) {
  event?.preventDefault();
  const input = $("#message-input"), message = input.value.trim();
  if (!message || state.busy || !state.sessionId) return;
  input.value = "";
  input.style.height = "auto";
  addMessage("user", message);
  const node = addMessage("assistant", "", true);
  setBusy(true);
  state.abort = new AbortController();
  let completed = false, reportedError = false;
  const onEvent = (type, data) => {
    if (type === "session") return;
    if (type === "plan_check") {
      const check = document.createElement("div");
      check.className = "tool-event";
      check.textContent = data.passed ? "行程约束校验通过" : "草案需要调整 · " + data.issues.join("，");
      node.querySelector(".tool-events").appendChild(check);
    } else if (type === "tool_start") toolStart(node, data);
    else if (type === "tool_end") toolEnd(node, data);
    else if (type === "token") {
      node._text += data.text;
      node.querySelector(".message-content").innerHTML = markdown(node._text);
      scrollBottom();
    } else if (type === "done") {
      completed = true;
      setReview(data.review_id);
      node._text = data.content;
      node.querySelector(".message-content").innerHTML = markdown(data.content || "本次没有生成文本，请换个方式告诉我你的计划。");
      renderSources(node, data.sources);
    } else if (type === "error") {
      reportedError = true;
      throw new Error(data.message || "本次请求未完成，请稍后重试。");
    }
  };
  try {
    const response = await fetch("/api/chat/stream", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({session_id: state.sessionId, review_id: state.reviewId, message}), signal: state.abort.signal,
    });
    if (!response.ok) {
      let error;
      try { error = await response.json(); } catch { error = {}; }
      throw new Error(error.error?.message || "助手暂时无法连接，请稍后重试。");
    }
    if (!response.body) throw new Error("浏览器不支持流式响应，请换用较新的浏览器。");
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = "";
    const parseBlock = (block) => {
      let type = "message", lines = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) type = line.slice(6).trim();
        else if (line.startsWith("data:")) lines.push(line.slice(5).trimStart());
      }
      if (lines.length) onEvent(type, JSON.parse(lines.join("\n")));
    };
    while (true) {
      const {value, done} = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), {stream: !done}).replace(/\r\n/g, "\n");
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        parseBlock(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
      }
      if (done) break;
    }
    if (buffer.trim()) parseBlock(buffer);
    if (!completed && !reportedError) throw new Error("连接已中断，本次内容尚未完整保存，请重试。");
  } catch (error) {
    state.abort?.abort();
    node.classList.add("error");
    const text = error.name === "AbortError" ? "已停止生成。你可以调整问题后再出发。" : error.message;
    node._text = text;
    node.querySelector(".message-content").innerHTML = markdown(text);
    node.querySelectorAll(".tool-event.working").forEach((item) => { item.classList.remove("working"); item.classList.add("failed"); });
  } finally {
    state.abort = null;
    setBusy(false);
    try { await Promise.all([refreshSessions(), refreshDocuments(), refreshFiles()]); } catch (error) { toast(error.message); }
    scrollBottom();
    input.focus();
  }
}

async function refreshDocuments() {
  const sessionId = state.sessionId;
  if (!sessionId) return;
  const {documents} = await api(`/api/knowledge/documents?session_id=${sessionId}`);
  if (state.sessionId !== sessionId) return;
  const list = $("#document-list");
  $("#documents-count").textContent = `${documents.length} 份`;
  list.replaceChildren();
  if (!documents.length) {
    list.innerHTML = `<div class="empty-state">${icon("book")}<p>好的旅行，也有自己的参考书</p><small>添加第一份资料，让行程更懂你</small></div>`;
    return;
  }
  for (const document of documents) {
    const item = window.document.createElement("div");
    item.className = "document-item";
    item.innerHTML = `${icon("file")}<div><strong title="${escapeHTML(document.title)}">${escapeHTML(document.title)}</strong><small>${document.chunks} 个知识片段 · ${new Date(document.created_at).toLocaleDateString("zh-CN")}</small></div><button class="icon-button" title="删除这份资料" aria-label="删除 ${escapeHTML(document.title)}">${icon("trash")}</button>`;
    item.querySelector("button").addEventListener("click", async () => {
      if (state.sessionId !== sessionId) return;
      if (!window.confirm(`从当前旅程的知识库删除「${document.title}」？`)) return;
      try {
        await api(`/api/knowledge/documents/${document.id}?session_id=${sessionId}`, {method: "DELETE"});
        if (state.sessionId !== sessionId) return;
        await refreshDocuments();
        $("#knowledge-results").replaceChildren();
        toast("资料及其知识片段已删除");
      } catch (error) { toast(error.message); }
    });
    list.appendChild(item);
  }
}

async function refreshFiles() {
  const sessionId = state.sessionId;
  if (!sessionId) return;
  const {files} = await api(`/api/files?session_id=${sessionId}`);
  if (state.sessionId !== sessionId) return;
  const list = $("#file-list");
  $("#files-count").textContent = files.length;
  list.replaceChildren();
  if (!files.length) { list.innerHTML = `<div class="empty-state">${icon("file")}<p>把行程放进口袋</p><small>让助手保存计划，随时下载带走</small></div>`; return; }
  for (const file of files) {
    const item = document.createElement("div");
    item.className = "file-item";
    item.innerHTML = `${icon("file")}<div><strong>${escapeHTML(file.filename)}</strong><small>${file.size < 1024 ? file.size + " B" : (file.size / 1024).toFixed(1) + " KB"} · UTF-8</small></div>`;
    const url = safeURL(file.download_url);
    if (url) {
      const link = document.createElement("a");
      link.className = "icon-button"; link.href = url; link.download = file.filename;
      link.title = "下载文件"; link.setAttribute("aria-label", `下载 ${file.filename}`); link.innerHTML = icon("download");
      item.appendChild(link);
    }
    list.appendChild(item);
  }
}

async function uploadFile(file) {
  if (!file || !state.sessionId) return;
  const status = $("#upload-status");
  status.classList.remove("error");
  if (!/\.(txt|md|pdf)$/i.test(file.name)) { status.textContent = "请选择 TXT、Markdown 或 PDF 文件。"; status.classList.add("error"); return; }
  if (file.size > 10 * 1024 * 1024) { status.textContent = "文件不能超过 10 MB。"; status.classList.add("error"); return; }
  const sessionId = state.sessionId;
  $("#upload-zone").classList.add("uploading");
  $("#file-input").disabled = true;
  status.textContent = "正在提取文本、生成向量并写入知识库…";
  const form = new FormData(); form.append("session_id", sessionId); form.append("file", file);
  try {
    const result = await api("/api/knowledge/documents", {method: "POST", body: form});
    if (state.sessionId === sessionId) {
      status.textContent = `已添加「${result.title}」，共 ${result.chunks} 个可检索的知识片段。`;
      await refreshDocuments();
    }
    toast("资料已写入当前旅程的知识库");
    await refreshHealth(false);
  } catch (error) { if (state.sessionId === sessionId) { status.textContent = error.message; status.classList.add("error"); } }
  finally { $("#upload-zone").classList.remove("uploading"); $("#file-input").disabled = false; $("#file-input").value = ""; }
}

async function searchKnowledge(event) {
  event.preventDefault();
  const query = $("#knowledge-query").value.trim();
  const sessionId = state.sessionId;
  if (!query || !sessionId) return;
  const results = $("#knowledge-results");
  results.textContent = "正在检索…";
  try {
    const body = await api("/api/knowledge/search", {method: "POST", body: JSON.stringify({session_id: sessionId, query, k: 3})});
    if (state.sessionId !== sessionId) return;
    results.replaceChildren();
    if (!body.matches.length) { results.innerHTML = '<div class="knowledge-match">当前旅程还没有可检索的资料，请先添加文档。</div>'; return; }
    for (const match of body.matches) {
      const node = document.createElement("div"); node.className = "knowledge-match";
      node.innerHTML = `<strong>${escapeHTML(match.citation)} · ${escapeHTML(match.title)}</strong><p>${escapeHTML(match.content.slice(0, 500))}${match.content.length > 500 ? "…" : ""}</p><small>相似度 ${match.score.toFixed(3)}</small>`;
      results.appendChild(node);
    }
  } catch (error) { if (state.sessionId === sessionId) results.innerHTML = `<div class="knowledge-match">${escapeHTML(error.message)}</div>`; }
}

async function refreshHealth(check = true) {
  try {
    const health = await api(`/api/health?check=${check}`);
    state.health = health;
    const services = Object.values(health.mcp), available = services.filter((service) => service.status === "connected").length;
    const ready = health.agent_ready;
    $("#global-status").textContent = ready ? `DeepSeek Flash · ${available} 项服务已连接` : "助手需要配置模型";
    $("#global-dot").className = "status-dot" + (ready ? "" : " error");
    const kbStatus = health.milvus.status;
    $("#kb-status").textContent = kbStatus === "connected" ? "已连接" : kbStatus === "unavailable" ? "暂未连接" : "待检测";
    $("#kb-status").className = "pill " + kbStatus;
    const toolList = $("#tool-list");
    toolList.replaceChildren();
    const entries = [
      ["weather", "天气查询", "Open-Meteo · 无需密钥", "weather"],
      ["maps", "地点与路线", health.configured.amap ? "高德地图" : "OpenStreetMap / OSRM", "map"],
      ["files", "旅行文件", "当前旅程独立保存", "file"],
      ["knowledge", "资料知识库", "BAAI/bge-m3 · Milvus", "book"],
    ];
    for (const [name, title, subtitle, image] of entries) {
      const connected = name === "knowledge" ? kbStatus === "connected" : health.mcp[name]?.status === "connected";
      const node = document.createElement("div"); node.className = "document-item";
      node.innerHTML = `${icon(image)}<div><strong>${title}</strong><small>${subtitle}</small></div><span class="status-dot${connected ? "" : " pending"}"></span>`;
      toolList.appendChild(node);
    }
  } catch (error) {
    $("#global-status").textContent = "连接暂不可用";
    $("#global-dot").className = "status-dot error";
    if (check) toast(error.message);
  }
}

document.querySelectorAll("[data-prompt]").forEach((button) => button.addEventListener("click", () => {
  if (state.busy) return;
  $("#message-input").value = button.dataset.prompt;
  $("#message-input").dispatchEvent(new Event("input"));
  $("#message-input").focus();
}));
document.querySelectorAll("[data-tab]").forEach((button) => button.addEventListener("click", () => {
  document.querySelectorAll("[data-tab]").forEach((item) => { item.classList.toggle("active", item === button); item.setAttribute("aria-selected", String(item === button)); });
  document.querySelectorAll(".tab-content").forEach((panel) => { panel.hidden = panel.id !== `tab-${button.dataset.tab}`; });
}));
$("#chat-form").addEventListener("submit", sendMessage);
document.querySelectorAll("[data-review]").forEach((button) => button.addEventListener("click", () => {
  if (state.busy || !state.reviewId) return;
  $("#message-input").value = button.dataset.review;
  sendMessage();
}));
$("#stop-button").addEventListener("click", () => state.abort?.abort());
$("#new-session").addEventListener("click", () => createSession().catch((error) => toast(error.message)));
$("#health-refresh").addEventListener("click", () => refreshHealth(true));
$("#menu-toggle").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
$("#message-input").addEventListener("input", (event) => {
  $("#send-button").disabled = state.busy || !event.target.value.trim();
  event.target.style.height = "auto";
  event.target.style.height = Math.min(event.target.scrollHeight, 160) + "px";
});
$("#message-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); sendMessage(); }
});
document.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "n") { event.preventDefault(); if (!state.busy) createSession().catch((error) => toast(error.message)); }
});
$("#file-input").addEventListener("change", (event) => uploadFile(event.target.files[0]));
for (const name of ["dragenter", "dragover"]) $("#upload-zone").addEventListener(name, (event) => { event.preventDefault(); $("#upload-zone").classList.add("dragging"); });
for (const name of ["dragleave", "drop"]) $("#upload-zone").addEventListener(name, (event) => { event.preventDefault(); $("#upload-zone").classList.remove("dragging"); });
$("#upload-zone").addEventListener("drop", (event) => { if (!$("#file-input").disabled) uploadFile(event.dataTransfer.files[0]); });
$("#knowledge-search-form").addEventListener("submit", searchKnowledge);

(async function initialize() {
  refreshHealth(true);
  try {
    await refreshSessions();
    const remembered = localStorage.getItem("xinglv-session");
    const existing = state.sessions.find((session) => session.id === remembered) || state.sessions[0];
    if (existing) await selectSession(existing.id);
    else await createSession();
  } catch (error) { toast(error.message); $("#session-list").innerHTML = '<p class="subtle">未能加载旅程，请检查服务后刷新页面。</p>'; }
})();
