# XuanJi Shu（璇玑·枢）

端侧核心垂直切片：设备注册（`/ws/v2`）、版本化 Surface 展示、Agent 工单闭环、
自动灭屏与边云主动投递。本包用 [uv](https://docs.astral.sh/uv/) 管理，独立于
Buildroot 构建体系，宿主机即可完整运行与测试。

## Linux 快速运行

```bash
uv run --project shu xuanji-agent    # Agent 工作进程（默认 127.0.0.1:8001）
uv run --project shu xuanji-shu      # Shu 服务（默认 127.0.0.1:8000）
uv run --project shu pytest -q       # 全量测试
curl -fsS http://127.0.0.1:8000/health   # 换成实际 SHU_PORT 后探活
```

注意：Shu 的默认端口是 **8000**（`SHU_PORT`，见下表）。仓库根 Makefile 里
`make mock`（`MOCK_PORT`，默认 8080）跑的是 M2 阶段的旧 chen-mock 探针服务，
8080 不是 Shu 的端口。

或使用仓库根 Makefile 的等价目标：`make shu-run`、`make agent-run`、`make shu-test`。

## 配置（环境变量）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SHU_DB_PATH` | `xuanji-shu.db` | SQLite 路径（`:memory:` 为内存库） |
| `SHU_AGENT_URL` | `http://127.0.0.1:8001` | Shu 调用 Agent 工作进程的地址 |
| `SHU_AGENT_TIMEOUT_S` | `25` | Shu→Agent 工作进程超时秒数；必须大于 Agent 内部 LLM provider 预算（20s），否则真实模型的慢响应会被误判为服务不可用 |
| `SHU_HOST` | `127.0.0.1` | 监听地址 |
| `SHU_PORT` | `8000` | Shu 服务端口 |
| `SHU_AGENT_PORT` | `8001` | Agent 工作进程端口 |
| `SHU_IDLE_SECONDS` | `300` | Surface 无活动自动灭屏的超时秒数 |

## Agent 模型 Provider

Agent 工作进程通过环境变量选择外部模型（`XUANJI_` 前缀优先于原生
`ANTHROPIC_*` / `OPENAI_*`）：`XUANJI_ANTHROPIC_AUTH_TOKEN`（Bearer 网关）
或 `XUANJI_ANTHROPIC_API_KEY`（官方 API，二选一）、`XUANJI_ANTHROPIC_MODEL`、
`XUANJI_ANTHROPIC_BASE_URL`，以及 `XUANJI_OPENAI_API_KEY` /
`XUANJI_OPENAI_MODEL` / `XUANJI_OPENAI_BASE_URL`。均未配置时走离线确定性回退。

注意：`XUANJI_ANTHROPIC_DISABLE_THINKING=true` **仅用于在思考模式下拒绝
强制 `tool_choice` 的兼容网关**（个别网关需要禁用思考才能走 tool 调用路径）。
对官方 Anthropic API 默认不要设置——官方行为不需要它。

## 通道

- `GET /health`：探活，返回设备数。
- `WS /ws/v2`：端侧唯一通道。设备 `device.hello` 注册并接收
  `surface.switch / surface.patch / surface.blank / surface.ack` 回执；
  断线重连后 `device.hello` 会重放当前完整 Snapshot（不重放 patch 历史）。
- 设备能力协商：`device.hello.capabilities` 声明设备可消费的下行为白名单
  （`page.view` / `page.a2ui` / `webgl` / `touch`）。枢只向 agent 宣告与设备
  能力取交集后的产物集；缺 `page.view` 的设备产出页面制品时降级为专用提示
  而非笼统服务错误。未上报或空列表视为全能力（旧设备不降级）。
  见协议 §12.5。
- `POST /v1/surfaces/{surface_id}/blank`：管理入口，灭屏。body：
  `{"wake_mask": ["network"], "reason": "idle"}`。返回/推送 `surface.blank`。
- `POST /v1/surfaces/{surface_id}/present`：管理入口，边云主动投递。body：
  `{"event_id", "session_id", "ui", "display", "expires_at", "priority"}`。
  复用 `SurfaceManager` 的完整 Snapshot 路径，经现有 `/ws/v2` 推送通道下发
  一条 `surface.switch`；`expires_at` 已过期时返回 410 且零下发
  （不写库、不推送）。设备离线时快照留在 Store，重连即重放；若重连时
  已过 `expires_at`，则不下发快照而是下发 `surface.blank`（过期内容
  不再点亮屏幕，协议 §12.4“过期放弃”）。

## 灭屏与唤醒语义

- 设备注册即可空闲灭屏：从未显示过 UI 的 Surface 也能创建首个 blank 版本。
- 设备输入触发的 `surface.switch` 恒带 `display: "on"`——灭屏后的本地输入
  必须点亮屏幕，不会继承 blank 态的 `off`。
- 重复 blank 幂等：Surface 已灭时不再递增 `view_rev`，也不产生无意义的
  画面跳变；下一次真实变更（present / 输入唤醒）仍按既有规则继续递增。
- `IdlePowerPolicy` 只记录每个 Surface 的最近活动时间（注册、输入、主动
  显示都会刷新），FastAPI lifespan 每秒调度一次 `expire_idle(now)`，
  对超时且未处于 blank 状态的 Surface 下发 `surface.blank`（保留
  `network` 唤醒源）。灭屏后控制连接保持不断，边云可随时 `present` 唤醒。

## 安全

管理入口（`blank` / `present`）与 `/ws/v2` 默认只监听 `127.0.0.1`。
生产部署必须置于带认证的反向代理之后，切勿直接暴露到公网。

## 代码布局

- `src/xuanji_shu/app.py`：FastAPI 应用、`/ws/v2` 循环、管理入口与推送通道。
- `src/xuanji_shu/orchestrator.py`：输入编排与降级策略（唯一决策点）。
- `src/xuanji_shu/surfaces.py`：`view_rev` 版本化与 Snapshot/blank 状态机。
- `src/xuanji_shu/power.py`：`IdlePowerPolicy`（显式时间，测试不依赖真实等待）。
- `src/xuanji_shu/agent_client.py` / `agent_app.py` / `agent_runtime.py`：Agent 侧。
- `src/xuanji_shu/cli.py`：`xuanji-shu` / `xuanji-agent` 入口。
- `tests/`：协议、注册、Surface、Agent、编排与端到端集成测试。
