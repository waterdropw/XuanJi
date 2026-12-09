# 显示组合架构：A2UI、3D 与视频渲染器（草案）

> 2026-12-06 草案，**尚未实现**。定义在 A2UI 作为 2D 组合模型的前提下，
> `Scene3D`、`VideoWall`、宿主组件与显示级合成之间的边界。
> 2026-12-07 更新：A2UI v1.0 已冻结发布，璇玑决策**采用 v1.0 为 2D 组合语言**；
> 裁决原则为授信/边界/契约冲突优先以 A2UI 为准、无法覆盖再自研，
> 逐项裁决见[§8](#8-a2ui-v10-采用决策与冲突裁决2026-12-07)。
> 相关：[枢参考架构 §3.4](shu-deployment-reference.md#34-生成式-web-展示链路下一步规划) ·
> [场景模板](scene-templates.md) · [页面实时数据链路](page-data-feed.md) ·
> [Generation Lab](generation-lab.md)

## 1. 结论

- **A2UI 是界面组合语言，不是唯一的执行引擎。**
- `Scene3D` 作为 A2UI catalog 里的**宿主组件**：只占一个矩形区域，内容由 3D renderer 渲染。
- `VideoWall`、硬件 overlay、多平面、画中画、全屏图层作为**平级的 display composition 层**，不塞进 A2UI 的 2D 布局。
- 单 renderer 全屏（纯 3D 或纯视频）可以不套外层 2D surface。
- 特权 renderer（视频 overlay/DRM plane）只由 display host 授权和分配资源，页面/A2UI 组件不能直接拉起。

判断规则：

> **参与 2D 排版 → A2UI 宿主组件；参与显示级合成 → display composition 层。**

## 2. 名词对齐（沿用 A2UI）

| 名称 | 含义 |
|---|---|
| Catalog / `catalogId` | 组件能力目录：能画哪些组件、props/事件/schema |
| Component | Surface 里的组件；2D 组件或宿主组件 |
| Props / Children | 组件参数与子组件引用（扁平邻接表） |
| DataModel | 每个 Surface 的状态，JSON Pointer 寻址 |
| Surface / `surfaceId` | 一个渲染器管理的实例（组件 + dataModel） |
| Renderer | 实现某个 catalog 的受信代码 |
| Action | 用户交互产生的语义事件 |
| **宿主组件** | 仍是一个 Component；其 renderer 只占区域、管生命周期，内容交给另一个 renderer/surface（类似 iframe/portal/SurfaceView） |

## 3. 三种模式

### 3.1 单 renderer 全屏

顶层 surface 直接属于 scene 或 video catalog，没有外层 2D：

```json
{
  "type": "surface.switch",
  "surface_id": "main",
  "view_rev": 7,
  "surface": {
    "surfaceId": "scene-main",
    "catalogId": "xuanji/scene/assembly-workbench@1",
    "components": [ ... ],
    "dataModel": { ... }
  }
}
```

适合纯 3D kiosk、纯视频墙。display host 仍负责 `view_rev`、输入和 action 路由，
但它不是 2D UI renderer。

### 3.2 A2UI 组合 + 宿主组件

3D 视口作为 A2UI 布局里的一个矩形：

```json
{
  "surfaceId": "main",
  "catalogId": "xuanji/display@1",
  "components": [
    {"id": "root", "component": "Row", "children": ["panel", "scene"]},
    {"id": "panel", "component": "Card", "props": {"title": "部件详情"}},
    {"id": "scene", "component": "Scene3D", "props": {
      "surfaceId": "scene-main",
      "catalogId": "xuanji/scene/assembly-workbench@1",
      "artifact": {"artifact_id": "page-a1b2", "version": 3},
      "mode": "composed"
    }}
  ],
  "dataModel": { ... }
}
```

`Scene3D` 的 props 只有挂载信息，不承载 parts/材质/相机。

### 3.3 Display composition

显示级合成只描述层、区域、z-order 和输入映射；A2UI 只是其中一层：

```json
{
  "compositionId": "surveillance@1",
  "layers": [
    {"id": "ui", "type": "a2ui", "surfaceId": "main", "z": 20},
    {"id": "scene", "type": "scene3d", "surfaceId": "scene-main", "z": 10},
    {"id": "video", "type": "videowall", "surfaceId": "video-main", "z": 0,
     "region": {"x": 0, "y": 0, "w": 1, "h": 1}}
  ],
  "planeBudget": {"overlay": 2, "gpuFallback": true}
}
```

composition 层**不做第二套 2D 布局引擎**，只管理 renderer 的区域/层/平面和
特权资源。

## 4. 为什么这样分

| 维度 | 放进 A2UI catalog（宿主组件） | 平级 display composition |
|---|---|---|
| 2D 排版 | ✅ 跟随 Row/Column/Card | 不适合 |
| 矩形内嵌 3D 视口 | ✅ 自然 | 过度设计 |
| z-order / plane / overlay | ❌ 2D 布局表达不了 | ✅ 原生 |
| 画中画 / 全屏切层 | ❌ 别扭 | ✅ 原生 |
| 特权 renderer 授权 | 有风险 | ✅ display host 统一管理 |
| Agent 生成 | ✅ 一棵组件树 | 多一层 schema |
| 隔离与替换 | ✅ 沙箱内嵌 | ✅ 按层独立 |
| 实现复杂度 | 中 | 中高，但边界清晰 |

- `Scene3D` 是矩形内嵌视口，放 A2UI 最自然。
- `VideoWall` 需要 DRM overlay plane、硬解 DMABuf、z-order 和输入坐标映射，
  这些不是 A2UI 的职责，必须由 display host 统一处理。

## 5. Agent 生成组合

**不要让 agent 自由生成多层 surface + 多 catalog + 跨 surface 接线。**

推荐两段式：

1. **Agent 选择组合预设**：`single-scene`、`scene-with-panel`、`video-wall`、
   `split-view`；只填槽位与数据。
2. **Agent 生成内容**：`scene_spec`、2D dataModel、feed/stream 引用。
3. **枢展开预设**：填 `surfaceId`、`catalogId`、renderer、artifact、plane 预算；
   做 catalog/schema/限额校验，必要时回传结构化错误让模型修复。

组合根与宿主组件的接线属于受信服务端，不交给模型自由发挥。

## 6. 安全与生命周期

- Catalog 白名单；宿主组件只接受枢解析的 catalog/renderer/制品/流引用，拒绝任意 URL/代码。
- 3D 页面仍放 sandbox iframe；视频/overlay 由 display host 的 allowlist 和
  plane manager 授权。
- 输入映射：overlay/视频平面不接收触摸，由 display host 把坐标映射到区域并产生 action。
- `view_rev` 统一原子性；切层/灭屏/重连时释放 renderer、surface、plane 和流。
- action 携带 `surfaceId`，由 display host 路由到枢/agent；高频交互留在 renderer 本地。
- 版本 pin：display catalog、scene catalog、renderer、backend、composition schema
  全部记录到 provenance。

## 7. 非目标

- 通用 3D DSL 或通用场景编辑器。
- 让 agent 直接写宿主组件接线或任意嵌套 surface。
- 让页面/A2UI 组件直接控制特权渲染器、DRM plane 或视频流地址。
- 在 composition 层重建通用 2D/3D 布局引擎。

## 8. A2UI v1.0 采用决策与冲突裁决（2026-12-07）

> 裁决原则（2026-12-07 拍板）：**授信、边界、契约与 A2UI v1.0 冲突时，优先
> 采用 A2UI 的语义；A2UI 确实无法覆盖的再自研。** 自研部分必须注明
> "A2UI 未覆盖"的依据，不引入与 A2UI 平行的第二套语义。

A2UI 已冻结 v1.0（迁至 a2ui-project 组织，Apache-2.0，含正式规范、JSON
Schema、Evolution Guide 与多家厂商 renderer/背书），原"生态快速演进、暂不
采用"的保留条件解除。逐项裁决：

| 冲突点 | A2UI v1.0 立场 | 璇玑原方案 | 裁决 |
|---|---|---|---|
| 2D 组合格式 | `updateComponents` 扁平邻接表 + catalog JSON Schema | 自研嵌套树 + 手写 prop 白名单 | **采用 A2UI**:2D 组合格式统一为 A2UI surface payload(见下方契约落点) |
| 授信锚点 | catalog 由宿主声明并预装,catalog 内即受信 | 白名单 + 每组件手写校验规则 | **采用 A2UI**:授信锚点统一为 catalog(预装、版本化、枢/壳共享);设备词汇 = catalog 内容 |
| 客户端动作 | `action {event, context}` 发回 agent 侧 | `op` → 枢 Action Broker 权限/确认/审计 | **采用 A2UI 消息形态，路由收口为枢**：event 必须在 catalog 中声明；涉及设备/业务的 event 由宿主映射到 Action Broker 允许列表，catalog 声明即权限表述载体（宿主侧元数据，非协议分叉） |
| 沙箱生成代码 | 官方频谱第 3 档：生成 HTML/JS 跑 `<iframe sandbox>`（MCP Apps 嵌入） | PageView sandbox + 单向 marker 中继 | **采用 A2UI 沙箱模型**：iframe 沙箱标志与 postMessage 校验对齐官方语义；PageView 即该档位的宿主实现 |
| 设备实时数据 | 未覆盖（页面数据 feed / 订阅生命周期无定义） | `page.data`/`page.subscribe` 宿主中继（[page-data-feed.md](page-data-feed.md)） | **保留自研**：A2UI/MCP Apps 均未覆盖设备数据 feed；落地时消息校验规则尽量复用 A2UI 沙箱桥语义 |
| 会话/编排语义 | 仅 `surfaceId`，无 session/`view_rev`/优先级/过期/灭屏 | Session/Surface + `view_rev` 防串场 | **无冲突，保留自研**：A2UI 是 surface 载荷格式；璇玑编排信封在外层包裹，不进入 A2UI 语义 |
| 首屏确定性 | 支持静态 payload（server-driven UI 模式） | 首屏只引用预装组件、不依赖远程 JS | **采用 A2UI**：首屏 = 静态 A2UI surface，catalog 预装在壳；catalog 缺失/能力未协商时回退确定性壳页 |
| 尺寸/深度上限 | 规范不定，宿主自定 | 64KiB/512 节点/深度 32 手写上限 | **保留为宿主约束**：写进设备能力声明与枢侧校验参数，不属协议语义 |

契约层落点：

- `AgentDecision` 的 UI 输出是可选 `surface` 字段(A2UI v1.0 内联
  payload:components + dataModel)——纯文本回答不产 UI
  树;仅 `message` 时由壳渲染确定性消息面板。
- surface 校验由共享 catalog 的 JSON Schema 承担;白名单拒绝、尺寸/深度上限、
  PageView 无子节点等安全属性平移到 catalog 校验语义,一个不丢。
- 现行 `surface.patch`/共享计数的 2D 侧更新统一到 A2UI `updateDataModel`
  （JSON Pointer 绑定），与[页面实时数据链路](page-data-feed.md)的 2D 数据
  路径合一。
- renderer 选型（**2026-12-08 更新：官方 SDK 路线已落地**）：`@a2ui/web_core
  0.17.0` + `@a2ui/lit 0.17.0` + basic catalog v1 预构建为无依赖单文件 ESM
  （529KB，`web_runtime/a2ui/renderer.esm.min.js`），同 `threejs-engine` 的
  vendored + sha256 锁定 + 版本化制品模式（lockfile sha256 / npm tarball SRI /
  上游 commit 三重 provenance 锚）；壳页手写 renderer 与状态管理退役。
- **官方 SDK 集成路线（2026-12-08 更新）**：端侧官方渲染器链路 P0–P3 已
  落地——P0 制品化（docker 内可复现构建 + provenance 三重锚 + 契约单测）、
  P1 壳→页 `page.a2ui` 下行（session/`view_rev` 校验 + 体积上限）、P2 页→枢
  `xuanji-page-action` 上行（action 名词法 + Action Broker 允许列表）、P3
  e2e `a2ui_sdk_case`（官方 eval fixture 经 SDK 直渲，schema 校验零错误、
  零降级；Book Now 触控剩 click 合成断点——QEMU mouse 注入不合成 click，
  真机触摸屏 touch 路径不受影响，待 QEMU 9.1+ virtio-multitouch 或 guest
  uinput 触摸注入）。枢侧引入官方 Python SDK（catalog 协商、skill 生成、
  模型输出编译为 wire-stable 消息）仍为演进方向。
- **2D+3D 同链路（2026-12-07 补充）**：`Scene3D` 注册为 A2UI catalog 自定义
  宿主组件，仿官方 `catalog-vegachart` 先例（catalog 组件渲染复杂 spec：
  载荷 = scene_spec / 受信模板制品引用，渲染 = 三维场景模板可信代码）。
  2D 与 3D 走同一 session/surface/`view_rev` 链路，多轮修改统一为 A2UI
  增量消息（2D `updateDataModel`、3D scene patch）；可向上游提案。
  **2026-12-08 落地**：`Scene3D` 进入设备 catalog（`ui.CATALOG` + 壳页
  预装，`xuanji/display@1`）——childless、`src` 仅接受本枢制品路由
  （`/artifacts/<id>/v<n>`，catalog pattern 承载 §6 特权校验，拒绝任意
  URL/模型生成代码）、`mode` 钉死 `composed`；壳页在 surface 链路将其
  渲染为沙箱 iframe（与 PageView 同机制，加载受信 scene_spec 模板制品），
  灭屏/切换复用页面可见性下行契约（`xuanji-page-visibility`）。
  **A2UI SDK 直渲页内的 Scene3D 已实施（2026-12-08）**：renderer bundle
  构建入口按上游自定义组件扩展面（仿 catalog-vegachart 先例）注册
  `Scene3D`（`spec()` 注解 zod schema + `A2uiLitElement` 子类
  `xuanji-scene3d`，元素内嵌沙箱 iframe，src 限本枢制品路由），经
  `basicCatalog.withEntries()` 派生 host catalog——catalogId/函数集不变，
  现有 `createSurface` 消息无需改动；不改官方包源码，catalog 指纹仍锚定
  上游 basic catalog 18 组件。嵌套链路（scene iframe → host 页 → 壳）：
  scene 页 marker 由元素以 host 页身份中继给壳（壳只认 pageFrame 来源），
  壳下发的 `xuanji-page-visibility` 由 host 页 CustomEvent 转入元素后
  转发给 scene iframe；e2e `a2ui_sdk` 场景步骤验收 marker 中继 + 拖动
  交互 + 像素变化。
  `VideoWall`/composition 层（§3.3）涉及 DRM overlay plane 与硬解
  DMABuf，QEMU 链路无法验收，待真机（M3）与 §9 开放问题（composition
  schema 最小字段）收敛后实施。
- 三档展示频谱保持：A2UI catalog 组合（本节）→ `scene_spec` 受信模板
  （[scene-templates.md](scene-templates.md)）→ 沙箱生成页（PageView）。
  `artifact_request` 与 `surface` 各管各的档位。

## 9. 开放问题

- composition schema 的最小字段与区域模型（归一化坐标/像素/约束）。
- 宿主组件 props 的最小集合；`preset` 展开规则。
- catalog event → Action Broker 权限作用域的宿主侧元数据格式。
- overlay plane 预算与 GPU 纹理退化的触发条件。
- 视频 feed 的授权、隐私与录制策略。
- Agent 组合预设集合与评测口径（成功率/修复轮数/token/延迟）。

## 10. 关联

- [枢参考架构 §3.4.2：生成配置、生成契约与页面制品生命周期](shu-deployment-reference.md#342-生成配置生成契约与页面制品的生命周期)
- [场景模板与 scene_spec](scene-templates.md)
- [页面实时数据链路（草案）](page-data-feed.md)
- [Generation Lab](generation-lab.md)
- [路线图](roadmap.md)
