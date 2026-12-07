# 璇玑枢典型部署参考架构

> 状态：2026-12-02 架构确认稿，核心实现已在 Linux 完成验证。目标为典型单机边缘节点；参考资源档位为 16GB 内存、256GB 本地存储，支持 Linux 与 macOS。
>
> 核心决策：**采用模块化单体 Shu Core + 可替换 Agent Runtime + 可选设备集成层。默认不依赖 OpenClaw，不把 multi-agent 框架当作系统控制核心。**
>
> 2026-12-04 展示路线补充：**以科幻式实时交互工作空间为最终体验目标，下一步优先验证模型生成 Web 场景、枢托管与调度、WPE + WebGL 渲染的上限**，不以逐项增加自定义组件为主线，不以视频模拟三维交互。当前 UI 闭环与默认部署保持不变；新增路线为待实施规划，具体内容见 §3.4 和[阶段路线图](roadmap.md)。

相关文档：[Session 与 Surface 协议演进设计](session-surface-protocol.md) · [UI 协议与 Agent 交互参考](ui-protocol.md) · [边云节点规划](edge-cloud-planning.md) · [内存模型与基线优化](memory-optimization.md)

## 1. 目标与边界

目标是在典型单机边缘节点上运行完整璇玑枢，连接 QEMU 或真机端侧，并调用外部或本地 LLM API，实现：

- 设备自动注册、输入来源和设备上下文管理。
- 热 Session、共享状态、Action 权限与审计。
- Surface 实时切换、完整 Snapshot、版本防串场。
- 多设备路由、空闲灭屏和边云主动唤醒。
- 受约束的单 Agent/多 Agent 决策。
- LLM 或 Agent 失效时，确定性控制和显示链路仍可工作。

默认边界：

- 璇玑宸简化为独立 LLM API 服务。
- 复杂推理默认调用最新可用的 Claude 模型，也可替换其他 OpenAI-compatible 或本地推理服务。
- 端侧保持无 Session/UI/业务缓存。
- 部署主机不承担端侧 WPE 渲染，也不作为默认的大型本地模型推理节点。
- 第一版不引入 Kubernetes、PostgreSQL、Redis、Kafka、向量数据库或多种 Agent 框架。

## 2. 总体架构

```text
                        外部 LLM API（璇玑宸）
                                ▲
                                │ ModelAdapter
                                │
┌───────────────────────────────┴─────────────────────────┐
│ 单机边缘节点：璇玑枢                                   │
│                                                         │
│ ① Access Gateway                                        │
│   WSS、设备注册、认证、心跳、输入接收、Surface 回执         │
│                                                         │
│ ② Context & State                                       │
│   Device/Location/Session/State/Subscription             │
│   state_rev、Session 生命周期、共享领域状态                │
│                                                         │
│ ③ Experience Orchestrator                               │
│   Surface 选择、view_rev、完整 Snapshot                  │
│   亮灭屏、主动唤醒、离线投递、多屏编排                     │
│                                                         │
│ ④ Action & Integration                                  │
│   Action Broker、权限、确认、幂等、审计                   │
│   Home Assistant / MQTT / MCP / 自定义设备适配器          │
│                                                         │
│ ⑤ Agent Runtime（独立进程、可替换）                       │
│   Router、RunManager、ModelAdapter                       │
│   简单状态机 / LangGraph / OpenClaw Adapter              │
└───────────────▲───────────────────────────────┬─────────┘
                │ input.event / ack             │ switch/patch/blank
          ┌─────┴───────────────────────────────▼─────┐
          │ 璇玑OS：无业务缓存的显示与输入终端          │
          └───────────────────────────────────────────┘
```

Shu Core 的①②③④在第一版采用**模块化单体**，不拆成多个微服务。Agent Runtime 独立进程，便于隔离故障、限制权限和替换实现。

## 3. 三条处理链路

### 3.1 实时控制链路

```text
输入 → Context/Router → Action Broker → State → Surface.patch
```

明确、简单的设备操作不调用 LLM。状态版本、权限、幂等和 Surface 更新全部由确定性代码完成。

### 3.2 Agent 决策链路

