"""Wire-protocol and agent DTOs for the Shu vertical slice.

All later tasks pass data through these Pydantic models only. Field shapes
follow ``docs/session-surface-protocol.md``; the v0.1 messages in
``docs/ui-protocol.md`` are unchanged.

Agent contract evolution: ``contract_ver`` + capability negotiation +
``decision_profile`` bound the decision products a consumer may read — the
products an agent implementation may emit are limited to the capabilities
the Shu side declared on the request, so consumers never receive product
types they do not understand.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from .web_runtime import a2ui

# 模型可见的 A2UI v1.0 官方 basic catalog 18 组件（与渲染器单一事实源同源）。
DEFAULT_UI_CATALOG: tuple[str, ...] = tuple(sorted(a2ui.BASIC_CATALOG_COMPONENTS))

# 决策产物类型。枢只消费它声明过能力的产物；能力协商是产物集合的
# 唯一扩展机制，不引入第二套消息形态。
DECISION_PRODUCTS = {
    "ui_intent": "surface",          # 基线层：白名单组件树（含纯文本）
    "action_request": "action_request",
    "artifact_request": "artifact_request",
    "presentation_request": "presentation_request",
}

# 基线能力集：message + ui_intent。presentation_request 未被枢消费，
# 能力集里不宣告；扩展能力通过协商逐项加入，不改协议形态。
DEFAULT_AGENT_CAPABILITIES = ["ui_intent", "action_request", "artifact_request"]

# ---------------------------------------------------------------------------
# 设备能力词汇表（v1 首发，session-surface-protocol §12.5）。
#
# 设备在 device.hello.capabilities 上报可消费的下行为白名单；枢在构造
# AgentRequest 时取「设备能力 ∩ 枢可消费产物集」宣告，消费侧再做硬
# 校验。兼容规则：
#   * hello 未带 capabilities 或为空列表 → 视为全能力（旧设备不降级）
#   * 未知词汇清洗丢弃（前向兼容）
#   * role 为 control/status 的管理连接不参与产物消费，不影响能力集
DEVICE_CAPABILITIES = {
    "page.view": "PageView 组件（可加载 HTML 制品页）",
    "page.a2ui": "A2UI SDK 直渲 wire 消息通道（page.a2ui）",
    "webgl": "WebGL 渲染可用（three.js/Scene3D 生成可上屏）",
    "touch": "触控输入",
}

# 决策产物 → 设备必备能力：产物宣告超出设备能力时，枢在请求侧剔除
# 该产物（agent 返回超集产物将被拒为 capability_unavailable）。
PRODUCT_DEVICE_REQUIREMENTS = {
    "artifact_request": "page.view",
}

# 结构化降级错误码：枢按 code 分类展示降级 UI 与指标，不再从异常
# 文本猜测原因。
AGENT_ERROR_CODES = {
    "timeout": "agent worker or model gateway timed out",
    "model_quota": "model provider quota/auth failure (HTTP 429/403)",
    "unreachable": "agent worker or model provider unreachable",
    "invalid_response": "response was not a valid, conformant decision",
    "contract_mismatch": "decision contract version or identity mismatch",
    "capability_unavailable": "decision uses products the Shu side did not negotiate",
}


class DeviceHello(BaseModel):
    device_id: str = Field(min_length=1)
    boot_id: str = Field(min_length=1)
    role: Literal["control", "status", "media", "kiosk"]
    protocol_ver: int = Field(default=1, ge=1)
    location_ref: str | None = None
    location_rev: int = Field(default=0, ge=0)
    surfaces: list[str] = Field(min_length=1)
    input_sources: list[str] = []
    wake_sources: list[str] = []
    capabilities: list[str] = []
    # 设备侧重启后经重连上报的输入序号基线（session-surface-protocol
    # §12.1）：Shu 据此重置该 (device_id, boot_id) 的水位，避免重连后
    # 所有新输入都被误判为 stale
    last_input_seq: int = Field(default=0, ge=0)


class InputEvent(BaseModel):
    event_id: str
    input_seq: int = Field(ge=1)
    device_id: str
    boot_id: str
    surface_id: str = "main"
    session_id: str | None = None
    text: str = Field(min_length=1)


class ArtifactRef(BaseModel):
    """页面制品引用：契约只传引用（id/版本/完整性），不传代码内容。"""

    artifact_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    version: int = Field(ge=1)
    integrity: str = Field(pattern=r"^[0-9a-f]{64}$")


class ArtifactRequest(BaseModel):
    """决策请求展示某个版本化页面制品（§10.2 展示层产物）。"""

    artifact: ArtifactRef


class AgentRequest(BaseModel):
    session_id: str
    run_id: str
    device_id: str
    text: str
    contract_ver: int = Field(default=1, ge=1)
    # 未显式声明时默认基线能力集（向后兼容：既有调用方不传字段即
    # 获得基线档）；显式传空列表表示该调用方不消费任何决策产物。
    agent_capabilities: list[str] = Field(
        default_factory=lambda: list(DEFAULT_AGENT_CAPABILITIES))
    # 设备能力白名单（device.hello 上报，枢取交集后透传）：生成侧据此
    # 选择可用产物与页面形态（如无 webgl 不生成 3D 场景）；枢侧消费
    # 校验仍以 agent_capabilities 为准（device_capabilities 只是生成
    # 提示，不承担约束语义）。
    device_capabilities: list[str] = []
    allowed_tools: list[str] = []
    ui_catalog: list[str] = Field(default_factory=lambda: list(DEFAULT_UI_CATALOG))
    # 多轮场景编辑轻路线：同一 session 上一轮已上屏的 scene_spec 基线
    # （可选）。枢侧/调用方显式传入时优先生效；未传入时 provider 用
    # 自己按 session 记住的上一轮已发布 spec 兑现同一语义。spec 原文
    # 仍不进 AgentDecision——这里只是生成侧的输入基线。
    scene_spec_previous: dict[str, Any] | None = None


class AgentDecision(BaseModel):
    session_id: str
    run_id: str
    contract_ver: int = Field(default=1, ge=1)
    # 本次决策使用的产物集合（能力协商的回应侧）：None 表示未声明，
    # 枢按实际产物字段推导后仍受 agent_capabilities 约束。
    decision_profile: list[str] | None = None
    message: str
    # 离线兜底标记：模型 provider 不可用（timeout / model_quota /
    # unreachable）时 agent 已改用确定性离线生成。``fallback_reason``
    # 是触发的结构化错误码，消费侧据此显示降级提示并计入指标。
    fallback: Literal["offline"] | None = None
    fallback_reason: str | None = None
    # A2UI v1.0 内联 surface payload（docs/display-composition.md §8）：
    # components 扁平邻接表 + dataModel，由 ui.validate_surface 按
    # 预装 catalog 校验；纯文本回答可为 None（壳渲染确定性消息面板）。
    surface: dict[str, Any] | None = None
    presentation_request: dict[str, Any] | None = None
    action_request: dict[str, Any] | None = None
    artifact_request: ArtifactRequest | None = None


class SurfaceSwitch(BaseModel):
    """Full-snapshot switch for the current surface of a device."""

    surface_id: str
    session_id: str
    view_rev: int = Field(ge=1)
    input_seq: int | None = Field(default=None, ge=1)
    event_id: str | None = None
    display: Literal["on", "off"] | None = None
    priority: str | None = None
    expires_at: str | None = None
    ui: dict[str, Any] | None = None


class SurfaceAck(BaseModel):
    """Device confirmation that a view_rev was actually rendered."""

    surface_id: str
    view_rev: int = Field(ge=1)
    applied_at: str | None = None


class Heartbeat(BaseModel):
    """v1 keepalive: seq echo only, never a timestamp (clock-domain rule).

    Devices ping while blanked so Shu can tell ``display_off + ready``
    from a half-open connection (session-surface-protocol §12.1 item 7).
    The reply echoes ``seq`` verbatim; no RTT is computed from it.
    """

    seq: int = Field(ge=0)
