"""受信 2D 领域卡片模板库：data-only spec → 品牌级页面（§8.4.1 第 3 层）。

scene_spec 路线泛化到 2D：模型只产出**数据**（品项、航线、时间线、
价格、动作标签），布局/装饰/版式全部由本模板库代码保证——设备执行的
是受信页面制品 + 烤入的数据，观感确定性 100%。与第 1 层 Design Token
主题（``web_runtime/a2ui/theme.py``）叠加：模板配色引用同一品牌槽位。

与 A2UI surface 链路的关系：surface wire 走官方 basic catalog（第 1 层
负责其观感）；本模板库面向**确认有商业价值、观感要求 100% 确定**的
页面形态（§8.4.1 裁决），不经 wire——数据经 hub 校验后静态渲染进
HTML，页面零 JS（除诊断 marker）、零外部依赖。

模板注册表 ``CARD_TEMPLATES`` 是 2D 领域模板的扩展点（与
scene_template 的 ``TEMPLATES`` 同语义）：每个模板提供同一运行时接口
（spec 校验 + 页面构建 + envelope 引用），由 agent 在生成期按请求域
自动选择（``card_spec.template``）——登记新模板不需要改 shu core。

当前登记的典型模板：
- ``coffee-order-card``：咖啡/餐饮订单确认卡（品项 + 合计 + 动作）。
- ``flight-boarding-card``：航班登机牌（航线 + 时刻 + 座位事实 + 动作）。
- ``package-tracking-card``：快递跟踪卡（运单状态 + 时间线 + 动作）。
- ``hotel-booking-card``：酒店预订卡（入住/退房 + 房费 + 动作）。
"""

from __future__ import annotations

import copy
import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# 2D 卡片是单屏静态渲染，预算远小于 scene（512KB）。
MAX_SPEC_BYTES = 16 * 1024
MAX_PAGE_BYTES = 256 * 1024
# 数据绑定预算（page-data-feed v1：页面同源轮询）。feed/field 词法不带
# 下划线——页面壳是占位符串联替换，双下划线会污染替换语义。
MAX_BINDINGS = 8
MAX_CARD_FEEDS = 4
_BINDING_RE = re.compile(
    r"^(?P<feed>[a-z0-9][a-z0-9.-]{1,63})\.(?P<field>[a-z0-9][a-z0-9-]{0,31})$")

# 共享可绑定槽位：四个模板共用同一 hero 版式（状态 chip + 副标题行），
# 目录下发槽位语义描述，模型据此声明 bindings。
CARD_BINDABLE_SLOTS: dict[str, str] = {
    "eta": "hero 状态 chip：订单/航班/快递/酒店状态的短文本（如 制作中/登机中/派送中）",
    "meta": "hero 副标题行：订单号·取餐时间 / 航班日期 / 运单摘要",
}

# 显示字符串词法约束：价格/标签都是展示就绪文本，杜绝控制字符与
# 换行（模板按单行渲染，换行会破坏版式确定性）。
_PRICE_RE = re.compile(r"^[#$€£¥+\-0-9., ]{1,16}$")
_TEXT_RE = re.compile(r"^[^\r\n\x00-\x1f\x7f]{1,120}$")
_ACTION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,47}$")

_ACTION_STYLES = ("primary", "secondary")


def _optional_text(value: Any, field: str, max_len: int) -> str:
    """可选展示文本：缺省/空串合法，非空则走同一词法纪律。"""
    if value in (None, ""):
        return ""
    return _text(value, field, max_len)


def _text(value: Any, field: str, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"spec: {field} must be a non-empty string")
    if len(value) > max_len or not _TEXT_RE.match(value):
        raise ValueError(f"spec: {field} text invalid")
    if "__" in value:
        # 模板占位符同形子串：静态渲染是占位符串联替换，数据里出现会
        # 污染后续槽位——拒绝而非转义（展示文本不含双下划线）。
        raise ValueError(f"spec: {field} must not contain '__'")
    return value


def _price(value: Any, field: str) -> str:
    """展示就绪价格：限词法（货币符号/数字/分隔符），不做数值解释。"""
    if not isinstance(value, str) or not _PRICE_RE.match(value):
        raise ValueError(f"spec: {field} must be a display price string")
    return value