```text
输入 → Agent Runtime → LLM API
     → AgentDecision → Schema/权限校验
     → Action/UI/Session 编排 → Surface.switch/patch
```

Agent 可以超时、取消、重启或替换，但不能直接写设备状态、执行硬件动作或绕过 Surface 版本控制。

### 3.3 事件与主动投递链路

```text
设备/任务/外部事件
  → State/Session 更新
  → Experience Orchestrator
  → 选择目标 Surface
  → 主动唤醒并显示
```

LLM 或 Agent 不可用时，设备告警、普通状态更新、注册、心跳和直接控制仍可继续。

### 3.4 生成式 Web 展示链路（下一步规划）

先验证效果上限，再收敛生产约束。最终体验参考《钢铁侠》中工作室与班纳博士协作分析的展示：三维对象、空间化面板、实时数据和可操作的分析过程。受控开发阶段暂时接受模型生成的 HTML/CSS/JavaScript 与场景代码，**优先 WebGL 实时渲染，HTML/CSS 辅助承载文字与控件，视频仅用于原本的媒体内容**。WPE 的兼容范围与资源上限通过真实端侧验证；物理全息、空中手势与无限场景复杂度不属于现有屏幕和硬件的默认承诺。

规划链路：用户输入 → Agent/模型生成页面与场景代码 → 枢托管页面和依赖资源、绑定 Session/Surface 与展示版本 → 端侧展示容器加载 → WPE/WebGL 实时绘制与展示回执。相机操作、三维拾取、动画和面板反馈在端侧完成；模型只在任务或内容变化时参与，不逐帧生成像素、控制渲染或为普通旋转/缩放发起推理。业务状态提交和设备动作仍回到枢的确定性链路。

- **外层控制与内层展示分离**：枢继续掌握 `run_id/input_seq/view_rev`、目标 Surface、亮灭屏、过期和重连恢复。页面加载与回调绑定原始展示上下文，迟到页面和已销毁页面不能影响当前会话。
- **展示代码可接受，不意味着权限可信**：生成页面不获得模型密钥、设备凭证、数据库或管理接口访问能力，设备与业务动作不能绕过 Action Broker。原型只使用测试数据或已授权数据，不把演示交互宣称为真实执行。
- **容器方案待验证**：iframe、独立页面或其他 WPE/Cog 宿主方式不在规划阶段强行选定；须验证控制通道保持、脚本故障恢复、资源回收及重新投递。iframe 不能直接当作进程隔离，也不能假设同线程超时一定能打断死循环。
- **资源由枢管理**：生成页面和依赖版本在枢侧托管，端侧只保留当前展示所需的瞬态资源；不增加后台 Session/UI/业务缓存。切换、灭屏和重连的加载/回执语义单独设计，不能假设“URL 已下发”就等于成功上屏。
- **不改写当前协议语义**：A2UI surface、白名单 Snapshot 与 `surface.patch` 是现行 2D 链路；生成页面需要新增展示载荷或单独适配，不能把 HTML 当作 surface 组件树直接下发。具体字段和兼容机制待实现前确认。

首个交付物是**模型驱动的科幻式三维分析工作台**：围绕一个模拟工程对象，展示旋转/缩放、部件拾取、结构展开、空间标注、实时曲线和面板联动，并通过文本要求修改分析重点或展示方式。至少验证两种明显不同的场景组织或视觉风格，不把平台绑定为固定工作台模板；后续沿同一运行路径扩展个人助理、科学/工程分析与多屏协作。不以复杂多 Agent、长期记忆、语音/手势或成熟声明式协议为前置条件。

### 3.4.1 首轮设计决策与实施落点

