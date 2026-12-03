# 璇玑枢垂直切片 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在当前 Linux 环境实现并验证一个可运行的璇玑枢垂直切片：设备注册、当前 Surface、完整 UI Snapshot、受约束 AgentDecision、WebSocket 切换/回执，以及灭屏和边云主动唤醒。

**Architecture:** 新增独立 `shu/` Python 项目。`xuanji-shu` 是 FastAPI 模块化单体，拥有设备、Session、Surface 和状态；`xuanji-agent` 是独立 FastAPI Worker，只把 AgentRequest 转为 AgentDecision。端侧协议使用新 `/ws/v2`，既有 v0.1 mock、Buildroot 和 QEMU 配置保持不变。

**Tech Stack:** Python 3.11+、FastAPI、Pydantic v2、httpx、uvicorn、SQLite（stdlib `sqlite3`）、pytest、uv。

## Global Constraints

- 当前实现和全部自动测试必须在 Linux 上运行；不得依赖 `launchd`、macOS Keychain 或 macOS 专有路径。
- `docs/session-surface-protocol.md` 与 `docs/shu-deployment-reference.md` 是架构依据；`docs/ui-protocol.md` 的 v0.1 消息定义不变。
- 端侧无 Session/UI/业务缓存；Shu Core 是 Session/State/Surface 真源。
- 端侧只接收当前 Surface 的 `surface.switch/patch/blank`，后台 Session 不广播到端侧。
- `input_seq` 在 `boot_id` 内单调；`view_rev` 在每个 Surface 当前控制流内单调，重连后以完整 Snapshot 建立新起点。
- Agent 不直接访问硬件，不直接发送 Surface 指令，不持有设备凭证。
- OpenClaw、LangGraph、多 Agent、Home Assistant、多设备路由和真实硬件动作适配不进入本垂直切片。
- 外部模型默认使用 Anthropic Messages API；OpenAI-compatible Provider 用于兼容服务。所有外部 HTTP 测试必须使用 mock，禁止依赖真实 API Key 或公网。
- 默认模型调用超时 20 秒，内部 Agent Worker 调用超时 2 秒；失败时 Shu 返回确定性错误 UI，不执行动作。
- 只将本任务明确列出的文件加入提交，禁止加入 worktree 工具注入的 `.bashrc`、`.claude/` 等未跟踪文件。

## File Structure

```text
shu/
├── pyproject.toml                  # 独立依赖、CLI 和 pytest 配置
├── .gitignore                      # 排除 .venv、缓存和本地 DB
├── README.md                       # Linux/macOS 通用开发与运行说明
├── src/xuanji_shu/
│   ├── __init__.py                 # 包入口
│   ├── contracts.py                # 全部线路消息和 Agent DTO
│   ├── store.py                    # SQLite WAL、设备/Session/Surface 持久化
│   ├── registry.py                 # 设备注册与 ready
│   ├── surfaces.py                 # view_rev、Snapshot/Patch/Blank/Ack
│   ├── power.py                    # 可测试的空闲灭屏策略与调度
│   ├── ui.py                       # 白名单 UI Snapshot 构建
│   ├── agent_client.py             # Shu → Agent Worker 的 HTTP 接口
│   ├── orchestrator.py             # 输入 → AgentDecision → Surface
│   ├── app.py                      # Shu FastAPI、/ws/v2、健康与管理入口
│   ├── agent_runtime.py            # 确定性 Runtime 与 Provider 选择
│   ├── model_provider.py           # Anthropic/OpenAI-compatible Provider
│   ├── agent_app.py                # Agent Worker FastAPI
│   └── cli.py                      # xuanji-shu / xuanji-agent
└── tests/
    ├── __init__.py
    ├── helpers.py                  # make_request 与 HTTP Mock 工厂
    ├── test_contracts.py
    ├── test_registry.py
    ├── test_surfaces.py
    ├── test_agent_runtime.py
    ├── test_model_provider.py
    ├── test_orchestrator.py
    └── test_integration.py
```

---

### Task 1: 独立项目与协议 DTO

**Files:**
- Create: `shu/pyproject.toml`
- Create: `shu/.gitignore`
- Create: `shu/src/xuanji_shu/__init__.py`
- Create: `shu/src/xuanji_shu/contracts.py`
- Create: `shu/tests/__init__.py`
- Create: `shu/tests/helpers.py`
- Test: `shu/tests/test_contracts.py`

