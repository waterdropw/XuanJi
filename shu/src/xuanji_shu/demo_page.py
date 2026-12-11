"""内置演示页面（离线 fallback 的 G1 页面上屏验证素材）。

LLM 额外通道不可用时，离线运行时仍可验证「输入 → 制品发布 → PageView
上屏」全链路：本模块提供一个确定性、零外部依赖的 WebGL 演示页——
旋转立方体 + 触控拖拽交互，正好复用 G0 探测确认的 WPE 渲染路径。
页面内容固定（内容寻址幂等发布），因此同一构建的制品版本稳定。

URL 参数 ``?spin=0`` 关闭自动旋转：QEMU/TCG 下 llvmpipe 逐帧渲染极慢，
持续动画会让端侧验收的「稳定帧」判定无法达成；静止立方体仍是真实的
WebGL 栅格化输出（像素完全一致），足以支撑上屏断言。拖拽交互保留。
"""

from __future__ import annotations

DEMO_PAGE_ARTIFACT_ID = "demo-page"

# 页面触发的输入关键词：壳的默认触控上报（"触控"）与七政按钮（日/月/…）
# 都不会命中，避免把普通触摸当成页面请求。
PAGE_COMMAND_KEYWORDS = ("3d", "三维", "页面", "demo", "演示", "立方体")
# 工作台场景：命中时离线运行时发布受信场景模板 + 默认 spec（与模型
# scene_spec 路径同一代码），让交互门槛无需真实模型即可回归。
WORKBENCH_COMMAND_KEYWORDS = ("工作台", "爆炸视图", "联动面板")
WORKBENCH_MODIFY_KEYWORDS = ("展开视图", "爆炸布局", "异常部件")
# 2D 领域卡片：命中时离线运行时发布对应受信卡片模板 + 参考数据（与
# 模型 card_spec 路径同一代码）。关键词之间及与页面/工作台关键词均无
# 交集，避免路由歧义。
CARD_TEMPLATE_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("登机牌", "flight-boarding-card"),
    ("快递跟踪", "package-tracking-card"),
    ("酒店预订", "hotel-booking-card"),
    ("订单卡", "coffee-order-card"),
)
CARD_COMMAND_KEYWORDS = tuple(kw for kw, _ in CARD_TEMPLATE_KEYWORDS)


def is_page_command(text: str) -> bool:
    lowered = text.strip().lower()
    return any(keyword in lowered for keyword in PAGE_COMMAND_KEYWORDS)


def is_workbench_command(text: str) -> bool:
    lowered = text.strip().lower()
    return any(keyword in lowered for keyword in WORKBENCH_COMMAND_KEYWORDS)


def is_card_command(text: str) -> bool:
    lowered = text.strip().lower()
    return any(keyword in lowered for keyword in CARD_COMMAND_KEYWORDS)


def card_demo_template(text: str) -> str:
    """按请求文本选卡片模板名；未命中任一关键词时退回订单卡。"""
    lowered = text.strip().lower()
    for keyword, template_name in CARD_TEMPLATE_KEYWORDS:
        if keyword in lowered:
            return template_name
    return CARD_TEMPLATE_KEYWORDS[-1][1]


def is_workbench_modify_command(text: str) -> bool:
    lowered = text.strip().lower()
    return any(keyword in lowered for keyword in WORKBENCH_MODIFY_KEYWORDS)


DEMO_PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>璇玑 G1 演示页</title>
<style>
  html, body { margin: 0; height: 100%; background: #0a0e1a; color: #e8e4d8;
    overflow: hidden; touch-action: none; user-select: none;
    font-family: sans-serif; }
  #hud { position: fixed; top: 2vmin; left: 0; right: 0; text-align: center;
    font-size: 3vmin; opacity: .8; z-index: 2; }
  canvas { display: block; width: 100vw; height: 100vh; }
