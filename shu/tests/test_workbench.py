"""G2 三维分析工作台参考页：交互/视觉契约与采集参数。"""

from __future__ import annotations

import pytest

from xuanji_shu.web_runtime.threejs import workbench


def test_workbench_page_embeds_locked_engine_and_interactions():
    url = "http://10.0.2.2:8000/artifacts/threejs-engine/v1"
    renderer_url = "http://10.0.2.2:8000/artifacts/a2ui-renderer/v1"
    html = workbench.workbench_page_html(url, renderer_url)
    assert f"await import('{url}')" in html
    # 交互契约：拾取/高亮、爆炸视图、拖动旋转、滚轮/双指缩放
    assert "Raycaster" in html and "pick(" in html
    assert "explode" in html and "展开核心结构" in html
    assert "pointerdown" in html and "wheel" in html and "pinch" in html
    # 键盘采集契约：数字选部件 + E 爆炸（WPE 自动化用）
    assert "keydown" in html and "SELECT_KEYS" in html
    # 爆炸按钮：kiosk 链路上合成 click 不可靠，pointerup 直接驱动并抑制 click
    assert "pointerup" in html and "toggleExplode" in html
    # 联动面板与两种视觉组织
    assert "部件属性" in html and "遥测曲线" in html and "timeline" in html
    assert "schematic" in html and "console" in html
    # 采集参数与就绪标记
    assert "WORKBENCH_READY" in html and "__WORKBENCH" in html
    assert "get('style')" in html and "get('sel')" in html
    assert "get('explode')" in html and "get('debug')" in html


def test_workbench_page_rejects_non_http_engine_url():
    with pytest.raises(ValueError):
        workbench.workbench_page_html("file:///etc/passwd",
                                      "http://10.0.2.2:8000/a2ui/v1")
    with pytest.raises(ValueError):
        workbench.workbench_page_html("javascript:alert(1)",
                                      "http://10.0.2.2:8000/a2ui/v1")
