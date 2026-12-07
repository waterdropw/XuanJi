# 璇玑 Session 与 Surface 协议演进设计

> 状态：2026-12-02 设计确认稿。本文描述 v0.1 之后的演进方向，不改变现有《璇玑 UI 协议 v0.1》的消息定义，也不代表功能已经实现。
>
> 核心约束：**v0.1 保持极简冻结；端侧只负责显示、输入和电源执行，不保存 Session/UI/业务缓存；Session、路由、状态和动作由边云统一管理。**

相关文档：[UI 协议 v0.1 与业界参考](ui-protocol.md) · [架构与实现方案](architecture.md) · [边云节点规划](edge-cloud-planning.md) · [内存模型与基线优化](memory-optimization.md) · [璇玑枢典型部署参考架构](shu-deployment-reference.md)

## 1. 目标

后续协议需要支持：

1. 设备启动后自动注册并进入就绪状态。
2. 端侧在不同事件、应用和 Agent Session 之间实时切换。
3. 根据输入内容、输入来源设备、Session 需要、设备角色和逻辑位置，由边云决定展示目标。
4. 同一 Session 可呈现在多个设备/Surface，各 Surface 独立显示。
5. 空闲时灭屏进入低功耗，但保持控制通道和唤醒能力。
6. 本地输入与边云主动事件均可唤醒设备并投递显示。
7. 快速切换、迟发消息、弱网重连和动作并发时，不发生串场、重复执行或状态丢失。
8. v0.1 旧端作为极简兼容特例继续工作。

## 2. 核心设计判断

采用：

> **单条 WebSocket/WSS + 璇玑枢多 Session 编排 + 当前 Surface 全量切换 + `view_rev` 防乱序。**

不采用：

- 每个 Session 建立一条端侧 WebSocket。
- 端侧保存多个后台 Session 或 UI Snapshot。
- 端侧本地先切、边云随后校正。
- 切换时重新启动 Cog 或重新加载整个 SPA。
- 云端直接跨层操纵各个屏幕。
- 为普通显示切换改用视频像素流。

“多路复用”主要发生在璇玑枢：多个 Session、后端处理和设备路由共享端侧控制通道。端侧默认只接收当前 Surface 所需的更新，不接收全部后台 Session 流量。

## 3. 对象与标识

| 名称 | 含义 |
|---|---|
| `connection_id` | 物理连接的一次实例，重连后改变 |
| `device_id` | 设备稳定逻辑身份，由产线/fleet 体系签发；不等于 MAC、硬件序列号或连接 ID |
| `boot_id` | 设备一次启动的标识，用于区分重启前后的连接和状态 |
| `Surface` | 协议与应用层的逻辑界面容器，可独立绑定 Session、拥有独立显示版本 |
| `surface_id` | Surface 的标识，例如 `main`、`status`、`media`、`secondary` |
| `session_id` | 用户任务、应用上下文或可持续事件上下文，与设备和连接解耦 |
| `run_id` | Session 内一次 Agent 执行；一个 Session 可包含多个 Run |
| `app_id` | 提供组件、动作和业务能力的应用/服务；同一 App 可有多个 Session |
| `event_id` | 事件去重、追踪和投递关联标识 |
| `action_id` | 一次动作执行的标识 |
| `idempotency_key` | 动作重试时防止重复执行的幂等键 |
| `input_seq` | 端侧输入在同一 `boot_id` 内的单调序号，用于防止旧输入路由覆盖新输入 |
| `view_rev` | 璇玑枢为每个 Surface 在当前控制流内分配的单调显示版本，统一排序切换、增量和灭屏；重连后通过完整 Snapshot 建立新版本起点 |

Surface 不对应 DRM/GBM Surface、独立 Cog 进程或桌面 Window，也不隐含标题栏、层叠、缩放和窗口管理器。默认仍由同一个 WPE 壳管理当前 Surface。

普通事件不自动创建 Session。只有需要持续跟踪、确认或处理过程的事件，才提升为事件 Session。

### 3.1 序号与版本分配规则

