"""锁定的 Three.js 引擎制品：完整性、样机页契约。"""

from __future__ import annotations

import hashlib

import pytest

from xuanji_shu.web_runtime import threejs


def test_engine_bytes_match_pinned_integrity():
    data = threejs.engine_bytes()
    assert hashlib.sha256(data).hexdigest() == threejs.ENGINE_SHA256
    # r170 自包含单文件 module 构建：无相对导入（r171+ 拆分 core 后无法
    # 作为单制品托管），不含会破坏内嵌的 </script 序列
    assert b'from"./' not in data and b"from'./" not in data
    assert b"</script" not in data
    # REVISION 与锁定常量一致（文件内 const t="170"）
    assert f'"{threejs.ENGINE_REVISION}"'.encode() in data[:4096]


def test_engine_artifact_id_is_publishable_slug():
    assert threejs.ENGINE_ARTIFACT_ID == "threejs-engine"
    assert threejs.ENGINE_CONTENT_TYPE.startswith("text/javascript")


def test_sample_page_embeds_exact_engine_url():
    url = "http://10.0.2.2:8000/artifacts/threejs-engine/v1"
    html = threejs.sample_page_html(url)
    assert f"await import('{url}')" in html
    # 引擎锁定证据出口：HUD/结果对象带 THREE.REVISION，自动化可读
    assert "THREE.REVISION" in html
    assert "__THREE_SAMPLE" in html
    assert "THREE_SAMPLE_READY" in html
    # 交互证据出口：指针事件计数 + spin=0 静止模式（e2e 拖动断言依赖）
    assert "pointer_events" in html
    assert "get('spin')" in html


def test_sample_page_builds_holographic_lab_console():
    """视觉样机是实验室全息台（程序化 HUD 面板/辉光/粒子），非几何装配。"""
    html = threejs.sample_page_html(
        "http://10.0.2.2:8000/artifacts/threejs-engine/v1")
    assert "panelTexture" in html and "glowTexture" in html     # 程序化纹理
    assert "CanvasTexture" in html and "Points" in html         # 粒子/画布面板
    assert "能量核心" in html and "结构扫描" in html            # 可读中文面板
    # 采集模式必须冻结所有时间驱动动画，保证 stable_shot 收敛
    assert "const dt = capture ? 0" in html
    assert "clock += dt" in html


def test_sample_page_rejects_non_http_engine_url():
    with pytest.raises(ValueError):
        threejs.sample_page_html("file:///etc/passwd")
    with pytest.raises(ValueError):
        threejs.sample_page_html("javascript:alert(1)")
