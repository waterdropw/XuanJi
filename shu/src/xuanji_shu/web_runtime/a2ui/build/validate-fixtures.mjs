// 临时验证：新 fixture 必须通过官方 MessageProcessor schema 校验（0 错误）。
import { JSDOM } from 'jsdom';
import { readFileSync } from 'node:fs';

const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', { pretendToBeVisual: true });
for (const key of Object.getOwnPropertyNames(dom.window)) {
  if (!(key in globalThis)) { try { globalThis[key] = dom.window[key]; } catch {} }
}
globalThis.matchMedia ||= (q) => ({ matches:false, media:q, addEventListener(){}, removeEventListener(){}, addListener(){}, removeListener(){}, onchange:null, dispatchEvent(){ return false; } });
globalThis.ResizeObserver ||= class { observe(){} unobserve(){} disconnect(){} };

const fixtures = process.argv.slice(2);
let failed = false;
for (const path of fixtures) {
  const mod = await import(new URL('../renderer.esm.min.js', import.meta.url).href);
  const host = mod.createHost({ onAction: () => {} });
  const messages = JSON.parse(readFileSync(path, 'utf-8'));
  const errors = host.processMessagesWithErrors(messages);
  const summary = errors.map(e => e.error && `${e.error.code}@${e.error.path || ''}: ${e.error.message}`).join(' | ');
  console.log(`${errors.length ? 'FAIL' : 'OK  '} ${path.split('/').pop()} errors=${errors.length}${summary ? ' :: ' + summary.slice(0, 300) : ''}`);
  if (errors.length) failed = true;
  host.dispose();
}
process.exit(failed ? 1 : 0);