- **`input_seq` 基线**：新连接（含重连）时端侧在注册消息中上报 `last_input_seq`，璇玑枢据此重置该 `boot_id` 的基线；旧连接（旧 `connection_id`）的迟到输入直接丢弃，不参与路由——否则枢无法区分“重连后重新计数”与“旧连接迟到输入”，所有新输入都会被误判为落后。
- **`view_rev` 分配**：每 Surface 独立单调递增；`surface.blank` 消耗一个版本，唤醒后的 `surface.switch` 必须大于最近一次 blank 的 `view_rev`；`surface.resync` 返回的完整 Snapshot 同样携带新 `view_rev`（消耗一个版本）。
- **璇玑枢重启防回退**：`view_rev` 起点取“持久化的最近值”或携带 boot epoch 前缀，保证枢重启后新分配的版本不小于重启前已下发的版本。

## 4. 设备身份、角色与逻辑位置

### 4.1 设备档案与运行上下文

璇玑枢维护：

```text
DeviceRecord（较稳定，由 fleet/产线管理）
  device_id
  role
  location_ref
  capabilities
  surfaces[]
  credentials / trust_level

DeviceContext（随运行变化）
  connection_id / boot_id
  online / last_seen
  location_rev
  capabilities_rev
  current_surfaces
```

`device_id` 是逻辑身份，设备凭证用于证明它有权声明该身份。仅提供 ID 不等于完成认证。

### 4.2 逻辑位置

基础协议优先表达：

```text
site / building / floor / room / zone
location_ref / location_rev
source = provisioning / fleet / user
updated_at
```

设备角色示例：

```text
control   操作与确认
status    状态展示
media     媒体显示
kiosk     自助终端
```

边界：

- 设备位置不等于人员当前位置。
- 发起输入的设备不一定是最终展示或执行动作的设备。
- GPS 和实时人员定位不进入基础协议。
- 高风险动作必须使用 fleet/产线授信的设备配置，不能只相信端侧自报位置。

位置或角色变化通过版本化 `device.context.update` 更新。新输入使用新上下文，已存在 Session 和动作默认继续，不自动全局迁移或关闭。

## 5. 端边云职责

```text
璇玑宸
  复杂推理、任务规划、模型路由、UI/工具版本发布
  根据任务和 Agent 需要提出会话与展示需求
        │
        ▼
璇玑枢
  设备注册、热 Session、输入路由、状态真源
  Surface 调度、权限策略、Action Broker、动作审计
  UI Snapshot 构建、离线投递、多屏广播、功耗调度
        │ 当前 Surface 的 Snapshot/Patch/Power 指令
        ▼
璇玑OS
  自动注册、输入采集、当前 UI 渲染
  亮灭屏执行、唤醒源保持、版本检查与回执
```

云端提出展示需求，璇玑枢结合实时设备状态作最终设备/Surface 调度。端侧不决定应用、Session、展示目标或动作资源。

璇玑枢内部采用**确定性 Shu Core + 可替换 Agent Runtime**：Shu Core 负责设备、状态、权限、Action、Surface 和投递；Agent Runtime 只输出受约束的 Session/UI/Action 请求，不直接操作硬件或绕过状态真源。模块化单体、模型适配和典型部署方式见[璇玑枢参考部署架构](shu-deployment-reference.md)。

## 6. 端侧无业务缓存模型

端侧只保留：

```text
device_id / boot_id / connection_id
surface_id
当前显示的 session_id
当前 view_rev
最新 input_seq
当前 UI 树及瞬时渲染资源
```

端侧不保存：

- Session 列表、后台 Session 状态和历史 Snapshot。
- UI/业务缓存和离线业务页面。
- Agent 路由策略和跨设备目标选择。
- 后台 Action/Run 状态。
- 用于离线恢复的 Session 版本集合。

本地壳和白名单组件是预装程序，不属于业务缓存。切换瞬间用于构建新画面的临时 DOM/帧缓冲也不属于 Session 缓存，完成后立即释放。

璇玑枢不可达时，端侧只显示预装的系统级连接/唤醒/错误页面，不承诺显示缓存业务页面或恢复旧 Session。

v0.1 壳页面的 `state` 投影（最后收到的 `welcome/push` 快照）属于预装系统壳的遗留特例：随 v0.1 冻结继续工作（对应 ui-protocol.md 设计原则 4 的 ⚠️ 注记）；v0.2 起端侧不再累积此类投影缓存，离线行为收敛到本节“预装系统状态页”语义。