</style>
</head>
<body>
<div id="hud">璇玑 G1 · WebGL 演示页（拖动旋转）</div>
<canvas id="c"></canvas>
<script>
'use strict';
(function () {
  var canvas = document.getElementById('c');
  var gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl');
  var hud = document.getElementById('hud');
  if (!gl) { hud.textContent = 'WebGL 不可用'; return; }

  var VS = 'attribute vec3 p; attribute vec3 c; uniform mat4 mvp;'
    + 'varying vec3 col; void main(){ col = c;'
    + ' gl_Position = mvp * vec4(p, 1.0); }';
  var FS = 'precision mediump float; varying vec3 col;'
    + ' void main(){ gl_FragColor = vec4(col, 1.0); }';
  function shader(type, src) {
    var s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error('shader');
    return s;
  }
  var prog = gl.createProgram();
  gl.attachShader(prog, shader(gl.VERTEX_SHADER, VS));
  gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, FS));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error('link');
  gl.useProgram(prog);

  // 立方体：24 顶点（面法线无关，直接顶点色）+ 36 索引
  var faces = [
    [[-1,-1, 1],[ 1,-1, 1],[ 1, 1, 1],[-1, 1, 1], [0.55,0.72,1.00]],
    [[-1,-1,-1],[ 1,-1,-1],[ 1, 1,-1],[-1, 1,-1], [0.85,0.55,0.45]],
    [[-1, 1,-1],[-1, 1, 1],[ 1, 1, 1],[ 1, 1,-1], [0.45,0.85,0.60]],
    [[-1,-1,-1],[-1,-1, 1],[ 1,-1, 1],[ 1,-1,-1], [0.90,0.80,0.40]],
    [[ 1,-1,-1],[ 1,-1, 1],[ 1, 1, 1],[ 1, 1,-1], [0.70,0.50,0.90]],
    [[-1,-1,-1],[-1, 1,-1],[-1, 1, 1],[-1,-1, 1], [0.40,0.80,0.85]],
  ];
  var verts = [], idx = [];
  faces.forEach(function (f, fi) {
    var color = f[4];
    for (var i = 0; i < 4; i++) {
      verts.push(f[i][0] * 0.6, f[i][1] * 0.6, f[i][2] * 0.6,
                 color[0], color[1], color[2]);
    }
    var b = fi * 4;
    idx.push(b, b + 1, b + 2, b, b + 2, b + 3);
  });
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(verts), gl.STATIC_DRAW);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint16Array(idx), gl.STATIC_DRAW);
  var locP = gl.getAttribLocation(prog, 'p');
  var locC = gl.getAttribLocation(prog, 'c');
  gl.enableVertexAttribArray(locP);
  gl.enableVertexAttribArray(locC);
  gl.vertexAttribPointer(locP, 3, gl.FLOAT, false, 24, 0);
  gl.vertexAttribPointer(locC, 3, gl.FLOAT, false, 24, 12);
  var locMvp = gl.getUniformLocation(prog, 'mvp');
  gl.enable(gl.DEPTH_TEST); gl.enable(gl.CULL_FACE);
  gl.clearColor(0.04, 0.055, 0.10, 1);

  function resize() {
    var dpr = window.devicePixelRatio || 1;
    canvas.width = canvas.clientWidth * dpr;
    canvas.height = canvas.clientHeight * dpr;
    gl.viewport(0, 0, canvas.width, canvas.height);
  }
  resize();
  window.addEventListener('resize', resize);

  // 4x4 矩阵：perspective * rotateY(rx) * rotateX(ry)，列主序
  function multiply(a, b) {
    var o = new Float32Array(16);
    for (var r = 0; r < 4; r++)
      for (var c = 0; c < 4; c++)
        o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1]
                     + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    return o;
  }
  function rotateX(a) {
    var c = Math.cos(a), s = Math.sin(a);
    return new Float32Array([1,0,0,0, 0,c,s,0, 0,-s,c,0, 0,0,0,1]);
  }
  function rotateY(a) {
    var c = Math.cos(a), s = Math.sin(a);
    return new Float32Array([c,0,-s,0, 0,1,0,0, s,0,c,0, 0,0,0,1]);
  }
  function perspective(fov, aspect, near, far) {
    var f = 1 / Math.tan(fov / 2), nf = 1 / (near - far);
    return new Float32Array([
      f / aspect,0,0,0, 0,f,0,0, 0,0,(far+near)*nf,-1, 0,0,2*far*near*nf,0]);
  }

  var yaw = 0, pitch = 0.5, spin = 0.8, dragX = null, dragY = null;
  try {
    if (new URLSearchParams(window.location.search).get('spin') === '0') {
      spin = 0;  // 端侧验收静态模式：WebGL 仍渲染，只是不自动旋转
    }
  } catch (e) {}
  function pointer(e) {
    var t = e.touches ? e.touches[0] : e;
    return { x: t.clientX, y: t.clientY };
  }
  function down(e) { var p = pointer(e); dragX = p.x; dragY = p.y; }
  function move(e) {
    if (dragX === null) return;
    var p = pointer(e);
    yaw += (p.x - dragX) * 0.01; pitch += (p.y - dragY) * 0.01;
    dragX = p.x; dragY = p.y; e.preventDefault();
  }
  function up() { dragX = null; dragY = null; }
  canvas.addEventListener('pointerdown', down);
  canvas.addEventListener('pointermove', move);
  canvas.addEventListener('pointerup', up);
  canvas.addEventListener('pointerleave', up);
  canvas.addEventListener('touchstart', down, { passive: false });
  canvas.addEventListener('touchmove', move, { passive: false });
  canvas.addEventListener('touchend', up);

  function frame(t) {
    if (dragX === null) yaw += spin * 0.016;
    var mvp = multiply(
      perspective(0.9, canvas.width / Math.max(canvas.height, 1), 0.1, 100),
      multiply(rotateX(pitch), rotateY(yaw)));
    gl.uniformMatrix4fv(locMvp, false, mvp);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.drawElements(gl.TRIANGLES, idx.length, gl.UNSIGNED_SHORT, 0);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})();
</script>
</body>
</html>
"""