| 决策 | 首轮规划 | 验证重点 |
|---|---|---|
| WebGL 引擎 | 优先评估 Three.js，必要时对比 Babylon.js，选择一个锁定版本并由枢托管 | 实际 WPE 上下文、着色器与依赖兼容；不能默认新版本仍支持 WebGL1，不以 WebGPU 为前提 |
| 页面制品 | 页面入口、代码/资源及明确版本作为枢侧制品；共享引擎依赖可复用 | 模型生成代码不被改写为有限业务组件，发布后的页面/资源不可原地覆盖；不依赖临时 CDN |
| 展示封装 | 页面引用与 Session/Surface、生成 Run、输入关联和展示版本共同下发 | 页面内容与控制上下文分离；资源就绪、加载失败、首帧和旧版本拒绝有明确语义，字段在实现前确认 |
| 页面桥接 | 页面的就绪、错误和任务交互经宿主转发；相机与动画由页面本地处理 | 校验来源及当前展示实例，不信任页面自报身份；页面不能获得管理凭证，旧实例事件必须丢弃 |
| 后续修改 | 先把当前任务、选择与必要参数作为上下文交给模型，发布新制品版本；纯本地交互不重生成 | 明确任务状态由枢保持、视角等瞬态展示状态如何保留；连续修改不串场，不先发明通用场景 DSL |
| 展示容器与恢复 | 在实际 WPE/Cog 中短期对比可行宿主方式，再确定加载、销毁和故障恢复路径 | 控制通道保持、脚本故障、上下文丢失、灭屏停止绘制；不能假设 iframe 自带完整进程隔离 |
| 生成管线边界 | 生成实现与枢解耦，枢只消费版本化页面制品；提示词、场景模板与评测资产独立于枢核心代码维护 | 替换或新增生成实现不改动 Shu Core 与端侧；制品契约稳定，生成过程不进入协议语义 |
| 验证环境 | QEMU 验链路与兼容，硬件加速的 WPE 验画质、帧时间和交互上限 | 记录真实 GPU/软件路径；驱动或硬件不足时调整平台，不用视频替代，也不把软件渲染性能当上限 |

实现主要落在现有 Agent 输出/模型适配、枢的制品托管与 Surface 持久化、端侧展示容器和桥接、既有契约及 WPE 端到端验收；不另建渲染后端微服务，不让枢逐帧推送三维变换。资源生命周期须覆盖纹理、几何体、材质、渲染目标、动画循环与事件监听器，切换/灭屏后释放当前展示，重连和枢重启后可重新获取仍有效的制品。

按 **G0 能力探测与视觉样机 → G1 真实模型生成页面交付 → G2 完整工作台与持续修改 → G3 连续运行和跨屏投递 → G4 复盘及产品化选择** 推进。视觉样机与托管设计可并行；手写样机仅用于能力探测，不能代替真实生成验收。首个开工批次是确认三维对象和数据、探测 WebGL、选择引擎并确认最小制品/展示/桥接契约，随后直接打通生成与上屏。

