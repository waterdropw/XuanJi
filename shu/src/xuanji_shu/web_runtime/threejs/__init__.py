"""锁定的 Three.js 引擎制品（G0 收口：引擎版本与加载方式定稿）。

引擎选型结论（docs/roadmap.md G0）：

* **版本**：Three.js r170（``three.module.min.js``，vendored 于本目录，
  sha256 见 ``ENGINE_SHA256``）。r170 是最后一个自包含单文件 module 构建
  ——r171 起拆分为 ``three.core.js`` + 相对导入，无法作为单个版本化制品
  托管；r163 起 WebGLRenderer 仅支持 WebGL2，与 G0 实测结论（WPE WebGL2
  可用）一致。升级版本属于显式决策：替换文件、更新本模块常量并回归
  ``make e2e-shu`` 的 three 样机步骤。
* **加载方式**：引擎作为**独立版本化制品**（``threejs-engine``）经枢
  ``POST /v1/artifacts`` 发布，页面制品以精确版本 URL 动态 ``import()``。
  PageView iframe 是 sandbox opaque origin，模块跨源导入依赖枢制品路由
  的 ``Access-Control-Allow-Origin: *``（制品是公开页面内容，无凭据）。
  不把引擎内联进页面制品：每页省 ~700KB，且引擎版本由制品引用锁定，
  G1 模型生成页复用同一 URL。

许可证：MIT（文件头保留版权与 SPDX 声明）。
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

ENGINE_ARTIFACT_ID = "threejs-engine"
ENGINE_VERSION = "0.170.0"
ENGINE_REVISION = "170"
ENGINE_SHA256 = "08fd7545d13d2c7fb65ab691530a802dafefd638596501854f267d0fb13c39e7"
ENGINE_CONTENT_TYPE = "text/javascript; charset=utf-8"

_ENGINE_PATH = Path(__file__).resolve().parent / "three.module.min.js"


@lru_cache(maxsize=1)
def engine_bytes() -> bytes:
    """Vendored engine source; integrity is asserted against ENGINE_SHA256."""
    data = _ENGINE_PATH.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != ENGINE_SHA256:
        raise RuntimeError(
            f"vendored three.js integrity mismatch: {digest} != {ENGINE_SHA256}"
        )
    return data


def sample_page_html(engine_url: str) -> str:
    """实验室全息工作台样机（引擎锁定验收素材，G0→G1 过渡）。

    视觉参考钢铁侠/班纳实验室的合作场景：暗色实验舱内悬浮的方舟能量核心
    （发光内芯 + 线框球壳 + 三条倾斜光环 + 轨道光点），外圈环绕四块全息
    HUD 面板（能量环表、结构波形、频谱柱、链路拓扑，均为程序化 Canvas
    纹理），地面叠全息网格与光圈，空间中漂浮粒子，另有周期扫描光带。
    全部内容在页面内生成，不依赖任何外部资源。

    指针拖动旋转整组全息装置；HUD 显示引擎版本、首帧耗时与指针事件数，
    截图即可读数，作为归档证据。

    ``engine_url`` 必须是引擎制品的精确版本 URL（枢 ``url_path``）。
    ``?spin=0`` 进入定格采集模式：时间冻结（自动旋转、粒子、扫描、脉冲全部
    停止），仅在指针事件发生时更新 HUD——静止画面 + 注入拖动后的像素变化
    即交互证据（e2e three 步骤的断言方式，与 demo 页 ``?spin=0`` 同一模式）。
    """
    if not engine_url.startswith(("http://", "https://")):
        raise ValueError("engine_url must be an http(s) URL")
    return _SAMPLE_TEMPLATE.replace("__ENGINE_URL__", engine_url)


_SAMPLE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>璇玑 G0 · 实验室全息工作台</title>
<style>
  html, body { margin: 0; height: 100%; background: #04070d; color: #e8f6ff;
    overflow: hidden; touch-action: none; user-select: none;
    font-family: sans-serif; }
  canvas { display: block; width: 100vw; height: 100vh; }
  #scan { position: fixed; inset: 0; pointer-events: none; z-index: 1;
    background: repeating-linear-gradient(0deg,
      rgba(120, 220, 255, .045) 0 1px, transparent 1px 3px); }
  #vignette { position: fixed; inset: 0; pointer-events: none; z-index: 2;
    background: radial-gradient(ellipse at 50% 42%, transparent 36%,
      rgba(0, 6, 12, .6) 100%); }
  #hud { position: fixed; top: 2.2vmin; left: 0; right: 0; text-align: center;
    font-size: 2.3vmin; letter-spacing: .04em; opacity: .86; z-index: 3;
    pointer-events: none; white-space: pre-line; text-shadow: 0 0 1.2vmin #0b3b4a; }
  #hud b { color: #6ff0ff; font-weight: 600; }
</style>
</head>
<body>
<div id="scan"></div>
<div id="vignette"></div>
<div id="hud">加载引擎…</div>
<script type="module">
'use strict';
const hud = document.getElementById('hud');
const result = { engine: null, first_frame_ms: null, fps: null,
                 pointer_events: 0, error: null };
window.__THREE_SAMPLE = result;
const capture = (() => {
  try { return new URLSearchParams(window.location.search).get('spin') === '0'; }
  catch (e) { return false; }
})();
try {
  const THREE = await import('__ENGINE_URL__');
  result.engine = 'three.js r' + THREE.REVISION;

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.02;
  document.body.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x04070d);
  scene.fog = new THREE.FogExp2(0x04070d, 0.032);

  const camera = new THREE.PerspectiveCamera(48, 1, 0.1, 120);
  camera.position.set(0, 2.35, 6.6);
  camera.lookAt(0, 1.5, 0);

  scene.add(new THREE.AmbientLight(0x335577, 0.9));
  const keyLight = new THREE.DirectionalLight(0xbfe9ff, 1.5);
  keyLight.position.set(4, 6, 5);
  scene.add(keyLight);
  const rimLight = new THREE.DirectionalLight(0xffb066, 0.9);
  rimLight.position.set(-5, 3, -4);
  scene.add(rimLight);

  // Deterministic PRNG: screenshots and particle placement stay reproducible.
  let seed = 20261205 >>> 0;
  function rand() {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 4294967296;
  }

  function makeCanvas(width, height, draw) {
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    draw(canvas.getContext('2d'), width, height);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = 4;
    return texture;
  }

  function glowTexture(inner, outer) {
    return makeCanvas(128, 128, (g) => {
      g.clearRect(0, 0, 128, 128);
      const grad = g.createRadialGradient(64, 64, 0, 64, 64, 64);
      grad.addColorStop(0, inner);
      grad.addColorStop(0.35, outer);
      grad.addColorStop(1, 'rgba(0,0,0,0)');
      g.fillStyle = grad;
      g.fillRect(0, 0, 128, 128);
    });
  }

  // -- 全息 HUD 面板（程序化 Canvas 纹理） -----------------------------------
  const PANEL_TITLES = ['能量核心 · CORE', '结构扫描 · STRUCT',
                        '频谱遥测 · TELEMETRY', '链路矩阵 · LINK'];
  const PANEL_SUBS = ['arc flux 96.4%', 'mesh integrity 99.2%',
                      'band 2.4 - 5.8 GHz', 'nodes 12 / latency 3 ms'];

  function panelTexture(kind) {
    return makeCanvas(512, 340, (g) => {
      const W = 512, H = 340;
      const accent = kind % 2 ? '#ffb066' : '#4ef0ff';
      g.clearRect(0, 0, W, H);
      // 切角玻璃板
      g.beginPath();
      g.moveTo(26, 6); g.lineTo(W - 26, 6); g.lineTo(W - 6, 26);
      g.lineTo(W - 6, H - 26); g.lineTo(W - 26, H - 6); g.lineTo(26, H - 6);
      g.lineTo(6, H - 26); g.lineTo(6, 26); g.closePath();
      g.fillStyle = 'rgba(4, 13, 22, 0.78)';
      g.fill();
      g.strokeStyle = accent;
      g.globalAlpha = 0.85;
      g.lineWidth = 2.5;
      g.stroke();
      g.globalAlpha = 1;
      g.fillStyle = accent;
      g.fillRect(6, 70, W - 12, 1.5);
      g.font = '600 32px "WenQuanYi Zen Hei", sans-serif';
      g.fillText(PANEL_TITLES[kind], 30, 52);
      g.font = '15px "WenQuanYi Zen Hei", monospace';
      g.fillStyle = 'rgba(185, 228, 244, 0.78)';
      g.fillText(PANEL_SUBS[kind], 30, 98);

      g.save();
      g.translate(30, 118);
      const cw = W - 60, ch = H - 160;
      if (kind === 0) {
        const cx = cw / 2, cy = ch / 2, R = Math.min(cw, ch) / 2 - 12;
        g.strokeStyle = 'rgba(78, 240, 255, 0.16)';
        g.lineWidth = 10;
        g.beginPath(); g.arc(cx, cy, R, 0, Math.PI * 2); g.stroke();
        g.strokeStyle = accent;
        g.beginPath();
        g.arc(cx, cy, R, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * 0.82);
        g.stroke();
        g.fillStyle = '#d9f7ff';
        g.font = '600 52px sans-serif';
        g.textAlign = 'center';
        g.fillText('82%', cx, cy + 16);
        g.textAlign = 'left';
        for (let i = 0; i < 24; i++) {
          const a = i / 24 * Math.PI * 2;
          g.strokeStyle = 'rgba(120, 220, 240, 0.35)';
          g.lineWidth = 2;
          g.beginPath();
          g.moveTo(cx + Math.cos(a) * (R - 18), cy + Math.sin(a) * (R - 18));
          g.lineTo(cx + Math.cos(a) * (R - 12), cy + Math.sin(a) * (R - 12));
          g.stroke();
        }
      } else if (kind === 1) {
        g.strokeStyle = 'rgba(78, 240, 255, 0.16)';
        g.lineWidth = 1;
        for (let i = 0; i <= 6; i++) {
          g.beginPath(); g.moveTo(0, i * ch / 6); g.lineTo(cw, i * ch / 6); g.stroke();
        }
        g.strokeStyle = accent;
        g.lineWidth = 2.5;
        g.beginPath();
        for (let x = 0; x <= cw; x += 4) {
          const y = ch / 2 + Math.sin(x * 0.045) * Math.sin(x * 0.012 + 1.2) * ch * 0.36;
          if (x === 0) g.moveTo(x, y); else g.lineTo(x, y);
        }
        g.stroke();
      } else if (kind === 2) {
        for (let i = 0; i < 18; i++) {
          const v = 0.25 + 0.7 * Math.abs(Math.sin(i * 1.7) + Math.sin(i * 0.6)) / 2;
          const bh = ch * v;
          g.fillStyle = i % 3 === 0 ? accent : 'rgba(78, 240, 255, 0.4)';
          g.fillRect(i * (cw / 18) + 3, ch - bh, cw / 18 - 6, bh);
        }
      } else {
        const pts = [[0.1, 0.7], [0.32, 0.3], [0.55, 0.6],
                     [0.78, 0.25], [0.9, 0.75], [0.45, 0.9]];
        g.strokeStyle = 'rgba(120, 225, 245, 0.35)';
        g.lineWidth = 1.5;
        for (const [a, b] of [[0, 1], [1, 2], [2, 3], [2, 4], [2, 5], [0, 5], [1, 5]]) {
          g.beginPath();
          g.moveTo(pts[a][0] * cw, pts[a][1] * ch);
          g.lineTo(pts[b][0] * cw, pts[b][1] * ch);
          g.stroke();
        }
        for (const [x, y] of pts) {
          g.fillStyle = accent;
          g.beginPath(); g.arc(x * cw, y * ch, 5, 0, Math.PI * 2); g.fill();
        }
      }
      g.restore();
      g.strokeStyle = 'rgba(110, 210, 235, 0.25)';
      g.lineWidth = 1;
      for (let i = 0; i < 10; i++) {
        const x = 30 + i * (W - 60) / 9;
        g.beginPath(); g.moveTo(x, H - 34); g.lineTo(x, H - 24); g.stroke();
      }
    });
  }

  // -- 场景装配 --------------------------------------------------------------
  const holo = new THREE.Group();
  scene.add(holo);

  // 地面全息网格与光圈
  const grid = new THREE.GridHelper(7, 14, 0x0e3944, 0x0a2530);
  grid.material.transparent = true;
  grid.material.opacity = 0.32;
  grid.position.y = 0.002;
  holo.add(grid);
  for (const radius of [2.05, 2.65, 3.25]) {
    const ring = new THREE.Mesh(
      new THREE.RingGeometry(radius, radius + 0.02, 128),
      new THREE.MeshBasicMaterial({
        color: 0x2fb7d6, transparent: true,
        opacity: radius > 3 ? 0.12 : 0.26,
        side: THREE.DoubleSide, blending: THREE.AdditiveBlending,
        depthWrite: false,
      }));
    ring.rotation.x = -Math.PI / 2;
    holo.add(ring);
  }

  // 方舟能量核心
  const core = new THREE.Group();
  core.position.y = 1.55;
  holo.add(core);

  // 反应堆线圈：核心赤道一圈小匣，提升机械感
  const coils = new THREE.Group();
  for (let i = 0; i < 16; i++) {
    const a = i / 16 * Math.PI * 2;
    const coil = new THREE.Mesh(
      new THREE.BoxGeometry(0.075, 0.075, 0.16),
      new THREE.MeshStandardMaterial({
        color: i % 4 === 0 ? 0xffb36a : 0x9fe9ff,
        emissive: i % 4 === 0 ? 0x8a4b12 : 0x1a5a70,
        emissiveIntensity: 0.8, roughness: 0.4, metalness: 0.7,
      }));
    coil.position.set(Math.cos(a) * 0.9, 0, Math.sin(a) * 0.9);
    coil.lookAt(0, 0, 0);
    coils.add(coil);
  }
  coils.rotation.x = 0.32;
  core.add(coils);

  const orb = new THREE.Mesh(
    new THREE.IcosahedronGeometry(0.34, 1),
    new THREE.MeshStandardMaterial({
      color: 0x1de5ff, emissive: 0x1de5ff, emissiveIntensity: 2.2,
      roughness: 0.25, metalness: 0.6,
    }));
  core.add(orb);

  const shell = new THREE.Mesh(
    new THREE.SphereGeometry(0.72, 28, 20),
    new THREE.MeshBasicMaterial({
      color: 0x54d8ff, wireframe: true, transparent: true, opacity: 0.22,
    }));
  core.add(shell);

  const halo = new THREE.Sprite(new THREE.SpriteMaterial({
    map: glowTexture('rgba(120,225,255,0.8)', 'rgba(30,140,220,0.25)'),
    blending: THREE.AdditiveBlending, transparent: true,
    depthWrite: false, opacity: 0.62,
  }));
  halo.scale.set(2.9, 2.9, 1);
  core.add(halo);

  const rings = [];
  [[1.0, 0x4ef0ff, 0.55, 0.9],
   [1.18, 0xffb066, 0.4, -0.6],
   [1.38, 0x8f7bff, 0.3, 0.35]].forEach((spec, i) => {
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(spec[0], 0.012, 8, 160),
      new THREE.MeshBasicMaterial({
        color: spec[1], transparent: true, opacity: spec[2],
        blending: THREE.AdditiveBlending, depthWrite: false,
      }));
    ring.rotation.x = Math.PI / 2 + (i - 1) * 0.5;
    ring.rotation.y = i * 0.7;
    ring.userData.speed = spec[3];
    core.add(ring);
    rings.push(ring);
  });

  const nodes = [];
  for (let i = 0; i < 3; i++) {
    const node = new THREE.Mesh(
      new THREE.SphereGeometry(0.045, 12, 10),
      new THREE.MeshBasicMaterial({ color: i === 1 ? 0xffc07a : 0x9ff4ff }));
    core.add(node);
    nodes.push(node);
  }

  // 全息底座（线框锥台）
  const pedestal = new THREE.Mesh(
    new THREE.CylinderGeometry(0.9, 1.15, 0.18, 48, 1, true),
    new THREE.MeshBasicMaterial({
      color: 0x3fc8e6, wireframe: true, transparent: true, opacity: 0.18,
    }));
  pedestal.position.y = 0.55;
  holo.add(pedestal);

  // 投影光锥：底座到核心的全息辉光
  const coneTexture = makeCanvas(64, 128, (g) => {
    const grad = g.createLinearGradient(0, 0, 0, 128);
    grad.addColorStop(0, 'rgba(120, 235, 255, 0)');
    grad.addColorStop(1, 'rgba(120, 235, 255, 0.5)');
    g.fillStyle = grad;
    g.fillRect(0, 0, 64, 128);
  });
  const cone = new THREE.Mesh(
    new THREE.CylinderGeometry(0.12, 1.05, 1.55, 40, 1, true),
    new THREE.MeshBasicMaterial({
      map: coneTexture, transparent: true, opacity: 0.16,
      blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
      depthWrite: false,
    }));
  cone.position.y = 0.95;
  holo.add(cone);

  // 地面辐条
  const spokePoints = [];
  for (let i = 0; i < 24; i++) {
    const a = i / 24 * Math.PI * 2;
    spokePoints.push(Math.cos(a) * 0.5, 0.004, Math.sin(a) * 0.5,
                     Math.cos(a) * 3.3, 0.004, Math.sin(a) * 3.3);
  }
  const spokeGeometry = new THREE.BufferGeometry();
  spokeGeometry.setAttribute('position',
    new THREE.Float32BufferAttribute(spokePoints, 3));
  holo.add(new THREE.LineSegments(spokeGeometry,
    new THREE.LineBasicMaterial({
      color: 0x1d6f86, transparent: true, opacity: 0.25,
    })));

  // 环绕的全息面板
  const panelGroup = new THREE.Group();
  holo.add(panelGroup);
  const panelOffsets = [-1.15, -0.38, 0.38, 1.15];
  panelOffsets.forEach((angle, i) => {
    // 前后各一面，避免转到背面时文字镜像
    const geometry = new THREE.PlaneGeometry(2.1, 1.4);
    const texture = panelTexture(i);
    const face = () => new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({
      map: texture, transparent: true, opacity: 0.95,
      side: THREE.FrontSide, depthWrite: false,
    }));
    const panel = new THREE.Group();
    panel.add(face());
    const back = face();
    back.rotation.y = Math.PI;
    panel.add(back);
    panel.position.set(Math.sin(angle) * 3.1, 1.45 + (i % 2 ? 0.32 : 0),
                       -Math.cos(angle) * 3.1 + 0.5);
    panel.lookAt(0, 1.55, 0);
    panel.userData.baseY = panel.position.y;
    panel.userData.phase = i * 1.7;
    panelGroup.add(panel);
  });

  // 漂浮粒子
  const count = 700;
  const positions = new Float32Array(count * 3);
  for (let i = 0; i < count; i++) {
    const angle = rand() * Math.PI * 2;
    const radius = 1.1 + rand() * 2.3;
    positions[i * 3] = Math.cos(angle) * radius;
    positions[i * 3 + 1] = 0.15 + rand() * 2.9;
    positions[i * 3 + 2] = Math.sin(angle) * radius;
  }
  const particleGeometry = new THREE.BufferGeometry();
  particleGeometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  const particles = new THREE.Points(particleGeometry, new THREE.PointsMaterial({
    color: 0x6fe6ff, size: 0.022, transparent: true, opacity: 0.8,
    blending: THREE.AdditiveBlending, depthWrite: false, sizeAttenuation: true,
  }));
  holo.add(particles);

  // 周期扫描光带
  const sweepTexture = makeCanvas(256, 16, (g) => {
    const grad = g.createLinearGradient(0, 0, 0, 16);
    grad.addColorStop(0, 'rgba(90, 220, 255, 0)');
    grad.addColorStop(0.5, 'rgba(130, 240, 255, 0.55)');
    grad.addColorStop(1, 'rgba(90, 220, 255, 0)');
    g.fillStyle = grad;
    g.fillRect(0, 0, 256, 16);
  });
  const sweep = new THREE.Mesh(
    new THREE.PlaneGeometry(4.4, 0.05),
    new THREE.MeshBasicMaterial({
      map: sweepTexture, transparent: true, opacity: 0.5,
      blending: THREE.AdditiveBlending, depthWrite: false,
      side: THREE.DoubleSide,
    }));
  sweep.position.set(0, 1.2, -0.3);
  holo.add(sweep);

  // -- 交互与渲染循环 --------------------------------------------------------
  let yaw = 0.62, pitch = 0.14, dragX = null, dragY = null, hudDirty = true;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function updateHud() {
    let text = result.engine + '\\n首帧 ' + result.first_frame_ms + ' ms';
    if (!capture && result.fps !== null) text += ' · ' + result.fps + ' fps';
    text += ' · 指针事件 ' + result.pointer_events + '（拖动旋转）';
    hud.textContent = text;
  }

  const down = (e) => {
    dragX = e.clientX; dragY = e.clientY;
    result.pointer_events += 1; hudDirty = true;
    e.preventDefault();
  };
  const move = (e) => {
    if (dragX === null) return;
    yaw += (e.clientX - dragX) * 0.005;
    pitch = clamp(pitch + (e.clientY - dragY) * 0.004, -0.9, 0.9);
    dragX = e.clientX; dragY = e.clientY;
    result.pointer_events += 1; hudDirty = true;
    e.preventDefault();
  };
  const up = () => { dragX = null; dragY = null; };
  const el = renderer.domElement;
  el.addEventListener('pointerdown', down);
  el.addEventListener('pointermove', move);
  el.addEventListener('pointerup', up);
  el.addEventListener('pointercancel', up);

  function resize() {
    renderer.setSize(window.innerWidth, window.innerHeight);
    camera.aspect = window.innerWidth / Math.max(window.innerHeight, 1);
    camera.updateProjectionMatrix();
  }
  resize();
  window.addEventListener('resize', resize);

  const start = performance.now();
  let last = start, clock = 0, hudAt = 0;
  const frames = [];
  function frame(now) {
    const dt = capture ? 0 : Math.min((now - last) / 1000, 0.05);
    last = now;
    clock += dt;
    if (!capture) {
      yaw += 0.12 * dt;
      core.rotation.y = clock * 0.25;
      shell.rotation.y = -clock * 0.18;
      shell.rotation.x = clock * 0.07;
      rings.forEach((ring, i) => {
        ring.rotation.z = clock * ring.userData.speed * (i % 2 ? -1 : 1);
      });
      nodes.forEach((node, i) => {
        const a = clock * (0.8 + i * 0.25) + i * 2.1;
        const radius = 1.05 + i * 0.16;
        node.position.set(Math.cos(a) * radius, Math.sin(a * 1.4) * 0.25,
                          Math.sin(a) * radius);
      });
      particles.rotation.y = clock * 0.05;
      sweep.position.y = 0.15 + ((clock * 0.35) % 2.9);
      panelGroup.children.forEach((panel) => {
        panel.position.y = panel.userData.baseY
          + Math.sin(clock * 0.8 + panel.userData.phase) * 0.04;
      });
      const pulse = 1 + Math.sin(clock * 2.2) * 0.05;
      orb.scale.setScalar(pulse);
      halo.material.opacity = 0.72 + Math.sin(clock * 2.2) * 0.14;
    }
    holo.rotation.set(pitch, yaw, 0);
    renderer.render(scene, camera);

    const nowMs = performance.now();
    if (result.first_frame_ms === null) {
      result.first_frame_ms = Math.round(nowMs - start);
    }
    frames.push(nowMs);
    if (frames.length > 120) frames.shift();
    if (frames.length > 20) {
      result.fps = Math.round(1000 * (frames.length - 1)
                              / (frames[frames.length - 1] - frames[0]));
    }
    if (!capture && nowMs - hudAt > 250) { updateHud(); hudAt = nowMs; }
    if (capture && hudDirty) { updateHud(); hudDirty = false; }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
  console.log('THREE_SAMPLE_READY');
} catch (e) {
  result.error = String(e && e.message || e).slice(0, 300);
  hud.textContent = '样机失败：' + result.error;
  console.log('THREE_SAMPLE_ERROR:' + result.error);
}
</script>
</body>
</html>
"""
