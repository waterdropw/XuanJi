"""受信 2D 卡片模板（§8.4.1 第 3 层）的 spec 纪律与页面构建契约。

模型只产出 data-only spec：校验失败的输入必须 ValueError（不静默容错），
页面零外部依赖、零运行期脚本（除诊断 marker）、字节预算受限——观感
确定性 100% 的代价是这些纪律在测试期全部锁死。
"""

from __future__ import annotations

import copy
import json
import re

import pytest

from xuanji_shu.web_runtime.card_template import (
    DEFAULT_SPEC,
    MAX_PAGE_BYTES,
    MAX_SPEC_BYTES,
    TEMPLATE_NAME,
    TEMPLATES,
    build_card_page_html,
    get_template,
    template_catalog,
    template_names,
    validate_spec,
)


def test_default_spec_validates_and_builds_reference_page():
    """参考 spec（官方 coffee_order 同数据）通过校验并构建确定性页面。"""
    normalized = validate_spec(copy.deepcopy(DEFAULT_SPEC))
    assert normalized["store"]["name"] == "Sunrise Coffee"
    assert len(normalized["items"]) == 2
    assert normalized["totals"][-1]["emphasis"] is True

    html_text = build_card_page_html(DEFAULT_SPEC)
    assert len(html_text.encode("utf-8")) <= MAX_PAGE_BYTES
    # 静态渲染契约：数据烤入 HTML
    for text in ("Sunrise Coffee", "Oat Milk Latte", "$6.45", "Purchase"):
        assert text in html_text
    # 零外部依赖、零运行期脚本（唯一 script 是诊断 marker）
    assert "http" not in html_text.lower()
    assert html_text.count("<script") == 1
    assert "XUANJI_PAGE_READY" in html_text
    assert f"{TEMPLATE_NAME}:v{TEMPLATES[TEMPLATE_NAME]}" in html_text


def test_validate_spec_is_pure_and_deterministic():
    """校验输出与输入对象独立（防模型侧对象被模板构建改写）。"""
    spec = copy.deepcopy(DEFAULT_SPEC)
    normalized = validate_spec(spec)
    normalized["store"]["name"] = "mutated"
    assert spec["store"]["name"] == "Sunrise Coffee"
    assert validate_spec(DEFAULT_SPEC)["store"]["name"] == "Sunrise Coffee"


@pytest.mark.parametrize("mutation", [
    lambda s: s.update(hacker=True),                      # 未知键
    lambda s: s["store"].update({"evil": 1}),             # store 未知键
    lambda s: s.__setitem__("items", []),                 # 空品项
    lambda s: s.__setitem__("items", s["items"] * 13),    # 超量品项
    lambda s: s["items"][0].__setitem__("price", "$1; DROP"),   # 价格词法
    lambda s: s["items"][0].__setitem__("name", "a" * 61),      # 超长文本
    lambda s: s["items"][0].__setitem__("name", "bad\nnewline"),# 控制字符
    lambda s: s["store"].__setitem__("name", "x__ITEMS__y"),    # 占位符同形
    lambda s: s["actions"][0].__setitem__("style", "raw-html"), # 动作样式
    lambda s: s["actions"][0].__setitem__("action", "1bad"),    # 动作名词法
])
def test_validate_spec_rejects_malformed_input(mutation):
    """任何越界/非法 spec 一律 ValueError——模板是受信代码，数据必须过闸。"""
    spec = copy.deepcopy(DEFAULT_SPEC)
    mutation(spec)
    with pytest.raises(ValueError):
        validate_spec(spec)


def test_page_escapes_model_data():
    """模型数据按文本渲染（HTML 转义），标签注入进不了页面结构。"""
    spec = copy.deepcopy(DEFAULT_SPEC)
    spec["store"]["name"] = "<script>alert(1)</script>"
    html_text = build_card_page_html(spec)
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;" in html_text


