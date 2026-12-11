// 渲染器制品的 DOM 级冒烟（升级门禁）：
// 在 jsdom 里以真实模块加载路径 import ../renderer.esm.min.js（与 e2e 完全
// 同一文件、同一求值语义——模块顶层定义类、派生 catalog），然后调用
// createHost 并推一条官方 wire 消息。任何模块求值期抛错（withEntries/
// copyWith schema 校验、装饰器求值等）都会在此秒级暴露，而不是等到 e2e
// 的 QEMU 循环里表现为「无 PAGE_READY 超时」。
//
// 用法：node smoke-bundle.mjs（build 目录内运行；jsdom 为 devDependency，
// 由 npm run build 在产物落盘后自动执行）。
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', {
  url: 'http://10.0.2.2:8000/artifacts/page-a2ui-host/v1',
  pretendToBeVisual: true,
});

// lit / 自定义元素需要的全局对象：把 jsdom window 的全部属性摊到
// globalThis（模块求值期引用 Document/CSSStyleSheet/window 等大写类名，
// 逐个白名单容易漏）。
for (const key of Object.getOwnPropertyNames(dom.window)) {
  if (!(key in globalThis)) {
    try { globalThis[key] = dom.window[key]; } catch { /* 只读绑定跳过 */ }
  }
}
// jsdom 无 matchMedia/ResizeObserver 的替身（lit 布局不真用它们）。
globalThis.matchMedia ||= (query) => ({
  matches: false, media: query, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {}, onchange: null, dispatchEvent() { return false; },
});
globalThis.ResizeObserver ||= class { observe() {} unobserve() {} disconnect() {} };

const mod = await import(new URL('../renderer.esm.min.js', import.meta.url).href);

const requiredExports = ['createHost', 'basicCatalog', 'hostCatalog',
  'MessageProcessor', 'Scene3dImplementation', 'SceneMeta3dImplementation',
  'Part3dImplementation', 'Panel3dImplementation', 'SDK_VERSIONS'];
for (const name of requiredExports) {
  if (mod[name] === undefined) {
    throw new Error(`bundle export missing: ${name}`);
  }
}

// Scene3D 已并入 host catalog：catalogId 与 basic 一致（createSurface 无需
// 改动），basic 全部组件仍在，Scene3D 以其 name 入册，元素已注册。
const basicNames = [...mod.basicCatalog.components.keys()];
const hostNames = [...mod.hostCatalog.components.keys()];
if (mod.hostCatalog.id !== mod.basicCatalog.id) {
  throw new Error(`hostCatalog id ${mod.hostCatalog.id} != basic ${mod.basicCatalog.id}`);
}
for (const name of basicNames) {
  if (!mod.hostCatalog.components.has(name)) {
    throw new Error(`hostCatalog lost basic component: ${name}`);
  }
}
const sceneName = mod.Scene3dImplementation.name;
if (!(sceneName in mod.hostCatalog.components)
    && !mod.hostCatalog.components.has(sceneName)) {
  throw new Error(`hostCatalog missing Scene3D entry (name=${sceneName}); `
    + `host keys=${hostNames.join(',')}`);
}
if (!dom.window.customElements.get('xuanji-scene3d')) {
  throw new Error('xuanji-scene3d not registered via copyWith');
}

// 3D 场景数据组件（Slice C 协议统一路线）：host catalog 入册 + 元素注册。
for (const impl of [mod.SceneMeta3dImplementation, mod.Part3dImplementation,
  mod.Panel3dImplementation]) {
  const name = impl.name;
  if (!mod.hostCatalog.components.has(name)) {
    throw new Error(`hostCatalog missing 3D data component: ${name}`);
  }
  if (!dom.window.customElements.get(impl.tagName)) {
    throw new Error(`${impl.tagName} not registered`);
  }
}