**Interfaces:**
- Produces: `DeviceHello`、`InputEvent`、`AgentRequest`、`AgentDecision`、`UiIntent`、`SurfaceSwitch`、`SurfaceAck`。后续任务只通过这些 Pydantic 类型传参。

- [ ] **Step 1: 写失败测试**

```python
from xuanji_shu.contracts import AgentDecision, DeviceHello, InputEvent


def test_device_hello_rejects_empty_device_id():
    try:
        DeviceHello(device_id="", boot_id="b1", role="control", surfaces=["main"])
        assert False, "empty device_id must fail"
    except ValueError:
        pass


def test_agent_decision_is_structured():
    decision = AgentDecision(
        session_id="s1", run_id="r1", message="ok",
        ui_intent={"component": "TextPanel", "props": {"text": "ok"}},
    )
    assert decision.ui_intent["component"] == "TextPanel"
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run --project shu pytest shu/tests/test_contracts.py -q`
Expected: 因项目依赖和模块尚未建立而失败。

- [ ] **Step 3: 添加最小项目配置与 DTO**

`pyproject.toml` 声明 Python `>=3.11`，运行依赖为 FastAPI、uvicorn、httpx、Pydantic v2，dev 依赖为 pytest 和 pytest-asyncio，并注册：

```toml
[project.scripts]
xuanji-shu = "xuanji_shu.cli:run_shu"
xuanji-agent = "xuanji_shu.cli:run_agent"
```

DTO 至少包含：

```python
class DeviceHello(BaseModel):
    device_id: str = Field(min_length=1)
    boot_id: str = Field(min_length=1)
    role: Literal["control", "status", "media", "kiosk"]
    location_ref: str | None = None
    location_rev: int = Field(default=0, ge=0)
    surfaces: list[str] = Field(min_length=1)
    input_sources: list[str] = []
    wake_sources: list[str] = []


class InputEvent(BaseModel):
    event_id: str
    input_seq: int = Field(ge=1)
    device_id: str
    boot_id: str
    surface_id: str = "main"
    session_id: str | None = None
    text: str = Field(min_length=1)


class AgentRequest(BaseModel):
    session_id: str
    run_id: str
    device_id: str
    text: str
    allowed_tools: list[str] = []
    ui_catalog: list[str] = ["TextPanel", "Column", "Text", "Button"]


class AgentDecision(BaseModel):
    session_id: str
    run_id: str
    message: str
    ui_intent: dict[str, Any]
    presentation_request: dict[str, Any] | None = None
    action_request: dict[str, Any] | None = None
```

`tests/helpers.py` 定义后续测试显式导入的工厂：

```python
import httpx
from xuanji_shu.contracts import AgentRequest


def make_request(text: str) -> AgentRequest:
    return AgentRequest(session_id="s1", run_id="r1", device_id="panel-1", text=text)


def failing_transport() -> httpx.MockTransport:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("forced test failure", request=request)
    return httpx.MockTransport(fail)
```

`.gitignore` 排除 `.venv/`、`__pycache__/`、`.pytest_cache/` 和 `*.db*`。

- [ ] **Step 4: 运行测试并确认通过**

Run: `uv run --project shu pytest shu/tests/test_contracts.py -q`
Expected: 2 passed。

- [ ] **Step 5: 提交本任务**

```bash
git add shu/pyproject.toml shu/.gitignore shu/src/xuanji_shu/__init__.py shu/src/xuanji_shu/contracts.py shu/tests shu/uv.lock
git commit -m "feat(shu): add protocol contracts and Python project"
```

### Task 2: SQLite 设备注册与 Session 真源

**Files:**
- Create: `shu/src/xuanji_shu/store.py`
- Create: `shu/src/xuanji_shu/registry.py`
- Test: `shu/tests/test_registry.py`

**Interfaces:**
- Consumes: Task 1 `DeviceHello`。
- Produces: `Store(path)`、`DeviceRegistry.register(hello, connection_id) -> dict`、`Store.create_session(device_id, session_id=None) -> str`、`Store.get_session(session_id) -> dict`。

- [ ] **Step 1: 写注册与重启恢复测试**

