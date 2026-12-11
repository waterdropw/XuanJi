#!/usr/bin/env node
// 浏览器本地 e2e（Slice C 页面侧验收第一道，零依赖）。
//
// 在真实 Firefox（headless + WebDriver BiDi，Node 25 内置 WebSocket，无需
// playwright/puppeteer）里驱动受信 3D 页整条链路：
//
//   枢侧编译器 scene_wire_messages(DEFAULT_SPEC) 产出内嵌 wire 批次
//     → 页面动态 import 三件套（engine.js / renderer.js / 内嵌 WIRE）
//     → 官方 MessageProcessor 按 host catalog schema 校验（XUANJI_A2UI_ERRORS:0）
//     → three.js 同步层投影（PART/PANEL 标记、拾取联动、爆炸视图）
//     → 注入 updateDataModel（page.a2ui 同构消息）验证 live 绑定投影。
//
// 设备侧 e2e（make e2e-shu，QEMU + WPE/Cog 循环很重）之前先在这里把页面
// 语义验通，避免把迭代时间浪费在设备侧排障上。
//
// 用法：node scripts/browser-e2e.mjs [page-url]
//   缺省：自动构建 DEFAULT_SPEC 页面 + vendored engine/renderer 制品到临时
//   目录，起 127.0.0.1 静态服务后驱动 Firefox。设 BROWSER_E2E_PORT 换端口。
import { execFileSync, spawn } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO = join(dirname(fileURLToPath(import.meta.url)), '..');
const PORT = Number(process.env.BROWSER_E2E_PORT || 8901);
const BIDI_PORT = Number(process.env.BROWSER_E2E_BIDI_PORT || 9223);
const PAGE_URL = process.argv[2]
  || `http://127.0.0.1:${PORT}/page.html`;
const READY_TIMEOUT_MS = 30_000;
const STEP_TIMEOUT_MS = 8_000;

// 枢侧构建页面制品（复用与生产完全相同的编译路径，不用简化替身）。
const PY_BUILD = `import pathlib, sys
from xuanji_shu.web_runtime import a2ui, threejs
from xuanji_shu.web_runtime.threejs import scene_template as st
d = pathlib.Path(sys.argv[1]); port = sys.argv[2]
engine_url = f"http://127.0.0.1:{port}/engine.js"
renderer_url = f"http://127.0.0.1:{port}/renderer.js"
page = st.build_scene_page_html(engine_url, renderer_url, st.DEFAULT_SPEC)
(d / "page.html").write_text(page, encoding="utf-8")
(d / "engine.js").write_bytes(threejs.engine_bytes())
(d / "renderer.js").write_bytes(a2ui.renderer_bytes())
`;

// Snap 打包的 Firefox 看不到 /tmp（私有命名空间）：工作目录固定在
// $HOME/.cache 下（可用 BROWSER_E2E_WORKDIR 覆盖）。
const workBase = process.env.BROWSER_E2E_WORKDIR
  || join(homedir(), '.cache', 'xuanji-browser-e2e');
mkdirSync(workBase, { recursive: true });
const workDir = mkdtempSync(join(workBase, 'run.'));
const fail = (message) => {
  console.error(`BROWSER-E2E-FAIL: ${message}`);
  process.exitCode = 1;
};

// -- 1. 构建制品 + 静态服务 ------------------------------------------------
execFileSync('uv',
  ['run', '--locked', '--project', join(REPO, 'shu'), 'python', '-c',
   PY_BUILD, workDir, String(PORT)],
  { stdio: 'inherit' });
const httpServer = spawn('python3',
  ['-m', 'http.server', String(PORT), '--bind', '127.0.0.1'],
  { cwd: workDir, stdio: 'ignore' });
await new Promise((resolve) => setTimeout(resolve, 600));