// createHost 真实执行（注入样式 + MessageProcessor + a2ui-surface 上树），
// 并以 basic catalogId 推一条官方 createSurface（向后兼容语义回归）。
const host = mod.createHost({ onAction: () => {} });
const errors = host.processMessagesWithErrors([
  { version: '1.0',
    createSurface: { surfaceId: 'main', catalogId: mod.basicCatalog.id } },
]);
if (errors.length) {
  throw new Error(`official createSurface rejected: ${JSON.stringify(errors).slice(0, 200)}`);
}

// 3D 场景批次：完整编译批次（SceneMeta3D + Part3D × 2 + Panel3D +
// updateDataModel）全部被 MessageProcessor 接受；绑定格式不合法的
// Panel3D 被拒绝（内容对不对的消费层边界）。
const sceneBatch = [
  { version: '1.0', updateComponents: { surfaceId: 'main', components: [
    // wire 节点 id 是 UAX #31 标识符（不允许连字符）：与 partId（spec 部件
    // id，允许连字符）分离——编译器做节点 id 消毒，页面同步层以 props 为准。
    { id: 'root', component: 'Column',
      children: ['meta', 'core', 'panelCore'] },
    { id: 'meta', component: 'SceneMeta3D', title: '冒烟场景',
      style: 'console', selected: 'core', initiallyExploded: false,
      explodeFactor: 1.35,
      timeline: [{ tag: 'T-01', text: '启动' }],
      decorations: { grid: true,
        shell: { radius: 0.72, color: '#4ef0ff', opacity: 0.2, y: 1.55 },
        groundRings: [{ radius: 2.2, tube: 0.02, color: '#4ef0ff' }],
        particles: { count: 100, color: '#ffb066' } } },
    { id: 'core', component: 'Part3D', partId: 'core', label: '能量核心',
      geometry: { type: 'icosahedron', radius: 0.36, detail: 2 },
      position: [0, 1.55, 0], color: '#4ef0ff', emissive: '#4ef0ff',
      emissiveIntensity: 2.4, metalness: 0.7, roughness: 0.2 },
    { id: 'pipe', component: 'Part3D', partId: 'pipe-1', label: '冷却管路',
      geometry: { type: 'tube', radius: 0.035, segments: 40, radialSegments: 8,
        points: [[0, 0.3, 0.95], [1, 0.9, 1]] },
      position: [0, 0, 0], color: '#ffb066', fixed: true },
    { id: 'panelCore', component: 'Panel3D', partId: 'core',
      status: '主反应腔运行中', statusSource: 'energy.core.status',
      telemetrySeed: 1,
      metrics: [
        { label: '输出能量', value: 96.4, unit: '%',
          source: 'energy.core.output' },
        { label: '温度', value: 41.2, unit: '°C' },
      ] },
  ] } },
  { version: '1.0', updateDataModel: { surfaceId: 'main', path: '/',
    value: { feeds: { 'energy.core': { status: '稳态', output: 96.4 } } } } },
];
const sceneErrors = host.processMessagesWithErrors(sceneBatch);
if (sceneErrors.length) {
  throw new Error(`scene batch rejected: ${JSON.stringify(sceneErrors).slice(0, 300)}`);
}
const badBatch = [{ version: '1.0', updateComponents: { surfaceId: 'main',
  components: [{ id: 'panel-bad', component: 'Panel3D', partId: 'core',
    status: 'x', metrics: [{ label: 'm', value: 1, unit: 'u',
      source: 'https://evil/x' }] }] } }];
const badErrors = host.processMessagesWithErrors(badBatch);
if (!badErrors.length) {
  throw new Error('Panel3D with malformed binding was accepted (schema strictness lost)');
}
host.dispose();

// 冒烟不落盘，只校验求值/注册/消息处理全链路可执行。
console.log(`bundle smoke OK：求值+注册+createHost+官方消息+3D 场景批次通过 `
  + `(basic=${basicNames.length}, host=${hostNames.length}, scene=${sceneName}, `
  + `bad-binding-rejected=${badErrors.length > 0})`);