```python
def test_register_is_idempotent_and_boot_is_tracked(tmp_path):
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    hello = DeviceHello(device_id="panel-1", boot_id="b1", role="control", surfaces=["main"])
    first = registry.register(hello, "c1")
    second = registry.register(hello, "c2")
    assert first["type"] == second["type"] == "device.ready"
    assert store.get_device("panel-1")["connection_id"] == "c2"
    assert store.count_devices() == 1


def test_session_is_persisted(tmp_path):
    store = Store(tmp_path / "shu.db")
    session_id = store.create_session("panel-1", "session-1")
    assert store.get_session(session_id)["status"] == "active"
```

- [ ] **Step 2: 确认测试失败**

Run: `uv run --project shu pytest shu/tests/test_registry.py -q`
Expected: `ModuleNotFoundError: xuanji_shu.store`。

- [ ] **Step 3: 实现 SQLite WAL 与注册**

使用 stdlib `sqlite3`，初始化 `PRAGMA journal_mode=WAL` 和外键。`Store` 在同一个实例内持有单连接（`check_same_thread=False`）和 `threading.RLock`，使 `:memory:` 测试与 FastAPI 请求看到同一数据库。建立 `devices`、`sessions`、`surfaces`、`events` 表；`register()` 使用 UPSERT 更新 `boot_id/connection_id/last_seen`，同一 `device_id` 不插入重复行。

- [ ] **Step 4: 验证测试**

Run: `uv run --project shu pytest shu/tests/test_registry.py -q`
Expected: 2 passed。

- [ ] **Step 5: 提交**

```bash
git add shu/src/xuanji_shu/store.py shu/src/xuanji_shu/registry.py shu/tests/test_registry.py
git commit -m "feat(shu): persist device registration and sessions"
```

### Task 3: Surface 完整 Snapshot、版本与灭屏

**Files:**
- Create: `shu/src/xuanji_shu/ui.py`
- Create: `shu/src/xuanji_shu/surfaces.py`
- Test: `shu/tests/test_surfaces.py`

**Interfaces:**
- Consumes: Task 2 `Store`。
- Produces: `build_snapshot(ui_intent, message) -> dict`、`SurfaceManager.switch(...) -> dict`、`patch(...) -> dict`、`blank(...) -> dict`、`ack(surface_id, view_rev) -> bool`、`resync(surface_id) -> dict`。

- [ ] **Step 1: 写版本和主动唤醒测试**

```python
def test_switch_blank_and_server_wake_are_ordered(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    first = manager.switch("main", "s1", ui={"component": "TextPanel"}, display="on")
    blank = manager.blank("main", wake_mask=["network"])
    wake = manager.switch("main", "s2", ui={"component": "TextPanel"}, display="on")
    assert (first["view_rev"], blank["view_rev"], wake["view_rev"]) == (1, 2, 3)
    assert wake["type"] == "surface.switch" and wake["display"] == "on"
    assert manager.ack("main", 2) is False
    assert manager.ack("main", 3) is True


def test_resync_returns_full_current_snapshot(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("main", "s1", ui={"component": "TextPanel"})
    assert manager.resync("main")["type"] == "surface.switch"
```

- [ ] **Step 2: 确认失败**

Run: `uv run --project shu pytest shu/tests/test_surfaces.py -q`
Expected: `ModuleNotFoundError: xuanji_shu.surfaces`。

- [ ] **Step 3: 实现 Snapshot 与版本**

`build_snapshot()` 只允许 `TextPanel`、`Column`、`Text`、`Button` 组件；未知组件抛出 `ValueError`。`switch/patch/blank` 在同一 SQLite 事务内递增 Surface `view_rev` 并保存当前完整 Snapshot。`ack` 仅接受当前版本；`resync` 返回完整 Snapshot，不返回 Patch 历史。

- [ ] **Step 4: 验证测试**

Run: `uv run --project shu pytest shu/tests/test_surfaces.py -q`
Expected: 2 passed。

- [ ] **Step 5: 提交**

```bash
git add shu/src/xuanji_shu/ui.py shu/src/xuanji_shu/surfaces.py shu/tests/test_surfaces.py
git commit -m "feat(shu): add versioned surface snapshots and power messages"
```

### Task 4: 独立 Agent Worker 与确定性降级

