// A2UI 官方渲染器 bundle 入口（P0）。
// @a2ui/web_core（消息处理/表达式求值/状态）+ @a2ui/lit（web components
// 渲染器）+ 官方 basic catalog v1（18 组件 + 函数）打包成单 ESM 文件，
// 在 PageView sandbox iframe 内执行。
// P1 将在 page-data 通道上接入 processMessages；P2 通过 actionHandler 上行。
//
// Scene3D 宿主组件（display-composition.md §3.2/§6）：官方 catalog 之上的
// 自定义组件注册，完全遵循上游扩展机制（仿官方 catalog-vegachart 先例与
// basic catalog 的 Video 组件形态）——schema 经 spec() 注解的 zod 定义、
// 元素继承 @a2ui/lit 的 A2uiLitElement、经 basicCatalog.copyWith() 派生
// 派生 catalog（id/protocolVersion/函数集不变，现有 createSurface 消息
// 引用的 basic catalogId 原样可用）。注册不修改官方包源码，bundle 升级
// = 改版本号重跑构建，Scene3D 实现随入口文件一起重新编译。
//
// 3D 场景数据组件（Slice C 协议统一路线，page-architecture-mechanisms.md
// §6）：SceneMeta3D/Part3D/Panel3D 三个惰性组件（render nothing，
// display:none）作为 catalog schema 校验载体——枢侧编译器把 scene_spec
// 编译成 wire 消息（结构走 updateComponents、状态走 updateDataModel），
// MessageProcessor 按 schema 严格校验后，页面 three.js 同步层从已接受的
// 批次投影（查受信绑定表 → 面板文本/材质），不依赖 Lit 内部机制。
import { MessageProcessor, spec } from '@a2ui/web_core';
import { DynamicStringSchema } from '@a2ui/web_core/v1_0';
import { registerUniversalElement } from '@a2ui/web_core/universal';
import { A2uiSurface, A2uiLitElement } from '@a2ui/lit';
import { basicCatalog, injectBasicCatalogStyles } from '@a2ui/web_core/catalogs/basic/v1';
import { html, css, nothing } from 'lit';
import { z } from 'zod';

/**
 * 创建渲染宿主：一个 MessageProcessor + 一个全屏 a2ui-surface。
 * 注入官方 basic catalog 默认样式（light/dark 色彩变体由 catalog 计算）。
 * onAction / onOutbound：P2 页→枢 action 上行出口（透传给壳中继）。
 */
export function createHost({ onAction, onOutbound, surfaceId = 'main' } = {}) {
  // 环境断言放在调用期而非模块求值期：求值期抛错只会让动态 import 静默
  // 失败（host 页 catch 无 marker 可上报），页面表现为白屏无 PAGE_READY。
  if (!customElements.get('a2ui-surface')) {
    throw new Error('a2ui-surface not registered');
  }
  injectBasicCatalogStyles();
  // host catalog（basic + Scene3D 宿主组件）替代裸 basicCatalog：
  // createSurface 引用的仍是 basic catalogId，语义向后兼容。
  const processor = new MessageProcessor([hostCatalog], onAction, {
    outboundListener: onOutbound,
  });
  const el = document.createElement('a2ui-surface');
  el.setAttribute('title', 'a2ui-official-renderer');
  document.body.appendChild(el);

  function bindMainSurface() {
    const surfaces = processor.model && processor.model.surfaces;
    let main = null;
    if (surfaces) {
      main = typeof surfaces.get === 'function' ? surfaces.get(surfaceId) : surfaces[surfaceId];
    }
    if (main) el.surface = main;
  }

  return {
    processMessages(messages) {
      processor.processMessages(messages);
      bindMainSurface();
    },
    processMessagesWithErrors(messages) {
      const errors = processor.processMessagesWithErrors(messages);
      bindMainSurface();
      return errors;
    },
    dispose() {
      el.remove();
      processor.dispose?.();
    },
  };
}

