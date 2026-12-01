# 璇玑 UI 协议 v0.1

壳页面（常驻 SPA）与云端（璇玑宸/璇玑枢）之间的数据契约。本协议是平台最重要的接口资产：**端侧镜像低频更新，页面内容由云端高频下发**——协议演进必须向前兼容。

相关文档：[架构与实现方案](architecture.md) · [阶段路线图](roadmap.md)

## 设计原则

1. **服务器是单一真源**：端侧只是平台状态的投影。任何冲突以服务器 `push` 为准。
2. **乐观 UI**：端侧交互立即本地渲染（<1 帧），异步回传，服务端确认后才算落库；超时回滚到服务器真源。
3. **增量优先**：状态变更只广播 patch，端侧只更新受影响的 DOM 节点。
4. **连接可降级**：WebSocket 断开时壳页面照常渲染（本地兜底态），恢复后自动重连并重同步。UI 可用性不依赖云端在线。
5. **只增不改**：消息字段只新增不修改语义；`welcome.ver` 携带协议版本，端侧不认识的 `type` 忽略。

## 传输

- WebSocket，路径 `/ws`，文本帧，UTF-8 JSON。所有消息必含 `"type"` 字段。
- 服务端可主动推送；客户端可随时发送。请求-响应通过 `id`/`seq` 关联（发起方生成）。
- 心跳：应用层 `ping`/`pong`（5s 周期，兼作下行 RTT 测量）；传输层 RFC 6455 control frame 由库处理。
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
| `welcome` | 建连即推；响应 `hello`/`resync` | `{ver, state, ts}` 全量状态快照 |
| `ack` | 对端侧 `op` 的确认（广播给所有端） | `{id, ok, t(回显), svr}` |
| `push` | 状态变更广播（增量 patch + 全量兜底） | `{patch, state, ts}` |
| `pong` | 响应 `ping` | `{id, t(回显)}` |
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