// Snap Firefox 不认 `--profile <路径>`（DBus remote 误判，秒退
// "already running"），必须用 `-P <命名 profile>`。在 snap 的 profile
// 根（~/snap/firefox/common/.mozilla/firefox）里预置幂等的 xuanji-e2e。
function ensureNamedProfile(snapRoot, name) {
  const firefoxDir = join(snapRoot, '.mozilla', 'firefox');
  const relPath = join('Profiles', name);
  const profilePath = join(firefoxDir, relPath);
  mkdirSync(profilePath, { recursive: true });
  // 软件 WebGL（无显示器环境）：关硬件加速 + 强制 webgl 上下文。
  writeFileSync(join(profilePath, 'user.js'), [
    'user_pref("layers.acceleration.disabled", true);',
    'user_pref("webgl.force-enabled", true);',
    'user_pref("browser.shell.checkDefaultBrowser", false);',
    'user_pref("datareporting.policy.dataSubmissionEnabled", false);',
    'user_pref("toolkit.telemetry.enabled", false);',
  ].join('\n'));
  const iniPath = join(firefoxDir, 'profiles.ini');
  let ini = '';
  try { ini = readFileSync(iniPath, 'utf8'); } catch { /* 首次创建 */ }
  if (!ini.split('\n').some((line) => line.trim() === `Name=${name}`)) {
    let maxIndex = -1;
    for (const match of ini.matchAll(/^\[Profile(\d+)\]$/gm)) {
      maxIndex = Math.max(maxIndex, Number(match[1]));
    }
    ini = `${ini.replace(/\n*$/, '\n')}
[Profile${maxIndex + 1}]
Name=${name}
IsRelative=1
Path=${relPath}
Default=0
`;
    writeFileSync(iniPath, ini);
  }
  return profilePath;
}
const snapRoot = join(homedir(), 'snap', 'firefox', 'common');
const chromePath = process.env.BROWSER_E2E_CHROME || '';
let browser;
let endpointPattern;
let chromeDriverBase = null; // chromedriver HTTP 根（Chrome 分支非空）
if (chromePath) {
  // Chrome 的 WebDriver BiDi 经 chromedriver 桥接：HTTP 建 WebDriver 会话
  // 拿 webSocketUrl，再走 BiDi WebSocket（Chrome 本体不暴露 /session 直连；
  // headless-shell 旧模式单 target，也不可用）。chromedriver 自己拉起/回收
  // chrome 进程，SwiftShader 软件 WebGL 经 goog:chromeOptions 注入。
  const driverPath = process.env.BROWSER_E2E_CHROMEDRIVER
    || [join(dirname(chromePath), 'chromedriver'),
        join(dirname(chromePath), '..', 'chromedriver-linux64', 'chromedriver')]
      .find((candidate) => existsSync(candidate));
  if (!driverPath) {
    console.error('BROWSER-E2E-FAIL: chromedriver not found next to chrome; '
      + 'set BROWSER_E2E_CHROMEDRIVER');
    process.exit(1);
  }
  browser = spawn(driverPath, [`--port=${BIDI_PORT}`],
    { stdio: ['ignore', 'ignore', 'pipe'] });
  chromeDriverBase = `http://127.0.0.1:${BIDI_PORT}`;
} else {
  // Snap Firefox 不认 `--profile <路径>`（DBus remote 误判，秒退
  // "already running"），必须用 `-P <命名 profile>`。在 snap 的 profile
  // 根（~/snap/firefox/common/.mozilla/firefox）里预置幂等的 xuanji-e2e。
  ensureNamedProfile(existsSync(snapRoot) ? snapRoot : homedir(), 'xuanji-e2e');
  // 无显示器且装了 NVIDIA EGL：强制 glvnd 走 Mesa + 纯软件渲染（swrast/
  // llvmpipe），并关 GPU 沙箱避免 headless 下驱动枚举被拦。
  const firefoxEnv = {
    ...process.env,
    LIBGL_ALWAYS_SOFTWARE: '1',
    __EGL_VENDOR_LIBRARY_FILENAMES:
      '/usr/share/glvnd/egl_vendor.d/50_mesa.json',
    MOZ_DISABLE_GPU_SANDBOX: '1',
    MOZ_DISABLE_RDD_SANDBOX: '1',
  };
  browser = spawn('firefox', [
    '--headless', '--no-remote', '-P', 'xuanji-e2e',
    '--remote-debugging-port', String(BIDI_PORT), 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'], env: firefoxEnv });
  endpointPattern = /WebDriver BiDi listening on (ws:\/\/[^\s]+)/;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function cleanup() {
  if (browser) {
    // chromedriver 先 SIGTERM（会回收它拉起的 chrome），再兜底 SIGKILL。
    try { browser.kill('SIGTERM'); } catch { /* 已退出 */ }
    setTimeout(() => { try { browser.kill('SIGKILL'); } catch { /* 已退出 */ } }, 1500);
  }
  try { httpServer.kill('SIGKILL'); } catch { /* 已退出 */ }
  try { rmSync(workDir, { recursive: true, force: true }); } catch { /* 忽略 */ }
}
process.on('exit', cleanup);
process.on('SIGINT', () => { cleanup(); process.exit(130); });

let bidiUrl;
if (chromePath) {
  // 轮询 chromedriver /status 就绪后，HTTP 建 WebDriver 会话拿 BiDi 入口。
  let webSocketUrl = null;
  for (let attempt = 0; attempt < 50 && !webSocketUrl; attempt++) {
    try {
      const status = await fetch(`${chromeDriverBase}/status`);
      if (status.ok) {
        const created = await fetch(`${chromeDriverBase}/session`, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ capabilities: { alwaysMatch: {
            browserName: 'chrome',
            // webSocketUrl: true 才会在响应里给 BiDi ws 入口。
            webSocketUrl: true,
            'goog:chromeOptions': { binary: chromePath, args: [
              // 旗标必须 `--switch=value` 连写（同 chrome 分支注释）。
              '--headless=new', '--no-sandbox', '--disable-dev-shm-usage',
              '--enable-unsafe-swiftshader', '--use-gl=angle',
              '--use-angle=swiftshader', '--window-size=1280,800',
            ] },
          } } }),
        });
        const payload = await created.json();
        webSocketUrl = payload.value && payload.value.webSocketUrl;
        if (!webSocketUrl) {
          throw new Error(`webdriver session failed: ${JSON.stringify(payload)}`);
        }
      }
    } catch (error) {
      if (attempt === 49) throw error;
    }
    if (!webSocketUrl) await sleep(200);
  }
  bidiUrl = webSocketUrl;
} else {
  bidiUrl = await new Promise((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new Error('firefox BiDi endpoint timeout')), 15_000);
    let buffer = '';
    browser.stderr.on('data', (chunk) => {
      buffer += chunk.toString();
      const match = buffer.match(endpointPattern);
      if (match) {
        clearTimeout(timer);
        // 部分版本监听行不带 /session 后缀；BiDi 约定路径固定 /session。
        const base = new URL(match[1]);
        resolve(match[1].endsWith('/session')
          ? match[1] : `ws://${base.host}/session`);
      }
    });
    browser.on('exit', () => {
      clearTimeout(timer);
      reject(new Error(`browser exited early (${browser.spawnargs.join(' ')}):\n${buffer}`));
    });
  });
}
console.log(`bidi endpoint: ${bidiUrl}`);

