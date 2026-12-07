# 璇玑 UI 协议 v0.1（已退役）

> ⚠️ **本协议已退役**：壳页面的 legacy 分支与璇玑宸 mock（`e2e-m2.sh`/`chen-mock.py`）已删除，端侧只实现会话面协议 v1（[session-surface-protocol.md](session-surface-protocol.md)）。本文保留作历史设计与调研资料，规范性内容不再维护。

壳页面（常驻 SPA）与云端（璇玑宸/璇玑枢）之间的数据契约。本协议是平台最重要的接口资产：**端侧镜像低频更新，页面内容由云端高频下发**——协议演进必须向前兼容。

相关文档：[架构与实现方案](architecture.md) · [阶段路线图](roadmap.md) · [Session 与 Surface 协议演进设计](session-surface-protocol.md) · [UI 演进调研与 Agent 交互研判](#业界-ui-流式下发方案参考资料性)

> 文档分层：本文件的「设计原则 / 传输 / 状态模型 / 消息定义 / 实时性验收 / Mock 实现 / 演进方向」为**规范性内容**；「业界 UI 流式下发方案参考」与「Agent 交互方向与未来演化研判」两章为**资料性调研**——不构成承诺，可独立于协议本体更新节奏（后续可拆分为独立调研文档）。

## 设计原则

1. **服务器是单一真源**：端侧只是平台状态的投影。任何冲突以服务器 `push` 为准。
2. **乐观 UI**：端侧交互立即本地渲染（<1 帧），异步回传，服务端确认后才算落库；超时回滚到服务器真源。
3. **增量优先**：状态变更只广播 patch，端侧只更新受影响的 DOM 节点。
4. **连接可降级**：WebSocket 断开时壳页面照常渲染（本地兜底态），恢复后自动重连并重同步。UI 可用性不依赖云端在线。⚠️ 此条为 v0.1 特例：壳页面持有的 `state` 投影属预装系统壳遗留行为，演进版（Session/Surface 模型）收紧为“枢不可达只显示预装系统状态页”，见 session-surface-protocol.md §6。
5. **只增不改**：消息字段只新增不修改语义；`welcome.ver` 携带协议版本，端侧不认识的 `type` 忽略。

## 传输

- WebSocket，路径 `/ws`，文本帧，UTF-8 JSON。所有消息必含 `"type"` 字段。
- 服务端可主动推送；客户端可随时发送。请求-响应通过 `id`/`seq` 关联（发起方生成）。
- 心跳：应用层 `ping`/`pong`（5s 周期，兼作下行 RTT 测量）；传输层 RFC 6455 control frame 由库处理。
- **RTT 测量时钟域规范**：延迟测量必须在**同一时钟域内由发起方完成**（端侧 `ping`→`pong` 用本地钟测往返）；`t` 字段跨端仅用于回显关联与排序，**不得用“对端时间戳 − 本地时钟”计算跨钟 RTT**——端云时钟未同步（NTP 前）偏差可达数百 ms（QEMU 实测 guest 比宿主慢 ~410ms）。
- 断线重连：客户端指数退避（1s 起、×2、封顶 10s）；重连后服务端推送 `welcome` 全量重同步。

## 状态模型

平台状态是一棵 JSON 树，当前版本：

```json
{
  "qizheng": {
    "sun": true, "moon": true,
    "mars": true, "mercury": false, "jupiter": true,
    "venus": false, "saturn": true
  }
}
```

`qizheng` 为端侧渲染的七个星位（日、月 + 五星），`true` = 亮。

## 消息定义

### 服务端 → 端侧

| type | 说明 | 载荷 |
|---|---|---|
| `welcome` | 建连即推（单播给新连接者）；响应 `hello`/`resync` | `{ver, state, ts}` 全量状态快照 |
| `ack` | 对端侧 `op` 的确认（广播给所有端） | `{id, ok, t(回显), svr}` |
| `push` | 状态变更广播（增量 patch + 全量兜底） | `{patch, state, ts}` |
| `pong` | 响应 `ping`（单播回发起方，回显 `id`/`t`） | `{id, t(回显)}` |
| `cmd` | 云端指令下发（如主题切换） | `{seq, kind, value, t}` |

### 端侧 → 服务端

| type | 说明 | 载荷 |
|---|---|---|
| `hello` | 设备注册/重同步请求 | `{device, viewport, ua}` |
| `op` | 乐观操作回传（已先行本地渲染） | `{id, kind, key, value, t}` |
| `ping` | 下行 RTT 探测 | `{id, t}` |
| `cmd-ack` | 端侧对 `cmd` 的回执 | `{seq, t(回显)}` |

### 闭环时序

```
云端                    端侧
 │ ── welcome(state) ──▶ │  建连/重同步：全量投影
 │ ◀── op(id,t) ──────── │  点击星位：本地已立即翻转（乐观）
 │ ── ack(id,ok,t) ────▶ │  确认：撤除 pending 态
 │ ── push(patch) ─────▶ │  最终态投影（含其他端变更）
 │
 │ ── cmd(seq,kind,t) ─▶ │  云端主动下发
 │ ◀── cmd-ack(seq,t) ── │  端侧回执（下发→回执 = 指令延迟）
```

## 实时性验收（模拟器验证逻辑与数量级，数字以 M3 真机实测为准）

| 指标 | 验收线 | 测量方式 | M2 实测 |
|---|---|---|---|
| 交互反馈 | < 50ms | 端侧 tap → 乐观 DOM 提交（`performance.now`，rAF 边界） | 壳页面状态栏"交互 Xms" |
| 指令下发 | < 200ms | `cmd.t` → `cmd-ack` 回执（mock 日志"下发→确认 Xms"） | `make mock` / e2e 日志 |
| 下行 RTT | < 200ms | `ping.t` → `pong`（5s 周期） | 壳页面状态栏"下行 Xms" |

## Mock 实现

`scripts/chen-mock.py`（Python 标准库零依赖，RFC 6455 基本帧）：
`make mock` 启动，宿主机 `0.0.0.0:8080`；QEMU guest 经 slirp 网关 `10.0.2.2` 直连。
`/health` 返回在线设备数与当前状态，供脚本探活。端到端验收：`./scripts/docker-build.sh ./scripts/e2e-m2.sh`。

## 演进方向（M4）

- 设备身份与会话（fleet 管理前提，见架构文档安全基线）
- 璇玑枢边缘广播：多端同状态（多屏一态），`push` 天然支持——mock 已按广播实现
- UI 描述下发的版本化（壳页面降级兜底与云端版本的兼容窗口）

## 业界 UI 流式下发方案参考（资料性）

> 本节用于协议演进调研，不属于璇玑 UI 协议 v0.1 的实现承诺。当前已落地链路仍是“本地常驻 SPA + WebSocket JSON 状态/指令流”；外部方案的成熟度与能力描述以 2026-12-02 检索到的官方资料为准，后续采用前需重新核对版本。

### 成熟的服务端 UI 流

| 方案 | 下发模型 | 对璇玑的参考价值与边界 |
|---|---|---|
| Phoenix LiveView | 首次 HTTP 返回 HTML，之后通过 WebSocket 发送模板 diff，客户端局部更新 DOM | 架构上最接近“壳页面 + 长连 + UI 增量”；可借鉴 diff tracking 和连接生命周期。服务端保存每连接 UI 状态，不能直接替代璇玑的状态广播模型 |
| Blazor Server | 服务端维护组件 Circuit，通过 SignalR 发送 UI diff，浏览器应用更新 | 与 LiveView 类似，适合参考 UI diff 与断线 Circuit 恢复；服务端需要 .NET，并承担每设备 Circuit 状态 |
| Turbo Streams | 通过 WebSocket、SSE 或 HTTP 下发 `append`、`prepend`、`replace`、`update`、`remove` 等 HTML 片段操作 | 接入简单，可作为 HTML fragment 流参考；版本兼容、内容清洗、离线恢复和细粒度状态管理需自行补齐 |
| React Server Components（RSC） | 服务端组件渲染为序列化 UI 描述并流式发送，客户端 React 完成渲染，可再次渲染更新 | 属于组件树流，不是 WebSocket DOM patch；与 React/Flight 和框架生态耦合，不宜直接作为璇玑轻端通用协议 |
| Streaming SSR / Suspense | HTTP 持续输出 HTML，数据完成后逐步替换占位区域 | 主要优化首屏和导航加载，不负责长期双向状态同步，可与 WebSocket 状态流组合 |

LiveView 与 Blazor Server 证明了服务端 UI diff 长连下发的生产可行性，但其“每设备 UI 会话驻留服务端”的代价，需要与璇玑当前的端侧渲染、服务端单一状态真源模型分开评估。

### 声明式 UI 与远程组件

| 方案 | 核心机制 | 对璇玑的参考价值与边界 |
|---|---|---|
| Microsoft Adaptive Cards | UI 以 JSON 描述，宿主应用使用原生组件和 Host Config 渲染 | 组件白名单、Schema、Host Config 和动作模型成熟；通常整卡下发，本身不是持续流协议 |
| Shopify Remote UI / Remote DOM | 扩展代码在 Worker、iframe 等隔离环境运行，DOM 变化经连接同步给宿主 Receiver | 适合参考端侧 Remote Renderer/Receiver、组件映射和沙箱边界；本身不是完整的云端网络协议 |
| Flutter Remote Flutter Widgets（RFW） | 运行时接收数据格式的 Widget 树，由本地 Flutter Widget 渲染 | 是原生端 SDUI 的直接参考，但不适用于 WPE；官方仍标为实验性，API 和描述格式可能变化 |

共同原则是：**云端决定展示什么，端侧决定允许使用哪些组件以及如何渲染。** 这比直接执行云端下发的任意 JavaScript 更适合资源受限、需要长期维护的终端。

### Agent 与生成式 UI 的新兴协议

#### A2UI

Google A2UI 使用可流式传输的 JSONL 描述 UI，客户端逐条接收消息并渐进渲染，通过受信任的客户端组件 Catalog 生成界面，而不是执行模型生成的任意 HTML/JS。

与璇玑的概念映射：

```text
A2UI JSONL 消息      → ui.snapshot / ui.patch
Surface              → 端侧一个页面或 UI 区域
组件 Catalog         → 璇玑白名单组件注册表
Data Model 更新      → 现有 welcome / push 状态流
客户端原生 Renderer  → WPE 壳页面中的组件渲染器
```

A2UI 是当前与璇玑“声明式 UI 流式下发”设想最接近的公开协议参考，但生态仍在快速演进，采用前必须冻结并核验具体规范版本。

> 2026-12-07 更新：A2UI v1.0 已冻结发布（迁至 a2ui-project 组织，Apache-2.0，含正式规范、JSON Schema、Evolution Guide 与多家厂商 renderer/背书），上述“生态快速演进”的保留条件解除。璇玑决策采用 v1.0 为 2D 组合语言，裁决原则为授信/边界/契约冲突优先以 A2UI 为准、无法覆盖再自研，逐项裁决见[显示组合架构 §8](display-composition.md)。

#### AG-UI

AG-UI 定义 Agent 运行、文本消息、工具调用、状态和活动等事件流，包含 `STATE_SNAPSHOT`、基于 JSON Patch 的 `STATE_DELTA` 等机制。

**AG-UI 不是 UI 组件树 Schema。** 它适合参考 Agent 与前端之间的运行生命周期、事件模型、快照 + 差量和断线恢复，再携带 A2UI 或自定义 UI 描述。

#### MCP-UI / MCP Apps

MCP-UI 通过 `UIResource` 将 HTML 等 UI 资源交给宿主，在沙箱 iframe 中渲染，并通过 JSON-RPC 与宿主双向通信。MCP Apps 标准化工作延续了这一模式。

它适合 Agent 工具返回交互面板和隔离第三方 UI，不是细粒度 UI 差分流。对璇玑的价值主要在 UI 资源标识、工具与 UI 关联、iframe 沙箱和宿主消息桥接。

#### Vercel AI SDK RSC / `streamUI`

`streamUI` 曾通过 RSC 流式返回 React 组件，是生成式 UI 的代表性实验。官方示例仓库已注明 AI SDK RSC 开发暂停，新生产应用应优先评估 AI SDK UI、工具结果和客户端组件渲染路线。因此本方案仅作历史与架构参考，不作为璇玑新协议的默认基础。

### 对璇玑协议演进的借鉴顺序

1. **A2UI**：流式 JSONL、渐进 UI 和组件 Catalog，协议形态最接近。
2. **Phoenix LiveView**：模板 diff、WebSocket 生命周期和断线重连，成熟工程经验最多。
3. **Adaptive Cards**：白名单 Schema、宿主渲染和版本兼容边界。
4. **Shopify Remote DOM**：端侧 Receiver、组件隔离和远程 DOM 操作模型。
5. **AG-UI**：仅在接入 Agent 时补充研究其运行时事件协议。
6. **MCP Apps**：仅在需要兼容 Agent 工具生态时研究其 UI 资源与沙箱模型。

RDP、Citrix、Amazon DCV、WebRTC 云渲染等属于像素流，不属于本节讨论的 UI 结构流，不纳入协议演进主线。

## Agent 交互方向与未来演化研判（资料性）

> 本节汇总 Agent 交互的协议分层、璇玑的适配方向和未来可能演化。除当前已有 `op/ack/push` 等实现外，其余均为架构建议或趋势推演，不构成璇玑 UI 协议 v0.1、产品路线图或交付承诺。

### Agent 交互的五个协议平面

Agent 交互不只是 UI 流式下发，而是人、Agent 和设备共享状态并安全完成动作。需要区分：

| 平面 | 解决的问题 | 代表方案 |
|---|---|---|
| 会话与运行事件 | Agent 开始、流式文本、工具调用、公开进度、错误、完成、中断与恢复 | AG-UI、模型厂商流式响应协议 |
| 声明式 UI | 动态生成页面、卡片、表单和控制面板 | A2UI、Open-JSON-UI、RSC/Generative UI |
| 工具与动作 | 工具发现、执行请求、用户确认、结果返回 | MCP、Function/Tool Calling |
| 共享状态 | 用户操作、Agent 操作和其他设备如何看到同一份状态 | AG-UI Snapshot/Delta、LiveView、CRDT、璇玑 `welcome/push` |
| 嵌入式工具 UI | 第三方工具如何提供带交互的独立面板 | MCP Apps/MCP-UI、OpenAI Apps SDK |

A2A 解决 Agent 之间的协作，不是端侧 UI 协议，不应与 AG-UI/A2UI 混用。

### 从 Generative UI 到 Agentic UI

| 层级 | 交互形态 | 能力边界 |
|---|---|---|
| L1：流式问答 | 用户输入后逐 token 返回文本 | 成熟简单，但界面仍主要是聊天框 |
| L2：工具结果组件化 | Agent 调用工具，前端以预定义卡片、表格或表单渲染结构化结果 | 当前较稳妥的生产路线：组件预先存在，Agent 选择组件并填充数据 |
| L3：声明式 UI 流 | Agent 下发 UI Schema、Surface 或 Component Patch，客户端白名单渐进渲染 | A2UI 主要覆盖此层；Agent 可改变布局，但不能直接执行任意代码 |
| L4：持续共享工作区 | 用户和 Agent 同时操作持久界面，支持确认、修改、撤销、中断恢复和跨设备同步 | 需要组合运行事件、UI 描述、工具协议和共享状态，不是单靠 UI 流能够实现 |

长期方向不是简单增加一个聊天框，而是让 Agent 成为多屏控制系统的另一个操作者。聊天会保留为命令入口、解释通道和异常兜底，复杂任务则更多沉淀为持续工作区。

### 璇玑的关键收敛点：统一 Action/State

现有 `op → ack → push` 模型可同时承接直接操控和 Agent 操控：

```text
路径 A：用户直接操作
用户操作控件 → op → 璇玑枢执行/确认 → push 新状态

路径 B：Agent 间接操作
用户语言/文字请求 → Agent 生成工具调用 → 权限检查/必要确认
→ 璇玑枢执行同一个业务动作 → push 新状态
```

两条路径必须汇入同一个动作和状态系统。直接操控与 Agent 操控只是不同入口，不应形成两套设备状态、权限规则或执行结果。

### 推荐的端边云职责

```text
璇玑宸
  复杂推理、任务规划、模型路由、UI/工具版本发布
        │ Agent 事件、工具调用、声明式 UI
        ▼
璇玑枢
  Agent 会话、工具执行、权限策略、状态真源
  离线兜底、动作审计、UI 资源缓存、多屏广播
        │ ui.patch / state.push / action.request
        ▼
璇玑OS
  白名单组件渲染、触控/语音输入、用户确认
  本地直接操作、断网可用、动作回执
```

边界纪律：

- Agent 不直接访问硬件，所有动作经过璇玑枢的 Action Broker。
- 端侧不执行模型生成的任意 HTML/JavaScript。
- 不可逆或高风险动作必须经过确定性权限规则和必要的人工确认。
- Agent 离线时，原有本地控制 UI 仍然可用。
- 多屏共享任务、设备和动作状态，但不必共享同一份 DOM。

### 协议平面的演进建议

| 协议平面 | 候选消息族 | 说明 |
|---|---|---|
| Agent Run | `agent.run.*` | 运行开始、公开进度、完成、失败和中断；不传输隐式推理过程 |
| UI 描述 | `ui.snapshot`、`ui.patch` | A2UI 风格的 Surface、组件树和版本化增量 |
| 动作 | `action.request`、`action.approve`、`action.result` | 工具调用、权限确认、幂等执行和审计 |
| 共享状态 | 复用 `welcome`、`push`、`op` | 用户、Agent 和其他屏幕统一收敛到状态真源 |

贯穿各平面的关联字段包括：

```text
session_id / run_id / device_id
schema_ver / ui_rev / base_rev
seq / action_id / idempotency_key
```

这些消息族是演进建议，不是当前 v0.1 已实现的消息定义。

### 未来演化研判

核心判断：**未来更可能形成“稳定系统壳 + 可信组件目录 + 按需生成的任务界面 + 统一动作协议”，而不是所有 UI 都由大模型实时生成。** 以下时间窗口和判断均为概率性推演。

| 时间窗口 | 可能演化 | 置信度与说明 |
|---|---|---|
| 2026–2027 | 聊天入口 + 工具卡片 + 少量动态面板普及；结构化结果、人工确认、权限检查和协议适配器成为重点 | 较高。主要瓶颈从“生成 UI”转向组件受控、动作可靠、状态一致和错误恢复 |
| 2028–2029 | 持续任务工作区增多；Agent 维护任务进度，用户可直接修改和撤销；多屏显示同一任务的不同视图 | 中等。依赖会话恢复、共享状态、动作审计和跨设备身份能力 |
| 2030 及以后 | App 边界可能弱化，任务级临时界面和跨 Agent 工作区增多 | 较低。受成本、安全、用户习惯和生态割据影响，也可能长期停留在固定工作区 + 工具卡片 |

### 可能的结构性变化

1. **从 token 流到语义事务**：复杂交互的最小单位逐步变为语义事件、UI 操作、状态增量、动作请求和执行结果。
2. **从自由生成到受约束编译**：Agent 生成任务意图或 UI 草图，经 Schema、权限、设计系统和布局约束检查后，由确定性 Renderer 呈现。
3. **高频预编译、长尾动态生成**：稳定高频界面继续缓存和预构建，动态生成主要用于长尾任务、临时视图和个性化区域。
4. **协议分层组合而非快速统一**：运行事件、UI 描述、工具调用、Agent 协作和端侧渲染分别演化，由 Adapter/Gateway 连接。
5. **从应用权限到动作权限**：权限细化到资源、范围、额度、现场、确认、连续动作和撤销条件，并形成可审计的动作收据。
6. **从同页广播到任务多视图**：不同屏幕展示控制、详情、媒体或授权视图，共享任务和状态而非 DOM。
7. **端侧不因生成式 UI 必然堆 AI 算力**：云端负责复杂推理，边缘负责隐私上下文、会话、工具和离线自治，端侧保持确定性渲染、直接操控和本地降级。

可能的 Agent UI 编译管线：

```text
Agent 生成任务意图/UI 草图
  → Schema 校验
  → 组件与动作权限检查
  → 设计系统和布局约束
  → 确定性 UI 编译器
  → 端侧白名单 Renderer
```

### 不确定性与不宜提前下注的事项

- 是否会出现真正统一的 Agent UI 标准。
- Agent 是否会大规模取代传统 App。
- 用户是否接受每次任务都生成不同界面。
- 多 Agent 是否直接暴露给用户，还是由单一编排器呈现。
- 云端生成 UI 的成本和延迟能否长期优于传统页面分发。

一种同样可能的保守结果是：主流产品长期采用“聊天 + 工具卡片 + 固定工作区”，完全动态 UI 只服务少数场景。因此内部协议不应绑死某个版本的 A2UI、AG-UI 或其他外部方案，而应保持外部协议可替换、内部 UI/State/Action 模型稳定。

### 当前建议的下注顺序

1. 统一 Action/State/Policy，使本地操作和 Agent 工具调用共享权限、执行、回执和状态广播。
2. 建立自己的组件 Catalog、能力协商和版本兼容机制。
3. 支持持久任务会话、撤销、审计、幂等和断线恢复。
4. 再增加 A2UI 风格的动态 Surface，并保留确定性本地 UI。
5. 通过边缘适配器连接 AG-UI、MCP、A2A 等外部生态。
6. 语音、多 Agent 和计算机视觉操作界面作为后续独立能力，不进入第一版协议。

最终边界：**Agent 可以改变界面和发起动作，但不能绕过组件边界、状态真源和动作权限。**

## 附录 A：业界方案 Sources

以下优先保留官方文档、规范或源码仓库，供后续查阅；链接内容可能随上游版本更新。

### 服务端 UI 流与 Streaming SSR

- [Phoenix LiveView 官方文档](https://hexdocs.pm/phoenix_live_view/Phoenix.LiveView.html)
- [ASP.NET Core Blazor Hosting Models](https://learn.microsoft.com/en-us/aspnet/core/blazor/hosting-models)
- [Turbo Streams Handbook](https://turbo.hotwired.dev/handbook/streams)
- [React Server Components 官方文档](https://react.dev/reference/rsc/server-components)

### 声明式 UI 与远程组件

- [Microsoft Adaptive Cards 官方站点](https://adaptivecards.io/)
- [Adaptive Cards Schema Explorer](https://adaptivecards.io/explorer/)
- [Shopify Remote DOM 源码与文档](https://github.com/Shopify/remote-dom)
- [Shopify Engineering：Remote rendering](https://shopify.engineering/remote-rendering-ui-extensibility)
- [Flutter Remote Flutter Widgets（RFW）](https://pub.dev/packages/rfw)

### Agent 与生成式 UI

- [Google A2UI 官方文档](https://google.github.io/A2UI/)
- [A2UI 协议规范（v0.8 文档快照入口）](https://github.com/google/A2UI/blob/main/specification/v0_8/docs/a2ui_protocol.md)
- [AG-UI 1.0 Specification](https://docs.ag-ui.com/spec/1.0)
- [AG-UI Generative UI 规范关系说明](https://docs.ag-ui.com/concepts/generative-ui-specs)
- [MCP Apps：SEP-1865](https://modelcontextprotocol.io/seps/1865-mcp-apps-interactive-user-interfaces-for-mcp)
- [MCP-UI 官方文档](https://mcpui.dev/guide/introduction)
- [Vercel AI SDK RSC 文档](https://ai-sdk.dev/docs/reference/ai-sdk-rsc)
- [Vercel RSC Generative UI 示例仓库（含开发暂停说明）](https://github.com/vercel-labs/ai-sdk-preview-rsc-genui)