def _flags(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if value is True or value is False:
        return value
    raise ValueError("spec: flag must be a boolean")


def _normalize_actions(actions: Any, prefix: str) -> list[dict[str, Any]]:
    """共享动作行：标签/样式/事件名；事件名只是词法受限的展示名。"""
    if actions is None:
        return []
    if not isinstance(actions, list) or len(actions) > 3:
        raise ValueError(f"spec: {prefix} must be a list of 0..3")
    normalized = []
    for index, action in enumerate(actions):
        if not isinstance(action, dict) or action.keys() - {"label", "style", "action"}:
            raise ValueError(f"spec: {prefix}[{index}] must be label/style/action")
        style = action.get("style", "primary")
        if style not in _ACTION_STYLES:
            raise ValueError(f"spec: {prefix}[{index}].style must be one of {_ACTION_STYLES}")
        name = action.get("action")
        if not isinstance(name, str) or not _ACTION_RE.match(name):
            raise ValueError(f"spec: {prefix}[{index}].action invalid")
        normalized.append({
            "label": _text(action.get("label"), f"{prefix}[{index}].label", 24),
            "style": style,
            "action": name,
        })
    return normalized


def _normalize_totals(totals: Any, prefix: str) -> list[dict[str, Any]]:
    """共享合计行：label/value/emphasis（coffee 与 hotel 复用）。"""
    if totals is None:
        return []
    if not isinstance(totals, list) or len(totals) > 6:
        raise ValueError(f"spec: {prefix} must be a list of 0..6")
    normalized = []
    for index, total in enumerate(totals):
        if not isinstance(total, dict) or total.keys() - {"label", "value", "emphasis"}:
            raise ValueError(f"spec: {prefix}[{index}] must be label/value/emphasis")
        normalized.append({
            "label": _text(total.get("label"), f"{prefix}[{index}].label", 24),
            "value": _price(total.get("value"), f"{prefix}[{index}].value"),
            "emphasis": total.get("emphasis", False) is True,
        })
    return normalized


def _check_bytes(normalized: dict[str, Any]) -> None:
    if len(json.dumps(normalized, ensure_ascii=False).encode("utf-8")) > MAX_SPEC_BYTES:
        raise ValueError("spec: exceeds byte budget")


def _validate_bindings(value: Any, where: str) -> dict[str, str]:
    """可选拓扑 bindings：`<feed>.<field>` → 可绑定槽位（v1：eta/meta）。

    只声明绑定不携带实时值：静态文本是首帧回退值，页面运行时经枢
    `/v1/page-feeds/latest` 同源轮询刷新（失败隔离：保留静态值）。
    """
    if value is None:
        return {}
    if not isinstance(value, dict) or not value:
        raise ValueError(f"spec: {where} must be a non-empty object")
    if len(value) > MAX_BINDINGS:
        raise ValueError(f"spec: {where} references more than {MAX_BINDINGS} fields")
    feeds: set[str] = set()
    slots: set[str] = set()
    clean: dict[str, str] = {}
    for binding, slot in value.items():
        match = _BINDING_RE.fullmatch(binding) if isinstance(binding, str) else None
        if match is None:
            raise ValueError(f"spec: {where} key must be '<feed>.<field>'")
        if slot not in CARD_BINDABLE_SLOTS:
            raise ValueError(
                f"spec: {where}[{binding!r}] slot must be one of {sorted(CARD_BINDABLE_SLOTS)}")
        if slot in slots:
            raise ValueError(f"spec: {where} binds slot {slot!r} more than once")
        feeds.add(match.group("feed"))
        slots.add(slot)
        clean[binding] = slot
    if len(feeds) > MAX_CARD_FEEDS:
        raise ValueError(f"spec: {where} references more than {MAX_CARD_FEEDS} feeds")
    return clean


# ---------------------------------------------------------------------------
# 共享页面壳与共享片段（品牌槽位与第 1 层 theme luckin-dark 同源）
# ---------------------------------------------------------------------------

_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>璇玑 · __TEMPLATE_META__</title>
<style>
  :root {
    --xj-bg: #0f1420;
    --xj-surface: #1a2233;
    --xj-primary: #2f6bff;
    --xj-primary-deep: #16255c;
    --xj-secondary: #222c42;
    --xj-border: #2c3750;
    --xj-on: #e9e7e2;
    --xj-muted: #8ea0c2;
    --xj-radius: 24px;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; }
  body {
    display: grid; place-items: center;
    background: radial-gradient(120vmax 90vmax at 18% -10%,
                #18223c 0%, var(--xj-bg) 58%);
    color: var(--xj-on);
    font-family: "Noto Sans CJK SC", "PingFang SC", system-ui, sans-serif;
    overflow: hidden;
  }
  .card {
    width: min(420px, 92vmin);
    border-radius: var(--xj-radius);
    background: var(--xj-surface);
    box-shadow: 0 24px 64px rgba(0, 0, 0, 0.55), 0 4px 12px rgba(0, 0, 0, 0.4);
    overflow: hidden;
  }
  /* Hero：品牌渐变横幅 + 装饰几何（无外链图片，观感确定性 100%） */
  .hero {
    position: relative;
    padding: 26px 26px 20px;
    background: linear-gradient(135deg, #3d78ff 0%, var(--xj-primary) 42%,
                var(--xj-primary-deep) 100%);
    color: #ffffff;
    overflow: hidden;
  }
  .hero::before, .hero::after {
    content: ""; position: absolute; border-radius: 50%;
    background: rgba(255, 255, 255, 0.12);
  }
  .hero::before { width: 150px; height: 150px; right: -46px; top: -58px; }
  .hero::after  { width: 92px;  height: 92px;  right: 52px;  bottom: -44px;
                 background: rgba(255, 255, 255, 0.08); }
  .brand-row { position: relative; display: flex;
               justify-content: space-between; align-items: center; gap: 12px; }
  .store { margin: 0; font-size: 22px; font-weight: 700; letter-spacing: 0.01em; }
  .eta {
    flex: none; padding: 6px 13px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.18); font-size: 12px; font-weight: 600;
    white-space: nowrap;
  }
  .meta { position: relative; margin: 8px 0 0; font-size: 13px;
          color: rgba(255, 255, 255, 0.78); }
  .body { padding: 6px 26px 26px; }
  /* 合计行：coffee 与 hotel 共享 */
  .total-row {
    display: flex; justify-content: space-between; align-items: baseline;
    gap: 16px; padding: 10px 0;
  }
  .total-label { font-size: 14px; color: var(--xj-muted); }
  .total-value { font-size: 14px; font-weight: 600;
                 font-variant-numeric: tabular-nums; }
  .total-row.grand { margin-top: 4px; padding-top: 16px;
                     border-top: 1px solid rgba(255, 255, 255, 0.14); }
  .total-row.grand .total-label { font-size: 16px; color: var(--xj-on);
                                  font-weight: 700; }
  .total-row.grand .total-value { font-size: 20px; font-weight: 700;
                                  color: #ffffff; }
  .actions { display: flex; gap: 12px; margin-top: 22px; }
  .btn {
    flex: 1; padding: 13px 0; border-radius: 16px; text-align: center;
    font-size: 15px; font-weight: 700; letter-spacing: 0.02em;
    user-select: none;
  }
  .btn.primary {
    background: linear-gradient(135deg, #4d84ff, var(--xj-primary));
    color: #ffffff;
    box-shadow: 0 10px 24px rgba(47, 107, 255, 0.35);
  }
  .btn.secondary { border: 1px solid var(--xj-border);
                   background: var(--xj-secondary); color: var(--xj-on); }
__TEMPLATE_CSS__
</style>
</head>
<body>
__CARD__
<script>
'use strict';
try {
  window.parent.postMessage({ type: 'xuanji-page-marker',
                              marker: 'XUANJI_PAGE_READY' }, '*');
} catch (e) { /* 诊断通道不可用不影响页面 */ }
</script>
__BINDING_RUNTIME__
</body>
</html>
"""


def _render_page(name: str, version: int, css: str, card: str,
                 bindings: dict[str, str] | None = None) -> str:
    """模板壳 + 模板私有 CSS + 卡片标记 → 完整静态页面（确定性）。

    有 bindings 时才烤入轮询运行时（无绑定的卡片保持零 JS 不变）。
    """
    slot_attrs = {slot: f' data-xj-bind="{slot}"'
                  for slot in set((bindings or {}).values())}
    runtime = _binding_runtime(bindings or {})
    page = (_PAGE
            .replace("__TEMPLATE_META__", f"{name}:v{version}")
            .replace("__TEMPLATE_CSS__", css)
            .replace("__CARD__", card)
            .replace("__ETA_SLOT__", slot_attrs.get("eta", ""))
            .replace("__META_SLOT__", slot_attrs.get("meta", ""))
            .replace("__BINDING_RUNTIME__", runtime))
    if len(page.encode("utf-8")) > MAX_PAGE_BYTES:
        raise ValueError("card page exceeds byte budget")
    return page


_BINDING_RUNTIME = """<script>
'use strict';
// page-data-feed v1：页面同源轮询（opaque origin 下 CSP connect-src
// 'self' 匹配文档 URL 源 = 枢源；端点 ACAO:* 放行 null origin）。
// 失败隔离：轮询失败/数据不可达时保留首帧静态回退值。
(function () {
  var BINDINGS = __BINDINGS_JSON__;
  var FEEDS = __FEEDS_JSON__;
  if (!FEEDS.length) return;
  var lastSeq = {};
  var timer = 0;
  function apply(feed, values) {
    if (!values || typeof values !== 'object') return;
    for (var field in values) {
      var slot = BINDINGS[feed + '.' + field];
      if (!slot) continue;
      var value = values[field];
      if (typeof value !== 'number' && typeof value !== 'boolean'
          && typeof value !== 'string') continue;
      var el = document.querySelector('[data-xj-bind="' + slot + '"]');
      if (el) el.textContent = String(value);
    }
  }
  function poll() {
    fetch('/v1/page-feeds/latest?feeds=' + encodeURIComponent(FEEDS.join(',')),
          { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        var feeds = d && d.feeds;
        if (!feeds) return;
        for (var feed in feeds) {
          var state = feeds[feed];
          if (!state || state.seq === lastSeq[feed]) continue;
          lastSeq[feed] = state.seq;
          apply(feed, state.values);
        }
      })
      .catch(function () { /* 静态回退 */ });
  }
  function start() { if (!timer) { poll(); timer = setInterval(poll, 2000); } }
  function stop() { if (timer) { clearInterval(timer); timer = 0; } }
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) stop(); else start();
  });
  start();
})();
</script>"""


def _binding_runtime(bindings: dict[str, str]) -> str:
    """按 spec bindings 实例化轮询运行时（无绑定时返回空串）。"""
    if not bindings:
        return ""
    feeds = sorted({key.rsplit(".", 1)[0] for key in bindings})
    return (_BINDING_RUNTIME
            .replace("__BINDINGS_JSON__",
                     json.dumps(bindings, ensure_ascii=False,
                                separators=(",", ":")))
            .replace("__FEEDS_JSON__",
                     json.dumps(feeds, ensure_ascii=False,
                                separators=(",", ":"))))


def _actions_html(items: list[dict[str, Any]]) -> str:
    return "".join(
        '<div class="btn {}">{}</div>'.format(
            action["style"], html.escape(action["label"]))
        for action in items)


def _totals_html(items: list[dict[str, Any]]) -> str:
    return "".join(
        '<div class="total-row{grand}"><span class="total-label">{label}</span>'
        '<span class="total-value">{value}</span></div>'.format(
            grand=" grand" if total["emphasis"] else "",
            label=html.escape(total["label"]),
            value=html.escape(total["value"]))
        for total in items)


# ---------------------------------------------------------------------------
# coffee-order-card：咖啡/餐饮订单确认卡
# ---------------------------------------------------------------------------

COFFEE_TEMPLATE_NAME = "coffee-order-card"
COFFEE_TEMPLATE_VERSION = 1

_COFFEE_EXAMPLE: dict[str, Any] = {
    "store": {"name": "Sunrise Coffee",
              "meta": "Order #1042 · Pickup in 12 min"},
    "items": [
        {"name": "Oat Milk Latte", "note": "Grande, Extra Shot, Warmed",
         "price": "$6.45"},
        {"name": "Chocolate Croissant", "note": "Warmed", "price": "$4.25"},
    ],
    "totals": [
        {"label": "Subtotal", "value": "$10.70"},
        {"label": "Tax", "value": "$0.96"},
        {"label": "Total", "value": "$11.66", "emphasis": True},
    ],
    "actions": [
        {"label": "Purchase", "style": "primary", "action": "order.purchase"},
        {"label": "Add to cart", "style": "secondary", "action": "order.add"},
    ],
}

_COFFEE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["store", "items"],
    "properties": {
        "store": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "meta"],
            "properties": {
                "name": {"type": "string", "maxLength": 60},
                "meta": {"type": "string", "maxLength": 120,
                          "description": "' · '-separated single-line meta, e.g. Order #1042 · Pickup in 12 min"},
            },
        },
        "items": {
            "type": "array", "minItems": 1, "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "price"],
                "properties": {
                    "name": {"type": "string", "maxLength": 60},
                    "note": {"type": "string"},
                    "price": {"type": "string", "maxLength": 16,
                               "description": "display-ready price text, e.g. $6.45"},
                },
            },
        },
        "totals": {
            "type": "array", "maxItems": 6,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "value"],
                "properties": {
                    "label": {"type": "string", "maxLength": 24},
                    "value": {"type": "string", "maxLength": 16},
                    "emphasis": {"type": "boolean"},
                },
            },
        },
        "actions": {
            "type": "array", "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "action"],
                "properties": {
                    "label": {"type": "string", "maxLength": 24},
                    "style": {"type": "string", "enum": ["primary", "secondary"]},
                    "action": {"type": "string",
                                "description": "event name like order.purchase; never code or URL"},
                },
            },
        },
    },
}

_COFFEE_CSS = """  .item {
    display: flex; justify-content: space-between; align-items: baseline;
    gap: 16px; padding: 14px 0;
    border-bottom: 1px solid rgba(255, 255, 255, 0.07);
  }
  .item-name { font-size: 16px; font-weight: 600; }
  .item-note { margin-top: 3px; font-size: 13px; color: var(--xj-muted); }
  .price { flex: none; font-size: 16px; font-weight: 600;
           font-variant-numeric: tabular-nums; }
