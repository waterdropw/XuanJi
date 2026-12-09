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
  'MessageProcessor', 'Scene3dImplementation', 'SDK_VERSIONS'];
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
host.dispose();

// 冒烟不落盘，只校验求值/注册/消息处理全链路可执行。
console.log(`bundle smoke OK：求值+注册+createHost+官方消息通过 `
  + `(basic=${basicNames.length}, host=${hostNames.length}, scene=${sceneName})`);