## 7. 建连协商与 v0.1 兼容

后续版本在建连时协商：

```text
protocol_ver
session_mux
surface
device_context
power_management
ui_catalog_ver
```

旧端没有宣告新能力，就继续按冻结的 v0.1 工作。v0.1 现有的本地壳页面和降级行为保持不变；“无业务缓存”仅约束后续 Session/Surface 模型，不等于删除端侧预装系统壳。

v0.1 可视为兼容特例：

```text
device_id  = legacy-device
session_id = default
surface_id = main
run_id     = 无
```

v0.1 消息向后续版本的映射（实现下一阶段时冻结；映射只覆盖消息语义，v0.1 由发起方生成 `id/seq` 的关联机制在演进版被璇玑枢统一 `seq` + `view_rev` 排序取代，不保留旧机制）：

| v0.1 消息 | 演进版归宿 | 说明 |
|---|---|---|
| `hello` | `device.hello` | 增补 `device_id/boot_id`、能力/位置声明与 `last_input_seq` 基线 |
| `welcome` | `device.ready` + 建连首帧 `surface.switch` | 全量 Snapshot 语义不变 |
| `op` | `input.event` | 增补 `origin_device_id`、`input_seq` |
| `ack` | `input.ack` / 动作回执 | 仍广播给关联端 |
| `push` | `surface.patch` | 增补 `base_view_rev`/`view_rev` |
| `cmd` | `action.request` + `surface.switch/patch` | 拆分为动作与展示两个语义 |
| `ping`/`pong` | 不变 | 测量时钟域规范见 ui-protocol.md 传输章 |

pong 单播、e2e 硬失败和异常测试属于 v0.1 实现 bugfix，与新增协议能力分开处理，不改变 v0.1 极简消息模型。

## 8. 消息归属与状态模型

### 8.1 消息作用域

后续消息遵循：

```text
type / ver
session_id       Session 级消息使用
surface_id       Surface 显示消息使用
run_id           Agent Run 消息按需使用
event_id         事件去重和追踪
seq              需要时由璇玑枢统一排序
payload
```

普通上行消息默认继承连接对应的 `device_id`。跨设备展示、Session 迁移或动作路由时，才显式表达目标设备/Surface。

输入和动作可携带 `context_rev`，供璇玑枢判断它基于哪一版设备上下文产生。

### 8.2 Session 状态不等于共享设备状态

```text
Session 私有状态
  当前任务、草稿、步骤、Agent 上下文、订阅关系

共享领域状态
  灯光、房间、设备、媒体播放状态、告警
```

Session 保存任务状态和共享状态订阅，不拥有共享领域状态。两个 Session 操作同一盏灯时，Action 更新璇玑枢的统一领域状态，再向相关 Session/Surface 广播。

状态版本按状态作用域独立，避免一个全局 `state_rev` 让无关 Session 相互触发全量重同步。端侧无缓存模式下，这些内部状态版本主要由璇玑枢维护；端侧只关心当前 Surface 的 `view_rev`。

## 9. 实时切换协议

### 9.1 原子全量切换

由于端侧没有 Session/UI 缓存，切换不能依赖端侧再查询 Session、UI 和状态。璇玑枢必须一次提供可立即渲染的完整 Snapshot：

```text
surface.switch
  surface_id
  session_id
  view_rev
  input_seq          输入触发时使用
  event_id           事件/主动投递时使用
  display: on        需要亮屏时使用
  priority           可选
  expires_at         可选
  ui                 完整 UI Snapshot
```

端侧：

1. 检查 `input_seq/view_rev`。
2. 在不可见状态构建完整新 UI。
3. 原子替换当前 UI，必要时开启显示输出。
4. 释放旧 DOM、图片、视频和纹理。
5. 返回实际上屏回执。

首屏只引用本地壳已有的白名单组件，不依赖二次请求远程 JavaScript 才能渲染。

### 9.2 当前 Surface 增量

```text
surface.patch
  surface_id
  session_id
  base_view_rev
  view_rev
  ops

surface.ack
  surface_id
  view_rev
  applied_at
```

`base_view_rev` 不匹配时，端侧发送 `surface.resync`，璇玑枢直接返回当前完整 Snapshot。无需重连整个设备，也不需要端侧恢复后台 Session。