"""

_COFFEE_CARD = """<div class="card">
  <div class="hero">
    <div class="brand-row">
      <h1 class="store">__STORE__</h1>
      <span class="eta"__ETA_SLOT__>__ETA__</span>
    </div>
    <p class="meta"__META_SLOT__>__META__</p>
  </div>
  <div class="body">
    __ITEMS__
    __TOTALS__
    __ACTIONS__
  </div>
</div>"""


def _validate_coffee(spec: Any) -> dict[str, Any]:
    """校验并规范化订单卡 spec；非法输入一律 ValueError（不静默容错）。

    校验后的深拷贝是页面构建的唯一数据源：hub 渲染进 HTML 的每个字符串
    都来自这里，模型输出永远只是过 schema 的数据。
    """
    if not isinstance(spec, dict):
        raise ValueError("spec: must be an object")
    unknown = spec.keys() - {"store", "items", "totals", "actions", "bindings"}
    if unknown:
        raise ValueError(f"spec: unknown keys {sorted(unknown)}")

    store = spec.get("store")
    if not isinstance(store, dict) or store.keys() - {"name", "meta"}:
        raise ValueError("spec: store must be an object with name/meta")
    normalized_store = {
        "name": _text(store.get("name"), "store.name", 60),
        "meta": _text(store.get("meta"), "store.meta", 120),
    }

    items = spec.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 12:
        raise ValueError("spec: items must be a list of 1..12")
    normalized_items = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.keys() - {"name", "note", "price"}:
            raise ValueError(f"spec: items[{index}] must be name/note/price")
        normalized_items.append({
            "name": _text(item.get("name"), f"items[{index}].name", 60),
            "note": _optional_text(item.get("note", ""), f"items[{index}].note", 80),
            "price": _price(item.get("price"), f"items[{index}].price"),
        })

    normalized = {"store": normalized_store, "items": normalized_items}
    totals = _normalize_totals(spec.get("totals"), "totals")
    actions = _normalize_actions(spec.get("actions"), "actions")
    if totals:
        normalized["totals"] = totals
    if actions:
        normalized["actions"] = actions
    bindings = _validate_bindings(spec.get("bindings"), "bindings")
    if bindings:
        normalized["bindings"] = bindings
    _check_bytes(normalized)
    return normalized


def _build_coffee(data: dict[str, Any]) -> str:
    store = data["store"]
    # eta chip 取 meta 里的 Pickup 段（约定 "Order #1042 · Pickup in 12 min"）；
    # 无 "Pickup" 段时退化为 "Pickup"（仍确定性）。
    segments = [seg.strip() for seg in store["meta"].split("·")]
    eta = next((seg for seg in segments if seg.lower().startswith("pickup")),
               "Pickup")
    items_html = "".join(
        '<div class="item"><div><div class="item-name">{}</div>{}</div>'
        '<div class="price">{}</div></div>'.format(
            html.escape(item["name"]),
            ('\n        <div class="item-note">{}</div>'.format(
                html.escape(item["note"])) if item["note"] else ""),
            html.escape(item["price"]))
        for item in data["items"])
    card = (_COFFEE_CARD
            .replace("__STORE__", html.escape(store["name"]))
            .replace("__ETA__", html.escape(eta))
            .replace("__META__", html.escape(store["meta"]))
            .replace("__ITEMS__", items_html)
            .replace("__TOTALS__", _totals_html(data.get("totals", [])))
            .replace("__ACTIONS__", _actions_html(data.get("actions", []))))
    return card


# ---------------------------------------------------------------------------
# flight-boarding-card：航班登机牌
# ---------------------------------------------------------------------------

FLIGHT_TEMPLATE_NAME = "flight-boarding-card"
FLIGHT_TEMPLATE_VERSION = 1

_FLIGHT_EXAMPLE: dict[str, Any] = {
    "flight": {"airline": "东方航空", "number": "MU5101",
               "date": "12月14日 周一", "status": "值机中"},
    "route": {"from_code": "SHA", "from_city": "上海虹桥", "from_time": "10:15",
              "to_code": "PEK", "to_city": "北京首都", "to_time": "12:45"},
    "facts": [
        {"label": "登机", "value": "09:35"},
        {"label": "登机口", "value": "C22"},
        {"label": "座位", "value": "32K"},
        {"label": "舱位", "value": "经济舱"},
    ],
    "actions": [
        {"label": "值机选座", "style": "primary", "action": "flight.checkin"},
    ],
}

_FLIGHT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["flight", "route"],
    "properties": {
        "flight": {
            "type": "object",
            "additionalProperties": False,
            "required": ["airline", "number", "date", "status"],
            "properties": {
                "airline": {"type": "string", "maxLength": 30},
                "number": {"type": "string", "maxLength": 10,
                            "description": "flight number like MU5101"},
                "date": {"type": "string", "maxLength": 20},
                "status": {"type": "string", "maxLength": 12,
                            "description": "single-line status chip, e.g. 值机中"},
            },
        },
        "route": {
            "type": "object",
            "additionalProperties": False,
            "required": ["from_code", "from_city", "from_time",
                          "to_code", "to_city", "to_time"],
            "properties": {
                "from_code": {"type": "string", "maxLength": 6,
                               "description": "IATA-style code, e.g. SHA"},
                "from_city": {"type": "string", "maxLength": 20},
                "from_time": {"type": "string", "maxLength": 8,
                               "description": "HH:MM"},
                "to_code": {"type": "string", "maxLength": 6},
                "to_city": {"type": "string", "maxLength": 20},
                "to_time": {"type": "string", "maxLength": 8},
            },
        },
        "facts": {
            "type": "array", "minItems": 1, "maxItems": 6,
            "description": "fact chips: boarding time, gate, seat, cabin, ...",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "value"],
                "properties": {
                    "label": {"type": "string", "maxLength": 12},
                    "value": {"type": "string", "maxLength": 16},
                },
            },
        },
        "actions": {
            "type": "array", "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "action"],
                "properties": {
                    "label": {"type": "string", "maxLength": 24},
                    "style": {"type": "string", "enum": ["primary", "secondary"]},
                    "action": {"type": "string",
                                "description": "event name like flight.checkin; never code or URL"},
                },
            },
        },
    },
}

_FLIGHT_CSS = """  .route {
    display: flex; align-items: center; justify-content: space-between;
    gap: 10px; padding: 18px 0 14px;
  }
  .endpoint { min-width: 0; }
  .endpoint.right { text-align: right; }
  .code { font-size: 26px; font-weight: 800; letter-spacing: 0.02em;
          font-variant-numeric: tabular-nums; }
  .city { margin-top: 2px; font-size: 13px; color: var(--xj-muted);
          white-space: nowrap; }
  .time { margin-top: 6px; font-size: 14px; font-weight: 600;
          font-variant-numeric: tabular-nums; }
  .route-line { flex: 1; display: flex; align-items: center;
                color: var(--xj-muted); font-size: 14px; }
  .route-line::before {
    content: ""; flex: 1; height: 1px;
    background: linear-gradient(90deg, rgba(255, 255, 255, 0.05),
                rgba(255, 255, 255, 0.35), rgba(255, 255, 255, 0.05));
  }
  .route-line span { padding: 0 8px; }
  .facts {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(72px, 1fr));
    gap: 8px; padding: 14px 0 4px;
    border-top: 1px solid rgba(255, 255, 255, 0.07);
  }
  .fact { text-align: center; padding: 10px 4px; border-radius: 12px;
          background: rgba(255, 255, 255, 0.04); }
  .fact-label { font-size: 11px; color: var(--xj-muted); }
  .fact-value { margin-top: 4px; font-size: 15px; font-weight: 700;
                white-space: nowrap; }
