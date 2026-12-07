"""Generation Lab single-page UI (dev-only, loopback by default).

The generated page is always rendered in a sandboxed iframe without
``allow-same-origin``. The lab token lives only in this document; the
sandboxed artifact cannot read it or the API-key fields.
"""

HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>璇玑 Generation Lab</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  :root { color-scheme: dark; }
  body { font: 13px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: #12121c; color: #e8e8f0; height: 100vh; overflow: hidden; }
  header { height: 46px; display: flex; align-items: center; justify-content: space-between;
    padding: 0 16px; background: #1a1a2e; border-bottom: 1px solid #2b2b45; }
  header strong { color: #ff5c77; font-size: 15px; }
  .hint { color: #8b8ba7; font-size: 11px; }
  .status { color: #8b8ba7; font-size: 12px; }
  #qemuStatus { white-space: pre-wrap; }
  main { display: flex; height: calc(100vh - 46px); }
  .left { width: 430px; min-width: 360px; overflow: auto; padding: 12px;
    border-right: 1px solid #2b2b45; background: #161624; }
  .right { flex: 1; display: flex; flex-direction: column; min-width: 0; background: #0e0e16; }
  .history { width: 260px; overflow: auto; padding: 12px; border-left: 1px solid #2b2b45;
    background: #131320; }
  .card { background: #1b1b2d; border: 1px solid #2b2b45; border-radius: 8px;
    padding: 10px; margin-bottom: 10px; }
  label { display: block; color: #9a9ab8; font-size: 11px; text-transform: uppercase;
    letter-spacing: .04em; margin-bottom: 5px; }
  input, select, textarea { width: 100%; background: #0f0f1a; color: #e8e8f0;
    border: 1px solid #2b2b45; border-radius: 6px; padding: 8px; font: inherit; }
  input:focus, select:focus, textarea:focus { outline: none; border-color: #ff5c77; }
  textarea { resize: vertical; font-family: "SF Mono", Monaco, monospace; font-size: 12px;
    line-height: 1.5; }
  #prompt { min-height: 70px; }
  #systemPrompt { min-height: 140px; }
  .row { display: flex; gap: 8px; align-items: center; }
  .row > * { flex: 1; }
  .row > button, .row > .hint { flex: 0 0 auto; }
  button { background: #26304d; color: #dfe6ff; border: 1px solid #34405f;
    border-radius: 6px; padding: 8px 12px; font: inherit; cursor: pointer; }
  button:hover { background: #31406a; }
  button:disabled { opacity: .45; cursor: not-allowed; }
  button.primary { background: #ff5c77; border-color: #ff5c77; color: #fff; font-weight: 600; }
  button.primary:hover { background: #e14a63; }
  button.small { padding: 4px 8px; font-size: 11px; }
  .tabs { padding: 8px 12px; background: #14141f; border-bottom: 1px solid #2b2b45; }
  .tabs button { background: transparent; border: 1px solid #2b2b45; color: #8b8ba7; }
  .tabs button.active { background: #ff5c77; border-color: #ff5c77; color: #fff; }
  #preview { flex: 1; width: 100%; border: none; background: #fff; }
  #source { flex: 1; display: none; overflow: auto; padding: 12px; margin: 0;
    background: #0f0f1a; font: 12px/1.55 "SF Mono", Monaco, monospace; white-space: pre-wrap;
    word-break: break-word; }
  .result { background: #0f0f1a; border: 1px solid #2b2b45; border-radius: 6px;
    padding: 10px; max-height: 220px; overflow: auto; white-space: pre-wrap;
    font: 11px/1.5 "SF Mono", Monaco, monospace; color: #b8c0d8; }
  .result.error { border-color: #ff5c77; color: #ff8d9e; }
  .lint { list-style: none; margin-top: 8px; display: grid; gap: 4px; }
  .lint li { font-size: 11px; padding: 4px 6px; border-radius: 4px; background: #232338; }
  .lint li.warning { color: #ffcf7a; }
  .lint li.error { color: #ff8d9e; }
  .lint li.info { color: #8fb8ff; }
  details summary { cursor: pointer; color: #9a9ab8; font-size: 12px; margin-bottom: 8px; }
  .run { width: 100%; text-align: left; margin-bottom: 6px; background: #1b1b2d; }
  .run.outcome-error { border-color: #ff5c77; }
  .run .meta { display: block; color: #8b8ba7; font-size: 10px; margin-top: 2px; }
  .modes { display: flex; gap: 6px; }
  .modes button { padding: 5px 10px; }
  .modes button.active { background: #ff5c77; border-color: #ff5c77; color: #fff; }
  .editor-left { width: 290px; min-width: 250px; overflow: auto; padding: 12px;
    border-right: 1px solid #2b2b45; background: #161624; }
  .editor-center { flex: 1; display: flex; flex-direction: column; min-width: 0;
    background: #0e0e16; }
  .editor-right { width: 360px; min-width: 320px; overflow: auto; padding: 12px;
    border-left: 1px solid #2b2b45; background: #131320; }
  #specPreview { flex: 1; width: 100%; border: none; background: #fff; }
  .part-button { width: 100%; text-align: left; margin-bottom: 4px; background: #1b1b2d; }
  .part-button.active { border-color: #ff5c77; }
  .metric-row { display: grid; grid-template-columns: 1fr 64px 44px auto; gap: 4px;
    margin-bottom: 4px; }
  .timeline-row { display: grid; grid-template-columns: 72px 1fr auto; gap: 4px;
    margin-bottom: 4px; }
  .metric-row input, .timeline-row input { padding: 4px; font-size: 11px; }
  .geometry-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; }
  .geometry-grid input { padding: 4px; font-size: 11px; }
  .checkbox-row { display: flex; gap: 10px; flex-wrap: wrap; font-size: 11px;
    color: #b8c0d8; }
  .checkbox-row label { display: flex; align-items: center; gap: 4px;
    text-transform: none; margin: 0; }
  .checkbox-row input { width: auto; }
  .color-input { height: 30px; padding: 2px; }
  .hidden { display: none !important; }
  @media (max-width: 1100px) { .history { display: none; } .left { width: 50%; } }
</style>
</head>
<body>
<header>
  <div style="display:flex;align-items:center;gap:14px;">
    <strong>璇玑 Generation Lab</strong>
    <div class="modes">
      <button class="active" data-mode="generate">生成</button>
      <button data-mode="editor">Spec 编辑器</button>
    </div>
  </div>
  <div class="status" id="status">就绪</div>
</header>
<main id="generate-view">
  <section class="left">
    <div class="card">
      <label>Profile</label>
      <div class="row">
        <select id="profile"></select>
        <button class="small" id="loadProfile">加载提示词</button>
      </div>
      <div class="hint" id="profileMeta" style="margin-top:6px;">加载中…</div>
    </div>

    <div class="card">
      <label>用户请求</label>
      <textarea id="prompt">生成一个三维能量核心分析工作台，包含能量核心、冷却系统、控制面板，支持爆炸视图和部件拾取</textarea>
    </div>

    <div class="card">
      <div class="row" style="margin-bottom:6px;">
        <label style="margin:0;">系统提示词</label>
        <span class="hint" id="tokenEstimate"></span>
        <button class="small" id="lintBtn">Lint</button>
      </div>
      <textarea id="systemPrompt" placeholder="留空使用所选 profile 的提示词"></textarea>
      <ul class="lint" id="lint"></ul>
    </div>

    <details class="card">
      <summary>模型配置</summary>
      <div class="row">
        <div><label>Provider</label>
          <select id="provider">
            <option value="anthropic">Anthropic</option>
            <option value="openai">OpenAI Compatible</option>
          </select></div>
        <div><label>模型</label><input id="model" value="deepseek-chat"></div>
      </div>
      <label style="margin-top:8px;">Base URL</label>
      <input id="baseUrl" value="https://api.deepseek.com/anthropic">
      <div class="row" style="margin-top:8px;">
        <div><label>API Key</label><input type="password" id="apiKey" autocomplete="off"></div>
        <div><label>Auth Token</label><input type="password" id="authToken" autocomplete="off"></div>
      </div>
      <div class="row" style="margin-top:8px;">
        <div><label>Max Tokens</label><input type="number" id="maxTokens" value="8192"></div>
        <div><label>Timeout(s)</label><input type="number" id="timeout" value="60"></div>
      </div>
    </details>

    <div class="row" style="margin: 12px 0;">
      <button class="primary" id="generateBtn">生成页面</button>
      <button id="qemuBtn" disabled>发送到 QEMU</button>
      <button id="clearBtn">清空</button>
    </div>
    <div id="qemuStatus" class="hint" style="margin-bottom:10px;"></div>
    <pre class="result" id="result">等待生成…</pre>
    <div class="hint" id="meta" style="margin-top:8px;"></div>
  </section>

  <section class="right">
    <div class="tabs row">
      <button class="active" data-tab="preview">预览</button>
      <button data-tab="source">源码</button>
      <span class="hint" style="text-align:right;">iframe sandbox: no same-origin</span>
    </div>
    <iframe id="preview" sandbox="allow-scripts allow-pointer-lock" title="sandboxed preview"></iframe>
    <pre id="source" class="hidden"></pre>
  </section>

  <aside class="history">
    <div class="row" style="margin-bottom:8px;">
      <strong style="font-size:12px;">运行历史</strong>
      <button class="small" id="refreshRuns">刷新</button>
    </div>
    <div id="runs" class="hint">暂无运行</div>
  </aside>
</main>

<main id="editor-view" class="hidden">
  <section class="editor-left">
    <div class="card">
      <label>Spec 来源</label>
      <select id="specSource"></select>
      <div class="row" style="margin-top:6px;">
        <button id="loadSpec" class="small">加载</button>
        <button id="newSpec" class="small">默认 / 新草稿</button>
      </div>
    </div>
    <div class="card">
      <div class="row">
        <label style="margin:0;">部件</label>
        <button id="addPart" class="small">+</button>
      </div>
      <div id="partsList" style="margin-top:6px;"></div>
      <div class="row" style="margin-top:6px;">
        <button id="dupPart" class="small">复制</button>
        <button id="delPart" class="small">删除</button>
      </div>
    </div>
    <div class="card">
      <div class="row">
        <label style="margin:0;">时间线</label>
        <button id="addTimeline" class="small">+</button>
      </div>
      <div id="timelineList" style="margin-top:6px;"></div>
    </div>
    <div class="card">
      <label>草稿名</label>
      <input id="draftName" placeholder="my-draft">
      <div class="row" style="margin-top:6px;">
        <button id="saveDraft" class="small">保存草稿</button>
        <button id="exportSpec" class="small">导出 JSON</button>
      </div>
    </div>
    <div class="row"><button class="primary" id="applySpec">应用并预览</button></div>
    <div class="hint" id="specStatus" style="margin-top:8px;"></div>
  </section>
  <section class="editor-center">
    <div class="tabs row">
      <strong style="font-size:12px;">场景预览</strong>
      <span class="hint" style="text-align:right;">点击部件选中 · sandboxed</span>
    </div>
    <iframe id="specPreview" sandbox="allow-scripts allow-pointer-lock" title="spec preview"></iframe>
  </section>
  <aside class="editor-right">
    <div class="card">
      <label>全局</label>
      <input id="specTitle" placeholder="title">
      <div class="row" style="margin-top:6px;">
        <select id="specStyle">
          <option value="console">console</option>
          <option value="schematic">schematic</option>
        </select>
        <select id="specSelected"></select>
      </div>
      <div class="checkbox-row" style="margin-top:6px;">
        <label><input type="checkbox" id="specExploded"> 初始爆炸</label>
      </div>
      <input type="number" id="specExplodeFactor" step="0.05"
        placeholder="explode.factor" style="margin-top:6px;">
    </div>
    <div class="card" id="partInspector"><div class="hint">选择一个部件</div></div>
    <div class="card" id="panelInspector"><div class="hint">选中部件后面板数据</div></div>
    <details class="card">
      <summary>高级：完整 JSON</summary>
      <textarea id="specJson" style="min-height:180px;"></textarea>
      <div class="row" style="margin-top:6px;">
        <button id="applyJson" class="small">从 JSON 应用</button>
        <button id="syncJson" class="small">同步到 JSON</button>
      </div>
      <div class="hint" id="specJsonError"></div>
    </details>
  </aside>
</main>

<script>
const LAB_TOKEN = __LAB_TOKEN_JSON__;
const $ = id => document.getElementById(id);
let currentArtifact = null;
let currentSource = "";
let currentTab = "preview";
let loadedProfilePrompt = null;

async function api(path, options = {}) {
  const headers = Object.assign({ "X-Lab-Token": LAB_TOKEN }, options.headers || {});
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const response = await fetch(path, Object.assign({}, options, { headers }));
  const data = await response.json().catch(() => ({ detail: "HTTP " + response.status }));
  if (!response.ok) throw new Error(data.detail || ("HTTP " + response.status));
  return data;
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[ch]);
}

function setStatus(text) { $("status").textContent = text; }

function renderLint(issues) {
  const list = $("lint");
  list.replaceChildren();
  (issues || []).forEach(issue => {
    const item = document.createElement("li");
    item.className = issue.level;
    item.textContent = issue.message;
    list.appendChild(item);
  });
}

function updateTokenEstimate() {
  const chars = $("systemPrompt").value.length;
  $("tokenEstimate").textContent = chars ? "≈" + Math.max(1, Math.round(chars / 4)) + " tokens" : "";
}

async function lintPrompt() {
  try {
    const data = await api("/api/lint", {
      method: "POST",
      body: JSON.stringify({ system_prompt: $("systemPrompt").value }),
    });
    renderLint(data.issues);
  } catch (err) {
    renderLint([{ level: "error", message: "Lint 失败: " + err.message }]);
  }
}

async function loadProfiles() {
  const data = await api("/api/profiles");
  const select = $("profile");
  select.replaceChildren();
  data.profiles.forEach(profile => {
    const option = document.createElement("option");
    option.value = profile.id + ":" + profile.version;
    option.textContent = profile.id + ":v" + profile.version + " · " + profile.name;
    select.appendChild(option);
  });
  updateProfileMeta();
}

function updateProfileMeta() {
  const profile = $("profile").selectedOptions[0];
  $("profileMeta").textContent = profile ? "已选择 " + profile.textContent : "无可用 profile";
}

async function applyProfile() {
  const [id, version] = $("profile").value.split(":");
  if (!id || !version) return;
  const data = await api("/api/profiles/" + encodeURIComponent(id) + "/" + version);
  $("systemPrompt").value = data.system_prompt;
  loadedProfilePrompt = data.system_prompt;
  $("profileMeta").textContent = data.id + ":v" + data.version +
    " · integrity " + data.integrity.slice(0, 12) + "… · 已加载到编辑器";
  updateTokenEstimate();
  lintPrompt();
}

function config() {
  return {
    provider: $("provider").value,
    model: $("model").value,
    base_url: $("baseUrl").value,
    api_key: $("apiKey").value,
    auth_token: $("authToken").value,
    max_tokens: parseInt($("maxTokens").value),
    timeout: parseInt($("timeout").value),
    // 未编辑时交回 profile pin；只有真正改动才作为 prompt override。
    system_prompt: $("systemPrompt").value === loadedProfilePrompt
      ? "" : $("systemPrompt").value,
    profile_ref: $("profile").value,
    prompt: $("prompt").value.trim(),
  };
}

function switchTab(tab) {
  currentTab = tab;
  document.querySelectorAll("[data-tab]").forEach(button => {
    button.classList.toggle("active", button.dataset.tab === tab);
  });
  $("preview").classList.toggle("hidden", tab !== "preview");
  $("source").classList.toggle("hidden", tab !== "source");
}

function showSource(text) {
  currentSource = text || "";
  $("source").textContent = currentSource;
}

function showArtifact(artifact) {
  currentArtifact = artifact;
  const url = "/artifacts/" + artifact.artifact_id + "/v" + artifact.version;
  $("preview").removeAttribute("srcdoc");
  $("preview").src = url;
  $("qemuBtn").disabled = false;
  fetch(url).then(r => r.text()).then(showSource).catch(() => showSource(""));
  switchTab("preview");
}

function showPlain(data) {
  currentArtifact = null;
  $("qemuBtn").disabled = true;
  const text = JSON.stringify(data, null, 2);
  $("preview").removeAttribute("src");
  $("preview").srcdoc =
    "<!DOCTYPE html><html><head><meta charset='utf-8'><style>" +
    "body{font:13px/1.5 sans-serif;background:#f6f7fb;color:#23242c;padding:28px;}" +
    "pre{white-space:pre-wrap;word-break:break-word;background:#fff;padding:16px;" +
    "border-radius:8px;border:1px solid #d9dbe7;}</style></head><body><pre>" +
    escapeHtml(text) + "</pre></body></html>";
  showSource(text);
  switchTab("preview");
}

async function generate() {
  const body = config();
  if (!body.prompt) { setStatus("请输入 Prompt"); return; }
  const button = $("generateBtn");
  button.disabled = true;
  setStatus("调用模型中…");
  const started = Date.now();
  try {
    const data = await api("/api/generate", { method: "POST", body: JSON.stringify(body) });
    $("result").classList.remove("error");
    $("result").textContent = JSON.stringify(data, null, 2);
    $("meta").textContent = [
      "run " + data.run_id.slice(0, 8),
      "model " + (data.model || "?"),
      "latency " + data.latency_seconds + "s",
      "outcome " + data.outcome,
      data.page_kind !== "none" ? "kind " + data.page_kind : "",
      data.degrade_reason ? "degrade " + data.degrade_reason : "",
    ].filter(Boolean).join(" · ");
    renderLint(data.lint);
    if (data.artifact_request && data.artifact_request.artifact) {
      showArtifact(data.artifact_request.artifact);
    } else {
      showPlain(data);
    }
    setStatus("完成 (" + data.latency_seconds + "s)");
    refreshRuns();
  } catch (err) {
    $("result").classList.add("error");
    $("result").textContent = "错误: " + err.message;
    setStatus("生成失败");
  } finally {
    button.disabled = false;
    $("meta").dataset.elapsed = String(Date.now() - started);
  }
}

async function refreshRuns() {
  try {
    const data = await api("/api/runs?limit=30");
    const list = $("runs");
    if (!data.runs.length) { list.textContent = "暂无运行"; return; }
    list.replaceChildren();
    data.runs.forEach(run => {
      const button = document.createElement("button");
      button.className = "run" + (run.outcome === "error" ? " outcome-error" : "");
      button.innerHTML = escapeHtml(run.created_at.slice(11, 19) + " · " + run.model) +
        "<span class='meta'>" + escapeHtml(run.outcome + " · " + run.page_kind) + "</span>";
      button.onclick = () => loadRun(run.id);
      list.appendChild(button);
    });
  } catch (err) {
    $("runs").textContent = "历史加载失败: " + err.message;
  }
}

async function loadRun(runId) {
  const run = await api("/api/runs/" + encodeURIComponent(runId));
  $("prompt").value = run.prompt || "";
  $("systemPrompt").value = run.system_prompt || "";
  loadedProfilePrompt = null;
  if (run.profile_id && run.profile_version) {
    $("profile").value = run.profile_id + ":" + run.profile_version;
  }
  updateTokenEstimate();
  $("result").classList.remove("error");
  $("result").textContent = JSON.stringify(run, null, 2);
  $("meta").textContent = "history " + run.id.slice(0, 8) + " · " + run.outcome;
  if (run.artifact_id && run.artifact_version) {
    showArtifact({ artifact_id: run.artifact_id, version: run.artifact_version,
      integrity: run.artifact_integrity });
  } else {
    showPlain(run);
  }
}

async function sendToQemu() {
  if (!currentArtifact) return;
  setStatus("启动 QEMU 验证…");
  try {
    const data = await api("/api/qemu/verify", {
      method: "POST",
      body: JSON.stringify({ artifact_id: currentArtifact.artifact_id,
        version: currentArtifact.version }),
    });
    $("qemuStatus").textContent = "QEMU 已启动: job " + data.job_id + " · 日志 " + data.log;
    pollQemu(data.job_id);
  } catch (err) {
    $("qemuStatus").textContent = "QEMU 启动失败: " + err.message;
  }
}

async function pollQemu(jobId) {
  try {
    const data = await api("/api/qemu/jobs/" + encodeURIComponent(jobId));
    $("qemuStatus").textContent = "QEMU " + data.status + " · 日志 " + data.log +
      (data.tail ? "\\n" + data.tail : "");
    if (data.status === "running") setTimeout(() => pollQemu(jobId), 3000);
  } catch (err) {
    $("qemuStatus").textContent = "QEMU 状态读取失败: " + err.message;
  }
}

function clearAll() {
  $("result").textContent = "等待生成…";
  $("result").classList.remove("error");
  $("meta").textContent = "";
  $("lint").replaceChildren();
  $("qemuStatus").textContent = "";
  currentArtifact = null;
  currentSource = "";
  loadedProfilePrompt = null;
  $("qemuBtn").disabled = true;
  $("preview").removeAttribute("srcdoc");
  $("preview").src = "about:blank";
  switchTab("preview");
}

$("generateBtn").onclick = generate;
$("lintBtn").onclick = lintPrompt;
$("loadProfile").onclick = applyProfile;
$("clearBtn").onclick = clearAll;
$("refreshRuns").onclick = refreshRuns;
$("qemuBtn").onclick = sendToQemu;
$("profile").onchange = updateProfileMeta;
$("systemPrompt").oninput = updateTokenEstimate;
document.querySelectorAll("[data-tab]").forEach(button => {
  button.onclick = () => switchTab(button.dataset.tab);
});

// ---- Spec editor ---------------------------------------------------------
const GEOMETRY_FIELDS = {
  box: ["width", "height", "depth"],
  cylinder: ["radiusTop", "radiusBottom", "height", "radialSegments"],
  cone: ["radius", "height", "radialSegments"],
  sphere: ["radius", "widthSegments", "heightSegments"],
  icosahedron: ["radius", "detail"],
  torus: ["radius", "tube", "radialSegments", "tubularSegments"],
  tube: ["radius", "segments", "radialSegments"],
};
const GEOMETRY_DEFAULTS = {
  box: { width: 0.6, height: 0.6, depth: 0.6 },
  cylinder: { radiusTop: 0.3, radiusBottom: 0.3, height: 0.8, radialSegments: 24 },
  cone: { radius: 0.4, height: 0.8, radialSegments: 24 },
  sphere: { radius: 0.4, widthSegments: 24, heightSegments: 16 },
  icosahedron: { radius: 0.4, detail: 1 },
  torus: { radius: 0.5, tube: 0.05, radialSegments: 12, tubularSegments: 64 },
  tube: { points: [[0, 0, 0], [0, 1, 0]], radius: 0.05, segments: 32, radialSegments: 8 },
};
let specState = null;
let selectedPartId = null;

function clone(value) { return JSON.parse(JSON.stringify(value)); }

function specMsg(text, isError) {
  const element = $("specStatus");
  element.textContent = text;
  element.style.color = isError ? "#ff8d9e" : "#8fb8ff";
}

function writeSpecJson() {
  if (!specState) return;
  $("specJson").value = JSON.stringify(specState, null, 2);
}

function markSpecDirty() {
  if (!specState) return;
  writeSpecJson();
  specMsg("有未应用的修改");
}

function prepareSpec(spec) {
  spec = clone(spec || {});
  spec.title = spec.title || "未命名工作台";
  spec.style = spec.style || "console";
  spec.parts = Array.isArray(spec.parts) ? spec.parts : [];
  spec.panels = spec.panels || {};
  spec.panels.parts = spec.panels.parts || {};
  spec.panels.timeline = Array.isArray(spec.panels.timeline) ? spec.panels.timeline : [];
  spec.initiallyExploded = !!spec.initiallyExploded;
  spec.selected = spec.selected || (spec.parts[0] && spec.parts[0].id) || "";
  return spec;
}

function currentPart() {
  if (!specState) return null;
  return specState.parts.find(part => part.id === selectedPartId) || null;
}

function formatValue(value) {
  if (value === undefined || value === null) return "";
  return typeof value === "number" ? String(value) : JSON.stringify(value);
}

function parseScalarOrVec(text) {
  const value = text.trim();
  if (!value) return undefined;
  if (/^-?\\d+(\\.\\d+)?$/.test(value)) return parseFloat(value);
  const parsed = JSON.parse(value);
  if (!Array.isArray(parsed) || parsed.length !== 3) throw new Error("需为数字或 [x,y,z]");
  return parsed;
}

function setNumber(target, key, raw) {
  const value = parseFloat(raw);
  if (Number.isFinite(value)) target[key] = value;
  else delete target[key];
}

function setSpecState(spec, name) {
  specState = prepareSpec(spec);
  selectedPartId = specState.parts.some(part => part.id === specState.selected)
    ? specState.selected
    : ((specState.parts[0] && specState.parts[0].id) || null);
  $("draftName").value = name || "";
  renderEditor();
}

function renderEditor() {
  if (!specState) return;
  $("specTitle").value = specState.title || "";
  $("specStyle").value = specState.style || "console";
  $("specExploded").checked = !!specState.initiallyExploded;
  const factor = specState.explode && specState.explode.factor;
  $("specExplodeFactor").value = factor === undefined ? "" : factor;
  renderParts();
  renderSelectedOptions();
  renderTimeline();
  renderInspector();
  renderPanelInspector();
  writeSpecJson();
}

function renderParts() {
  const list = $("partsList");
  list.replaceChildren();
  if (!specState.parts.length) { list.textContent = "暂无部件"; return; }
  specState.parts.forEach(part => {
    const button = document.createElement("button");
    button.className = "part-button small" + (part.id === selectedPartId ? " active" : "");
    button.textContent = (part.label || part.id) + " · " + part.id;
    button.onclick = () => selectPart(part.id);
    list.appendChild(button);
  });
}

function renderSelectedOptions() {
  const select = $("specSelected");
  select.replaceChildren();
  specState.parts.forEach(part => {
    const option = document.createElement("option");
    option.value = part.id;
    option.textContent = part.id;
    select.appendChild(option);
  });
  select.value = selectedPartId || "";
}

function selectPart(id) {
  selectedPartId = id;
  specState.selected = id;
  renderParts();
  renderSelectedOptions();
  renderInspector();
  renderPanelInspector();
  markSpecDirty();
}

function renderTimeline() {
  const list = $("timelineList");
  list.replaceChildren();
  const events = specState.panels.timeline;
  if (!events.length) { list.textContent = "暂无事件"; return; }
  events.forEach((event, index) => {
    const row = document.createElement("div");
    row.className = "timeline-row";
    const tag = document.createElement("input");
    tag.value = event.tag || ""; tag.placeholder = "tag";
    tag.oninput = () => { event.tag = tag.value; markSpecDirty(); };
    const text = document.createElement("input");
    text.value = event.text || ""; text.placeholder = "text";
    text.oninput = () => { event.text = text.value; markSpecDirty(); };
    const remove = document.createElement("button");
    remove.className = "small"; remove.textContent = "×";
    remove.onclick = () => { events.splice(index, 1); renderTimeline(); markSpecDirty(); };
    row.append(tag, text, remove);
    list.appendChild(row);
  });
}

function renderInspector() {
  const box = $("partInspector");
  const part = currentPart();
  if (!part) { box.innerHTML = '<div class="hint">选择一个部件</div>'; return; }
  part.geometry = part.geometry || { type: "box", ...clone(GEOMETRY_DEFAULTS.box) };
  const color = /^#[0-9a-fA-F]{6}$/.test(part.color || "") ? part.color : "#4ef0ff";
  const emissive = /^#[0-9a-fA-F]{6}$/.test(part.emissive || "") ? part.emissive : "#000000";
  const position = Array.isArray(part.position) ? part.position : [0, 0, 0];
  const rotation = Array.isArray(part.rotation) ? part.rotation : ["", "", ""];
  box.innerHTML = `
    <label>id</label><input value="${escapeHtml(part.id)}" disabled>
    <label>label</label><input id="partLabel" value="${escapeHtml(part.label || "")}">
    <label>color</label><input id="partColor" class="color-input" type="color" value="${color}">
    <label>position</label>
    <div class="row">
      <input id="posX" type="number" step="0.01" value="${position[0]}">
      <input id="posY" type="number" step="0.01" value="${position[1]}">
      <input id="posZ" type="number" step="0.01" value="${position[2]}">
    </div>
    <label>rotation（可选）</label>
    <div class="row">
      <input id="rotX" type="number" step="0.01" value="${rotation[0]}" placeholder="x">
      <input id="rotY" type="number" step="0.01" value="${rotation[1]}" placeholder="y">
      <input id="rotZ" type="number" step="0.01" value="${rotation[2]}" placeholder="z">
    </div>
    <label>geometry</label>
    <select id="geoType">
      ${Object.keys(GEOMETRY_FIELDS).map(type =>
        `<option value="${type}"${type === part.geometry.type ? " selected" : ""}>${type}</option>`).join("")}
    </select>
    <div class="geometry-grid" id="geoFields"></div>
    ${part.geometry.type === "tube"
      ? `<label>points (JSON)</label><textarea id="geoPoints" style="min-height:80px;">${escapeHtml(JSON.stringify(part.geometry.points || []))}</textarea>`
      : ""}
    <label>material</label>
    <div class="row">
      <input id="matOpacity" type="number" step="0.05" placeholder="opacity" value="${part.opacity ?? ""}">
      <input id="matMetal" type="number" step="0.05" placeholder="metalness" value="${part.metalness ?? ""}">
      <input id="matRough" type="number" step="0.05" placeholder="roughness" value="${part.roughness ?? ""}">
    </div>
    <input id="matEmissive" class="color-input" type="color" value="${emissive}" title="emissive">
    <input id="matEmissiveIntensity" type="number" step="0.1" placeholder="emissiveIntensity" value="${part.emissiveIntensity ?? ""}">
    <div class="checkbox-row">
      ${["fixed", "unlit", "additive", "wireframe"].map(flag =>
        `<label><input type="checkbox" data-flag="${flag}"${part[flag] ? " checked" : ""}> ${flag}</label>`).join("")}
    </div>
    <label>labelOffset / explode</label>
    <div class="row">
      <input id="partLabelOffset" placeholder="number 或 [x,y,z]" value="${escapeHtml(formatValue(part.labelOffset))}">
      <input id="partExplode" placeholder="number 或 [x,y,z]" value="${escapeHtml(formatValue(part.explode))}">
    </div>
  `;
  $("partLabel").oninput = () => { part.label = $("partLabel").value; markSpecDirty(); };
  $("partColor").oninput = () => { part.color = $("partColor").value; markSpecDirty(); };
  [["posX", 0], ["posY", 1], ["posZ", 2]].forEach(([id, index]) => {
    $(id).oninput = () => {
      const next = Array.isArray(part.position) ? part.position.slice() : [0, 0, 0];
      next[index] = parseFloat($(id).value) || 0;
      part.position = next;
      markSpecDirty();
    };
  });
  [["rotX", 0], ["rotY", 1], ["rotZ", 2]].forEach(([id, index]) => {
    $(id).oninput = () => {
      const next = Array.isArray(part.rotation) ? part.rotation.slice() : [0, 0, 0];
      next[index] = parseFloat($(id).value) || 0;
      part.rotation = next;
      markSpecDirty();
    };
  });
  $("geoType").onchange = () => {
    part.geometry = { type: $("geoType").value, ...clone(GEOMETRY_DEFAULTS[$("geoType").value] || {}) };
    renderInspector();
    markSpecDirty();
  };
  const geometry = part.geometry;
  (GEOMETRY_FIELDS[geometry.type] || []).forEach(key => {
    const input = document.createElement("input");
    input.type = "number"; input.step = "any"; input.placeholder = key;
    input.value = geometry[key] !== undefined
      ? geometry[key]
      : (((GEOMETRY_DEFAULTS[geometry.type] || {})[key]) ?? "");
    input.oninput = () => { setNumber(geometry, key, input.value); markSpecDirty(); };
    $("geoFields").appendChild(input);
  });
  if (geometry.type === "tube" && $("geoPoints")) {
    $("geoPoints").oninput = () => {
      try {
        geometry.points = JSON.parse($("geoPoints").value);
        $("specJsonError").textContent = "";
        markSpecDirty();
      } catch (err) {
        $("specJsonError").textContent = "points 不是合法 JSON: " + err.message;
      }
    };
  }
  $("matOpacity").oninput = () => { setNumber(part, "opacity", $("matOpacity").value); markSpecDirty(); };
  $("matMetal").oninput = () => { setNumber(part, "metalness", $("matMetal").value); markSpecDirty(); };
  $("matRough").oninput = () => { setNumber(part, "roughness", $("matRough").value); markSpecDirty(); };
  $("matEmissive").oninput = () => { part.emissive = $("matEmissive").value; markSpecDirty(); };
  $("matEmissiveIntensity").oninput = () => {
    setNumber(part, "emissiveIntensity", $("matEmissiveIntensity").value);
    markSpecDirty();
  };
  box.querySelectorAll("[data-flag]").forEach(input => {
    input.onchange = () => {
      if (input.checked) part[input.dataset.flag] = true;
      else delete part[input.dataset.flag];
      markSpecDirty();
    };
  });
  $("partLabelOffset").onchange = () => {
    try {
      const value = parseScalarOrVec($("partLabelOffset").value);
      if (value === undefined) delete part.labelOffset; else part.labelOffset = value;
      markSpecDirty();
    } catch (err) { specMsg("labelOffset: " + err.message, true); }
  };
  $("partExplode").onchange = () => {
    try {
      const value = parseScalarOrVec($("partExplode").value);
      if (value === undefined) delete part.explode; else part.explode = value;
      markSpecDirty();
    } catch (err) { specMsg("explode: " + err.message, true); }
  };
}

function renderPanelInspector() {
  const box = $("panelInspector");
  const part = currentPart();
  if (!part) { box.innerHTML = '<div class="hint">选择部件</div>'; return; }
  const panel = specState.panels.parts[part.id];
  if (!panel) {
    box.innerHTML = '<div class="hint">该部件暂无面板数据</div>' +
      '<button id="createPanel" class="small">创建面板</button>';
    $("createPanel").onclick = () => {
      specState.panels.parts[part.id] = { status: "", metrics: [] };
      renderPanelInspector();
      markSpecDirty();
    };
    return;
  }
  box.innerHTML = `
    <label>status</label>
    <input id="panelStatus" value="${escapeHtml(panel.status || "")}">
    <label style="margin-top:6px;">metrics</label>
    <div id="metrics"></div>
    <button id="addMetric" class="small">+ 指标</button>
  `;
  $("panelStatus").oninput = () => { panel.status = $("panelStatus").value; markSpecDirty(); };
  const metrics = Array.isArray(panel.metrics) ? panel.metrics : (panel.metrics = []);
  metrics.forEach((metric, index) => {
    const row = document.createElement("div");
    row.className = "metric-row";
    const label = document.createElement("input");
    label.value = metric.label || ""; label.placeholder = "label";
    label.oninput = () => { metric.label = label.value; markSpecDirty(); };
    const value = document.createElement("input");
    value.type = "number"; value.step = "any"; value.value = metric.value ?? 0;
    value.oninput = () => { metric.value = parseFloat(value.value) || 0; markSpecDirty(); };
    const unit = document.createElement("input");
    unit.value = metric.unit || ""; unit.placeholder = "unit";
    unit.oninput = () => { metric.unit = unit.value; markSpecDirty(); };
    const remove = document.createElement("button");
    remove.className = "small"; remove.textContent = "×";
    remove.onclick = () => { metrics.splice(index, 1); renderPanelInspector(); markSpecDirty(); };
    row.append(label, value, unit, remove);
    $("metrics").appendChild(row);
  });
  $("addMetric").onclick = () => {
    metrics.push({ label: "指标", value: 0, unit: "" });
    renderPanelInspector();
    markSpecDirty();
  };
}

async function loadSpecList() {
  const data = await api("/api/specs");
  const select = $("specSource");
  select.replaceChildren();
  data.specs.forEach(spec => {
    const option = document.createElement("option");
    option.value = spec.name;
    option.textContent = spec.name + " · " + spec.source + (spec.title ? " · " + spec.title : "");
    select.appendChild(option);
  });
}

async function loadSelectedSpec() {
  const name = $("specSource").value;
  if (!name) return;
  const data = await api("/api/specs/" + encodeURIComponent(name));
  setSpecState(data.spec, data.source === "draft" ? name : "");
  specMsg("已加载 " + name + " (" + data.source + ")");
  await renderSpecPreview();
}

async function renderSpecPreview() {
  if (!specState) return;
  specMsg("渲染中…");
  try {
    const data = await api("/api/specs/render", {
      method: "POST",
      body: JSON.stringify({ spec: specState, name: $("draftName").value.trim() }),
    });
    if (data.spec) {
      const keep = selectedPartId;
      specState = prepareSpec(data.spec);
      selectedPartId = specState.parts.some(part => part.id === keep)
        ? keep : ((specState.parts[0] && specState.parts[0].id) || null);
      renderEditor();
    }
    const artifact = data.artifact;
    $("specPreview").removeAttribute("srcdoc");
    $("specPreview").src =
      "/artifacts/" + artifact.artifact_id + "/v" + artifact.version;
    specMsg("已渲染 " + artifact.artifact_id + " v" + artifact.version +
      (data.title ? " · " + data.title : ""));
  } catch (err) {
    specMsg("渲染失败: " + err.message, true);
  }
}

async function persistDraft() {
  if (!specState) return;
  const name = $("draftName").value.trim();
  if (!/^[a-z0-9][a-z0-9-]{0,47}$/.test(name)) {
    specMsg("草稿名需为小写字母/数字/连字符，最长 48", true);
    return;
  }
  try {
    await api("/api/specs/drafts/" + encodeURIComponent(name), {
      method: "POST", body: JSON.stringify({ spec: specState }),
    });
    await loadSpecList();
    $("specSource").value = name;
    specMsg("已保存草稿 " + name);
  } catch (err) {
    specMsg("保存失败: " + err.message, true);
  }
}

function newDraft() {
  setSpecState({
    title: "新工作台",
    style: "console",
    selected: "part-1",
    initiallyExploded: false,
    parts: [{
      id: "part-1", label: "新部件",
      geometry: { type: "box", ...clone(GEOMETRY_DEFAULTS.box) },
      position: [0, 0.5, 0], color: "#4ef0ff",
    }],
    panels: { parts: {}, timeline: [] },
  }, "");
  specMsg("已创建新草稿");
}

function nextPartId() {
  let index = 1;
  while (specState.parts.some(part => part.id === "part-" + index)) index += 1;
  return "part-" + index;
}

function createPart() {
  if (!specState) return;
  const id = nextPartId();
  specState.parts.push({
    id, label: "新部件",
    geometry: { type: "box", ...clone(GEOMETRY_DEFAULTS.box) },
    position: [0, 0.5, 0], color: "#4ef0ff",
  });
  selectPart(id);
  renderParts();
}

function duplicatePart() {
  if (!specState) return;
  const part = currentPart();
  if (!part) return;
  const copy = clone(part);
  copy.id = nextPartId();
  copy.label = (copy.label || copy.id) + " 副本";
  specState.parts.push(copy);
  selectPart(copy.id);
  renderParts();
}

function deletePart() {
  if (!specState) return;
  const part = currentPart();
  if (!part) return;
  specState.parts = specState.parts.filter(item => item.id !== part.id);
  delete specState.panels.parts[part.id];
  selectedPartId = (specState.parts[0] && specState.parts[0].id) || null;
  specState.selected = selectedPartId || "";
  renderEditor();
  markSpecDirty();
}

function createTimelineEvent() {
  if (!specState) return;
  specState.panels.timeline.push({ tag: "NOW", text: "新事件" });
  renderTimeline();
  markSpecDirty();
}

function downloadSpec() {
  if (!specState) return;
  const blob = new Blob([JSON.stringify(specState, null, 2)],
    { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = ($("draftName").value.trim() || "scene-spec") + ".json";
  link.click();
  URL.revokeObjectURL(url);
}

function switchMode(mode) {
  document.querySelectorAll("[data-mode]").forEach(button => {
    button.classList.toggle("active", button.dataset.mode === mode);
  });
  $("generate-view").classList.toggle("hidden", mode !== "generate");
  $("editor-view").classList.toggle("hidden", mode !== "editor");
  if (mode === "editor" && !specState) {
    loadSpecList()
      .then(loadSelectedSpec)
      .catch(err => specMsg("加载失败: " + err.message, true));
  }
}

document.querySelectorAll("[data-mode]").forEach(button => {
  button.onclick = () => switchMode(button.dataset.mode);
});
$("loadSpec").onclick = () => loadSelectedSpec()
  .catch(err => specMsg("加载失败: " + err.message, true));
$("newSpec").onclick = newDraft;
$("applySpec").onclick = renderSpecPreview;
$("saveDraft").onclick = persistDraft;
$("exportSpec").onclick = downloadSpec;
$("addPart").onclick = createPart;
$("dupPart").onclick = duplicatePart;
$("delPart").onclick = deletePart;
$("addTimeline").onclick = createTimelineEvent;
$("syncJson").onclick = writeSpecJson;
$("applyJson").onclick = () => {
  try {
    const parsed = JSON.parse($("specJson").value);
    setSpecState(parsed, $("draftName").value.trim());
    $("specJsonError").textContent = "";
    specMsg("已从 JSON 更新");
  } catch (err) {
    $("specJsonError").textContent = "JSON 解析失败: " + err.message;
  }
};
$("specTitle").oninput = () => {
  if (specState) { specState.title = $("specTitle").value; markSpecDirty(); }
};
$("specStyle").onchange = () => {
  if (specState) { specState.style = $("specStyle").value; markSpecDirty(); }
};
$("specSelected").onchange = () => {
  if (specState) selectPart($("specSelected").value);
};
$("specExploded").onchange = () => {
  if (specState) { specState.initiallyExploded = $("specExploded").checked; markSpecDirty(); }
};
$("specExplodeFactor").oninput = () => {
  if (!specState) return;
  const value = parseFloat($("specExplodeFactor").value);
  if (Number.isFinite(value)) specState.explode = { ...(specState.explode || {}), factor: value };
  else if (specState.explode) delete specState.explode.factor;
  markSpecDirty();
};

window.addEventListener("message", event => {
  const frame = $("specPreview");
  if (!frame || event.source !== frame.contentWindow) return;
  const data = event.data;
  if (!data || data.type !== "xuanji-page-marker" || typeof data.marker !== "string") return;
  const match = /^XUANJI_PICK:([a-z0-9][a-z0-9-]{0,31})$/.exec(data.marker);
  if (match && specState && specState.parts.some(part => part.id === match[1])) {
    selectPart(match[1]);
  }
});

loadProfiles().catch(err => { $("profileMeta").textContent = "profile 加载失败: " + err.message; });
refreshRuns();
</script>
</body>
</html>
"""