// -- 3. BiDi 会话 -----------------------------------------------------------
const ws = new WebSocket(bidiUrl);
await new Promise((resolve, reject) => {
  ws.addEventListener('open', resolve, { once: true });
  ws.addEventListener('error', () => reject(new Error('bidi ws error')), { once: true });
});
let rpcId = 0;
const pending = new Map();
const consoleLines = [];
ws.addEventListener('message', (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id !== undefined && pending.has(msg.id)) {
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    if (msg.error) reject(new Error(`${msg.error}: ${JSON.stringify(msg.message || '')}`));
    else resolve(msg.result);
    return;
  }
  if (msg.method === 'log.entryAdded') {
    const entry = msg.params || {};
    const text = typeof entry.text === 'string' ? entry.text : '';
    if (text) consoleLines.push(text);
  }
});
function rpc(method, params) {
  const id = ++rpcId;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
    setTimeout(() => {
      if (pending.has(id)) { pending.delete(id); reject(new Error(`${method} timeout`)); }
    }, STEP_TIMEOUT_MS);
  });
}

// chromedriver 路径下会话已在 HTTP 建会话时创建（socket 是会话级的），
// 只有 Firefox 直连才需要 session.new。
if (!chromePath) {
  await rpc('session.new', { capabilities: {} });
}
await rpc('session.subscribe', { events: ['log.entryAdded'] });
// Firefox 走新建 tab；chromedriver 会话自带初始 target，优先复用。
let context;
try {
  const tree = await rpc('browsingContext.getTree', {});
  context = tree.contexts[0].context;
} catch { /* 不支持 getTree 时回退新建 */ }
if (!context) {
  context = (await rpc('browsingContext.create', { type: 'tab' })).context;
}
await rpc('browsingContext.navigate', { context, url: PAGE_URL, wait: 'complete' });

// -- 4. 断言链路 -------------------------------------------------------------
function waitFor(predicate, timeoutMs, label) {
  return new Promise((resolve, reject) => {
    const started = Date.now();
    const timer = setInterval(() => {
      if (predicate()) { clearInterval(timer); resolve(); }
      else if (Date.now() - started > timeoutMs) {
        clearInterval(timer);
        reject(new Error(`${label} timeout`));
      }
    }, 250);
  });
}
const all = (needle) => consoleLines.some((line) => line.includes(needle));
const partMarkers = consoleLines
  .map((line) => line.match(/XUANJI_PART:([a-z0-9-]+):(-?\d+),(-?\d+)/))
  .filter(Boolean);