def test_minimal_spec_builds_within_budgets():
    """只有 store+items 的最小 spec 合法（totals/actions 可缺省）。"""
    html_text = build_card_page_html({
        "store": {"name": "K", "meta": "m"},
        "items": [{"name": "Latte", "price": "$3"}],
    })
    assert len(html_text.encode("utf-8")) <= MAX_PAGE_BYTES
    assert "class=\"total-row" not in html_text
    assert "class=\"btn" not in html_text
    # spec 字节预算与页面预算独立成立
    assert len(json.dumps(DEFAULT_SPEC).encode()) <= MAX_SPEC_BYTES


def test_page_layout_markers_follow_spec():
    """结构层由 spec 数据驱动：emphasis 总行/动作样式/eta 芯片。"""
    html_text = build_card_page_html(DEFAULT_SPEC)
    assert 'class="total-row grand"' in html_text
    assert 'class="btn primary"' in html_text
    assert 'class="btn secondary"' in html_text
    assert 'class="eta"' in html_text
    # 词法白名单兜底：页面里不允许出现事件绑定/脚本注入面
    assert not re.search(r"\bon\w+\s*=", html_text)
    assert "fetch(" not in html_text and "import(" not in html_text


# -- 多模板注册表：agent 按请求域自动选择 --------------------------------------

TYPICAL_TEMPLATE_NAMES = (
    "coffee-order-card",
    "flight-boarding-card",
    "package-tracking-card",
    "hotel-booking-card",
)


def test_registry_exposes_typical_domain_templates():
    """登记表覆盖订单/登机牌/快递/酒店四类典型域，catalog 为独立深拷贝。"""
    assert tuple(template_names()) == TYPICAL_TEMPLATE_NAMES
    catalog = template_catalog()
    assert [entry["name"] for entry in catalog] == list(TYPICAL_TEMPLATE_NAMES)
    for entry in catalog:
        template = get_template(entry["name"])
        assert entry["version"] == template.version == 1
        assert isinstance(entry["spec_schema"], dict)
        assert isinstance(entry["example_spec"], dict)
        # catalog 条目与注册表隔离：改写返回值不影响注册表与校验
        probe = copy.deepcopy(entry["example_spec"])
        probe["__probe__"] = True
        assert template.validate(copy.deepcopy(template.example_spec))
        assert "__probe__" not in json.dumps(
            get_template(entry["name"]).example_spec, default=str)


def test_unknown_template_is_rejected():
    with pytest.raises(ValueError):
        get_template("hacker-card")
    with pytest.raises(ValueError):
        get_template(None)


@pytest.mark.parametrize("name", TYPICAL_TEMPLATE_NAMES)
def test_example_spec_validates_and_builds_deterministic_page(name):
    """每个典型模板：参考 spec 可校验、页面确定性且守住静态渲染纪律。"""
    template = get_template(name)
    spec = copy.deepcopy(template.example_spec)

    normalized = template.validate(spec)
    assert json.dumps(normalized, ensure_ascii=False)
    page = template.build_page_html(copy.deepcopy(spec))
    assert page == template.build_page_html(copy.deepcopy(spec))
    # 静态渲染契约：零外部依赖、唯一 script 是诊断 marker、预算受限
    assert "http" not in page.lower()
    assert page.count("<script") == 1
    assert "XUANJI_PAGE_READY" in page
    assert not re.search(r"\bon\w+\s*=", page)
    assert "import(" not in page and "fetch(" not in page
    assert f"{name}:v{TEMPLATES[name]}" in page
    assert len(page.encode("utf-8")) <= MAX_PAGE_BYTES
    # 校验输出与输入对象独立
    probe = copy.deepcopy(template.example_spec)
    template.validate(probe)
    assert probe == template.example_spec


def test_flight_page_bakes_route_and_facts():
    template = get_template("flight-boarding-card")
    page = template.build_page_html(copy.deepcopy(template.example_spec))
    for text in ("MU5101", "SHA", "PEK", "上海虹桥", "32K", "值机选座"):
        assert text in page
    assert 'class="route"' in page and 'class="fact"' in page


def test_package_page_bakes_timeline_states():
    template = get_template("package-tracking-card")
    page = template.build_page_html(copy.deepcopy(template.example_spec))
    assert "派送中" in page and "SF1042998877" in page
    assert 'class="tl-item done"' in page
    assert 'class="tl-item pending"' in page