### 9.3 防止快速 A/B 输入串场

输入触发的自动切换同时检查：

- `input_seq`：旧输入产生的路由不能覆盖更新输入。
- `view_rev`：旧 Snapshot/Patch/Blank 不能覆盖较新画面。

边云主动投递不依赖本地 `input_seq`，使用 `event_id + view_rev + priority/expires_at`。

Action 和 Agent Run 在璇玑枢继续保存。后台结果是否显示由边云决定，端侧不接收全部后台结果，也不因画面切换丢失动作执行语义。

## 10. 输入路由与多设备编排

### 10.1 三类目标分离

```text
Origin
  输入来源：origin_device_id / origin_surface_id

Presentation Target
  结果在哪个设备和 Surface 展示

Resource Target
  动作最终操作哪个灯光、房间、媒体播放器或其他资源
```

例如，客厅语音入口要求播放电影：输入来自语音设备，结果显示在客厅电视 `media` Surface，动作目标是客厅媒体播放器。

### 10.2 路由流程

璇玑枢：

1. 根据连接和 `origin_device_id` 获取授信设备档案。
2. 将“这里”“这个房间”等语义解析为逻辑位置。
3. 判断复用、恢复还是新建 Session。
4. 根据角色、能力和 Session 需要选择展示目标。
5. 单独计算动作资源和权限。
6. 决定更新原端、唤醒其他设备、多设备协同或只执行动作。

用户明确指定目标时优先于默认路由，但仍需权限检查。

### 10.3 多屏关系

同一 Session 可附着到多个 Surface，各 Surface 独立拥有：

```text
session_id 绑定
view_rev
显示策略和组件能力
```

一个 Surface 切换 Session 不改变其他 Surface 前台。共享状态按订阅广播，UI 按 Surface 独立差分。Session 迁移是目标 Surface attach、源 Surface 可选 detach，不是关闭并重建 Session。

## 11. Session、Run 与 Action 生命周期

Session 生命周期由璇玑枢管理：

| 状态 | 含义 |
|---|---|
| `active` | 至少一个 Surface 正在展示该 Session |
| `background` | 无前台 Surface，但继续等待任务、状态或动作结果 |
| `suspended` | 保留可恢复 Snapshot，暂停非必要处理 |
| `closed` | 生命周期结束，释放资源 |

采用混合生命周期：

- 应用/任务 Session 失去前台后可进入 `background`，再按策略转为 `suspended`。
- 临时事件在展示、确认或超时后自动 `closed`；需要持续处理时才成为事件 Session。
- Agent Run 创建时明确 `background_policy=continue/pause/cancel`，不受 Surface 切换隐式控制。
- 正在执行的 Action 不受 Session 挂起影响，结果必须保留并可审计。

Action 至少关联：

```text
action_id / idempotency_key
session_id（可选）
origin_device_id
resource_target
context_rev
run_id（Agent 动作可填）
```

动作结果更新领域状态并写回关联 Session。即使原设备离线或灭屏，也可由其他授权 Surface 查询。重试必须通过幂等键防止重复执行。

## 12. 自动注册、低功耗与主动唤醒

### 12.1 服务发现、自动注册与就绪

同一局域网内，璇玑枢通过 **mDNS/DNS-SD** 发布 `_xuanji-shu._tcp` 服务，端侧无需预置 Shu IP。服务端口和 TXT 元数据格式见[典型部署参考](shu-deployment-reference.md)。

```text
璇玑枢启动
  → 启动 xuanji-shu
  → 发布 _xuanji-shu._tcp

端侧启动
  → DHCP 获取网络
  → 加载或创建持久 device_id
  → 启动本地壳、输入和唤醒能力
  → mDNS 发现璇玑枢并解析当前地址
  → 建立 WebSocket /ws/v1
  → device.hello 自动注册
  → 璇玑枢认证并确认设备上下文
  → device.ready
  → 等待边云调度显示或灭屏
```

服务发现放在 `device-bootstrap/cog-supervisor` 等原生启动链路，不放在 Web 页面 JavaScript 中。端侧通过仅监听 loopback 的 BusyBox httpd 托管预装壳页面，Cog 使用 `http://127.0.0.1:<port>/?ws=...` 加载，发现结果继续复用现有 `?ws=` 参数。**不得依赖 `file://...?ws=`：WPE 实测该路径的 query 不可靠。** 壳页面本身不负责 DNS-SD。