**Files:**
- Create: `shu/src/xuanji_shu/agent_runtime.py`
- Create: `shu/src/xuanji_shu/agent_client.py`
- Create: `shu/src/xuanji_shu/agent_app.py`
- Test: `shu/tests/test_agent_runtime.py`

**Interfaces:**
- Consumes: Task 1 `AgentRequest/AgentDecision`。
- Produces: `AgentRuntime.decide(request) -> AgentDecision`、`AgentClient.decide(request) -> AgentDecision`、Worker `POST /v1/agent/decide`、`GET /health`。

- [ ] **Step 1: 写结构化输出和失败降级测试**

```python
import pytest

from .helpers import failing_transport, make_request


@pytest.mark.asyncio
async def test_rule_runtime_returns_valid_decision():
    runtime = AgentRuntime(provider=None)
    decision = await runtime.decide(make_request("你好"))
    assert decision.ui_intent["component"] == "TextPanel"
    assert "你好" in decision.message


@pytest.mark.asyncio
async def test_agent_client_rejects_non_200():
    client = AgentClient("http://agent", transport=failing_transport())
    with pytest.raises(AgentUnavailable):
        await client.decide(make_request("test"))
```

- [ ] **Step 2: 确认失败**

Run: `uv run --project shu pytest shu/tests/test_agent_runtime.py -q`
Expected: 模块不存在。

- [ ] **Step 3: 实现 Runtime、HTTP Client 与 Worker**

无 Provider 时使用确定性 `TextPanel`，确保离线开发可验证。HTTP Client 使用 `httpx.AsyncClient(timeout=2.0)`，非 200、超时和 DTO 校验失败统一抛 `AgentUnavailable`。Worker 只暴露 `/health` 和 `/v1/agent/decide`，不提供硬件或文件系统工具。

- [ ] **Step 4: 验证测试**

Run: `uv run --project shu pytest shu/tests/test_agent_runtime.py -q`
Expected: 2 passed。

- [ ] **Step 5: 提交**

```bash
git add shu/src/xuanji_shu/agent_runtime.py shu/src/xuanji_shu/agent_client.py shu/src/xuanji_shu/agent_app.py shu/tests/test_agent_runtime.py
git commit -m "feat(shu): add isolated agent worker and deterministic fallback"
```

### Task 5: 外部 LLM Provider（全部 HTTP Mock 验证）

**Files:**
- Create: `shu/src/xuanji_shu/model_provider.py`
- Test: `shu/tests/test_model_provider.py`

**Interfaces:**
- Consumes: Task 4 `AgentRuntime`。
- Produces: `AnthropicProvider.decide(request) -> AgentDecision`、`OpenAICompatibleProvider.decide(request) -> AgentDecision`、`provider_from_env()`。

- [ ] **Step 1: 写 Anthropic 工具输出和 OpenAI JSON 输出测试**

```python
import pytest

from .helpers import make_request


@pytest.mark.asyncio
async def test_anthropic_tool_use_becomes_decision():
    provider = AnthropicProvider(api_key="test", model="test-model", transport=anthropic_mock())
    decision = await provider.decide(make_request("显示能耗"))
    assert decision.session_id == "s1"
    assert decision.action_request is None


@pytest.mark.asyncio
async def test_openai_compatible_rejects_invalid_json():
    provider = OpenAICompatibleProvider(api_key="test", model="test", transport=bad_json_mock())
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
```

- [ ] **Step 2: 确认失败**

Run: `uv run --project shu pytest shu/tests/test_model_provider.py -q`
Expected: 模块不存在。

- [ ] **Step 3: 实现两个 Provider**

测试文件先用 `httpx.MockTransport` 定义 `anthropic_mock()` 和 `bad_json_mock()`：Anthropic 响应体为 `{"content": [{"type": "tool_use", "input": {"session_id": "s1", "run_id": "r1", "message": "ok", "ui_intent": {"component": "TextPanel", "props": {"text": "ok"}}}}]}`；坏响应返回 200，但消息正文为 `"not-json"`。两个工厂只返回固定本地响应，不访问网络。