// ---- Scene3D 宿主组件（枢 catalog `xuanji/display@1` 的 SDK 直渲页镜像）----
//
// 安全边界与壳页实现（shell index.html Scene3D）一致：矩形视口内嵌沙箱
// iframe（sandbox 无 allow-same-origin），src 只能是枢制品路由
// `http(s)://<host>/artifacts/<id>/v<n>`（枢侧 ui.CATALOG pattern 已校验，
// 元素侧再验一次——页面内执行层不信任上游载荷），指向受信 scene_spec
// 模板制品，绝不加载任意 URL/模型生成代码。
//
// 嵌套通道（三层 iframe）：scene iframe → 本页（host 页）→ 壳。
// * 上行：scene 页的 `xuanji-page-marker` 由本元素以 host 页身份转发给壳
//   （壳只认 pageFrame.contentWindow 来源的 marker，故必须经本页转发）；
// * 下行：壳发给本页的 `xuanji-page-visibility`（灭屏停绘/亮屏恢复）由
//   host 页 CustomEvent 转入元素，元素再 postMessage 给 scene iframe。
const SCENE_SRC_RE = /^https?:\/\/[^/]+\/artifacts\/[A-Za-z0-9_-]{1,64}\/v[0-9]{1,6}$/;

class XuanjiScene3dElement extends A2uiLitElement {
  /** @nocollapse */
  static tagName = 'xuanji-scene3d';

  /** @nocollapse */
  static styles = css `
    :host {
      display: block;
      width: 100%;
      height: 100%;
      background: #000;
    }
    iframe {
      display: block;
      width: 100%;
      height: 100%;
      border: 0;
      background: #000;
    }
  `;

  render() {
    const props = this.controller && this.controller.props;
    const src = props && typeof props.src === 'string' ? props.src : '';
    if (!SCENE_SRC_RE.test(src)) {
      console.warn(`Scene3D src must be a hub artifact route (/artifacts/<id>/v<n>), got: ${String(src).slice(0, 80)}`);
      return nothing;
    }
    return html `
      <iframe src=${src}
        sandbox="allow-scripts allow-pointer-lock"
        title="xuanji-scene3d"></iframe>
    `;
  }

  connectedCallback() {
    super.connectedCallback();
    // scene 页上行 marker：核对来源后以本页身份转发给壳。
    this._onSceneMessage = (ev) => {
      const frame = this.renderRoot && this.renderRoot.querySelector('iframe');
      if (!frame || !frame.contentWindow || ev.source !== frame.contentWindow) return;
      const data = ev.data;
      if (!data || data.type !== 'xuanji-page-marker' || typeof data.marker !== 'string') return;
      try { window.parent.postMessage(data, '*'); } catch (e) { /* 上行失败不阻断渲染 */ }
    };
    addEventListener('message', this._onSceneMessage);
    // host 页下发的灭屏/亮屏（CustomEvent）转发给 scene 页。
    this._onSceneVisibility = (ev) => {
      const frame = this.renderRoot && this.renderRoot.querySelector('iframe');
      if (!frame || !frame.contentWindow) return;
      try {
        frame.contentWindow.postMessage(
          { type: 'xuanji-page-visibility', visible: !!(ev.detail && ev.detail.visible) }, '*');
      } catch (e) { /* 下行失败不影响页面 */ }
    };
    addEventListener('xuanji-scene-visibility', this._onSceneVisibility);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    removeEventListener('message', this._onSceneMessage);
    removeEventListener('xuanji-scene-visibility', this._onSceneVisibility);
  }
}

/** Scene3D 组件 API：src 为受信制品路由（支持 `${...}` 动态绑定），mode 钉死 composed。 */
export const Scene3dApi = {
  name: 'Scene3D',
  schema: spec(z
    .object({
      'src': DynamicStringSchema.describe('REF:#/$defs/DynamicString|The trusted hub artifact route (/artifacts/<id>/v<n>) of the scene template page to embed. Never an arbitrary URL or model-generated code.'),
      'mode': z
        .enum(['composed'])
        .describe("The only supported composition mode: the scene renders inside the A2UI surface composition.")
        .optional(),
    })
    .strict(), { mixins: [] }),
};

/** WebComponentImplementation（官方扩展面）：{name, schema, tagName, element}。 */
export const Scene3dImplementation = {
  ...Scene3dApi,
  tagName: XuanjiScene3dElement.tagName,
  element: XuanjiScene3dElement,
};