"""

_FLIGHT_CARD = """<div class="card">
  <div class="hero">
    <div class="brand-row">
      <h1 class="store">__STORE__</h1>
      <span class="eta"__ETA_SLOT__>__ETA__</span>
    </div>
    <p class="meta"__META_SLOT__>__META__</p>
  </div>
  <div class="body">
    <div class="route">
      <div class="endpoint">
        <div class="code">__FROM_CODE__</div>
        <div class="city">__FROM_CITY__</div>
        <div class="time">__FROM_TIME__</div>
      </div>
      <div class="route-line"><span>✈</span></div>
      <div class="endpoint right">
        <div class="code">__TO_CODE__</div>
        <div class="city">__TO_CITY__</div>
        <div class="time">__TO_TIME__</div>
      </div>
    </div>
    __FACTS__
    __ACTIONS__
  </div>
</div>"""


def _validate_flight(spec: Any) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("spec: must be an object")
    unknown = spec.keys() - {"flight", "route", "facts", "actions", "bindings"}
    if unknown:
        raise ValueError(f"spec: unknown keys {sorted(unknown)}")

    flight = spec.get("flight")
    if (not isinstance(flight, dict)
            or flight.keys() - {"airline", "number", "date", "status"}):
        raise ValueError("spec: flight must be airline/number/date/status")
    normalized_flight = {
        "airline": _text(flight.get("airline"), "flight.airline", 30),
        "number": _text(flight.get("number"), "flight.number", 10),
        "date": _text(flight.get("date"), "flight.date", 20),
        "status": _text(flight.get("status"), "flight.status", 12),
    }

    route = spec.get("route")
    if (not isinstance(route, dict)
            or route.keys() - {"from_code", "from_city", "from_time",
                               "to_code", "to_city", "to_time"}):
        raise ValueError("spec: route must be from_code/from_city/from_time/"
                         "to_code/to_city/to_time")
    normalized_route = {
        "from_code": _text(route.get("from_code"), "route.from_code", 6),
        "from_city": _text(route.get("from_city"), "route.from_city", 20),
        "from_time": _text(route.get("from_time"), "route.from_time", 8),
        "to_code": _text(route.get("to_code"), "route.to_code", 6),
        "to_city": _text(route.get("to_city"), "route.to_city", 20),
        "to_time": _text(route.get("to_time"), "route.to_time", 8),
    }

    facts = spec.get("facts")
    if not isinstance(facts, list) or not 1 <= len(facts) <= 6:
        raise ValueError("spec: facts must be a list of 1..6")
    normalized_facts = []
    for index, fact in enumerate(facts):
        if not isinstance(fact, dict) or fact.keys() - {"label", "value"}:
            raise ValueError(f"spec: facts[{index}] must be label/value")
        normalized_facts.append({
            "label": _text(fact.get("label"), f"facts[{index}].label", 12),
            "value": _text(fact.get("value"), f"facts[{index}].value", 16),
        })

    normalized = {
        "flight": normalized_flight, "route": normalized_route,
        "facts": normalized_facts,
    }
    actions = _normalize_actions(spec.get("actions"), "actions")
    if actions:
        normalized["actions"] = actions
    bindings = _validate_bindings(spec.get("bindings"), "bindings")
    if bindings:
        normalized["bindings"] = bindings
    _check_bytes(normalized)
    return normalized


def _build_flight(data: dict[str, Any]) -> str:
    flight, route = data["flight"], data["route"]
    facts_html = "".join(
        '<div class="fact"><div class="fact-label">{}</div>'
        '<div class="fact-value">{}</div></div>'.format(
            html.escape(fact["label"]), html.escape(fact["value"]))
        for fact in data["facts"])
    card = (_FLIGHT_CARD
            .replace("__STORE__", html.escape(
                f"{flight['airline']} {flight['number']}"))
            .replace("__ETA__", html.escape(flight["status"]))
            .replace("__META__", html.escape(flight["date"]))
            .replace("__FROM_CODE__", html.escape(route["from_code"]))
            .replace("__FROM_CITY__", html.escape(route["from_city"]))
            .replace("__FROM_TIME__", html.escape(route["from_time"]))
            .replace("__TO_CODE__", html.escape(route["to_code"]))
            .replace("__TO_CITY__", html.escape(route["to_city"]))
            .replace("__TO_TIME__", html.escape(route["to_time"]))
            .replace("__FACTS__", f'<div class="facts">{facts_html}</div>')
            .replace("__ACTIONS__", _actions_html(data.get("actions", []))))
    return card


# ---------------------------------------------------------------------------
# package-tracking-card：快递跟踪卡
# ---------------------------------------------------------------------------

PACKAGE_TEMPLATE_NAME = "package-tracking-card"
PACKAGE_TEMPLATE_VERSION = 1

_PACKAGE_EXAMPLE: dict[str, Any] = {
    "courier": {"name": "顺丰速运", "tracking_no": "SF1042998877",
                "status": "派送中"},
    "summary": "今日 18:00 前送达",
    "timeline": [
        {"time": "08:12", "desc": "快件已到达 [北京] 望京营业点", "done": True},
        {"time": "09:40", "desc": "快件正在派送途中 · 派送员 张明", "done": True},
        {"time": "预计 18:00", "desc": "送达 望京西园三区", "done": False},
    ],
    "actions": [
        {"label": "联系快递员", "style": "secondary", "action": "delivery.contact"},
    ],
}

_PACKAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["courier", "timeline"],
    "properties": {
        "courier": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "tracking_no", "status"],
            "properties": {
                "name": {"type": "string", "maxLength": 20},
                "tracking_no": {"type": "string", "maxLength": 32},
                "status": {"type": "string", "maxLength": 12,
                            "description": "single-line status chip, e.g. 派送中"},
            },
        },
        "summary": {"type": "string", "maxLength": 60,
                     "description": "optional one-line ETA banner, e.g. 今日 18:00 前送达"},
        "timeline": {
            "type": "array", "minItems": 1, "maxItems": 6,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["time", "desc"],
                "properties": {
                    "time": {"type": "string", "maxLength": 8,
                              "description": "HH:MM or short absolute marker"},
                    "desc": {"type": "string", "maxLength": 80},
                    "done": {"type": "boolean",
                              "description": "false renders the upcoming step dimmed"},
                },
            },
        },
        "actions": {
            "type": "array", "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "action"],
                "properties": {
                    "label": {"type": "string", "maxLength": 24},
                    "style": {"type": "string", "enum": ["primary", "secondary"]},
                    "action": {"type": "string",
                                "description": "event name like delivery.contact; never code or URL"},
                },
            },
        },
    },
}

_PACKAGE_CSS = """  .summary { padding: 14px 0 4px; font-size: 14px; font-weight: 600; }
  .timeline { position: relative; margin-top: 6px; padding-left: 18px; }
  .timeline::before {
    content: ""; position: absolute; left: 5px; top: 12px; bottom: 16px;
    width: 2px; background: rgba(255, 255, 255, 0.14);
  }
  .tl-item { position: relative; display: flex; gap: 12px;
             padding: 9px 0; align-items: baseline; }
  .tl-dot {
    position: absolute; left: -18px; top: 15px; width: 12px; height: 12px;
    border-radius: 50%; background: var(--xj-muted);
    box-shadow: 0 0 0 3px rgba(142, 160, 194, 0.18);
  }
  .tl-item.done .tl-dot {
    background: var(--xj-primary);
    box-shadow: 0 0 0 3px rgba(47, 107, 255, 0.25);
  }
  .tl-time { flex: none; font-size: 13px; color: var(--xj-muted);
             font-variant-numeric: tabular-nums; }
  .tl-desc { font-size: 14px; min-width: 0; }
  .tl-item.pending .tl-desc { color: var(--xj-muted); }