Anthropic 使用 `POST /v1/messages` 和强制 `emit_decision` tool，解析 `tool_use.input`；OpenAI-compatible 使用 `/chat/completions` 和 JSON Schema response format。两者都校验为 Task 1 `AgentDecision`，API Key 只从环境变量读取，构造函数接受可选 `httpx.AsyncBaseTransport` 供 Mock 注入，超时 20 秒，不记录响应头或密钥。

- [ ] **Step 4: 验证测试**

Run: `uv run --project shu pytest shu/tests/test_model_provider.py -q`
Expected: 2 passed。

- [ ] **Step 5: 提交**

```bash
git add shu/src/xuanji_shu/model_provider.py shu/tests/test_model_provider.py
git commit -m "feat(shu): add constrained external model providers"
```

### Task 6: 输入编排与 `/ws/v2` 垂直闭环

**Files:**
- Create: `shu/src/xuanji_shu/orchestrator.py`
- Create: `shu/src/xuanji_shu/app.py`
- Create: `shu/src/xuanji_shu/cli.py`
- Test: `shu/tests/test_orchestrator.py`
- Test: `shu/tests/test_integration.py`

**Interfaces:**
- Consumes: Tasks 1–5 的 DTO、Registry、SurfaceManager、AgentClient。
- Produces: `Orchestrator.handle_input(event) -> list[dict]`、Shu `GET /health`、`WS /ws/v2`、CLI `xuanji-shu`/`xuanji-agent`。

- [ ] **Step 1: 写端到端 WebSocket 测试**

```python
def test_register_input_switch_and_ack():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v2") as ws:
        ws.send_json({"type": "device.hello", "device_id": "panel-1", "boot_id": "b1",
                      "role": "control", "surfaces": ["main"]})
        assert ws.receive_json()["type"] == "device.ready"
        ws.send_json({"type": "input.event", "event_id": "e1", "input_seq": 1,
                      "device_id": "panel-1", "boot_id": "b1", "text": "你好"})
        message = ws.receive_json()
        assert message["type"] == "surface.switch"
        assert message["view_rev"] == 1
        assert message["ui"]
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        assert ws.receive_json()["type"] == "surface.ack.ok"
```

- [ ] **Step 2: 确认失败**

Run: `uv run --project shu pytest shu/tests/test_integration.py -q`
Expected: 应用和路由不存在。

- [ ] **Step 3: 实现编排和 FastAPI 应用**

`handle_input()` 校验来源连接对应的 `device_id/boot_id`，拒绝旧 `input_seq`，调用 AgentClient，将 AgentDecision 交给白名单 UI Builder，最后由 SurfaceManager 生成 `surface.switch`。Agent 失败时返回确定性错误 UI；`action_request` 非空时返回“当前版本不支持该动作”的 UI，不执行任何副作用。设备重连发送 `device.ready` 后，若 Surface 已有当前画面，立即发送完整 Snapshot，而不是 Patch 历史。CLI 使用环境变量 `SHU_DB_PATH`、`SHU_AGENT_URL`、`SHU_HOST`、`SHU_PORT`，默认仅监听 `127.0.0.1`。

`test_integration.py` 另加重连用例：第一次连接完成 switch 后断开，第二次 `device.hello` 使用同一 `boot_id` 和新 `connection_id`，断言收到 `device.ready` 和当前完整 `surface.switch`。同时定义 `panel` fixture，返回仍处于 WebSocket 上下文中的 `(client, ws)`，供 Task 7 复用。

- [ ] **Step 4: 运行编排与集成测试**

Run: `uv run --project shu pytest shu/tests/test_orchestrator.py shu/tests/test_integration.py -q`
Expected: 全部通过。

- [ ] **Step 5: 提交**

```bash
git add shu/src/xuanji_shu/orchestrator.py shu/src/xuanji_shu/app.py shu/src/xuanji_shu/cli.py shu/tests/test_orchestrator.py shu/tests/test_integration.py
git commit -m "feat(shu): connect device input to versioned surface snapshots"
```

### Task 7: 灭屏、主动投递与 Linux 运行验收

**Files:**
- Create: `shu/src/xuanji_shu/power.py`
- Modify: `shu/src/xuanji_shu/app.py`
- Modify: `shu/tests/test_integration.py`
- Create: `shu/README.md`
- Modify: `Makefile`