// ---- 3D 场景数据组件（Slice C 协议统一路线）-----------------------------
//
// schema 与 scene_spec 规范化形状一一镜像（validate_scene_spec 是枢纽侧
// 安全边界，这里只是消费层的内容校验）；绑定字符串保持 spec 原格式
// `<feed>.<field>`（feed 本身 `<ns>.<name>` 两段），页面同步层换算成
// dataModel 指针 `/feeds/<feed>/<field>` 后投影。
const BINDING_RE = /^[a-z0-9][a-z0-9-]{0,31}\.[a-z0-9][a-z0-9-]{0,31}\.[a-z0-9][a-z0-9-]{0,31}$/;
const Vec3 = z.array(z.number()).min(3).max(3);
const GEOMETRY_TYPES = ['box', 'cylinder', 'cone', 'sphere', 'icosahedron',
  'torus', 'tube'];

// 惰性元素基类：组件只承担 schema 校验与组件树占位，渲染为空。
class XuanjiInertElement extends A2uiLitElement {
  /** @nocollapse */
  static styles = css `:host { display: none; }`;
  render() { return nothing; }
}

class XuanjiSceneMetaElement extends XuanjiInertElement {
  /** @nocollapse */ static tagName = 'xuanji-scene-meta';
}
class XuanjiPart3dElement extends XuanjiInertElement {
  /** @nocollapse */ static tagName = 'xuanji-part3d';
}
class XuanjiPanel3dElement extends XuanjiInertElement {
  /** @nocollapse */ static tagName = 'xuanji-panel3d';
}

