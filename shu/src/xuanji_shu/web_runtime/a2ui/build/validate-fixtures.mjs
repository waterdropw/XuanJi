// A2UI fixture 本地校验：不经 e2e/QEMU 即验证官方 wire 消息能通过 vendored
// 官方渲染器的 MessageProcessor schema（errors=0 才算过）。
//
// 用法：
//   node validate-fixtures.mjs                    # 校验 fixtures/a2ui 全部 .json
//   node validate-fixtures.mjs <path.json> [...]  # 校验指定文件
//
// 注意：同一 host 实例不能重复 createSurface("main")（INTEGRITY_ERROR），
// 每个文件使用独立 host 实例；e2e 同一页面多次推入时须剔除后续 fixture
// 的 createSurface 消息。
import { JSDOM } from 'jsdom';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const BUILD_DIR = dirname(fileURLToPath(import.meta.url));
const FIXTURE_DIR = resolve(BUILD_DIR, '../../../fixtures/a2ui');

const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', { pretendToBeVisual: true });
for (const key of Object.getOwnPropertyNames(dom.window)) {
  if (!(key in globalThis)) { try { globalThis[key] = dom.window[key]; } catch {} }
}
globalThis.matchMedia ||= (q) => ({ matches:false, media:q, addEventListener(){}, removeEventListener(){}, addListener(){}, removeListener(){}, onchange:null, dispatchEvent(){ return false; } });
globalThis.ResizeObserver ||= class { observe(){} unobserve(){} disconnect(){} };

const files = process.argv.slice(2).length
  ? process.argv.slice(2)
  : readdirSync(FIXTURE_DIR)
      .filter((name) => name.endsWith('.json') && name !== 'provenance.json')
      .sort()
      .map((name) => resolve(FIXTURE_DIR, name));

let failed = false;
for (const path of files) {
  const mod = await import(new URL('../renderer.esm.min.js', import.meta.url).href);
  const host = mod.createHost({ onAction: () => {} });
  const messages = JSON.parse(readFileSync(path, 'utf-8'));
  const errors = host.processMessagesWithErrors(messages);
  const summary = errors
    .map((e) => e.error && `${e.error.code}@${e.error.path || ''}: ${e.error.message}`)
    .join(' | ');
  console.log(`${errors.length ? 'FAIL' : 'OK  '} ${path.split('/').pop()} errors=${errors.length}${summary ? ' :: ' + summary.slice(0, 300) : ''}`);
  if (errors.length) failed = true;
  host.dispose();
}
process.exit(failed ? 1 : 0);