**Interfaces:**
- Consumes: Task 6 FastAPI 应用。
- Produces: `POST /v1/surfaces/{surface_id}/blank`、`POST /v1/surfaces/{surface_id}/present`、`IdlePowerPolicy.mark_activity(...)`、`IdlePowerPolicy.expire_idle(now)`、根 Make 目标 `shu-test`、`shu-run`、`agent-run`。

- [ ] **Step 1: 写灭屏后边云主动唤醒测试**

```python
def test_blank_then_server_present_wakes_surface(panel):
    client, ws = panel
    blank = client.post("/v1/surfaces/main/blank", json={"wake_mask": ["network"]}).json()
    assert blank["type"] == "surface.blank"
    assert ws.receive_json()["view_rev"] == blank["view_rev"]
    response = client.post("/v1/surfaces/main/present", json={
        "event_id": "evt-2", "session_id": "s2",
        "ui": {"component": "TextPanel", "props": {"text": "告警"}}, "display": "on"
    })
    pushed = ws.receive_json()
    assert response.status_code == 200
    assert pushed["type"] == "surface.switch" and pushed["display"] == "on"
    assert pushed["view_rev"] > blank["view_rev"]


def test_expired_present_is_rejected(panel):
    client, _ = panel
    response = client.post("/v1/surfaces/main/present", json={
        "event_id": "old", "session_id": "s2", "expires_at": "2000-01-01T00:00:00Z",
        "ui": {"component": "TextPanel"}, "display": "on"
    })
    assert response.status_code == 410


def test_idle_policy_blanks_only_after_timeout(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("main", "s1", ui={"component": "TextPanel"}, display="on")
    policy = IdlePowerPolicy(manager, idle_seconds=30)
    t0 = datetime.now(timezone.utc)
    policy.mark_activity("main", t0)
    assert policy.expire_idle(t0 + timedelta(seconds=29)) == []
    blanks = policy.expire_idle(t0 + timedelta(seconds=31))
    assert [m["type"] for m in blanks] == ["surface.blank"]
```

- [ ] **Step 2: 确认失败**

Run: `uv run --project shu pytest shu/tests/test_integration.py -q`
Expected: 管理入口 404。

- [ ] **Step 3: 实现灭屏/投递入口和文档**

管理入口默认只监听 localhost，生产部署时必须置于认证反代之后。`present` 复用 SurfaceManager 完整 Snapshot，过期请求返回 410 且不下发。`IdlePowerPolicy` 只保存每个 Surface 的最近活动时间，`expire_idle(now)` 对超时且当前亮屏的 Surface 调用 `blank()`；FastAPI lifespan 每秒调度一次，`SHU_IDLE_SECONDS` 默认 300，输入和主动显示会刷新活动时间，灭屏后保持控制连接和 `network` 唤醒能力。测试使用显式时间，不依赖真实等待。

README 给出 Linux 命令：

```bash
uv run --project shu xuanji-agent
uv run --project shu xuanji-shu
uv run --project shu pytest -q
curl -fsS http://127.0.0.1:8080/health
```

根 Makefile 添加 `shu-test`、`shu-run`、`agent-run`，不修改既有 `mock`、`smoke` 和 Buildroot 目标。

- [ ] **Step 4: 运行完整 Linux 验收**

```bash
uv run --project shu pytest -q
python3 -m py_compile scripts/chen-mock.py
bash -n scripts/e2e-m2.sh
git diff --check
```

Expected: Shu 测试全绿，既有语法检查通过，无 whitespace 错误。

- [ ] **Step 5: 提交**

```bash
git add shu/src/xuanji_shu/power.py shu/src/xuanji_shu/app.py shu/tests/test_integration.py shu/README.md Makefile
git commit -m "feat(shu): add server wake delivery and Linux verification"
```

## 本计划明确不覆盖

- v0.1 的 pong 单播 bugfix 和既有 e2e 改造。
- OpenClaw/LangGraph 集成和 multi-agent 图。
- Action Broker 的真实设备执行、Home Assistant/MQTT/MCP。
- 跨设备 Presentation Target、多 Surface、多屏编排。
- 离线持久投递队列、深度 SoC 休眠和 macOS launchd 实机验证。
- Buildroot/WPE 端侧的 `/ws/v2` 客户端；本计划用协议级 WebSocket 测试端代替，后续再接入壳页面。
