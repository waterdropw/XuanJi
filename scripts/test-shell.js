'use strict';
// Zero-dependency tests execute the actual shipped page script, not a model of it.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { spawnSync } = require('node:child_process');
const root = path.resolve(__dirname, '..');
const htmlPath = path.join(root, 'buildroot-external/board/xuanji/common/rootfs-overlay/usr/share/xuanji/shell/index.html');
const html = fs.readFileSync(htmlPath, 'utf8');
const source = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function harness(options = {}) {
  let now = 0, nextTimer = 1;
  const timers = new Map(), raf = [], events = new Map(), elements = new Map();
  const sockets = [], posts = [], power = [], storage = options.storage || new Map();
  class Element {
    constructor(tag) {
      this.tagName = tag; this.children = []; this.parentNode = null; this.style = {};
      this.className = ''; this._text = ''; this.listeners = new Map();
      this.classList = { toggle: () => {} };
      this.clientLeft = 0; this.clientTop = 0;
      this.clientWidth = 140; this.clientHeight = 60;
      this.contentWindow = {};
    }
    setAttribute(name, value) { this[name] = value; }
    set id(value) { this._id = value; elements.set(value, this); }
    get id() { return this._id; }
    set textContent(value) { this._text = value; this.replaceChildren(); }
    get textContent() { return this._text + this.children.map(ch => ch.textContent).join(''); }
    appendChild(ch) { ch.parentNode = this; this.children.push(ch); return ch; }
    replaceChildren(...children) {
      this.children.forEach(ch => { ch.parentNode = null; }); this.children = [];
      children.forEach(ch => this.appendChild(ch));
    }
    addEventListener(name, fn) { this.listeners.set(name, fn); }
    contains(el) { return el === this || this.children.some(ch => ch.contains(el)); }
    get isConnected() { return !!this.parentNode && (this.parentNode === body || this.parentNode.isConnected); }
    getClientRects() {
      for (let el = this; el; el = el.parentNode) if (el.style.display === 'none') return [];
      return this.isConnected ? [this.getBoundingClientRect()] : [];
    }
    getBoundingClientRect() { return { x: 100, y: 200, width: 140, height: 60 }; }
    pointer() {
      let stopped = false;
      const event = { target: this, stopPropagation() { stopped = true; } };
      this.listeners.get('pointerdown')?.(event);
      if (!stopped) emit('pointerdown', event);
    }
  }
  const body = new Element('body');
  ['bar', 'link', 'rtt', 'qizheng', 'surface', 'meta', 'diagnostic-controls', 'blackout'].forEach(id => {
    const el = new Element('div'); el.id = id; body.appendChild(el);
  });
  elements.get('surface').style.display = 'none'; elements.get('blackout').style.display = 'none';
  function emit(name, ev) { (events.get(name) || []).forEach(fn => fn(ev)); }
  function timer(fn, delay, repeat) { const id = nextTimer++; timers.set(id, { fn, at: now + delay, repeat }); return id; }
  function advance(ms) {
    const target = now + ms;
    for (;;) {
      const entry = [...timers.entries()].filter(([, t]) => t.at <= target).sort((a, b) => a[1].at - b[1].at)[0];
      if (!entry) break;
      const [id, t] = entry; now = t.at;
      if (t.repeat) t.at += t.repeat; else timers.delete(id);
      t.fn();
    }
    now = target;
  }
  class Socket {
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; sockets.push(this); }
    send(value) { if (options.sendThrows) throw new Error('send'); this.sent.push(JSON.parse(value)); }
    close() { this.readyState = 3; this.onclose?.(); }
    open() { this.readyState = 1; this.onopen?.(); }
    message(value) { this.onmessage?.({ data: typeof value === 'string' ? value : JSON.stringify(value) }); }
  }
  const context = {
    URLSearchParams, Map, AbortController, console, performance: { now: () => now },
    location: { search: options.search || '?device=panel-a&boot=boot-a&diagnostics=1' },
    innerWidth: 1024, innerHeight: 768,
    document: { getElementById: id => elements.get(id) || null, createElement: tag => new Element(tag) },
    localStorage: {
      getItem(key) { if (options.storageThrows) throw new Error('read'); return storage.get(key) || null; },
      setItem(key, value) { if (options.storageThrows) throw new Error('write'); storage.set(key, value); }
    },
    getComputedStyle: el => ({ display: el.style.display || 'block', visibility: el.style.visibility || 'visible', opacity: el.style.opacity || '1' }),
    WebSocket: options.constructThrows ? class { constructor() { throw new Error('socket'); } } : Socket,
    setTimeout: (fn, ms) => timer(fn, ms, 0), clearTimeout: id => timers.delete(id),
    setInterval: (fn, ms) => timer(fn, ms, ms), clearInterval: id => timers.delete(id),
    requestAnimationFrame: fn => raf.push(fn),
    addEventListener: (name, fn) => events.set(name, [...(events.get(name) || []), fn]),
    fetch: (url, init) => {
      posts.push({ url, ...init, data: JSON.parse(init.body) });
      if (options.fetchHangs) return new Promise((resolve, reject) => init.signal.addEventListener('abort', () => reject(new Error('aborted'))));
      return Promise.resolve({ ok: true });
    }
  };
  context.window = context;
  // Worker 总线 stub：壳页把 WS+心跳整体放进 Blob Worker（独立线程）。
  // 沙箱在同一 vm 上下文内执行 blob 源码，共享 Socket/timer stub，
  // 与真实浏览器中 Worker 与主线程共享 WebProcess 资源的行为对齐。
  context.Blob = class { constructor(parts) { this._src = parts.map(String).join(''); } };
  context.URL = { createObjectURL: blob => blob._src };
  context.Worker = class {
    constructor(src) {
      const selfStub = { postMessage: data => { if (this.onmessage) this.onmessage({ data }); } };
      context.__workerSelf = selfStub;
      vm.runInContext(`var self = __workerSelf; (0, eval)(${JSON.stringify(src)});`, context,
        { filename: 'worker-blob.js' });
      this._self = selfStub;
    }
    postMessage(data) { if (this._self.onmessage) this._self.onmessage({ data }); }
  };
  if (options.bridge) context.webkit = { messageHandlers: { xuanjiPower: { postMessage: value => power.push(value) } } };
  vm.createContext(context); vm.runInContext(source, context, { filename: htmlPath });
  function paint() { for (let i = 0; i < 2; i++) raf.splice(0).forEach(fn => fn()); }
  function ready() { sockets.at(-1).open(); sockets.at(-1).message({ type: 'device.ready' }); }
  const messages = type => sockets.flatMap(s => s.sent).filter(m => m.type === type);
  return { c: context, sockets, elements, storage, posts, power, advance, paint, ready, messages, emit,
    msg: value => sockets.at(-1).message(value), snapshot: () => JSON.parse(JSON.stringify(context.diagnosticSnapshot())) };
}
const text = value => ({ component: 'Text', props: { text: value }, children: [] });
const button = (label = '+1', action = 'counter.increment') => ({ component: 'Button', props: { text: label, action }, children: [] });
const column = (...children) => ({ component: 'Column', props: {}, children });
// A2UI fixture builders: nested ergonomics flatten into the wire payload.
let uid = 0;
function flatten(node, list) {
  const id = 'c' + (++uid);
  const entry = { id, component: { type: node.component, ...node.props } };
  const kids = node.children.map(ch => flatten(ch, list));
  if (kids.length === 1) entry.component.child = kids[0];
  else if (kids.length > 1) entry.component.children = kids;
  list.push(entry);
  return id;
}
const payload = tree => { uid = 0; const list = []; flatten(tree, list);
  return { surfaceId: 'main', catalogId: 'xuanji/display@1', components: list, dataModel: {} }; };