设备身份优先级：产线/fleet 预写 ID → 首次启动生成 UUID 并写入 `/data/identity/device_id`。**身份持久化不属于业务缓存**；端侧无 Session/UI 缓存不能导致每次启动生成新设备。`boot_id` 每次启动变化，`connection_id` 每次连接变化。

注册信息包括：

```text
device_id / boot_id
protocol_ver / ui_catalog_ver
device_role / location_ref / location_rev
surfaces[] / input_sources[] / wake_sources[]
power_capabilities[] / last_input_seq
```

新设备可以注册为 `location_ref=unassigned` 和默认角色，再由 Shu/fleet 分配 site/room/zone 与 control/status/media/kiosk 角色。位置缺失时不得猜测执行“这里的灯”等位置敏感动作。

重复连接时，璇玑枢通过 `device_id/boot_id/connection_id` 清理旧连接并重新确认状态。运行期间保持长连，灭屏不触发重新发现；断线重连时重新解析 DNS-SD 地址，避免依赖历史 IP。

发现异常处理：

- 未发现 Shu：显示预装系统状态页，指数退避重试并保留唤醒能力，不显示旧业务 UI。
- 出现多个 Shu：按 `cluster/site` 过滤，使用稳定优先级选择；运行中不因新实例出现而跳变，只有当前实例失效后才切换并获取完整 Snapshot。
- 单 Shu 阶段不承诺多实例状态共享；多实例高可用需要额外的 Session/State 共享机制，不能只依赖服务发现。
- 静态 Shu 地址和 QEMU `10.0.2.2 + socat` 仅作为开发或 mDNS 不可用时的回退路径。

#### 发现与互连的实施前置条件

本阶段实现必须同时包含以下能力，不能只完成 WebSocket 消息处理：

1. **Shu 服务发布**：启动时发布、停止时撤销 `_xuanji-shu._tcp`，TXT 中的协议、路径、cluster/site 与实际服务一致。
2. **原生发现链路**：等待 DHCP、查询并解析服务、校验元数据、未发现时退避、连接失败后重新解析地址。
3. **壳页面入口**：使用 loopback httpd 托管壳页面并传递 `?ws=`，禁止依赖 file URL query。
4. **稳定身份与契约**：持久 `device_id`，原生生成 `boot_id`，注册携带 `last_input_seq`；Shu 的 DeviceHello DTO 必须同步支持这些字段。
5. **ready 握手**：Shu UPSERT DeviceRecord、替换旧连接、返回授信角色/位置和初始显示策略；端侧收到 `device.ready` 后才接受业务 Session。
6. **断线恢复**：指数退避、Shu 重启与地址变化后的重连、新连接接管、失效连接消息拒绝、切换后完整 Snapshot。
7. **灭屏保活**：v1 心跳 ping/pong 不因灭屏停止，Shu 能区分 display_off 与半开连接，边云仍可主动唤醒投递。

第一阶段保持单 Shu；多 Shu 发现不构成高可用。WSS、真实背光/DPMS、Surface Patch、Action Broker、多 Agent 和完整多屏编排不属于本发现与互连阶段的前置条件。

### 12.2 在线、就绪和亮屏分离

默认低功耗状态为：

```text
online + ready + display_off + push_reachable
```

灭屏时：

- 关闭背光或 DSI/HDMI 输出。
- 释放**当前 Surface 的业务 UI 资源**（DOM、图片、视频、纹理），不保留 Session 缓存；壳进程本身保持存活——它是控制通道的宿主。
- 保持控制通道和心跳，不能误判离线。
- 保持约定唤醒源，网络唤醒默认可用。

WebProcess 冻结/降级等更深层的端侧功耗策略属于实现细节，协议只约束上述控制通道语义。

更深层 SoC/网络休眠属于后续独立能力，必须另行验证唤醒通道、重连和投递延迟。

### 12.3 边云控制灭屏

```text
surface.blank
  surface_id
  view_rev
  reason
  wake_mask
```

端侧灭屏、释放 UI 并返回 `surface.power_ack`。端侧不自行恢复上次业务页面。

