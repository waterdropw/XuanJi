# 璇玑枢典型部署参考架构

> 状态：2026-12-02 架构确认稿，核心实现已在 Linux 完成验证。目标为典型单机边缘节点；参考资源档位为 16GB 内存、256GB 本地存储，支持 Linux 与 macOS。
>
> 核心决策：**采用模块化单体 Shu Core + 可替换 Agent Runtime + 可选设备集成层。默认不依赖 OpenClaw，不把 multi-agent 框架当作系统控制核心。**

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
- 生成完整 UI Snapshot 和当前 Surface Patch。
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
ui_intent             组件、数据和布局意图
action_request        请求调用的业务动作及参数
run_status            完成、等待确认、失败或需要继续
```

`presentation_request` 和 `action_request` 都是请求，不是已执行命令。Shu Core 负责最终目标选择、权限检查、UI 白名单映射和 Snapshot 构建。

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
| UI Snapshot | Shu Core 确定性构建 | LLM 不直接生成可执行页面 |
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

> **系统基座是薄而确定的 Shu Core；Agent 是可替换的决策插件；模型是独立推理服务；设备集成框架只承担资源适配。**

典型单机部署的默认组合是：**FastAPI 模块化单体 + SQLite + 独立单 Agent Worker + 外部 LLM API**。复杂任务出现后引入 LangGraph；OpenClaw 只通过同一 Agent 契约做 Sidecar 验证。

## 附录 A：框架资料 Sources

- [LangGraph 官方概览](https://docs.langchain.com/oss/python/langgraph/overview)
- [LangGraph GitHub](https://github.com/langchain-ai/langgraph)
- [OpenClaw 官方文档](https://docs.openclaw.ai/)
- [OpenClaw Multi-agent Routing](https://docs.openclaw.ai/concepts/multi-agent)
- [OpenClaw Session Management](https://docs.openclaw.ai/concepts/session)
- [Home Assistant Developer Documentation](https://developers.home-assistant.io/)