def test_hotel_page_bakes_stay_and_totals():
    template = get_template("hotel-booking-card")
    page = template.build_page_html(copy.deepcopy(template.example_spec))
    assert "三亚湾红树林度假世界" in page and "12月20日" in page
    assert 'class="total-row grand"' in page


@pytest.mark.parametrize("name,mutation", [
    ("flight-boarding-card",
     lambda s: s.update(hacker=True)),                       # 未知键
    ("flight-boarding-card",
     lambda s: s.__setitem__("facts", [])),                  # 空事实
    ("flight-boarding-card",
     lambda s: s["flight"].__setitem__("status", "a\nb")),   # 换行破坏版式
    ("package-tracking-card",
     lambda s: s.__setitem__("timeline", [])),               # 空时间线
    ("package-tracking-card",
     lambda s: s["timeline"][0].__setitem__("desc", "x__y")),  # 占位符同形
    ("hotel-booking-card",
     lambda s: s["stay"].__setitem__("check_in", "12月20日")),  # 结构破坏
    ("hotel-booking-card",
     lambda s: s.__setitem__("totals",
                             [{"label": "L", "value": "1; DROP"}])),  # 价格词法
])
def test_new_templates_reject_malformed_specs(name, mutation):
    spec = copy.deepcopy(get_template(name).example_spec)
    mutation(spec)
    with pytest.raises(ValueError):
        get_template(name).build_page_html(spec)


# ---------------------------------------------------------------------------
# 数据绑定（page-data-feed v1：页面同源轮询）
# ---------------------------------------------------------------------------


def test_bindings_render_slots_and_polling_runtime():
    """声明 bindings 的卡片烤入槽位标注与同源轮询运行时。"""
    spec = copy.deepcopy(DEFAULT_SPEC)
    spec["bindings"] = {"demo.coffee.status": "eta",
                        "demo.coffee.order": "meta"}
    html_text = build_card_page_html(spec)
    assert 'data-xj-bind="eta"' in html_text
    assert 'data-xj-bind="meta"' in html_text
    assert "/v1/page-feeds/latest?feeds=" in html_text
    assert "demo.coffee" in html_text
    # 静态文本保留为首帧回退值
    assert "Pickup in 12 min" in html_text


def test_card_without_bindings_stays_zero_script():
    """无绑定的卡片保持零 JS 契约：无槽位标注、无轮询运行时。"""
    html_text = build_card_page_html(copy.deepcopy(DEFAULT_SPEC))
    assert "data-xj-bind" not in html_text
    assert "page-feeds" not in html_text
    # 唯一脚本是诊断 marker
    assert html_text.count("<script>") == 1


def test_catalog_lists_bindable_slots():
    """目录下发槽位语义，模型据此声明 bindings。"""
    for entry in template_catalog():
        assert set(entry["bindable_slots"]) == {"eta", "meta"}


@pytest.mark.parametrize("bindings", [
    {"demo.x.y": "nope"},                                  # 未知槽位
    {"demo.a.b": "eta", "demo.c.d": "eta"},                # 同槽重复绑定
    {"A.B": "eta"},                                        # 大写违反词法
    {"demo": "eta"},                                       # 缺 field 段
    {"demo.a.b__c": "eta"},                                # 双下划线污染占位符
    {f"demo.f{i}.status": "meta" for i in range(5)},       # 超 feed 预算
    {f"demo.f.status{i}": "meta" for i in range(9)},       # 超绑定预算
    {"demo.a.b": None},                                    # 值非字符串
    {},                                                    # 空对象
])
def test_bindings_reject_malformed_declarations(bindings):
    spec = copy.deepcopy(DEFAULT_SPEC)
    spec["bindings"] = bindings
    with pytest.raises(ValueError):
        validate_spec(spec)


def test_bindings_across_all_templates_render():
    """四个模板的绑定路径同构：eta 槽位标注 + 运行时烤入。"""
    for name in template_names():
        template = get_template(name)
        spec = copy.deepcopy(template.example_spec)
        spec["bindings"] = {"demo.t.status": "eta"}
        page = template.build_page_html(spec)
        assert 'data-xj-bind="eta"' in page
        assert "/v1/page-feeds/latest" in page