"""

_PACKAGE_CARD = """<div class="card">
  <div class="hero">
    <div class="brand-row">
      <h1 class="store">__STORE__</h1>
      <span class="eta"__ETA_SLOT__>__ETA__</span>
    </div>
    <p class="meta"__META_SLOT__>__META__</p>
  </div>
  <div class="body">
    __SUMMARY__
    <div class="timeline">
      __TIMELINE__
    </div>
    __ACTIONS__
  </div>
</div>"""


def _validate_package(spec: Any) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("spec: must be an object")
    unknown = spec.keys() - {"courier", "summary", "timeline", "actions", "bindings"}
    if unknown:
        raise ValueError(f"spec: unknown keys {sorted(unknown)}")

    courier = spec.get("courier")
    if (not isinstance(courier, dict)
            or courier.keys() - {"name", "tracking_no", "status"}):
        raise ValueError("spec: courier must be name/tracking_no/status")
    normalized_courier = {
        "name": _text(courier.get("name"), "courier.name", 20),
        "tracking_no": _text(courier.get("tracking_no"), "courier.tracking_no", 32),
        "status": _text(courier.get("status"), "courier.status", 12),
    }

    timeline = spec.get("timeline")
    if not isinstance(timeline, list) or not 1 <= len(timeline) <= 6:
        raise ValueError("spec: timeline must be a list of 1..6")
    normalized_timeline = []
    for index, step in enumerate(timeline):
        if not isinstance(step, dict) or step.keys() - {"time", "desc", "done"}:
            raise ValueError(f"spec: timeline[{index}] must be time/desc/done")
        normalized_timeline.append({
            "time": _text(step.get("time"), f"timeline[{index}].time", 8),
            "desc": _text(step.get("desc"), f"timeline[{index}].desc", 80),
            "done": _flags(step.get("done"), True),
        })

    normalized = {"courier": normalized_courier, "timeline": normalized_timeline}
    summary = _optional_text(spec.get("summary", ""), "summary", 60)
    if summary:
        normalized["summary"] = summary
    actions = _normalize_actions(spec.get("actions"), "actions")
    if actions:
        normalized["actions"] = actions
    bindings = _validate_bindings(spec.get("bindings"), "bindings")
    if bindings:
        normalized["bindings"] = bindings
    _check_bytes(normalized)
    return normalized


def _build_package(data: dict[str, Any]) -> str:
    courier = data["courier"]
    timeline_html = "".join(
        '<div class="tl-item {cls}"><div class="tl-dot"></div>'
        '<div class="tl-time">{time}</div><div class="tl-desc">{desc}</div>'
        '</div>'.format(
            cls="done" if step["done"] else "pending",
            time=html.escape(step["time"]),
            desc=html.escape(step["desc"]))
        for step in data["timeline"])
    card = (_PACKAGE_CARD
            .replace("__STORE__", html.escape(courier["name"]))
            .replace("__ETA__", html.escape(courier["status"]))
            .replace("__META__", html.escape(courier["tracking_no"]))
            .replace("__SUMMARY__", (
                f'<div class="summary">{html.escape(data["summary"])}</div>'
                if data.get("summary") else ""))
            .replace("__TIMELINE__", timeline_html)
            .replace("__ACTIONS__", _actions_html(data.get("actions", []))))
    return card


# ---------------------------------------------------------------------------
# hotel-booking-card：酒店预订卡
# ---------------------------------------------------------------------------

HOTEL_TEMPLATE_NAME = "hotel-booking-card"
HOTEL_TEMPLATE_VERSION = 1

_HOTEL_EXAMPLE: dict[str, Any] = {
    "hotel": {"name": "三亚湾红树林度假世界", "meta": "三亚 · 海景大床房"},
    "badge": "3晚",
    "stay": {
        "check_in": {"date": "12月20日", "note": "周五 · 14:00 后入住"},
        "check_out": {"date": "12月23日", "note": "周一 · 12:00 前退房"},
    },
    "totals": [
        {"label": "房费 3 晚", "value": "$468.00"},
        {"label": "Total", "value": "$468.00", "emphasis": True},
    ],
    "actions": [
        {"label": "确认预订", "style": "primary", "action": "hotel.confirm"},
    ],
}

_HOTEL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["hotel", "stay"],
    "properties": {
        "hotel": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "meta"],
            "properties": {
                "name": {"type": "string", "maxLength": 40},
                "meta": {"type": "string", "maxLength": 60,
                          "description": "' · '-separated single-line meta, e.g. 三亚 · 海景大床房"},
            },
        },
        "badge": {"type": "string", "maxLength": 10,
                   "description": "status chip in the hero, e.g. 3晚 or 已确认"},
        "stay": {
            "type": "object",
            "additionalProperties": False,
            "required": ["check_in", "check_out"],
            "properties": {
                "check_in": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["date"],
                    "properties": {
                        "date": {"type": "string", "maxLength": 20},
                        "note": {"type": "string", "maxLength": 30,
                                  "description": "e.g. 周五 · 14:00 后入住"},
                    },
                },
                "check_out": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["date"],
                    "properties": {
                        "date": {"type": "string", "maxLength": 20},
                        "note": {"type": "string", "maxLength": 30},
                    },
                },
            },
        },
        "totals": {
            "type": "array", "maxItems": 6,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "value"],
                "properties": {
                    "label": {"type": "string", "maxLength": 24},
                    "value": {"type": "string", "maxLength": 16},
                    "emphasis": {"type": "boolean"},
                },
            },
        },
        "actions": {
            "type": "array", "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "action"],
                "properties": {
                    "label": {"type": "string", "maxLength": 24},
                    "style": {"type": "string", "enum": ["primary", "secondary"]},
                    "action": {"type": "string",
                                "description": "event name like hotel.confirm; never code or URL"},
                },
            },
        },
    },
}

_HOTEL_CSS = """  .stay {
    display: flex; align-items: stretch; justify-content: space-between;
    gap: 12px; padding: 16px 0 6px;
  }
  .stay-block { min-width: 0; }
  .stay-block.right { text-align: right; }
  .stay-label { font-size: 12px; color: var(--xj-muted); }
  .stay-date { margin-top: 4px; font-size: 19px; font-weight: 700; }
  .stay-note { margin-top: 3px; font-size: 12px; color: var(--xj-muted); }
  .stay-arrow { align-self: center; color: var(--xj-muted); font-size: 16px; }