async function evaluate(expression) {
  const result = await rpc('script.evaluate', {
    expression, target: { context }, awaitPromise: false,
    resultOwnership: 'none',
  });
  return result && result.result;
}

try {
  await waitFor(
    () => all('XUANJI_PAGE_READY') || all('XUANJI_PAGE_ERROR')
      || all('WORKBENCH_ERROR'),
    READY_TIMEOUT_MS, 'page ready');
  if (all('XUANJI_PAGE_ERROR') || all('WORKBENCH_ERROR')) {
    fail('page boot failed');
  }
  if (!all('XUANJI_A2UI_ERRORS:0')) {
    fail('embedded wire batch not accepted by MessageProcessor');
  }
  if (partMarkers.length === 0) {
    fail('no XUANJI_PART projection markers');
  }
  const workbench = await evaluate('JSON.stringify(window.__WORKBENCH)');
  if (!workbench || workbench.value.error) {
    fail(`__WORKBENCH error: ${workbench && workbench.value}`);
  }
  console.log(`scene started: engine=${workbench.value.engine}, `
    + `selected=${workbench.value.selected}, `
    + `parts=${partMarkers.length}, markers=${workbench.value.template}`);

  // 拾取联动：对第一个投影部件的视口坐标合成 pointerdown/up（与设备侧
  // 触控路径同语义：pointer 事件 → raycast → PICK/PANEL 标记）。
  const [, pickId, pickX, pickY] = partMarkers[0];
  await evaluate(`(() => {
    const canvas = document.getElementById('gl');
    const init = { bubbles: true, cancelable: true, pointerId: 1,
      clientX: ${pickX}, clientY: ${pickY}, button: 0, buttons: 1,
      isPrimary: true };
    canvas.dispatchEvent(new PointerEvent('pointerdown', init));
    canvas.dispatchEvent(new PointerEvent('pointerup',
      { ...init, buttons: 0 }));
    return 'ok';
  })()`);
  await waitFor(() => all(`XUANJI_PICK:${pickId}`) && all(`XUANJI_PANEL:${pickId}`),
    STEP_TIMEOUT_MS, `pick ${pickId}`);

  // 爆炸视图：按钮 pointerup（WPE 合成 click 不可靠，页面以 pointerup 驱动）。
  await evaluate(`(() => {
    document.getElementById('explode').dispatchEvent(
      new PointerEvent('pointerup', { button: 0, bubbles: true }));
    return 'ok';
  })()`);
  await waitFor(() => all('XUANJI_EXPLODE:1'), STEP_TIMEOUT_MS, 'explode');

  // 运行期状态下行（C-4 同构消息）：updateDataModel → 同步层 live 投影。
  await evaluate(`(() => {
    window.dispatchEvent(new MessageEvent('message', { data: {
      type: 'xuanji-page-a2ui',
      messages: [{ version: '1.0', updateDataModel: {
        surfaceId: 'main', path: '/feeds/energy/core',
        value: { output: 77.7, status: '实时联调', load: 1 } } }] },
    })); return 'ok';
  })()`);
  await waitFor(() => {
    const markers = consoleLines.filter((line) =>
      line.includes('XUANJI_A2UI_ERRORS:0'));
    return markers.length >= 2;
  }, STEP_TIMEOUT_MS, 'live update accepted');
  const panelText = await evaluate(
    'document.getElementById("prop-body").textContent');
  if (!panelText || !panelText.value) fail('panel text unavailable');
  if (!panelText.value.includes('77.7')) {
    fail(`live metric not projected: ${JSON.stringify(panelText.value)}`);
  }
  if (!panelText.value.includes('实时联调')) {
    fail(`live status binding not projected: ${JSON.stringify(panelText.value)}`);
  }

  console.log(`pick=${pickId} ok, explode ok, live projection ok `
    + `(状态/输出能量 ${JSON.stringify(panelText.value.slice(0, 80))})`);
  console.log(`console markers captured: ${consoleLines.length}`);
  console.log('BROWSER-E2E-OK');
} catch (error) {
  fail(String(error && error.message || error));
} finally {
  if (process.exitCode) {
    console.error('--- page console (all) ---');
    consoleLines.slice(0, 200).forEach((line) => console.error(`  ${line}`));
  }
  try { ws.close(); } catch { /* 已关闭 */ }
  browser.kill('SIGKILL');
  httpServer.kill('SIGKILL');
  rmSync(workDir, { recursive: true, force: true });
}