/** SceneMeta3D：标题/风格/初始选中/爆炸因子/时间线/装饰（每场景一条）。 */
export const SceneMeta3dApi = {
  name: 'SceneMeta3D',
  schema: spec(z
    .object({
      'title': z.string().max(80),
      'style': z.enum(['console', 'schematic']),
      'selected': z.string().max(32).optional(),
      'initiallyExploded': z.boolean().optional(),
      'explodeFactor': z.number().min(0).max(5).optional(),
      'timeline': z.array(z.object({
        'tag': z.string().max(12),
        'text': z.string().max(60),
      }).strict()).max(12).optional(),
      'decorations': z.object({
        'grid': z.boolean().optional(),
        'shell': z.object({
          'radius': z.number().min(0.1).max(20),
          'color': z.string().regex(/^#[0-9a-f]{6}$/).optional(),
          'opacity': z.number().min(0).max(1).optional(),
          'y': z.number().optional(),
        }).strict().optional(),
        'groundRings': z.array(z.object({
          'radius': z.number().min(0.1).max(50),
          'tube': z.number().min(0).max(2).optional(),
          'color': z.string().regex(/^#[0-9a-f]{6}$/).optional(),
          'opacity': z.number().min(0).max(1).optional(),
        }).strict()).max(8).optional(),
        'particles': z.object({
          'count': z.number().int().min(0).max(2000),
          'color': z.string().regex(/^#[0-9a-f]{6}$/).optional(),
        }).strict().optional(),
      }).strict().optional(),
    })
    .strict(), { mixins: [] }),
};

/**
 * Part3D：可拾取部件（几何/位姿/材质，静态结构，无绑定）。
 *
 * 注意：wire 组件条目的 `id` 字段被框架消费为组件树节点 ID，不进 props
 * 校验——部件标识用 partId（与 Panel3D.partId 同名约定），编译器从 spec
 * part.id 映射而来。
 */
export const Part3dApi = {
  name: 'Part3D',
  schema: spec(z
    .object({
      'partId': z.string().regex(/^[a-z0-9][a-z0-9-]{0,31}$/),
      'label': z.string().max(40),
      'geometry': z.object({
        'type': z.enum(GEOMETRY_TYPES),
        'width': z.number().optional(),
        'height': z.number().optional(),
        'depth': z.number().optional(),
        'radius': z.number().optional(),
        'radiusTop': z.number().optional(),
        'radiusBottom': z.number().optional(),
        'radialSegments': z.number().int().optional(),
        'widthSegments': z.number().int().optional(),
        'heightSegments': z.number().int().optional(),
        'tubularSegments': z.number().int().optional(),
        'tube': z.number().min(0.001).max(2).optional(),
        'detail': z.number().int().optional(),
        'segments': z.number().int().optional(),
        'points': z.array(Vec3).min(2).max(16).optional(),
      }).strict(),
      'position': Vec3,
      'rotation': Vec3.optional(),
      'color': z.string().regex(/^#[0-9a-f]{6}$/),
      'emissive': z.string().regex(/^#[0-9a-f]{6}$/).optional(),
      'emissiveIntensity': z.number().min(0).max(10).optional(),
      'metalness': z.number().min(0).max(1).optional(),
      'roughness': z.number().min(0).max(1).optional(),
      'opacity': z.number().min(0).max(1).optional(),
      'wireframe': z.boolean().optional(),
      'unlit': z.boolean().optional(),
      'additive': z.boolean().optional(),
      'fixed': z.boolean().optional(),
      'explode': Vec3.optional(),
      'labelOffset': z.union([z.number().min(0).max(5), Vec3]).optional(),
    })
    .strict(), { mixins: [] }),
};

/** Panel3D：部件面板（status/metrics 首帧回退值 + 可选数据绑定）。 */
export const Panel3dApi = {
  name: 'Panel3D',
  schema: spec(z
    .object({
      'partId': z.string().regex(/^[a-z0-9][a-z0-9-]{0,31}$/),
      'status': z.string().max(60),
      'statusSource': z.string().regex(BINDING_RE).optional(),
      'metrics': z.array(z.object({
        'label': z.string().max(20),
        'value': z.number().min(-1e9).max(1e9),
        'unit': z.string().max(10),
        'source': z.string().regex(BINDING_RE).optional(),
      }).strict()).max(6),
      'telemetrySeed': z.number().int().min(0).max(1e9).optional(),
    })
    .strict(), { mixins: [] }),
};

export const SceneMeta3dImplementation = {
  ...SceneMeta3dApi,
  tagName: XuanjiSceneMetaElement.tagName,
  element: XuanjiSceneMetaElement,
};
export const Part3dImplementation = {
  ...Part3dApi,
  tagName: XuanjiPart3dElement.tagName,
  element: XuanjiPart3dElement,
};
export const Panel3dImplementation = {
  ...Panel3dApi,
  tagName: XuanjiPanel3dElement.tagName,
  element: XuanjiPanel3dElement,
};

/**
 * host catalog：basic catalog v1 + Scene3D 宿主组件 + 3D 场景数据组件
 * （copyWith 追加语义：components 传入全量列表，故带原 basic 条目；
 * catalogId/函数集/主题不变，现有 `createSurface {catalogId: <basic>}`
 * 消息无需改动即可解析全部扩展组件）。
 *
 * 注意不能用 withEntries：它是替换语义且 functions 为必填——传单条
 * Scene3D 会丢掉全部 basic 组件，缺省 functions 则在 rebuild 内直接
 * TypeError（模块求值期抛出 → 动态 import 静默失败 → 页面无 PAGE_READY）。
 */
export const hostCatalog = basicCatalog.copyWith({
  components: [
    ...basicCatalog.components.values(),
    Scene3dImplementation,
    SceneMeta3dImplementation,
    Part3dImplementation,
    Panel3dImplementation,
  ],
});

// 注册自定义元素（官方扩展面 API，幂等：已注册同 tag 时跳过）。catalog
// 入册只让 MessageProcessor 能解析对应组件；customElements 注册才让
// a2ui-surface 真正渲染出该组件。
registerUniversalElement(Scene3dImplementation);
registerUniversalElement(SceneMeta3dImplementation);
registerUniversalElement(Part3dImplementation);
registerUniversalElement(Panel3dImplementation);

export { MessageProcessor, A2uiSurface, basicCatalog };

// 升级门禁所需的结构化版本信息（build 脚本经 info bundle 提取写 provenance）。
export const SDK_VERSIONS = { '@a2ui/web_core': '0.17.0', '@a2ui/lit': '0.17.0' };
export const PROTOCOL_VERSION_MIN = '1.0';
export const BASIC_COMPONENT_NAMES = [...basicCatalog.components.keys()];
