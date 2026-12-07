# 页面实时数据链路（草案）

> 2026-12-06 草案：当前生成页面是**一次性静态制品**，页面加载后不接收实时
> 采集数据。本文定义拟议的链路、契约、生命周期与实施切片，**尚未实现**，
> 不代表现有协议或端侧已支持。相关：[场景模板与 scene_spec](scene-templates.md) ·
> [枢参考架构 §3.4](shu-deployment-reference.md#34-生成式-web-展示链路下一步规划) ·
> [Session/Surface 协议 §16](session-surface-protocol.md#生成式-web-展示上限验证2026-12-04-新增优先方向) ·
> [路线图](roadmap.md)。

## 1. 现状与缺口

当前链路是**快照式**的：

```
scene_spec / page_draft → validate/build → POST /v1/artifacts
→ surface.switch{PageView.src} → iframe 加载 → 之后只响应本地指针交互
```

页面加载后没有数据入口。具体缺口：

| 环节 | 现状 | 缺口 |
|---|---|---|
| 采集源 → 枢 | 无数据接入路径 | 需要 ingest 与数据源适配 |
| 枢 → 设备 | 设备 WS 只接受 `surface.switch/patch/blank`、pong、device.ready | 需要按当前展示订阅的数据消息 |
| 设备壳 → 页面 | 只有页面 → 壳的单向诊断标记 `xuanji-page-marker` | 需要壳 → 页面的数据通道 |
| 页面数据绑定 | `scene_spec` 只有静态值；`telemetrySeed` 是模板内正弦模拟（`scene_template.py`） | 需要声明式 bindings 与运行时更新 |
| 生命周期 | 无订阅概念 | 需要切换/灭屏/重连/旧视图的取消与丢弃语义 |

现有两条"看起来像实时"的机制都不是真实采集：

- `telemetrySeed` + 本地正弦曲线：纯前端模拟，刷新后不保留。
- 共享计数 / `surface.patch`：更新的是 PageView **之外**的声明式 UI；PageView
  作为根节点时是全屏页面模式，没有同级面板。

## 2. 目标与非目标

**目标**

- 采集值在**不重载页面**的前提下更新已生成页面的状态、指标与后续图表。
- 数据只进受信模板的**声明式绑定**，不执行页面外代码、不引入任意网络访问。
- 与 `session_id` / `view_rev` / `run_id` 关联：旧视图、旧页面、断线后的迟到
  数据被丢弃，控制通道不受影响。
- 无数据时页面保持静态或本地模拟，不因数据源故障而不可用。

**非目标（v1 明确不做）**

- 页面自行连接采集源或任意 URL；页面仍然只允许 import 锁定引擎。
- 用实时数据改变几何、部件数量、布局或配色（这些属于重新生成/新制品版本）。
- 视频流、逐帧模型推理、多人同步编辑、历史数据持久化与回放。
- 对页面暴露凭证、业务动作或管理接口。

## 3. 总体链路（宿主中继）

```
采集源 ──ingest──> 枢（数据源适配 + 订阅注册 + 限频/合并）
                     │  按 (device, surface, session, view_rev) 订阅
                     ▼
设备 WS  page.data {session_id, view_rev, run_id, feed, seq, values}
                     │
                     ▼
设备壳（当前 PageView iframe 的宿主）
  - 校验来源/当前视图/体积/类型/seq
  - 只转发给当前 iframe
                     │  postMessage xuanji-page-data
                     ▼
受信场景模板（数据型绑定）
  - 更新 status / metrics / 图表
  - 丢弃过期 seq；不改变空闲静止策略
```

选择宿主中继而不是页面直连，原因：

1. PageView iframe 是 sandbox opaque origin，且生成策略禁止外部资源；宿主中继
   是唯一与现有安全边界一致的路径。
2. 枢已经掌握 Session/Surface/version 语义，可以按当前视图授权、限频和清理。
3. 页面不接触凭证，数据源地址与鉴权留在枢侧。

## 4. 契约草案

### 4.1 枢 → 设备：`page.data`

```json
{
  "type": "page.data",
  "device_id": "panel-1",
  "boot_id": "boot-a",
  "surface_id": "main",
  "session_id": "sess-...",
  "view_rev": 42,
  "run_id": "a1b2c3...",
  "feed": "energy.core",
  "seq": 17,
  "ts": "2026-12-06T10:30:12.345Z",
  "values": {"output": 96.4, "temperature": 41.2, "status": "稳态"}
}
```

| 字段 | 约束 |
|---|---|
| `session_id` / `view_rev` | 必须匹配设备当前展示；不匹配即丢弃 |
| `run_id` | 生成该页面的 run，用于排查与 provenance 关联 |
| `feed` | `^[a-z0-9][a-z0-9-]{0,31}\.[a-z0-9][a-z0-9-]{0,31}$`，页面订阅的允许列表内 |
| `seq` | 按 `(session_id, view_rev, feed)` 单调递增；只用于排序，允许跳号 |
| `values` | 单层对象，≤32 键；值为有限数字/布尔/≤128 字符字符串；禁止嵌套对象、代码、URL |
| 整条消息 | ≤8 KiB UTF-8；服务端按 feed 合并为最新值，≤10 Hz |

服务端合并策略是 **latest-wins**：同一 feed 在刷新周期内只保留最新一组值，
不排队；发送缓冲拥塞时丢值而不是阻塞 surface 消息。

### 4.2 设备 → 枢：`page.subscribe` / `page.unsubscribe`

页面加载完成后由模板推导出需要的数据源，经壳转发：

```
页面 → 壳    {type:"xuanji-page-subscribe", feeds:["energy.core"]}
壳   → 枢    {type:"page.subscribe", device_id, boot_id, surface_id,
              session_id, view_rev, feeds:["energy.core"]}
枢   → 壳    {type:"page.subscribe.rejected", reason:"stale_view|unknown_feed|too_many_feeds"}
```

- `feeds` ≤8 个；壳校验来源必须是当前 `pageFrame`，否则忽略。
- 枢按当前 `session_id/view_rev` 与 feed 允许列表授权；视图已变化则拒绝。
- `page.unsubscribe` 为可选优化；壳在 iframe 替换、灭屏、断线时尽力发送，
  枢也必须在视图变化或连接断开时自动取消。
- v1 不设计逐条数据 ACK；数据是幂等的最新值语义。

### 4.3 壳 → 页面：`xuanji-page-data`

```json
{
  "type": "xuanji-page-data",
  "feed": "energy.core",
  "seq": 17,
  "ts": "2026-12-06T10:30:12.345Z",
  "values": {"output": 96.4, "temperature": 41.2, "status": "稳态"}
}
```

- 壳只向当前 `pageFrame.contentWindow` 发送，载荷先按 4.1 的约束校验。
- 目标 origin 只能是 `*`（iframe 为 opaque origin），因此页面侧必须用
  `ev.source === window.parent` 并再次校验 `type/feed/seq/values`；不信任来源文本。
- 页面按 `(feed)` 记录最后 `seq`，`seq <= last` 直接丢弃。

### 4.4 scene_spec 数据绑定（v1 范围）

模型在生成时只声明**绑定**，不携带实时值：

```json
{
  "panels": {
    "parts": {
      "core": {
        "status": "主反应腔运行中",
        "statusSource": "energy.core.status",
        "metrics": [
          {"label": "输出能量", "value": 96.4, "unit": "%",
           "source": "energy.core.output"},
          {"label": "温度", "value": 41.2, "unit": "°C",
           "source": "energy.core.temperature"}
        ]
      }
    }
  }
}
```

约束与语义：

- `source` / `statusSource` 格式为 `<feed>.<field>`；feed 名从绑定中自动推导，
  页面据此发送订阅。
- `value` 保留为**首帧回退值**；收到数据前显示静态值或本地模拟。
- v1 只允许更新 `status` 和 `metrics[].value`；图表绑定、部件显隐/颜色变化
  留给后续版本（后者需要重新生成，不进入实时通道）。
- `validate_scene_spec()` 增加格式、重复、数量和"只允许数据"校验；未知字段
  仍拒绝。

### 4.5 相关性、过期与错误

| 事件 | 行为 |
|---|---|
| `view_rev` 不匹配当前视图 | 壳丢弃，不回退、不重试 |
| `session_id` 不匹配 | 丢弃 |
| `seq <= last`（同 feed） | 页面丢弃 |
| `seq` 跳号 | 接受最新值；不做补发/重放 |
| feed 未订阅 / 未知 | 枢拒绝订阅或停止推送 |
| 数据源断开 | 枢取消推送；页面保留最后值，静态显示 |
| 壳/页面崩溃 | 控制通道与 Surface 恢复流程不受影响；重新加载后重新订阅 |

## 5. 订阅生命周期

```
PageView 上屏/ACK
  → 页面 READY 后发送订阅
  → 壳校验并携带当前 session/view_rev 转给枢
  → 枢授权、注册，按 tick 推送
  → surface.switch / patch / blank / iframe 替换 / WS 断开 → 取消
```

- **创建**：页面必须等 `XUANJI_PAGE_READY` 之后再订阅，避免把首帧渲染与
  数据通道耦合。
- **更新**：同一视图内订阅只需一次；页面内部切换选中部件不改变订阅集合。
- **取消**：视图变化、灭屏、页面替换、连接断开、订阅超时；枢侧为准，
  壳侧卸载只是尽力优化。
- **重连**：壳在 `surface.resync`/重新 ready 后重新订阅；枢在下一个 tick
  发送当前最新值，不补历史。
- **背压**：每 feed 限频合并；总预算按设备约束；surface 控制消息优先级高于
  数据消息。

## 6. 安全边界

- **数据型**：`values` 只允许数字/布尔/短字符串，禁止 HTML/JS/URL/嵌套对象；
  壳与模板双重校验。
- **宿主中继**：页面不直连采集源，不接触凭证；枢负责源鉴权与允许列表。
- **来源校验**：壳只接受当前 `pageFrame` 的订阅消息，只向当前 iframe 转发
  数据；页面只接受 `window.parent` 的消息。
- **视图绑定**：`session_id + view_rev` 防止旧页面/旧回调串场；迟到数据丢弃。
- **失败隔离**：数据通道任何错误不得影响控制通道、亮灭屏、重连和 Surface
  回执；数据源故障时页面降级为静态/模拟。
- **制品不变**：实时值不写回页面制品，制品仍不可变、内容寻址、可复现。
- **能力协商**：设备在 `device.hello.capabilities` 声明 `page.data`；旧壳或
  未声明能力的设备不启用推送，页面按无数据模式运行。

## 7. 生成与 provenance

- 提示词新增：优先使用 `source`/`statusSource` 声明绑定；没有真实数据源时保留
  静态回退值；禁止把采集值写死为"实时"。
- `validate_scene_spec()` 校验绑定表达式与引用部件，保持"只允许数据"。
- provenance 记录 **feed 契约版本与 feed 名称**，不记录实时值；页面制品仍可按
  profile/模板/引擎复现，实时数据只属于当时会话。

## 8. 实施切片与验收

| 切片 | 内容 | 验收 |
|---|---|---|
| **A：端到端骨架** | 契约文档 + 壳订阅/转发 + 模板监听 + 共享计数作为首个真实 feed（离线确定性源） | 计数递增后面板数值/曲线在不重载页面的情况下更新；`view_rev` 变化后旧数据被丢弃；灭屏/切换后停止更新；控制链路无回归 |
| **B：枢侧接入** | ingest 适配器、订阅注册、允许列表、限频与合并、断连清理 | 多 feed 并发、限频生效、断开自动取消、控制消息不受数据洪峰影响 |
| **C：生成绑定** | `source/statusSource` 校验、prompt、provenance feed 记录 | 模型生成的页面声明绑定并在无数据时回退静态值；非法绑定被拒绝 |
| **D：生命周期与性能** | 重连/旧视图/背压/资源回收 e2e；硬件性能 | 迟到数据不串场、重连恢复最新值、数据停止后无持续绘制、面板更新延迟达标 |

初始预算（待实测校准，不是承诺）：每 feed ≤10 Hz、整条 ≤8 KiB、每页 ≤8 feed、
单次更新从枢发出到页面绘制 p95 ≤100 ms（不含采集源延迟）。

## 9. 待定问题

- feed 命名与允许列表的归属：按模板、按 profile 还是枢侧全局注册表？
- 采集源适配范围：首批只接共享计数/测试源，还是直接做 HTTP/MQTT/Modbus？
- 是否允许数据驱动有限的动画参数（如高亮强度），还是严格限定 status/metrics？
- 是否需要在 e2e 中记录一小段数据用于回放，以及隐私/留存策略。
- 多屏/多设备订阅同一 feed 时的扇出与预算分配。
- 旧壳灰度：能力开关放在壳配置、设备 hello，还是枢侧策略。

## 10. 与现有文档的关系

- 协议语义：新消息属于**新增展示载荷**，不改变 `surface.switch/patch/blank`
  与 `PageView` 的既有字段；落地前需在
  [Session/Surface 协议](session-surface-protocol.md) 中单独确认。
- 模板契约：`scene_spec` 的绑定字段需同步更新
  [场景模板与 scene_spec](scene-templates.md) 与 `validate_scene_spec`。
- 生成资产：feed 契约与绑定版本属于生成契约的一部分，随
  [§3.4.2 生命周期](shu-deployment-reference.md#342-生成配置生成契约与页面制品的生命周期)
  共同版本化；页面制品本身不包含实时数据。
- 显示组合：A2UI、`Scene3D`、`VideoWall`/overlay 的宿主组件与显示级合成边界见
  [显示组合架构（草案）](display-composition.md)。