"""

_HOTEL_CARD = """<div class="card">
  <div class="hero">
    <div class="brand-row">
      <h1 class="store">__STORE__</h1>
      <span class="eta"__ETA_SLOT__>__ETA__</span>
    </div>
    <p class="meta"__META_SLOT__>__META__</p>
  </div>
  <div class="body">
    <div class="stay">
      <div class="stay-block">
        <div class="stay-label">入住</div>
        <div class="stay-date">__IN_DATE__</div>
        <div class="stay-note">__IN_NOTE__</div>
      </div>
      <div class="stay-arrow">→</div>
      <div class="stay-block right">
        <div class="stay-label">退房</div>
        <div class="stay-date">__OUT_DATE__</div>
        <div class="stay-note">__OUT_NOTE__</div>
      </div>
    </div>
    __TOTALS__
    __ACTIONS__
  </div>
</div>"""


def _validate_hotel(spec: Any) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("spec: must be an object")
    unknown = spec.keys() - {"hotel", "badge", "stay", "totals", "actions", "bindings"}
    if unknown:
        raise ValueError(f"spec: unknown keys {sorted(unknown)}")

    hotel = spec.get("hotel")
    if not isinstance(hotel, dict) or hotel.keys() - {"name", "meta"}:
        raise ValueError("spec: hotel must be an object with name/meta")
    normalized_hotel = {
        "name": _text(hotel.get("name"), "hotel.name", 40),
        "meta": _text(hotel.get("meta"), "hotel.meta", 60),
    }

    stay = spec.get("stay")
    if not isinstance(stay, dict) or stay.keys() - {"check_in", "check_out"}:
        raise ValueError("spec: stay must be check_in/check_out")

    def _leg(key: str) -> dict[str, str]:
        leg = stay.get(key)
        if not isinstance(leg, dict) or leg.keys() - {"date", "note"}:
            raise ValueError(f"spec: stay.{key} must be date/note")
        normalized = {
            "date": _text(leg.get("date"), f"stay.{key}.date", 20),
            "note": _optional_text(leg.get("note", ""), f"stay.{key}.note", 30),
        }
        return normalized

    normalized = {"hotel": normalized_hotel,
                  "stay": {"check_in": _leg("check_in"),
                           "check_out": _leg("check_out")}}
    badge = _optional_text(spec.get("badge", ""), "badge", 10)
    if badge:
        normalized["badge"] = badge
    totals = _normalize_totals(spec.get("totals"), "totals")
    if totals:
        normalized["totals"] = totals
    actions = _normalize_actions(spec.get("actions"), "actions")
    if actions:
        normalized["actions"] = actions
    bindings = _validate_bindings(spec.get("bindings"), "bindings")
    if bindings:
        normalized["bindings"] = bindings
    _check_bytes(normalized)
    return normalized


def _build_hotel(data: dict[str, Any]) -> str:
    hotel, stay = data["hotel"], data["stay"]
    card = (_HOTEL_CARD
            .replace("__STORE__", html.escape(hotel["name"]))
            .replace("__ETA__", html.escape(data.get("badge", "预订")))
            .replace("__META__", html.escape(hotel["meta"]))
            .replace("__IN_DATE__", html.escape(stay["check_in"]["date"]))
            .replace("__IN_NOTE__", html.escape(stay["check_in"]["note"]))
            .replace("__OUT_DATE__", html.escape(stay["check_out"]["date"]))
            .replace("__OUT_NOTE__", html.escape(stay["check_out"]["note"]))
            .replace("__TOTALS__", _totals_html(data.get("totals", [])))
            .replace("__ACTIONS__", _actions_html(data.get("actions", []))))
    return card


# ---------------------------------------------------------------------------
# 注册表与生成 envelope
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CardTemplate:
    """一个 2D 领域卡片的运行时接口（与 scene_template 同语义）。

    ``validate`` 是安全边界：非法输入一律 ValueError；``build`` 只消费
    校验后的深拷贝数据。``schema``/``example_spec`` 只用于生成期 envelope
    提示，不参与运行期校验。
    """

    name: str
    version: int
    schema: dict[str, Any]
    example_spec: dict[str, Any]
    validate: Callable[[Any], dict[str, Any]]
    build: Callable[[dict[str, Any]], str]
    css: str

    def build_page_html(self, spec: Any) -> str:
        """校验并静态渲染页面；非法输入 ValueError（spec 原文不进异常文本）。"""
        normalized = self.validate(spec)
        bindings = normalized.pop("bindings", {})
        return _render_page(self.name, self.version, self.css,
                            self.build(normalized), bindings)


COFFEE = CardTemplate(COFFEE_TEMPLATE_NAME, COFFEE_TEMPLATE_VERSION,
                      _COFFEE_SCHEMA, _COFFEE_EXAMPLE,
                      _validate_coffee, _build_coffee, _COFFEE_CSS)
FLIGHT = CardTemplate(FLIGHT_TEMPLATE_NAME, FLIGHT_TEMPLATE_VERSION,
                      _FLIGHT_SCHEMA, _FLIGHT_EXAMPLE,
                      _validate_flight, _build_flight, _FLIGHT_CSS)
PACKAGE = CardTemplate(PACKAGE_TEMPLATE_NAME, PACKAGE_TEMPLATE_VERSION,
                       _PACKAGE_SCHEMA, _PACKAGE_EXAMPLE,
                       _validate_package, _build_package, _PACKAGE_CSS)
HOTEL = CardTemplate(HOTEL_TEMPLATE_NAME, HOTEL_TEMPLATE_VERSION,
                     _HOTEL_SCHEMA, _HOTEL_EXAMPLE,
                     _validate_hotel, _build_hotel, _HOTEL_CSS)

# 2D 卡片模板注册表：登记新模板只需在此追加（agent 自动按域选择）。
CARD_TEMPLATES: dict[str, CardTemplate] = {
    t.name: t for t in (COFFEE, FLIGHT, PACKAGE, HOTEL)
}

# 兼容旧导出形态：模板名 → 版本（coffee 是最初唯一的卡片模板）。
TEMPLATES: dict[str, int] = {name: t.version for name, t in CARD_TEMPLATES.items()}


def get_template(name: Any) -> CardTemplate:
    """按名取模板；未知名字 ValueError（由调用方降级，不抛栈内数据）。"""
    if not isinstance(name, str) or name not in CARD_TEMPLATES:
        raise ValueError(f"spec: unknown card template {name!r}")
    return CARD_TEMPLATES[name]


def template_names() -> list[str]:
    return list(CARD_TEMPLATES)


def template_catalog() -> list[dict[str, Any]]:
    """生成 envelope 里的 2D 卡片模板目录（schema 与参考 spec 随页面请求下发）。

    ``example_spec`` 是参考数据：模型据此贴近卡片的数据粒度（品项/航线/
    时间线/合计/动作标签），同时按用户请求生成实际数据——贴近结构，不
    照抄内容。
    """
    return [{
        "name": t.name, "version": t.version,
        "spec_schema": copy.deepcopy(t.schema),
        "example_spec": copy.deepcopy(t.example_spec),
        "bindable_slots": copy.deepcopy(CARD_BINDABLE_SLOTS),
    } for t in CARD_TEMPLATES.values()]


# ---------------------------------------------------------------------------
# 兼容导出：coffee-order-card 最初是唯一卡片模板，保留原函数名
# ---------------------------------------------------------------------------

TEMPLATE_NAME = COFFEE_TEMPLATE_NAME
TEMPLATE_VERSION = COFFEE_TEMPLATE_VERSION
DEFAULT_SPEC = copy.deepcopy(_COFFEE_EXAMPLE)
validate_spec = COFFEE.validate
build_card_page_html = COFFEE.build_page_html