体验成立后再决定可复用场景模块、生成页面、能力协商与降级的分工；对外或生产部署前完成相应代码发布、来源/权限隔离和资源治理。详细任务与性能目标以[阶段路线图“生成式 Web 展示上限验证”](roadmap.md#下一步产品重点生成式-web-展示上限验证)为准；本节是待实施计划，不代表当前 DTO、端侧或 WebGL 已完成验证。

### 3.4.2 生成配置、生成契约与页面制品的生命周期

生成侧资产（提示词、模板、示例、约束）与会话侧页面制品不是同一类对象：
前者是**可演进的生成输入**，后者是**不可变的消费输出**。两者之间只有一条
单向的出处记录边，不构成运行时依赖。三者分别定义：

| | 生成配置 Profile | 生成契约（接缝） | 页面制品 Page Artifact |
|---|---|---|---|
| 归属 | 生成侧作者（提示词/模板） | 生成侧与枢共同冻结 | 枢托管层 |
| 形态 | 版本化配置/代码资产（prompt、模板引用、示例、约束） | `scene_spec` schema、模板 `name:version`、引擎 revision、决策工具 schema | 内容寻址的不可变版本（`<artifact_id>/v<N>`） |
| 变更 | 发新版本，旧 pin 保留 | 共同版本化，新版本需生成侧与枢同时支持 | 永不原地修改，只追加 |
| 旧对象 | 旧 pin 仍可复现 | 旧组合继续可渲染 | 旧页面继续被设备消费 |
| 保留 | 只读，不参与配额回收 | 兼容矩阵 | 配额 LRU，受引用的引擎版本除外 |

**关联 ≠ 依赖。** 生成时记录 provenance（`profile` id/版本/内容哈希、模型与
提示词哈希、目标模板与引擎），放在制品旁路日志或元数据中，仅用于追溯与
复现；**页面渲染从不回查 Profile**。因此 Profile 变更只影响未来生成，不改变
任何已发布制品；制品被回收也不影响 Profile。

**独立迭代成立的前提**（三条反模式必须避免）：

1. 不把 Profile 版本/哈希写进页面内容——否则每次 Profile 改动都产生新字节，
   破坏内容寻址幂等与制品版本语义。
2. 消费时不回查 Profile 或模板——制品必须自包含（引擎依赖除外，见下）。
3. Profile 版本不可原地编辑，且不放在配额管理根目录——否则既破坏可复现性，
   又可能被 `enforce_quota` 回收。

**不能各自独立的部分**是生成契约：`scene_spec` schema、模板身份、引擎
revision/import ABI 与决策工具 schema 需要共同版本化。一个 Profile 版本应声明
它针对的契约组合（以 manifest 内容哈希固定），生成侧与枢在发布前做兼容性
校验；旧 Profile pin 与旧模板版本必须继续可渲染。

**唯一的制品间运行时耦合**：scene 页面以精确版本 URL 引用引擎制品
（`../threejs-engine/v<N>`）。因此被页面引用的引擎版本不能被配额回收，否则旧
页面白屏；引擎升级不删除旧版本，由页面引用锁定。自由页面（`page_draft`）完全
自包含，不受此约束。`enforce_quota` 通过 `protected_ids` 实现该约束，
`SHU_ARTIFACT_PROTECTED_IDS` 默认保护 `threejs-engine`；受保护字节仍计入配额，
若其单独超限则停止驱逐并告警。

角色分工：生成侧作者维护 Profile 与模板，但不越过本地白名单与契约校验；枢侧
运维负责制品托管、配额与 provenance 审计；设备/终端用户只读消费制品，不感知
Profile。

**Phase 1 落地（2026-12-06，单版本）**：

- `default:v1` 随包发布：`profiles/default/v1/profile.json` + `system.md`。
  profile 完整性为规范化 manifest 与 prompt 字节的 sha256，作为可复现 pin
  写入 provenance。
- `ProfileRegistry` 只读、按 `(id, version)` 缓存、无文件监听；
  `XUANJI_GEN_PROFILE=<id>[:<version>]` 在 worker 启动时解析，缺失或非法
  直接失败。
- 模型生成通道把每次生成尝试写入 `XUANJI_PROVENANCE_LOG`（默认
  `xuanji-provenance.jsonl`，空字符串禁用）：profile pin、模板/引擎身份、
  模型、prompt/input 哈希、制品引用、outcome/降级原因与耗时。记录不含用户
  文本或页面内容；写入 best-effort，失败不影响决策。纯文本回答与未产出页面
  的普通请求不入日志；模型调用失败记录 `outcome=error`。提示词被调优覆盖时
  以 `prompt_override=true` 标记，避免把覆盖结果误归到 profile pin。离线运行时
  （无模型）的确定性页面同样记录，标记 `generator=offline`、`profile=null`、
  `model=null`。
- 尚未实现：多版本并行、A/B 分流、热更新与 profile 级约束外置。

**Phase 2 落地（2026-12-06，模板数据资产外置）**：

- 场景模板身份、schema、参考 spec 与逻辑引擎声明外置为纯数据：
  `web_runtime/threejs/template.json`、`scene_spec.schema.json`、
  `default_spec.json`，随包发布并在导入时校验。
- 模板运行时与手写 `validate_scene_spec()` 保留为受信代码，安全边界不变；
  manifest 只声明逻辑引擎（id/artifact_id/revision/features），不写 import URL。
- 外置仅是数据搬家：同一 spec 生成的页面制品字节与改造前一致。
- 第二个场景（机房运维）随模板以 `examples/industrial-ops.json` 发布，经
  `load_example("industrial-ops")` 供给离线/实验路径；不自动进入生成 envelope。

**实时数据（待实现，G3）**：生成页面当前为一次性静态制品，实时采集数据进入
页面的链路尚未实现。拟议的宿主中继、`page.subscribe` / `page.data` 契约、
订阅生命周期与安全边界见[页面实时数据链路（草案）](page-data-feed.md)。

**显示组合（草案）**：A2UI 2D、`Scene3D` 宿主组件与 `VideoWall`/overlay 显示级
合成的分层、判断规则和 agent 组合生成边界见
[显示组合架构（草案）](display-composition.md)。

## 4. Shu Core 模块职责

### Access Gateway

- WebSocket/WSS 连接、协议版本协商和设备认证。
- `device.hello/device.ready`、心跳和重复连接清理。
- `input.event`、`surface.ack`、`surface.power_ack` 接收。
- 连接与 `device_id/boot_id/connection_id` 映射。

### Context & State

- DeviceRecord、DeviceContext、角色、位置和能力。
- Session 生命周期和热 Session。
- Session 私有状态与共享领域状态分离。
- 状态版本、订阅关系和持久化。
- Agent Runtime 的 Checkpoint 不得替代这里的系统状态真源。

### Experience Orchestrator

- 根据 Session、输入来源、角色和位置选择展示目标。
- 当前基线生成完整白名单 UI Snapshot 和当前 Surface Patch；下一步生成式 Web 路线扩展为页面/资源托管及展示版本绑定，不由枢限制页面内部布局。
- 分配 `view_rev`，防止旧画面覆盖新画面。
- 负责 `surface.switch/patch/blank`、亮灭屏和主动唤醒。
- 管理离线投递、过期、优先级和多屏独立显示。

### Action & Integration

- 统一 ActionRequest、权限、确认、幂等和审计。
- 本地操作与 Agent 工具调用共享同一 Action Broker。
- 通过 DeviceAdapter 对接实际资源。
- Agent 不直接持有设备凭证或绕过 Action Broker。

### Agent Runtime

- 接收标准化 AgentRequest，返回受约束 AgentDecision。
- 管理 `session_id/run_id` 与框架内部会话的映射。
- 通过 ModelAdapter 调用不同 LLM API。
- 支持超时、取消、背压和结构化输出校验。
- 第一版使用简单显式状态机，复杂任务出现后引入 LangGraph；OpenClaw 仅作为可选替代实现。

## 5. Agent 输入输出契约

### AgentRequest

```text
session_id / run_id
origin_device_id / device_role / location_ref
当前任务和必要状态 Snapshot
allowed_tools
ui_catalog / component_capabilities
action_permissions
deadline / background_policy
```

只提供当前任务所需上下文。设备凭证、无关隐私数据和完整历史不交给 Agent。

### AgentDecision

```text
message               给用户的文本
session_request       创建、恢复、切换或关闭 Session 的建议
presentation_request  请求在某类设备/Surface 展示
surface               A2UI v1.0 内联载荷（components + dataModel，可选）
action_request        请求调用的业务动作及参数
run_status            完成、等待确认、失败或需要继续
```

`presentation_request` 和 `action_request` 都是请求，不是已执行命令。Shu Core 负责最终目标选择、权限检查；UI 授信锚点为预装 catalog 的 JSON Schema 校验（逐项裁决见[显示组合架构 §8](display-composition.md)）。§3.4 的生成式 Web 路线新增页面展示契约，不把 surface 组件树等同于任意 HTML/JavaScript，也不放开动作权限。

### AgentRuntime 接口语义

```text
start_run / resume_run / cancel_run / get_events
```

接口只表达运行控制，不向框架暴露 Shu Core 内部数据库或设备权限。OpenClaw、LangGraph 和简单状态机都应通过同一契约适配。

## 6. 现成框架的复用位置

| 框架 | 适合复用 | 不应承担 | 默认决策 |
|---|---|---|---|
| LangGraph | 受控 Agent 状态图、工具调用、长任务、暂停恢复和人工介入 | Device/Surface/State/Action 系统真源 | 复杂 Agent 阶段优先采用 |
| OpenClaw | 多 Agent 路由、模型接入、会话上下文、工具与 Sandbox、个人助理生态 | 璇枢控制核心、实时设备控制和确定性 Surface 调度 | 可选 Sidecar，不作为基座 |
| Home Assistant | 家居设备接入、Entity 状态和动作生态 | 璇玑 Session、UI Snapshot 和跨 Surface 编排 | 家居场景按需部署 |
| Node-RED | 简单确定性事件流和协议桥接 | 复杂 Session/Agent/权限模型 | 有现成流时复用 |
| Dify | 云端 LLM 应用、RAG 和知识库工作流 | 低延迟边缘设备控制 | 不作为 Shu Core |
| n8n | 异步业务集成和通知工作流 | 每设备长连和实时显示控制 | 仅外围自动化 |
| A2UI / AG-UI | UI/Agent 协议参考 | 完整运行时和设备控制核心 | 只复用协议与适配器 |

### OpenClaw 的正确接入方式

```text
Shu Core → AgentRequest → OpenClaw Sidecar → LLM API
Shu Core ← AgentDecision ← OpenClaw Sidecar
```

OpenClaw Session/Transcript 不是璇玑 Session 真源；OpenClaw 工具不直接持有硬件权限。采用前需验证外部 API/RPC、Run 取消与恢复、结构化输出、Sandbox、并发背压、故障重建、资源占用和许可证。

### LangGraph 的边界

LangGraph 适合显式表达 Router、领域 Agent、工具和汇总节点，并可辅助 Run 持久化与恢复。其 Checkpoint 只表示 Agent 执行状态，不替代 Shu Core 的 Session、State 和 Action。

第一版流程简单时，不必为了使用框架而引入框架；先保持同样的 AgentRequest/AgentDecision 契约即可。

### Home Assistant 的边界

智能家居场景可将 Home Assistant 作为 ResourceAdapter，复用设备接入和 Entity 状态。Shu Core 将 `resource_target` 映射到 HA Entity，统一做权限和审计；Agent 不直接绕过 Shu Core 操作 HA。

## 7. 典型部署技术组合

| 组件 | 默认选择 | 原因 |
|---|---|---|
| 运行方式 | 原生进程 + systemd（Linux）/ launchd（macOS） | 避免常驻重型容器/VM 控制面 |
| Shu Core | Python + FastAPI + Pydantic | 接近现有 mock，适合严格 Schema 和 WebSocket |
| 并发 | asyncio + 进程内事件总线 | 单边缘单节点无需独立消息中间件；产品化多节点按 edge-cloud-planning 切 NATS |
| 数据库 | SQLite WAL | 单机、零独立服务、便于备份 |
| Agent Runtime | 独立 Python 进程；先状态机，后 LangGraph | 易隔离、替换和约束资源 |
| ModelAdapter | 直接 Provider/OpenAI-compatible 适配 | 第一版不增加模型网关服务 |
| UI Snapshot（当前基线） | Shu Core 确定性构建 | 现行协议只接受白名单组件；生成式 Web 页面是 §3.4 待实施的新增展示路径 |
| 服务发现 | mDNS/DNS-SD `_xuanji-shu._tcp` | 端侧免预置 Shu 地址，支持地址变化与重连 |
| 真机入口 | 局域网内 Shu 直接提供 WS；跨不可信网络再加 Caddy/WSS | 发现与注册优先，TLS 按部署边界引入 |
| 日志 | JSON 结构化日志 + 轮转 | 控制 SSD 占用并便于审计 |
| 启动恢复 | systemd/launchd 自动拉起 + 自动重连 | 适合边缘节点长期运行 |

默认进程：

```text
xuanji-shu
  FastAPI + WebSocket + SQLite
  Device/Session/Surface/State/Action/UI/Delivery

xuanji-agent
  AgentRequest/AgentDecision + ModelAdapter
  可独立重启、替换和停止
```

只有确实需要 Home Assistant、OpenClaw 或 Linux/QEMU 环境时，才额外启动容器/虚拟机。

进程内事件总线与 edge-cloud-planning 的 NATS 主选并不冲突：典型参考部署是**单边缘单节点**形态，进程内总线省掉一个常驻服务；出现多个边缘节点、或需要 Leaf Node 断连缓存/跨域互联时，按 edge-cloud-planning「状态总线 / 消息层」一节的触发条件切换 NATS——两者共享同一套 subject 命名约定，切换发生在璇玑枢内部，端侧协议不受影响。

### 7.1 局域网服务发现与监听

典型局域网部署不依赖预置 Shu IP。Shu 启动时发布 mDNS/DNS-SD 服务，停止时撤销：

```text
Service: _xuanji-shu._tcp
Port:    8000
TXT:
  protocol=1
  path=/ws/v1
  site=<站点>
  cluster=<边缘域>
  instance=<枢实例>
```

端侧原生启动链路执行 DHCP → DNS-SD 发现 → `/ws/v1` 注册。端侧使用仅监听 loopback 的 BusyBox httpd 托管预装壳页面，Cog 通过 `http://127.0.0.1:<port>/?ws=...` 加载并复用现有 query 传参；**不使用 WPE 下已验证不可靠的 `file://...?ws=` 路径**。发现逻辑不进入 Web 页面 JavaScript。端侧身份持久化、多实例选择和异常恢复见[Session/Surface 协议 §12.1](session-surface-protocol.md#121-服务发现自动注册与就绪)。

监听边界：

| 组件 | 默认范围 |
|---|---|
| `xuanji-shu` | 局域网设备接入时监听 `0.0.0.0:8000`；仅本机/反代场景可回到 localhost |
| `xuanji-agent` | 始终 `127.0.0.1:8001` |
| mDNS/DNS-SD | 仅对目标局域网发布 Shu 服务 |
| Caddy/TLS | 跨不可信网络或有统一证书需求时引入，不是局域网发现前提 |
| QEMU 静态地址 + socat | 仅开发/CI；真机默认使用 mDNS/DNS-SD |

Shu 地址变化时端侧重连并重新解析，因此固定 DHCP 地址只是运维便利，不是协议前提。第一阶段使用单 Shu；多实例需要共享 Session/State，发现机制本身不构成高可用。

发现与互连阶段的实施顺序：

```text
Shu 服务发布
  → 端侧原生发现/bootstrap
  → loopback httpd 与壳页面传参
  → device_id/boot_id/last_input_seq 身份基线
  → device.hello/device.ready 握手
  → 重连、连接接管与心跳保活
```

本阶段验收至少覆盖：

| 用例 | 通过条件 |
|---|---|
| 无预置 Shu IP 冷启动 | 自动发现、注册并进入 ready |
| 设备重启 | device_id 不变，不生成重复设备 |
| Cog 单独重启 | boot_id 不变，连接可恢复 |
| Shu 重启/地址变化 | 自动重连或重新解析，并收到完整 Snapshot |
| 同设备双连接 | 新连接接管，旧连接消息失效 |
| 未发现 Shu | 系统状态页与退避重试，不显示旧业务 UI |
| 多 Shu | 不跨 cluster/site，不随实例出现随机跳变 |
| 灭屏保活 | v1 心跳正常，边云可主动唤醒并投递 |
| QEMU 回退 | 静态地址 + socat 开发链路继续可用 |

## 8. 数据与存储

建议 SQLite 逻辑表：

```text
devices / surfaces / device_context
sessions / runs
actions / events
state_snapshots / ui_snapshots
delivery_queue / audit_log
```

原则：

- UI 资源和大文件放文件系统，数据库保存元数据、版本和路径。
- Session Transcript 定期压缩、裁剪和过期清理。
- Agent Checkpoint 不是系统状态的唯一备份。
- 日志设置明确大小/时间轮转上限。
- Buildroot `dl/`、`output/`、多个 QEMU 镜像放外置 SSD 或其他构建机。
- 不在系统盘长期保留多个大型本地模型。
- SQLite、设备配置和权限策略定期备份。

## 9. 资源规划

以下仅是规划口径，不是实测承诺：

| 负载 | 建议 |
|---|---|
| Shu Core + SQLite + Agent Worker | 目标控制在约 1–2GB 量级，长跑观察实际高水位 |
| 一个 QEMU 端侧 | 约 1–2GB，按需启动，不默认常驻 |
| 外部 LLM API | 不占本地模型内存，作为第一版默认 |
| 本地小模型 | 仅按需评估 3B–8B 量化模型，同时关闭不必要重负载 |
| 宿主 OS 与日常进程 | 保留足够系统和交互余量，不以全部 16GB 作为可分配预算 |

16GB 可以运行部分量化小模型，但模型、KV Cache、宿主 OS、Shu 和 QEMU 同时运行会明显压缩余量。14B 及更高级别不作为典型单机节点的默认保障能力。

部署主机建议使用有线网络、固定 DHCP 地址，并防止主机进入会中断 WebSocket 的系统睡眠；显示器可独立休眠。

## 10. 安全与失效处理

- LLM API Key 不进入仓库、日志、端侧或 Agent 可访问的任意工具环境。
- 发往外部模型的设备、位置和用户数据最小化并脱敏。
- 管理接口、SQLite 和 Agent 内部接口只监听 localhost。
- 可信局域网内可使用 WS；跨不可信网络时控制通道必须使用认证和 WSS。
- 非结构化或校验失败的模型输出不得触发动作。
- Agent 超时、取消或迟到结果通过 `run_id/input_seq/view_rev` 防止串场。
- LLM/Agent 不可用时，Shu Core 继续提供直接控制、状态查询、系统 UI、灭屏和基本事件投递。
- Home Assistant、MCP 和其他集成均通过 Action Broker，不成为权限旁路。

## 11. 分阶段落地

**2026-12-04 优先级补充**：在已有端枢闭环之上，先推进 §3.4 的生成式 Web 展示上限验证，优先于逐项扩充组件和复杂智能框架。以下阶段保留系统正确性与扩展职责，不因展示规划自动标记完成；已跑通的链路继续复用，未实现的 Action/多 Agent 能力不得作为已具备功能对外展示。

### 阶段 1：单端垂直闭环

一个 QEMU 端侧 + 单机 Shu Core + 一个外部 LLM API + 单 Agent Runtime：

1. 自动注册与 `device.ready`。
2. 输入上报和受约束 AgentDecision。
3. Shu 构建完整 UI Snapshot。
4. `surface.switch` 与 `surface.ack`。
5. 空闲灭屏、边云主动唤醒和重新投递。
6. LLM 断开时直接控制与系统降级页可用。

### 阶段 2：Session 与 Action 正确性

- 热 Session、挂起与恢复。
- `view_rev/input_seq` 防串场。
- Action 幂等、确认和审计。
- 离线投递与 `expires_at`。
- 快速 A/B 输入和断线重连测试。

### 阶段 3：多设备

- 一块真机 + QEMU。
- 输入来源、展示目标和动作资源分离。
- 多 Surface 独立 `view_rev`。
- 跨设备主动唤醒。

### 阶段 4：按需智能扩展

- 引入 LangGraph 多 Agent 图。
- Session/UI 预构建。
- 可选本地小模型处理简单任务。
- 需要时评估 OpenClaw Sidecar，不与 LangGraph 同时作为默认依赖。

## 12. 最终建议

> **系统基座是薄而确定的 Shu Core；Agent 是可替换的决策插件；页面生成是可替换的制品供给方；模型是独立推理服务；设备集成框架只承担资源适配。**

典型单机部署的默认组合是：**FastAPI 模块化单体 + SQLite + 独立单 Agent Worker + 外部 LLM API**。复杂任务出现后引入 LangGraph；OpenClaw 只通过同一 Agent 契约做 Sidecar 验证。生成式页面管线同样通过制品契约与枢对接，可独立替换与演进。

## 附录 A：框架资料 Sources

- [LangGraph 官方概览](https://docs.langchain.com/oss/python/langgraph/overview)
- [LangGraph GitHub](https://github.com/langchain-ai/langgraph)
- [OpenClaw 官方文档](https://docs.openclaw.ai/)
- [OpenClaw Multi-agent Routing](https://docs.openclaw.ai/concepts/multi-agent)
- [OpenClaw Session Management](https://docs.openclaw.ai/concepts/session)
- [Home Assistant Developer Documentation](https://developers.home-assistant.io/)