const raw = (components, dataModel = {}) =>
  ({ surfaceId: 'main', catalogId: 'xuanji/display@1', components, dataModel });
const counterPayload = (value = 0) => ({ surfaceId: 'main', catalogId: 'xuanji/display@1', components: [
  { id: 'root', component: { type: 'Column', children: ['value', 'inc'] } },
  { id: 'value', component: { type: 'Text', text: { path: '$.dataModel.counter.value' } } },
  { id: 'inc', component: { type: 'Button', text: '+1', action: 'counter.increment' } }],
  dataModel: { counter: { value } } });
const sw = (rev, ui = text(`rev ${rev}`), extra = {}) => ({ type: 'surface.switch', surface_id: 'main', session_id: 's1', view_rev: rev, display: 'on', ui: ui && ui.catalogId ? ui : payload(ui), ...extra });
const blank = (rev, wake = ['network', 'touch']) => ({ type: 'surface.blank', surface_id: 'main', view_rev: rev, display: 'off', wake_mask: wake });
const patch = (base, rev, ops, extra = {}) => ({ type: 'surface.patch', surface_id: 'main', session_id: 's1', base_view_rev: base, view_rev: rev, ops, ...extra });
const dm = value => ({ type: 'updateDataModel', values: { '/counter/value': value } });
const dm2 = (pointer, value) => ({ type: 'updateDataModel', values: { [pointer]: value } });
function active() { const h = harness(); h.ready(); h.msg(sw(1, counterPayload(0))); h.paint(); return h; }

