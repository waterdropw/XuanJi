"""A2UI 官方渲染器 host 页面模板（完全兼容路线 P0→P3 的页面侧）。

页面在 PageView sandbox iframe 内运行，动态 ``import()`` 锁定的官方渲染器
制品（``@a2ui/web_core`` + ``@a2ui/lit`` + basic catalog v1，见
``web_runtime/a2ui/__init__.py``），然后经壳页 postMessage 通道收官方
A2UI wire 消息、上行动作：

* **下行（P1）**：壳 → 页 ``{type:"xuanji-page-a2ui", messages:[...]}``——
  枢侧把官方 payload 的 A2UI 消息（createSurface/updateComponents/
  updateDataModel）按当前视图推入；页面侧 ``processMessagesWithErrors`` 进
  MessageProcessor，渲染错误经诊断 marker 上报。
* **上行（P2）**：页 → 壳 ``{type:"xuanji-page-action", name, args?}``——
  官方 catalog 组件的 action（如 Book Now 按钮）由页面捕获后转发给壳，
  壳映射为 ``a2ui:<name>`` 文本经既有 ``input.event`` 上行（与壳页 Button
  的 sendInput 同一语义：动作只是文本上报，状态变更仍只经 agent 裁决）。
* **Scene3D 宿主组件（嵌套三层 iframe）**：渲染器 bundle 入口在官方 basic
  catalog 之上注册 Scene3D 自定义组件（``xuanji-scene3d``，元素内嵌沙箱
  iframe 加载受信 scene_spec 模板制品，src 限本枢制品路由）。scene 页的
  ``xuanji-page-marker`` 由元素以本页身份中继给壳（壳只认 pageFrame
  来源）；壳发给本页的 ``xuanji-page-visibility``（灭屏停绘/亮屏恢复）
  由本页 CustomEvent 转入元素，再由元素转发给 scene iframe。

安全边界：iframe 是 opaque origin（sandbox 无 allow-same-origin），页面
只能 postMessage；下行载荷由页面侧 MessageProcessor 按 catalog schema
严格校验，不执行页面外代码；action 名受 ``ACTION_NAME_RE`` 约束。渲染器
制品是唯一允许 import 的模块（版本由制品引用锁定）。

页面就绪证据经既有诊断 marker（``XUANJI_PAGE_READY``）上报，e2e 直接复用
现有 ``page_markers_since`` 断言通道。
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import a2ui_wire
from .web_runtime import a2ui

A2UI_HOST_MARKER_RE = re.compile(r"^XUANJI_PAGE_READY$")

# 上行动作名：官方 catalog 的 action 名（如 book_restaurant）经 event_map
# 绑定；这里只约束词法，业务白名单在枢侧（与壳页 EVENTS 同纪律）。
ACTION_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,47}$")


def validate_action_name(name: str) -> str:
    """校验页面上行的 action 名（壳页转发前调用）。"""
    if not isinstance(name, str) or not ACTION_NAME_RE.match(name):
        raise ValueError("action name")
    return name


def _json_for_script(value: Any) -> str:
    """安全内联进 ``<script>`` 的 JSON：转义 ``<`` 与行分隔符，防脚本逃逸。"""
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def host_page_html(renderer_import: str, probe_label: str | None = None,
                   card_max_width: int | None = None,
                   theme_href: str | None = None,
                   initial_messages: list[dict[str, Any]] | None = None) -> str:
    """A2UI 官方渲染器 host 页面。

    ``renderer_import`` 必须是渲染器制品的相对版本 URL（页面制品动态
    ``import`` 用，如 ``../a2ui-renderer/v3``；与 threejs 引擎制品同模式）。
    ``probe_label`` 是可选的交互探针标签（如官方订餐卡片的 ``Book Now``）：
    每批消息渲染后页面跨 shadow DOM 找到含该标签的最深可点元素，把其
    viewport 矩形经白名单 marker ``XUANJI_A2UI_PICK`` 上报，e2e 据此把
    页面内坐标映射到屏幕触控坐标（与受信模板 ``XUANJI_CONTROL`` 同语义）。
    ``card_max_width`` 是可选的居中卡片宽度（如官方画廊典型案例截图用）：
    给 a2ui-surface 加最大宽度并居中，避免单卡载荷被拉伸到全屏；Scene3D
    等全屏页面不传（保持 100% 宽度）。
    ``theme_href`` 是可选的主题制品相对版本 URL（如
    ``../a2ui-theme-luckin-dark/v1``，见 ``web_runtime/a2ui/theme.py``）：
    页面在渲染器 import 之前 fetch 主题 CSS 并注入 ``<style>``，覆盖官方
    默认 token 表（§8.4.1 三层主题化第 1 层）。主题在首屏渲染前就位，
    fetch 失败留诊断 marker 并降级回官方默认主题（业务渲染不阻断）。
    """
    if not re.match(r"^\.\./[a-z0-9-]+/v[1-9][0-9]*$", renderer_import):
        raise ValueError("renderer_import must be a relative versioned URL")
    if theme_href is not None and not re.match(
            r"^\.\./[a-z0-9-]+/v[1-9][0-9]*$", theme_href):
        raise ValueError("theme_href must be a relative versioned URL")
    label_js = "null"
    if probe_label is not None:
        if not re.match(r"^[A-Za-z0-9+][A-Za-z0-9 .,+_-]{0,63}$", probe_label):
            raise ValueError("probe_label")
        label_js = json.dumps(probe_label)
    theme_js = "null"
    if theme_href is not None:
        theme_js = json.dumps(theme_href)
    initial_js = "null"
    if initial_messages is not None:
        validated = a2ui_wire.validate_wire_messages(
            initial_messages, allow_host_components=True
        )
        initial_js = _json_for_script(validated)
    center_js = ""
    if card_max_width is not None:
        if not 120 <= card_max_width <= 4096:
            raise ValueError("card_max_width")
        center_js = ("body { display: grid; place-items: center; }\n"
                     f"  a2ui-surface {{ width: 100%; max-width: {card_max_width}px; }}")
    return (_HOST_TEMPLATE.replace("__RENDERER_IMPORT__", renderer_import).replace(
        "__PROBE_LABEL__", label_js).replace("__CENTER_STYLE__", center_js)
        .replace("__THEME_HREF__", theme_js)
        .replace("__INITIAL_MESSAGES__", initial_js))


def renderer_import_url(version: int) -> str:
    """相对 import URL（页面制品与渲染器制品同处 ArtifactStore 命名空间）。"""
    if version < 1:
        raise ValueError("version")
    return f"../{a2ui.RENDERER_ARTIFACT_ID}/v{version}"


_HOST_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>璇玑 · A2UI 官方渲染器</title>
<!-- xuanji-a2ui-host:v1 -->
<style>
  html, body { margin: 0; height: 100%;
    /* 基底走官方 token（§8.4.1 第 1 层）：无主题时回退原白底（默认 token
       的 :where() 零特异性不会改写它）；挂暗色主题后整页随主题基底走。 */
    background: var(--a2ui-color-background, #ffffff);
    color: var(--a2ui-color-on-background, #1c1b1f);
    overflow: hidden; font-family: sans-serif; }
  a2ui-surface { display: block; height: 100vh; overflow: auto; }
  __CENTER_STYLE__
  #boot { padding: 4vmin; font-size: 3.6vmin; color: #666; }
</style>
</head>
<body>
<div id="boot">A2UI 渲染器加载中…</div>
<script type="module">
'use strict';
const boot = document.getElementById('boot');
function emitMarker(marker) {
  try {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: 'xuanji-page-marker', marker: marker }, '*');
    }
  } catch (e) { /* 诊断通道不可用不影响页面 */ }
}
const ready = (info) => { boot.textContent = ''; emitMarker('XUANJI_PAGE_READY'); };
const PROBE_LABEL = __PROBE_LABEL__;
const INITIAL_MESSAGES = __INITIAL_MESSAGES__;
// Design Token 主题（§8.4.1 第 1 层）：官方默认主题是 :where() 零特异性
// token 表，页面样式可覆盖。主题 CSS 是 hub 署名的版本化制品（sha256
// 锚定），这里只 fetch + 注入 <style>，不执行任何主题内容。在渲染器
// import 之前就位，保证首屏即主题观感；失败留诊断 marker 并降级默认
// 主题（观感回退，业务渲染不阻断）。
const THEME_HREF = __THEME_HREF__;
async function applyTheme() {
  if (!THEME_HREF) return;
  try {
    const resp = await fetch(THEME_HREF, { credentials: 'omit' });
    if (!resp.ok) throw new Error('http ' + resp.status);
    const css = await resp.text();
    // 受信制品防御：主题只能是纯 CSS（拒绝任何可执行载荷混入）。
    if (/<\\/?script|javascript:|on\\w+\\s*=/i.test(css)) throw new Error('rejected');
    const style = document.createElement('style');
    style.textContent = css;
    document.head.appendChild(style);
  } catch (e) {
    emitMarker('XUANJI_A2UI_PAGE_ERROR:theme '
      + String(e && e.message || e).replace(/[^A-Za-z0-9_ .:/-]/g, '').slice(0, 60));
  }
}
// 跨 shadow DOM 找含指定标签的最深叶子元素（官方 lit 组件默认 open
// shadowRoot）；返回其在 iframe viewport 内的矩形，e2e 经壳页上报的
// page_view_bounds 映射到屏幕坐标。找不到返回 null。
function probeRect(label) {
  const surface = document.querySelector('a2ui-surface');
  if (!surface) return null;
  let found = null;
  (function walk(root) {
    if (found) return;
    for (const el of root.querySelectorAll('*')) {
      if (found) return;
      if (el.shadowRoot) walk(el.shadowRoot);
      if (el.childElementCount === 0
          && (el.textContent || '').indexOf(label) >= 0) {
        const r = el.getBoundingClientRect();
        if (r.width > 4 && r.height > 4) { found = r; return; }
      }
    }
  })(surface.shadowRoot || surface);
  return found;
}
function reportProbe() {
  if (!PROBE_LABEL) return;
  const r = probeRect(PROBE_LABEL);
  if (r) {
    emitMarker('XUANJI_A2UI_PICK:' + Math.round(r.x) + ',' + Math.round(r.y)
      + ',' + Math.round(r.width) + ',' + Math.round(r.height));
  } else {
    emitMarker('XUANJI_A2UI_PICK_MISS');
  }
}
try {
  await applyTheme();
  const mod = await import('__RENDERER_IMPORT__');
  // 官方 MessageProcessor：catalog schema 严格校验（渲染错误不出进程）。
  const host = mod.createHost({
    onAction: (action) => {
      // P2 上行：官方组件 action → 壳中继 → input.event。onAction 载荷为
      // 扁平 ActionEvent {name, surfaceId, ...}；防御性兼容 {event:{name}}
      // 包装（bundle cx() 规范化前的中间形态）。
      const src = action && typeof action === 'object'
        && action.event && typeof action.event === 'object' ? action.event : action;
      const name = String(src && typeof src.name === 'string' ? src.name : '');
      if (!/^[A-Za-z][A-Za-z0-9_.]{0,47}$/.test(name)) {
        // 收到 action 但名字解析失败也要留证据（否则静默丢上行无法定位）。
        emitMarker('XUANJI_A2UI_ACTION_BAD:'
          + String(action && action.name !== undefined ? action.name
            : JSON.stringify(action).slice(0, 60)).replace(/[^A-Za-z0-9_ .,:{}"-]/g, ''));
        return;
      }
      // 证据 marker：动作名直接上报（e2e 断言不依赖 input_seq 时序）。
      emitMarker('XUANJI_A2UI_ACTION:' + name);
      try {
        window.parent.postMessage({
          type: 'xuanji-page-action', name: name,
          args: action && action.args !== undefined ? { value: String(action.args).slice(0, 128) } : {},
        }, '*');
      } catch (e) { /* 上行失败不阻断渲染 */ }
    },
  });
  function applyMessages(messages) {
    try {
      const errors = host.processMessagesWithErrors(messages);
      // 渲染结果证据：错误数经白名单 marker 上报（0 表示官方消息全通过）。
      emitMarker('XUANJI_A2UI_ERRORS:' + (errors && errors.length ? errors.length : 0));
      if (errors && errors.length) {
        console.log('A2UI_RENDER_ERRORS:' + errors.length);
        // 错误摘要经白名单 PAGE_ERROR 通道上行（e2e 失败取证）。
        const first = errors[0];
        const detail = first && (first.message || first.error || first);
        emitMarker('XUANJI_A2UI_PAGE_ERROR:render '
          + String(detail && detail.message !== undefined ? detail.message : detail)
            .replace(/[^A-Za-z0-9_ .:/-]/g, '').slice(0, 60));
        return;
      }
      if (PROBE_LABEL) setTimeout(reportProbe, 400);
    } catch (e) {
      // 处理器内部异常也要上报（否则链路断点无法定位）。
      const msg = String(e && e.message || e).slice(0, 80);
      emitMarker('XUANJI_A2UI_PAGE_ERROR:' + msg);
      console.log('A2UI_PAGE_EXCEPTION:' + msg);
    }
  }
  // 首屏内嵌官方 wire（在线生成 / 共享计数器）：无需等 WS 往返即可渲染，
  // 浏览器镜像页（demo_viewer）也能直接显示完整官方组件树。
  if (Array.isArray(INITIAL_MESSAGES) && INITIAL_MESSAGES.length) {
    applyMessages(INITIAL_MESSAGES);
  }
  // 下行（P1）：壳中继推送的官方 A2UI wire 消息（含运行期 updateDataModel 增量）。
  addEventListener('message', (ev) => {
    if (ev.source !== window.parent || !ev.data) return;
    const data = ev.data;
    // 页面可见性下行（灭屏停绘/亮屏恢复）：转发给 Scene3D 元素（监听该
    // CustomEvent 后再 postMessage 给嵌套 scene iframe），本页自身无 rAF。
    if (data.type === 'xuanji-page-visibility') {
      window.dispatchEvent(new CustomEvent('xuanji-scene-visibility',
        { detail: { visible: !!data.visible } }));
      return;
    }
    if (data.type !== 'xuanji-page-a2ui' || !Array.isArray(data.messages)) return;
    applyMessages(data.messages);
  });
  ready();
  // 事件到达性诊断：真实触控多级监听（捕获阶段），定位 tap→click 断点在
  // 哪一级（pointerdown / mousedown / mouseup / click / touchstart）。
  ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'pointermove',
    'click', 'touchstart'].forEach((type) => {
    addEventListener(type, (ev) => {
      const t = ev.target;
      const tag = t && t.tagName ? String(t.tagName).toLowerCase().slice(0, 12) : 'n';
      const x = typeof ev.clientX === 'number' ? Math.round(ev.clientX) : -1;
      const y = typeof ev.clientY === 'number' ? Math.round(ev.clientY) : -1;
      const suffix = type === 'click' ? 'CLICK'
        : type === 'pointermove' && !ev.buttons ? null : type.toUpperCase();
      // POINTERMOVE 仅在按住状态记录（避免指针自由移动刷爆 marker 缓冲）。
      if (suffix) {
        emitMarker('XUANJI_A2UI_' + suffix + ':' + x + ',' + y + ',' + tag);
      }
    }, true);
  });
  console.log('A2UI_HOST_READY');
} catch (e) {
  const msg = String(e && e.message || e).slice(0, 200);
  boot.textContent = 'A2UI 渲染器加载失败';
  // 失败必留痕：console 在 guest 里不可见，marker 是唯一可达的诊断通道。
  // e2e 可直接断言 XUANJI_A2UI_PAGE_ERROR，而不是「无 PAGE_READY 超时」盲猜。
  emitMarker('XUANJI_A2UI_PAGE_ERROR:' + msg.slice(0, 80).replace(/[\\r\\n,]/g, ' '));
  console.log('A2UI_HOST_ERROR:' + msg);
}
</script>
</body>
</html>
"""