### 12.4 两条唤醒路径

| 路径 | 触发来源 | 后续决策 |
|---|---|---|
| 本地输入唤醒 | 触控、按键、语音、接近传感器、GPIO 等 | 上报输入，由边云决定原端、其他端、多端或无显示动作 |
| 边云主动唤醒 | Session 更新、告警、任务结果、媒体投递、远程控制 | 直接下发完整 UI 和 `display:on`，端侧构建后亮屏并回执 |

本地唤醒后，端侧最多显示预装的中性系统页，不能自行选择应用、Session、历史页面或路由目标。

边云主动投递可携带 `priority/expires_at`。设备暂不可达时，由璇玑枢决定等待、用最新 Snapshot 替代旧增量、过期放弃或转投其他设备。

## 13. 离线、异常与恢复

| 情况 | 行为 |
|---|---|
| 云端不可达、璇玑枢可用 | 本地会话、设备控制和边缘 Agent 继续；云端 Session 标记降级 |
| 璇玑枢不可达 | 端侧只显示预装系统状态页；不恢复业务缓存 |
| 目标 Session 不存在 | 返回明确错误，不猜测性切换到相似 Session |
| 目标 Surface 不存在 | 璇玑枢选择回退 Surface 并记录原因 |
| `input_seq` 落后 | 不执行旧输入对应的自动切换 |
| `view_rev/base_view_rev` 失配 | 拒绝旧画面或请求当前 Surface 全量重同步 |
| Session 权限变化 | 璇玑枢更新可展示内容并撤销不允许的动作入口 |
| Action 状态未知 | 查询动作状态，不盲目重试执行 |

重连后，璇玑枢直接下发当前 Surface 的完整 Snapshot，端侧不依赖业务缓存恢复。

后台消息治理由璇玑枢完成：前台显示优先，后台状态可合并降频，但 `ack/action.result` 不得因限流丢失。高优先级事件是否主动唤醒由边云策略决定。

## 14. 安全与权限边界