test('page script syntax and CGI executable syntax', () => {
  new vm.Script(source);
  const cgi = path.join(path.dirname(htmlPath), 'cgi-bin/diagnostics');
  assert.equal(spawnSync('sh', ['-n', cgi]).status, 0);
  assert.ok(fs.statSync(cgi).mode & 0o111);
  assert.match(html, /#blackout[^}]*z-index: 2147483647[^}]*background: #000/);
});
test('hello uses identity/boot baseline and no business storage', () => {
  const h = harness(); h.ready();
  assert.deepEqual(h.messages('device.hello')[0], { type: 'device.hello', device_id: 'panel-a', boot_id: 'boot-a',
    role: 'kiosk', protocol_ver: 1, surfaces: ['main'], input_sources: ['touch'],
    capabilities: ['touch', 'page.view', 'page.a2ui'], last_input_seq: 0 });
  h.c.sendInput('test');
  assert.equal(h.storage.size, 1);
  assert.equal([...h.storage.keys()][0], 'xuanji:last_input_seq:["panel-a","boot-a"]');
});
test('not ready, foreign surface/device/boot and malformed frames cannot render', () => {
  const h = harness(); h.sockets[0].open(); h.msg(sw(10));
  assert.equal(h.c.session.surface, null); h.msg({ type: 'device.ready' });
  [null, [], 42, '{broken', sw(10, text('wrong'), { surface_id: 'secondary' }),
    sw(10, text('wrong'), { device_id: 'panel-b' }), sw(10, text('wrong'), { boot_id: 'boot-b' })].forEach(m => h.msg(m));
  assert.equal(h.c.session.rev, 0); assert.equal(h.messages('surface.resync').length, 0);
});
test('monotonic switch/blank, duplicate switch disallowed except pending resync', () => {
  const h = active(); h.msg(sw(4)); h.msg(sw(3)); h.msg(blank(2)); h.msg(sw(4, text('duplicate')));
  assert.equal(h.elements.get('surface').textContent, 'rev 4');
  h.c.requestResync(); h.msg(sw(4, text('resynced'))); h.paint();
  assert.equal(h.elements.get('surface').textContent, 'resynced'); assert.equal(h.c.session.resyncPending, false);
  h.msg(blank(5)); h.msg(sw(4)); h.msg(blank(3)); h.paint();
  assert.equal(h.c.session.rev, 5); assert.equal(h.c.session.surface, null);
  assert.equal(h.elements.get('blackout').style.display, 'block');
  assert.equal(h.elements.get('surface').children.length, 0);
  assert.equal(h.messages('surface.ack').at(-1).view_rev, 5);
  assert.equal(h.messages('surface.power_ack').length, 0);
});
test('blank sends only existing main surface.ack after two frames, without power ACK fields', () => {
  const h = active(), before = h.messages('surface.ack').length;
  h.msg(blank(2));
  assert.equal(h.messages('surface.ack').length, before);
  h.paint();
  const ack = h.messages('surface.ack').at(-1);
  assert.equal(ack.type, 'surface.ack'); assert.equal(ack.surface_id, 'main'); assert.equal(ack.view_rev, 2);
  assert.ok(Number.isFinite(Date.parse(ack.applied_at)));
  assert.deepEqual(Object.keys(ack).sort(), ['type', 'surface_id', 'view_rev', 'applied_at'].sort());
  assert.equal(h.messages('surface.power_ack').length, 0);
  assert.doesNotMatch(source, /surface\.power_ack/);
});
test('opaque full-screen static business layer stacks above animated fallback', () => {
  const css = html.match(/#surface\s*\{([^}]+)\}/)[1];
  assert.match(css, /position:\s*fixed/); assert.match(css, /inset:\s*0/);
  assert.match(css, /z-index:\s*1/); assert.match(css, /background:\s*#0a0e1a/);
  assert.doesNotMatch(css, /animation:|opacity:/);
  const h = active(); h.msg(sw(2, { component: 'TextPanel', props: { text: 'static panel' }, children: [] }));
  assert.equal(h.elements.get('surface').style.display, 'flex');
  assert.equal(h.elements.get('surface').textContent, 'static panel');
  assert.equal(h.snapshot().business_visible, true);
});
test('shared broadcasts without input_seq still apply after local input and same-rev resync is accepted', () => {
  const h = active(); h.c.sendInput('counter.increment'); h.c.sendInput('counter.increment');
  h.msg(patch(1, 2, [dm('shared 2')]));
  assert.equal(h.c.session.rev, 2); assert.equal(h.c.session.inputSeq, 2);
  h.msg(sw(3, column(text('shared snapshot'), button())));
  assert.equal(h.c.session.rev, 3);
  h.c.requestResync(); h.msg(sw(3, column(text('same-rev full'), button()))); h.paint();
  assert.equal(h.elements.get('surface').textContent, 'same-rev full+1');
  assert.equal(h.c.session.resyncPending, false); assert.equal(h.c.session.inputSeq, 2);
  assert.equal(h.messages('surface.ack').at(-1).view_rev, 3);
});
test('ACK waits for two frames and superseded/old epoch callbacks cannot ACK', () => {
  const h = harness(); h.ready(); h.msg(sw(1));
  assert.equal(h.messages('surface.ack').length, 0);
  h.msg(sw(2)); h.paint();
  assert.deepEqual(h.messages('surface.ack').map(m => m.view_rev), [2]);
  h.msg(sw(3)); h.sockets[0].close(); h.paint();
  assert.equal(h.messages('surface.ack').length, 1);
});
test('updateDataModel patches commit atomically, mutate only dataModel and re-render bindings', () => {
  const h = active(), old = h.c.session.surface, oldDOM = h.elements.get('surface').children[0];
  h.msg(patch(1, 2, [dm(1)]));
  assert.equal(old.dataModel.counter.value, 0); assert.ok(Object.isFrozen(h.c.session.surface.components));
  assert.notEqual(h.elements.get('surface').children[0], oldDOM);
  assert.equal(h.elements.get('surface').textContent, '1+1');
  h.msg(patch(2, 3, [dm('root')])); h.paint();
  assert.equal(h.elements.get('surface').textContent, 'root+1');
  assert.equal(h.c.session.surface.dataModel.counter.value, 'root');
  assert.equal(h.messages('surface.ack').at(-1).view_rev, 3);
});
test('patch base_rev alias supported but conflicting canonical base rejected', () => {
  const h = active();
  const p = patch(1, 2, [dm('alias')]); delete p.base_view_rev; p.base_rev = 1;
  h.msg(p); assert.equal(h.c.session.rev, 2);
  h.msg(patch(99, 3, [dm('bad')], { base_rev: 2 }));
  assert.equal(h.c.session.rev, 2); assert.equal(h.c.session.resyncPending, true);
});
for (const [name, make] of Object.entries({
  baseline: () => patch(0, 2, [dm(2)]),
  session: () => patch(1, 2, [dm(2)], { session_id: 's2' }),
  missingPointer: () => patch(1, 2, [dm2('/counter/nope', 2)]),
  stringPointer: () => patch(1, 2, [{ type: 'updateDataModel', values: { 'counter.value': 2 } }]),
  unsupportedOp: () => patch(1, 2, [{ type: 'updateDataModel', values: { '/counter/value': 2 }, op: 'eval' }]),
  legacyTreeOp: () => patch(1, 2, [{ path: [], ui: text('legacy') }]),
  partialFailure: () => patch(1, 2, [dm(2), dm2('/counter/nope', 3)]),
  tooManyOps: () => patch(1, 2, Array.from({ length: 129 }, () => dm(2))),
  noOps: () => patch(1, 2, []),
  missingType: () => patch(1, 2, [{ values: { '/counter/value': 2 } }]),
  missingValues: () => patch(1, 2, [{ type: 'updateDataModel' }])
})) test(`invalid patch ${name} preserves DOM/rev and requests one resync`, () => {
  const h = active(), node = h.elements.get('surface').children[0];
  h.msg(make()); h.msg(make());
  assert.equal(h.c.session.rev, 1); assert.equal(h.elements.get('surface').children[0], node);
  assert.equal(h.messages('surface.resync').length, 1); assert.equal(h.c.session.resyncPending, true);
});
test('resync times out/retries, newer patch cannot bypass pending snapshot, same version recovery', () => {
  const h = active(); h.c.requestResync(); h.c.requestResync();
  h.advance(3000); assert.equal(h.messages('surface.resync').length, 2);
  h.msg(patch(1, 2, [dm(2)])); assert.equal(h.c.session.rev, 1);
  h.msg(sw(1, text('full'))); h.advance(3000);
  assert.equal(h.messages('surface.resync').length, 2); assert.equal(h.c.session.resyncPending, false);
});
test('resync sends at most three attempts then reconnects and registers for a full snapshot', () => {
  const h = active(); h.c.requestResync(); h.advance(9000);
  assert.equal(h.messages('surface.resync').length, 3);
  assert.equal(h.c.session.ready, false); assert.equal(h.c.session.surface, null);
  assert.equal(h.c.session.resyncPending, false);
  h.advance(1000); h.ready(); h.msg(sw(1, text('replayed')));
  assert.equal(h.messages('device.hello').length, 2); assert.equal(h.c.session.ready, true);
  assert.equal(h.elements.get('surface').textContent, 'replayed');
});
test('late old revisions neither request resync nor force a reconnect', () => {
  const h = active(); h.msg(sw(10));
  for (let i = 0; i < 10; i++) { h.msg(sw(2)); h.msg(blank(3)); h.msg(patch(1, 2, [dm(2)])); }
  assert.equal(h.c.session.rev, 10); assert.equal(h.messages('surface.resync').length, 0);
  assert.equal(h.sockets.length, 1); assert.equal(h.c.session.ready, true);
});
test('blank resync same version ends retry without restoring business tree', () => {
  const h = active(); h.msg(blank(2)); h.c.requestResync(); h.msg(blank(2)); h.advance(3000);
  assert.equal(h.c.session.rev, 2); assert.equal(h.c.session.surface, null);
  assert.equal(h.c.session.resyncPending, false); assert.equal(h.messages('surface.resync').length, 1);
});
for (const [name, make] of Object.entries({
  component: () => raw([{ id: 'a', component: { type: 'iframe' } }]),
  dangerousProp: () => raw([{ id: 'a', component: { type: 'Text', text: 'x', onclick: 'alert(1)' } }]),
  style: () => raw([{ id: 'a', component: { type: 'Text', text: 'x', style: 'display:none' } }]),
  url: () => raw([{ id: 'a', component: { type: 'Text', text: 'x', src: 'https://evil' } }]),
  prototype: () => JSON.parse('{"surfaceId":"main","catalogId":"xuanji/display@1","components":[{"id":"a","component":{"type":"Text","text":"x","__proto__":{}}}],"dataModel":{}}'),
  unknownAction: () => payload(button('evil', 'shell.exec')),
  actionOnText: () => raw([{ id: 'a', component: { type: 'Text', text: 'x', action: 'counter.increment' } }]),
  objectText: () => raw([{ id: 'a', component: { type: 'Text', text: {} } }]),
  arrayComponent: () => raw([{ id: 'a', component: [] }]),
  nullChild: () => raw([{ id: 'a', component: { type: 'Column', children: [null] } }]),
  unknownEntryKey: () => ({ ...raw([{ id: 'a', component: { type: 'Text', text: 'x' } }]), html: '<script>' }),
  badCatalog: () => ({ ...raw([{ id: 'a', component: { type: 'Text', text: 'x' } }]), catalogId: 'other@1' }),
  twoRoots: () => raw([{ id: 'a', component: { type: 'Text', text: 'x' } }, { id: 'b', component: { type: 'Text', text: 'y' } }]),
  missingRef: () => raw([{ id: 'a', component: { type: 'Column', children: ['ghost'] } }]),
  cycle: () => raw([{ id: 'a', component: { type: 'Column', children: ['b'] } }, { id: 'b', component: { type: 'Column', children: ['a'] } }, { id: 'r', component: { type: 'Text', text: 'r' } }]),
  unreachable: () => raw([{ id: 'r', component: { type: 'Text', text: 'r' } }, { id: 'a', component: { type: 'Column', children: ['b'] } }, { id: 'b', component: { type: 'Column', children: ['a'] } }]),
  childXor: () => raw([{ id: 'a', component: { type: 'Column', child: 'b', children: ['b'] } }, { id: 'b', component: { type: 'Text', text: 'x' } }]),
  boundMissing: () => raw([{ id: 'a', component: { type: 'Text', text: { path: '$.dataModel.missing' } } }]),
  badBindingPath: () => raw([{ id: 'a', component: { type: 'Text', text: { path: 'dataModel.x' } } }]),
  bindingObject: () => raw([{ id: 'a', component: { type: 'Text', text: { path: '$.dataModel.obj' } } }], { obj: {} }),
  textLimit: () => payload(text('a'.repeat(8193))),
  nodeLimit: () => payload(column(...Array.from({ length: 512 }, () => text('a')))),
  totalTextLimit: () => payload(column(...Array.from({ length: 5 }, () => text('a'.repeat(8192))))),
  depthLimit: () => payload(Array.from({ length: 32 }).reduce(node => column(node), text('deep')))
})) test(`unsafe/oversized switch ${name} is rejected before any DOM mutation`, () => {
  const h = active(), node = h.elements.get('surface').children[0]; h.msg(sw(2, make()));
  assert.equal(h.c.session.rev, 1); assert.equal(h.elements.get('surface').children[0], node);
  assert.equal(h.messages('surface.resync').length, 1);
});
test('text uses literal textContent, never HTML, and zero length strings render', () => {
  const h = active(); h.msg(sw(2, text('<img src=x onerror=evil()>')));
  assert.equal(h.elements.get('surface').textContent, '<img src=x onerror=evil()>');
  h.msg(sw(3, text(''))); assert.equal(h.elements.get('surface').textContent, '');
});
test('PageView renders a sandboxed iframe; unsafe srcs/children stay rejected', () => {
  const h = active();
  const page = (src, children = []) => ({ component: 'PageView', props: src ? { src } : {}, children });
  h.msg(sw(2, column(text('页面'), page('http://10.0.2.2:8000/artifacts/demo/v1'))));
  const root = h.elements.get('surface').children[0];
  const frame = root.children[1];
  assert.equal(frame.tagName, 'iframe');
  assert.equal(frame.src, 'http://10.0.2.2:8000/artifacts/demo/v1');
  assert.equal(frame.sandbox, 'allow-scripts allow-pointer-lock');
  assert.equal(frame.title, 'xuanji-page');
  assert.equal(frame.className, 'ui-page');
  assert.equal(frame.children.length, 0);
  // 诊断上报 iframe 内容盒：页面内坐标 ↔ 屏幕坐标的映射依据。
  assert.deepEqual(h.snapshot().page_view_bounds,
    { x: 100, y: 200, width: 140, height: 60 });
  // 非 http(s) scheme、无 src、携带 children、src 出现在非 PageView 上：全部拒绝并只请求一次 resync
  for (const bad of [page('javascript:alert(1)'), page('data:text/html,<b>x</b>'), page(null),
                     page('https://x', [text('in')]), { component: 'Text', props: { src: 'https://evil' }, children: [] }]) {
    h.msg(sw(3, bad)); h.msg(sw(3, bad));
  }
  assert.equal(h.c.session.rev, 2);
  assert.equal(h.elements.get('surface').children[0].children[1].tagName, 'iframe');
  assert.equal(h.messages('surface.resync').length, 1);
  assert.equal(h.c.session.resyncPending, true);
});
test('PageView markers relay only whitelisted iframe messages with a monotonic seq', () => {
  const h = active();
  const page = { component: 'PageView', props: { src: 'http://10.0.2.2:8000/artifacts/demo/v1' }, children: [] };
  h.msg(sw(2, column(text('页面'), page)));
  const frame = h.elements.get('surface').children[0].children[1];
  const marker = (data, source = frame.contentWindow) => h.emit('message', { source, data });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_PAGE_READY' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_CONTROL:explode:10,20,30,40' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_A2UI_ERRORS:0' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_A2UI_PICK:100,-20,120,40' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_A2UI_PICK_MISS' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_A2UI_PICK:1,2,3,4' });
  // 非法来源/类型/语法/长度一律忽略。
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_PICK:core' }, {});
  marker({ type: 'other', marker: 'XUANJI_PICK:core' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_PICK:' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_PART:cap:1' });
  marker({ type: 'xuanji-page-marker', marker: 'X' + 'A'.repeat(200) });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_A2UI_ERRORS:-1' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_A2UI_PICK:1,2,3' });
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_A2UI_PICK:x,y,w,h' });
  const snapshot = h.snapshot();
  assert.deepEqual(snapshot.page_markers, [
    { seq: 1, marker: 'XUANJI_PAGE_READY' },
    { seq: 2, marker: 'XUANJI_CONTROL:explode:10,20,30,40' },
    { seq: 3, marker: 'XUANJI_A2UI_ERRORS:0' },
    { seq: 4, marker: 'XUANJI_A2UI_PICK:100,-20,120,40' },
    { seq: 5, marker: 'XUANJI_A2UI_PICK_MISS' },
    { seq: 6, marker: 'XUANJI_A2UI_PICK:1,2,3,4' }]);
  assert.equal(snapshot.marker_seq, 6);
  // 灭屏/切换后旧 iframe 不再可注入。
  h.msg(blank(4)); h.paint();
  marker({ type: 'xuanji-page-marker', marker: 'XUANJI_PICK:core' });
  assert.equal(h.snapshot().marker_seq, 6);
});
test('page.a2ui relays official wire messages to the live PageView only', () => {
  const h = active();
  const page = { component: 'PageView',
    props: { src: 'http://10.0.2.2:8000/artifacts/a2ui-host/v1' }, children: [] };
  h.msg(sw(2, column(text('页面'), page)));
  const frame = h.elements.get('surface').children[0].children[1];
  const pushed = [];
  frame.contentWindow.postMessage = (msg) => pushed.push(msg);
  const push = (rev, session, messages, extra = {}) =>
    h.msg({ type: 'page.a2ui', surface_id: 'main', session_id: session,
            view_rev: rev, messages, ...extra });
  const messages = [{ version: '1.0', createSurface: { surfaceId: 'main' } }];
  // 过期 rev / 未来 rev / 异 session / 空消息 / 非数组 / 超限载荷：全部丢弃。
  push(1, 's1', messages);
  push(3, 's1', messages);
  push(2, 's2', messages);
  push(2, 's1', []);
  push(2, 's1', 'x');
  push(2, 's1', [{ oversized: 'B'.repeat(200000) }]);
  assert.equal(pushed.length, 0);
  push(2, 's1', messages);
  assert.deepEqual(JSON.parse(JSON.stringify(pushed)),
    [{ type: 'xuanji-page-a2ui', messages }]);
});
test('PAGE_READY requests a2ui replay; same view/rev replay reaches the live iframe', () => {
  const h = active();
  const page = { component: 'PageView',
    props: { src: 'http://10.0.2.2:8000/artifacts/a2ui-host/v1' }, children: [] };
  h.msg(sw(2, column(text('页面'), page)));
  const frame = h.elements.get('surface').children[0].children[1];
  const pushed = [];
  frame.contentWindow.postMessage = (msg) => pushed.push(msg);
  const marker = () => h.emit('message',
    { source: frame.contentWindow, data: { type: 'xuanji-page-marker', marker: 'XUANJI_PAGE_READY' } });
  const messages = [{ version: '1.0', createSurface: { surfaceId: 'main' } }];
  // 首载 PAGE_READY：向枢发 sync 请求（尚无批次可放，枢不回消息）。
  marker();
  assert.deepEqual(h.messages('page.a2ui.sync'),
    [{ type: 'page.a2ui.sync', surface_id: 'main' }]);
  assert.equal(pushed.length, 0);
  // 页面重载（Cog 崩溃恢复路径）：新 PAGE_READY 再次 sync；枢回放同
  // 会话同 rev 的最近一批 → 经既有 page.a2ui 通道转发进 iframe。
  marker();
  assert.equal(h.messages('page.a2ui.sync').length, 2);
  h.msg({ type: 'page.a2ui', surface_id: 'main', session_id: 's1',
          view_rev: 2, messages });
  assert.deepEqual(JSON.parse(JSON.stringify(pushed)),
    [{ type: 'xuanji-page-a2ui', messages }]);
  // 非 PageView 视图（无 iframe）时 PAGE_READY 不发 sync。
  h.msg(sw(3, text('plain')));
  const syncBefore = h.messages('page.a2ui.sync').length;
  h.emit('message', { source: {}, data: { type: 'xuanji-page-marker', marker: 'XUANJI_PAGE_READY' } });
  assert.equal(h.messages('page.a2ui.sync').length, syncBefore);
});
test('A2UI page actions relay as a2ui: input text with lexical validation', () => {
  const h = active();
  const page = { component: 'PageView',
    props: { src: 'http://10.0.2.2:8000/artifacts/a2ui-host/v1' }, children: [] };
  h.msg(sw(2, column(text('页面'), page)));
  const frame = h.elements.get('surface').children[0].children[1];
  const action = (data, source = frame.contentWindow) =>
    h.emit('message', { source, data });
  action({ type: 'xuanji-page-action', name: 'book_restaurant' });
  assert.equal(h.messages('input.event').at(-1).text, 'a2ui:book_restaurant');
  // 非法词法 / 超长 / 错误来源 / 未知类型：一律不上行。
  const before = h.messages('input.event').length;
  action({ type: 'xuanji-page-action', name: 'bad name!' });
  action({ type: 'xuanji-page-action', name: 'x'.repeat(64) });
  action({ type: 'xuanji-page-action', name: 'ok' }, {});
  action({ type: 'other', name: 'ok' });
  assert.equal(h.messages('input.event').length, before);
  // 灭屏后旧 iframe 失效，action 不再上行。
  h.msg(blank(3)); h.paint();
  action({ type: 'xuanji-page-action', name: 'book_restaurant' });
  assert.equal(h.messages('input.event').length, before);
});
test('root PageView enters full-screen page mode and leaves it on other trees', () => {
  const h = active();
  h.msg(sw(2, { component: 'PageView',
    props: { src: 'http://10.0.2.2:8000/artifacts/demo/v1' }, children: [] }));
  assert.equal(h.elements.get('surface').className, 'page-mode');
  assert.equal(h.elements.get('surface').children[0].tagName, 'iframe');
  h.msg(sw(3, text('plain')));
  assert.equal(h.elements.get('surface').className, '');
  h.msg(sw(4, { component: 'PageView',
    props: { src: 'http://10.0.2.2:8000/artifacts/demo/v1' }, children: [] }));
  h.msg(blank(5)); h.paint();
  assert.equal(h.elements.get('surface').className, '');
});
test('Button action, not label, maps to input text; old detached buttons cannot input', () => {
  const h = active(), node = h.elements.get('surface').children[0].children[1]; node.pointer();
  assert.equal(h.messages('input.event').at(-1).text, 'counter.increment');
  h.msg(sw(2, text('new'))); node.pointer(); assert.equal(h.messages('input.event').length, 1);
});
test('input ordering and expiration reject late automatic switches, network presentation is independent', () => {
  const h = active(); h.c.sendInput('A'); h.c.sendInput('B');
  h.msg(sw(3, text('old A'), { input_seq: 1 })); assert.equal(h.c.session.rev, 1);
  h.msg(sw(4, text('expired'), { expires_at: '2000-01-01T00:00:00Z' })); assert.equal(h.c.session.rev, 1);
  h.msg(sw(5, text('network'), { event_id: 'network' })); assert.equal(h.c.session.rev, 5);
});
test('black fallback does not reveal shell/debug and touch wake never locally selects display/session', () => {
  const h = active(); h.msg(blank(2, ['network'])); h.emit('pointerdown', {});
  assert.equal(h.messages('input.event').length, 0); assert.equal(h.snapshot().business_visible, false);
  assert.deepEqual(h.snapshot().button_bounds, {});
  h.msg(blank(3, ['touch'])); h.emit('pointerdown', {});
  assert.equal(h.messages('input.event').at(-1).text, '唤醒');
  assert.equal(h.c.session.display, 'off'); assert.equal(h.c.session.surface, null);
  h.msg(sw(4, text('network wake'))); assert.equal(h.c.session.display, 'on');
  assert.equal(h.elements.get('blackout').style.display, 'none'); assert.equal(h.snapshot().business_visible, true);
});
test('display off switch keeps only current snapshot and patch preserves black mask', () => {
  const h = active(); h.msg(sw(2, raw([
    { id: 'root', component: { type: 'Column', children: ['value', 'inc'] } },
    { id: 'value', component: { type: 'Text', text: { path: '$.dataModel.counter.value' } } },
    { id: 'inc', component: { type: 'Button', text: '+1', action: 'counter.increment' } }],
    { counter: { value: 'hidden' } }), { display: 'off' }));
  assert.ok(h.c.session.surface); assert.equal(h.snapshot().business_visible, false);
  h.msg(patch(2, 3, [dm('hidden patch')])); h.paint();
  assert.equal(h.c.session.rev, 3); assert.equal(h.c.session.display, 'off');
  assert.equal(h.elements.get('blackout').style.display, 'block');
  assert.equal(h.messages('surface.ack').at(-1).view_rev, 3);
  h.msg(blank(4)); assert.equal(h.c.session.surface, null);
});
test('native bridge off/on and unsupported result still ACK logical black', () => {
  const h = harness({ bridge: true }); h.ready(); h.msg(sw(1)); h.msg(blank(2));
  assert.deepEqual(h.power, ['off']);
  h.emit('xuanji-power', { detail: { display: 'off', mode: 'unsupported', success: false } }); h.paint();
  assert.equal(h.snapshot().power_mode, 'unsupported');
  assert.equal(h.messages('surface.ack').at(-1).view_rev, 2);
  assert.equal(h.messages('surface.power_ack').length, 0);
  h.msg(sw(3)); assert.deepEqual(h.power, ['off', 'on']);
  h.emit('xuanji-power', { detail: { display: 'off', mode: 'dpms', success: true } });
  assert.equal(h.snapshot().power_mode, 'pending');
  h.emit('xuanji-power', { detail: { display: 'on', mode: 'dpms', success: true } });
  assert.equal(h.snapshot().power_mode, 'dpms');
});
test('ping continues during blank, pong seq/RTT validated, silence rebuilds socket and keeps rev', () => {
  const h = active(); h.msg(blank(2)); h.advance(5000); h.msg({ type: 'pong', seq: 2 });
  assert.equal(h.c.session.pongSeq, 2); h.advance(5000);
  assert.equal(h.messages('ping').length, 3);
  h.msg({ type: 'pong', seq: 1 }); h.msg({ type: 'pong', seq: 999 }); h.msg({ type: 'pong', seq: true });
  assert.equal(h.c.session.pongSeq, 2); h.advance(10000);
  // pong 静默 15s：Worker 只重建 socket（不通知主线程毁视图），
  // 业务状态与 rev 保留——同 rev 重放会被等 rev 守卫跳过。
  assert.equal(h.c.session.ready, false); assert.equal(h.c.session.rev, 2);
  h.advance(1000); assert.equal(h.sockets.length, 2); h.ready();
  h.msg(blank(2)); assert.equal(h.c.session.rev, 2); assert.equal(h.c.session.ready, true);
});
test('busy incoming surface traffic cannot replace a pong for heartbeat', () => {
  const h = active(); h.advance(10000); h.msg(sw(2)); h.advance(5000);
  // 静默 15s 只重建连接：业务视图保留等待重放，不再清空。
  assert.equal(h.c.session.ready, false);
  assert.ok(h.elements.get('surface').children.length > 0);
});
test('close keeps view/rev; reconnect skips same-rev replay, newer snapshot applies', () => {
  const h = active(); h.c.requestResync(); h.sockets[0].close();
  // 瞬断：主线程保留视图与 rev，等待 Worker 重连（不清业务、不重置会话）。
  assert.equal(h.c.session.ready, false); assert.equal(h.c.session.resyncPending, false);
  assert.equal(h.elements.get('surface').textContent, '0+1'); assert.equal(h.c.session.rev, 1);
  h.advance(1000); h.ready();
  h.msg(sw(1)); assert.equal(h.elements.get('surface').textContent, '0+1');
  h.msg(sw(2, text('new epoch'))); h.paint();
  assert.equal(h.c.session.rev, 2); assert.equal(h.elements.get('surface').textContent, 'new epoch');
});
test('old socket open/message/close/error cannot pollute current connection or send old ACK', () => {
  const h = active(), old = h.sockets[0]; old.close(); h.advance(1000); h.ready(); h.msg(sw(2, text('fresh')));
  const helloCount = h.messages('device.hello').length;
  old.onopen(); old.message(sw(999)); old.onclose(); old.onerror(); h.paint();
  assert.equal(h.c.session.ready, true); assert.equal(h.c.session.rev, 2);
  assert.equal(h.messages('device.hello').length, helloCount); assert.equal(h.elements.get('surface').textContent, 'fresh');
});
test('same DEVICE/BOOT survives Cog reload; different boot/device isolated; storage load failure safe', () => {
  const storage = new Map(), h = harness({ storage }); h.ready(); h.c.sendInput('one'); h.c.sendInput('two');
  const reload = harness({ storage }); reload.ready();
  assert.equal(reload.messages('device.hello')[0].last_input_seq, 2);
  reload.c.sendInput('three'); assert.equal(reload.c.session.inputSeq, 3);
  for (const search of ['?device=panel-a&boot=boot-b', '?device=panel-b&boot=boot-a']) {
    const other = harness({ storage, search }); other.ready(); assert.equal(other.c.session.inputSeq, 0);
  }
  const denied = harness({ storageThrows: true }); denied.ready(); denied.c.sendInput('ok'); assert.equal(denied.c.session.inputSeq, 1);
});
test('input event_id includes boot identity, is unique across boots and monotonic on reload', () => {
  const storage = new Map();
  const first = harness({ storage }); first.ready(); first.c.sendInput('one');
  const reload = harness({ storage }); reload.ready(); reload.c.sendInput('two');
  const nextBoot = harness({ storage, search: '?device=panel-a&boot=boot-b' }); nextBoot.ready(); nextBoot.c.sendInput('one');
  const ids = [first, reload, nextBoot].map(h => h.messages('input.event')[0].event_id);
  assert.equal(new Set(ids).size, 3);
  assert.deepEqual(ids.map(id => JSON.parse(id)), [['boot-a', 1], ['boot-a', 2], ['boot-b', 1]]);
});
test('malformed input baseline does not corrupt monotonic sequence', () => {
  for (const value of ['NaN', '-1', '1.5', '9007199254740992', '3junk']) {
    const h = harness({ storage: new Map([['xuanji:last_input_seq:["panel-a","boot-a"]', value]]) });
    h.ready(); assert.equal(h.c.session.inputSeq, 0);
  }
});
test('constructor/send failure keeps retrying without a half-ready session', () => {
  const h = harness({ constructThrows: true }); h.advance(1000); h.advance(2000);
  assert.equal(h.c.session.ready, false); assert.equal(h.c.busLive, false);
  const broken = harness({ sendThrows: true }); broken.sockets[0].open();
  // 发送失败由 Worker 吞掉重试：主线程不误判连接死亡、不清视图。
  assert.equal(broken.c.session.ready, false);
  assert.equal(broken.sockets[0].readyState, 1);
});
test('real diagnostics pointer emits surface.resync and actual bounds/visibility state', async () => {
  const h = active(); h.elements.get('resync-button').pointer();
  assert.equal(h.messages('surface.resync').length, 1); assert.equal(h.messages('input.event').length, 0);
  const snapshot = h.snapshot();
  assert.deepEqual(Object.keys(snapshot).sort(), ['connected', 'business_visible', 'session_id', 'view_rev', 'display',
    'input_seq', 'pong_seq', 'resync_count', 'resync_pending', 'button_bounds', 'page_view_bounds',
    'page_markers', 'marker_seq', 'power_mode',
    'power_ack_count', 'page_id', 'diag_seq', 'sent_at'].sort());
  assert.deepEqual(snapshot.button_bounds['counter.increment'], { x: 100, y: 200, width: 140, height: 60 });
  assert.ok(snapshot.button_bounds['surface.resync']);
  h.elements.get('surface').style.visibility = 'hidden'; assert.equal(h.snapshot().business_visible, false);
  h.elements.get('surface').style.visibility = 'visible';
  await new Promise(resolve => setImmediate(resolve)); h.c.reportDiagnostics();
  assert.equal(h.posts.at(-1).url, '/cgi-bin/diagnostics'); assert.equal(h.posts.at(-1).method, 'POST');
  assert.equal(h.posts.at(-1).headers['Content-Type'], 'application/json');
  assert.equal(h.posts.at(-1).headers.Origin, undefined); assert.equal(h.posts.at(-1).data.connected, true);
  assert.equal(h.posts.at(-1).referrerPolicy, 'same-origin');
});
test('diagnostic freshness identifies each document and sequences actual POST attempts', async () => {
  const h = harness(), other = harness();
  assert.notEqual(h.snapshot().page_id, other.snapshot().page_id);
  const first = h.posts[0].data;
  assert.equal(first.diag_seq, 1); assert.ok(Number.isFinite(Date.parse(first.sent_at)));
  assert.equal(first.power_ack_count, 0);
  await new Promise(resolve => setImmediate(resolve)); h.c.reportDiagnostics();
  assert.equal(h.posts.at(-1).data.diag_seq, 2); assert.equal(h.posts.at(-1).data.page_id, first.page_id);
});
test('diagnostic fetch aborts at three seconds and releases busy slot while WS stays live', async () => {
  const h = harness({ fetchHangs: true }); h.ready();
  h.advance(2999); assert.equal(h.posts[0].signal.aborted, false);
  h.advance(1); assert.equal(h.posts[0].signal.aborted, true);
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(h.posts.length >= 2); assert.equal(h.c.session.ready, true);
  assert.equal(h.sockets.length, 1); assert.equal(h.posts.at(-1).data.diag_seq, 2);
});
test('native result counter distinguishes actual unsupported reply from initial fallback', () => {
  const h = harness({ bridge: true }); h.ready(); h.msg(blank(1));
  assert.equal(h.snapshot().power_ack_count, 0);
  h.emit('xuanji-power', { detail: { display: 'off', mode: 'unsupported', success: false } });
  assert.equal(h.snapshot().power_ack_count, 1);
  h.emit('xuanji-power', { detail: { display: 'on', mode: 'dpms', success: true } });
  assert.equal(h.snapshot().power_ack_count, 1);
});
test('diagnostics opt-in disabled omits control and POST', () => {
  const h = harness({ search: '?device=a&boot=b' }); h.ready(); h.advance(1000);
  assert.equal(h.elements.has('resync-button'), false); assert.equal(h.posts.length, 0);
});
test('UTF-8 byte bounds apply to Chinese and astral text, not just JS string length', () => {
  const h = active();
  assert.equal(h.c.utf8Size('璇玑😀'), 10);
  h.msg(sw(2, column(text('中'.repeat(8192)), text('中'.repeat(8192)))));
  assert.equal(h.c.session.rev, 1); assert.equal(h.c.session.resyncPending, true);
});
test('invalid display/revision/wake mask cannot change current black state', () => {
  for (const message of [sw(2, text('bad'), { display: 'invalid' }), sw(-1), sw(1.5),
    { ...blank(2), wake_mask: 'touch' }, { ...blank(2), display: 'on' }]) {
    const h = active(); h.msg(message); assert.equal(h.c.session.rev, 1);
    assert.equal(h.c.session.display, 'on'); assert.equal(h.c.session.resyncPending, true);
  }
});
test('CGI local guard, length bounds, atomic write and shell-input isolation', t => {
  // Test the exact CGI with only its fixed filesystem roots relocated to an isolated fixture.
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'xuanji-cgi-test-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.writeFileSync(path.join(dir, 'debug'), '');
  const cgi = fs.readFileSync(path.join(path.dirname(htmlPath), 'cgi-bin/diagnostics'), 'utf8')
    .replaceAll('/tmp/xuanji-debug', path.join(dir, 'debug')).replaceAll('/run/xuanji', path.join(dir, 'run'));
  const env = { PATH: process.env.PATH, HTTP_HOST: '127.0.0.1:8088', HTTP_ORIGIN: 'http://127.0.0.1:8088',
    REQUEST_METHOD: 'POST', CONTENT_TYPE: 'application/json' };
  const run = (body, overrides = {}) => {
    const requestEnv = { ...env, CONTENT_LENGTH: String(Buffer.byteLength(body)), ...overrides };
    Object.keys(requestEnv).forEach(key => { if (requestEnv[key] === undefined) delete requestEnv[key]; });
    return spawnSync('sh', ['-c', cgi], { input: body, encoding: 'utf8', env: requestEnv });
  };
  const payload = JSON.stringify({ text: `$(touch ${dir}/executed); \`touch ${dir}/executed\``, connected: true });
  assert.match(run(payload).stdout, /204 No Content/);
  const output = path.join(dir, 'run/diagnostics.json');
  assert.equal(fs.readFileSync(output, 'utf8'), payload);
  assert.equal(fs.existsSync(path.join(dir, 'executed')), false);
  for (const [overrides, status] of [
    [{ HTTP_HOST: '127.0.0.1:8088.evil' }, '403'], [{ HTTP_ORIGIN: '' }, '403'],
    [{ HTTP_ORIGIN: 'http://evil' }, '403'], [{ REQUEST_METHOD: 'GET' }, '405'],
    [{ CONTENT_TYPE: 'text/plain' }, '415'], [{ CONTENT_LENGTH: '-1' }, '400'],
    [{ CONTENT_LENGTH: '5x' }, '400'], [{ CONTENT_LENGTH: '0' }, '400'],
    [{ CONTENT_LENGTH: '16385' }, '413'], [{ CONTENT_LENGTH: '999999999999999' }, '413'],
    [{ CONTENT_LENGTH: String(payload.length + 1) }, '400']
  ]) {
    assert.match(run(payload, overrides).stdout, new RegExp(`Status: ${status}`));
    assert.equal(fs.readFileSync(output, 'utf8'), payload);
  }
  for (const referer of ['http://127.0.0.1:8088/', 'http://127.0.0.1:8088/?diagnostics=1&ws=ws%3A%2F%2Fhost',
    'http://127.0.0.1:8088/index.html', 'http://127.0.0.1:8088/index.html?diagnostics=1']) {
    assert.match(run(payload, { HTTP_ORIGIN: undefined, HTTP_REFERER: referer }).stdout, /204 No Content/);
  }
  for (const referer of ['', 'http://evil/', 'http://127.0.0.1:8088.evil/', 'http://127.0.0.1:8088@evil/',
    'http://127.0.0.1:80880/', 'https://127.0.0.1:8088/', 'http://localhost:8088/',
    'http://127.0.0.1:8088/evil', 'http://127.0.0.1:8088/index.html.evil', 'http://127.0.0.1:8088//evil']) {
    assert.match(run(payload, { HTTP_ORIGIN: undefined, HTTP_REFERER: referer }).stdout, /403 Forbidden/);
  }
  for (const origin of ['', 'null', 'http://evil', 'http://127.0.0.1:8088.evil']) {
    assert.match(run(payload, { HTTP_ORIGIN: origin, HTTP_REFERER: 'http://127.0.0.1:8088/' }).stdout, /403 Forbidden/);
  }
  assert.match(run(payload, { HTTP_ORIGIN: undefined, HTTP_REFERER: 'http://127.0.0.1:8088/', CONTENT_TYPE: 'text/plain' }).stdout, /415 Unsupported Media Type/);
  assert.match(run(payload, { HTTP_ORIGIN: undefined, HTTP_REFERER: 'http://127.0.0.1:8088/', REQUEST_METHOD: 'GET' }).stdout, /405 Method Not Allowed/);
  assert.match(run(payload, { HTTP_ORIGIN: undefined, HTTP_REFERER: 'http://127.0.0.1:8088/', REQUEST_METHOD: 'OPTIONS' }).stdout, /405 Method Not Allowed/);
  assert.equal(fs.readFileSync(output, 'utf8'), payload);
  fs.unlinkSync(path.join(dir, 'debug'));
  assert.match(run(payload, { HTTP_ORIGIN: undefined, HTTP_REFERER: 'http://127.0.0.1:8088/' }).stdout, /403 Forbidden/);
  fs.writeFileSync(path.join(dir, 'debug'), '');
  const bounded = JSON.stringify({ text: 'a'.repeat(16373) });
  assert.equal(Buffer.byteLength(bounded), 16384);
  assert.match(run(bounded).stdout, /204 No Content/);
  assert.equal(fs.readFileSync(output, 'utf8'), bounded);
  assert.deepEqual(fs.readdirSync(path.join(dir, 'run')), ['diagnostics.json']);
});
test('native discovery once and repeated resolution preserve native identity and explicit diagnostic flag', t => {
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'xuanji-discovery-test-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const common = path.resolve(path.dirname(htmlPath), '../../../../..');
  const discoveryPath = path.join(common, 'xuanji-discovery');
  const original = fs.readFileSync(discoveryPath, 'utf8');
  assert.equal(spawnSync('sh', ['-n', discoveryPath]).status, 0);
  const code = original.replaceAll('/etc/xuanji/shu.conf', path.join(dir, 'shu.conf'))
    .replaceAll('/tmp/xuanji-url', path.join(dir, 'url')).replaceAll('/run/xuanji', path.join(dir, 'run'))
    .replaceAll('/tmp/xuanji-diagnostics', path.join(dir, 'diagnostics'))
    .replaceAll('/etc/init.d/S50cog', path.join(dir, 'must-not-restart'));
  fs.mkdirSync(path.join(dir, 'run')); fs.writeFileSync(path.join(dir, 'run/device_id'), 'device-native');
  fs.writeFileSync(path.join(dir, 'run/boot_id'), 'boot-native');
  fs.writeFileSync(path.join(dir, 'shu.conf'), 'SHU_ADDR=10.0.2.2:8123\n');
  const once = () => spawnSync('sh', ['-c', code, 'discovery', 'once'], { encoding: 'utf8' });
  const base = 'http://127.0.0.1:8088/?ws=ws://10.0.2.2:8123/ws/v1&device=device-native&boot=boot-native';
  assert.equal(once().status, 0); assert.equal(fs.readFileSync(path.join(dir, 'url'), 'utf8').trim(), base);
  fs.writeFileSync(path.join(dir, 'debug'), '');
  assert.equal(once().status, 0); assert.equal(fs.readFileSync(path.join(dir, 'url'), 'utf8').trim(), base);
  fs.writeFileSync(path.join(dir, 'diagnostics'), '');
  assert.equal(once().status, 0); assert.equal(fs.readFileSync(path.join(dir, 'url'), 'utf8').trim(), base + '&diagnostics=1');
  const functions = code.slice(0, code.indexOf('\nmkdir -p "$RUN_DIR"'));
  const repeated = spawnSync('sh', ['-c', functions + '\nwrite_url "10.0.2.2:8123"; test "$?" -eq 1'], { encoding: 'utf8' });
  assert.equal(repeated.status, 0); assert.equal(fs.readFileSync(path.join(dir, 'url'), 'utf8').trim(), base + '&diagnostics=1');
  fs.unlinkSync(path.join(dir, 'diagnostics')); assert.equal(once().status, 0);
  assert.equal(fs.readFileSync(path.join(dir, 'url'), 'utf8').trim(), base);
  assert.doesNotMatch(once().stderr, /must-not-restart/);
});
test('both targets install full CJK font and remove the obsolete shell-only subset', () => {
  const external = path.join(root, 'buildroot-external');
  for (const target of ['qemu_aarch64', 'rpi4']) {
    const config = fs.readFileSync(path.join(external, 'configs', `xuanji_${target}_defconfig`), 'utf8');
    assert.match(config, /^BR2_PACKAGE_WQY_ZENHEI=y$/m);
    assert.match(config, /^BR2_PACKAGE_FONTCONFIG=y$/m);
  }
  for (const board of ['qemu-aarch64', 'rpi4']) {
    const file = path.join(external, 'board/xuanji', board, 'post-build.sh');
    const code = fs.readFileSync(file, 'utf8');
    assert.equal(spawnSync('sh', ['-n', file]).status, 0);
    assert.match(code, /rm -f "\$TARGET_DIR\/usr\/share\/fonts\/xuanji\/xuanji-subset\.ttf"/);
    assert.match(code, /test -s "\$TARGET_DIR\/usr\/share\/fonts\/wqy-zenhei\/wqy-zenhei\.ttc"/);
  }
  assert.equal(fs.existsSync(path.join(external, 'board/xuanji/common/rootfs-overlay/usr/share/fonts/xuanji/xuanji-subset.ttf')), false);
  assert.match(html, /"WenQuanYi Zen Hei"/);
});
test('BusyBox config explicitly supports directory index with CGI and bounded reads', () => {
  const common = path.resolve(path.dirname(htmlPath), '../../../../..');
  const config = fs.readFileSync(path.join(common, 'busybox.config.fragment'), 'utf8');
  for (const key of ['CONFIG_HTTPD', 'CONFIG_FEATURE_HTTPD_CGI', 'CONFIG_FEATURE_HTTPD_BASIC_AUTH', 'CONFIG_TIMEOUT']) {
    assert.match(config, new RegExp(`^${key}=y$`, 'm'));
  }
  assert.doesNotMatch(config, /^CONFIG_FEATURE_HTTPD_CONFIG_WITH_SCRIPT_INTERPR=y$/m);
  const cgi = fs.readFileSync(path.join(path.dirname(htmlPath), 'cgi-bin/diagnostics'), 'utf8');
  assert.match(cgi, /timeout 3 dd bs=1 count="\$length"/);
});
test('CGI stalled body times out without changing published diagnostics', async t => {
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'xuanji-cgi-timeout-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.writeFileSync(path.join(dir, 'debug'), ''); fs.mkdirSync(path.join(dir, 'run'));
  fs.writeFileSync(path.join(dir, 'run/diagnostics.json'), '{"previous":true}');
  const code = fs.readFileSync(path.join(path.dirname(htmlPath), 'cgi-bin/diagnostics'), 'utf8')
    .replaceAll('/tmp/xuanji-debug', path.join(dir, 'debug')).replaceAll('/run/xuanji', path.join(dir, 'run'));
  const child = require('node:child_process').spawn('sh', ['-c', code], { env: { PATH: process.env.PATH,
    HTTP_HOST: '127.0.0.1:8088', HTTP_ORIGIN: 'http://127.0.0.1:8088', REQUEST_METHOD: 'POST',
    CONTENT_TYPE: 'application/json', CONTENT_LENGTH: '20' } });
  t.after(() => { child.stdin.destroy(); child.kill(); });
  let output = ''; child.stdout.on('data', chunk => { output += chunk; });
  const start = Date.now(); child.stdin.write('{'); // Keep pipe open, simulating a stalled sender.
  const guard = setTimeout(() => child.kill('SIGKILL'), 6000);
  await new Promise((resolve, reject) => { child.on('error', reject); child.on('close', resolve); });
  clearTimeout(guard); child.stdin.destroy();
  assert.match(output, /400 Bad Request/); assert.ok(Date.now() - start < 5500);
  assert.equal(fs.readFileSync(path.join(dir, 'run/diagnostics.json'), 'utf8'), '{"previous":true}');
  assert.deepEqual(fs.readdirSync(path.join(dir, 'run')), ['diagnostics.json']);
});
test('CGI rejects requests without local opt-in, never returns submitted business bytes', () => {
  const cgi = path.join(path.dirname(htmlPath), 'cgi-bin/diagnostics');
  const result = spawnSync('sh', [cgi], { input: '{"business":"secret"}', encoding: 'utf8',
    env: { PATH: process.env.PATH, HTTP_HOST: 'evil', HTTP_ORIGIN: 'http://evil', REQUEST_METHOD: 'POST', CONTENT_TYPE: 'application/json', CONTENT_LENGTH: '21' } });
  assert.match(result.stdout, /403 Forbidden/); assert.doesNotMatch(result.stdout, /secret/);
});