> 2026-12-04 规划说明：第 1 条是现行展示边界，不是 WPE 的能力上限，也不是平台永久排除生成页面。下一步在受控开发环境中接受模型生成 HTML/CSS/必要的 JavaScript，以验证展示上限；该路线需另行设计页面载荷、资源加载、容器生命周期与回执，不改变 surface 校验或让端侧执行任意页面。详见[阶段路线图](roadmap.md#下一步产品重点生成式-web-展示上限验证)和[枢参考架构 §3.4](shu-deployment-reference.md#34-生成式-web-展示链路下一步规划)。展示表达放开，不等于放开设备、业务动作或凭证访问权限。

1. 当前组件树路径中，端侧不执行模型生成的任意 HTML/JavaScript，只渲染白名单组件。
2. Agent 不直接访问硬件，所有动作经过璇玑枢 Action Broker。
3. 设备 ID、位置和角色必须由可信注册与凭证体系支撑。
4. 高风险动作根据授信设备档案、资源范围和用户确认执行。
5. 确认必须绑定原始 Action、权限范围、当前显示版本和幂等 ID。
6. 端侧缓存缺失不影响审计：Session、Action 和投递结果由璇玑枢持久记录。
7. 主动唤醒和跨设备展示必须有明确权限、优先级、过期和审计策略。

## 15. 验收要求

| 场景 | 验收重点 |
|---|---|
| mDNS 服务发现 | 无预置 Shu IP 可发现 `/ws/v1`；地址变化后重连可重新解析 |
| 未发现/多实例发现 | 系统页与退避重试正确；按 cluster/site 和稳定优先级选择，不随实例抖动跳变 |
| 启动自动注册 | 无人工配置进入 `ready`，设备、角色、位置和 Surface 正确 |
| 重复连接/设备重启 | 正确清理旧连接，不生成重复设备 |
| 空闲灭屏 | UI 资源释放，控制通道和心跳保持 |
| 本地输入唤醒 | 正确识别来源设备，由边云决定展示目标 |
| 边云主动唤醒 | 无本地输入也可投递完整 UI、亮屏并收到回执 |
| 快速 A/B 输入 | 旧 `input_seq/view_rev` 不覆盖新画面 |
| 主动投递过期 | 超过 `expires_at` 后不再唤醒显示 |
| 灭屏期间 Action 完成 | 结果在边云保存，按策略决定是否唤醒 |
| 多设备协同 | 来源、展示目标和动作资源可分别位于不同设备 |
| 多屏独立显示 | 各 Surface 的 Session 和 `view_rev` 独立 |
| 弱网与重连 | 重连后直接获取当前完整 Snapshot |
| 内存回收 | 切换和灭屏后旧 UI 资源释放 |

必须分别测量并记录 P95/P99：

```text
设备启动 → device.ready
本地输入 → 目标 UI 首帧上屏
边云主动投递 → 目标设备亮屏并首帧上屏
surface.blank → 实际灭屏
灭屏 → 主动投递 → 完成唤醒
```

当前设计只要求协议具备完整测量点，不设未经验证的固定延迟承诺。

## 16. 分阶段演进

### v0.1：保持冻结

- 保留当前极简协议，不增加 Session、Surface、设备位置或功耗字段。
- pong 单播和测试补强作为实现 bugfix 单独处理。
- 后续通过 `default Session + main Surface` 兼容旧端。

### 下一阶段：设备与 Surface 基线

- 版本和能力协商。
- 自动注册和 `device.ready`。
- 单连接、当前 Surface、完整 Snapshot。
- `view_rev/input_seq` 防乱序。
- `surface.switch/patch/blank/ack`。
- 灭屏低功耗与边云主动唤醒。

### 再下一阶段：Session 与多设备编排

- 璇玑枢热 Session 和生命周期。
- 输入来源、展示目标、动作资源分离。
- 多 Surface、多屏任务视图。
- Agent Run、Action、权限和审计。
- Session 预构建和切换延迟优化。

### 生成式 Web 展示上限验证（2026-12-04 新增优先方向）

- 以科幻式实时交互工作空间为体验目标，已有端枢闭环之上优先跑通模型生成页面/场景、枢托管与调度、WPE + WebGL 实时渲染；不以逐项补齐自定义组件或引入复杂 Agent 框架为前提，不以视频替代三维展示与交互。
- 新展示载荷与资源获取单独设计，保留 Session/Surface 归属、版本防串场、亮灭屏、过期、重连与展示回执；不覆盖现有组件树字段和 patch 语义。制品来源不绑定单一生成实现，协议只约束制品、版本与回执语义，不表达生成过程。
- 受控原型环境先接受生成页面表达，以模型驱动的三维分析工作台验证视角控制、部件拾取、面板联动与后续修改；相机/动画在端侧执行，模型不逐帧参与。QEMU 验证链路与兼容，硬件加速 WPE 验证视觉与性能上限；设备与业务动作仍走枢的权限和执行链路。
- 在实现前确认页面制品、展示封装、桥接来源/当前实例校验、首帧/失败回执、容器故障恢复、WebGL 资源回收与端侧无业务缓存语义；采用 G0–G4 的实施顺序，产品化的来源隔离、代码发布、能力协商和降级根据验证结果收敛，详见[阶段路线图](roadmap.md)和[枢参考架构 §3.4.1](shu-deployment-reference.md#341-首轮设计决策与实施落点)。

- 页面实时数据（采集值进入已加载页面）尚未实现；拟议的 `page.subscribe` /
  `page.data`、宿主中继与 `scene_spec` 数据绑定为草案，见
  [页面实时数据链路（草案）](page-data-feed.md)。草案不改变现有协议语义。

### 后续生态适配

- A2UI 声明式 UI（2026-12-07 决策：**采用 A2UI v1.0 为 2D 组合语言**；裁决原则为授信/边界/契约冲突优先以 A2UI 为准、无法覆盖再自研，见[显示组合架构 §8](display-composition.md)。本节是后续生态适配规划，不改变现行协议语义。）
- AG-UI 风格 Agent Run 事件。
- MCP 工具与 MCP Apps 适配。
- 更深层硬件休眠和其他唤醒通道。

## 17. 最终边界

> **端侧是在线、可唤醒、无业务缓存的显示与输入终端；璇玑枢统一管理 Session、状态、动作、设备和 Surface。任何时刻是否亮屏、点亮哪块屏、进入哪个 Session，都由边云根据任务需要和输入来源决定。**
