"""Worker-side artifact publishing: the generation channel to 枢's hosting.

模型生成页面不走表面契约（§10.2：契约只传引用）：worker 把页面 HTML 通过
枢的 ``POST /v1/artifacts`` 上传为版本化制品，再把返回的
``{artifact_id, version, integrity}`` 引用填进 ``AgentDecision`` 的
``artifact_request``。上传通道与展示通道分离，枢从不接触模型草稿原文。

发布失败一律抛 ``ArtifactPublishError``（消息只含状态码/异常类名，不携带
页面内容），由调用方降级为纯文本决策——页面生成失败不是服务故障。
"""

from __future__ import annotations

import logging

import httpx
from pydantic import ValidationError

from .contracts import ArtifactRef

logger = logging.getLogger(__name__)

DEFAULT_PUBLISH_TIMEOUT_SECONDS = 5.0


class ArtifactPublishError(Exception):
    """Artifact publishing failed; never carries page content."""


class ArtifactPublisher:
    """Posts page HTML to 枢's ``POST /v1/artifacts`` and returns its ref."""

    def __init__(
        self, base_url: str, *,
        timeout: float = DEFAULT_PUBLISH_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def publish(
        self, artifact_id: str, content: str,
        content_type: str = "text/html; charset=utf-8",
    ) -> dict:
        """Publish one artifact version; returns a contract-shaped ref."""
        try:
            response = await self._client.post(
                f"{self._base_url}/v1/artifacts",
                json={"artifact_id": artifact_id, "content": content,
                      "content_type": content_type},
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ArtifactPublishError(
                f"artifact transport failed with {type(exc).__name__}"
            ) from exc
        if response.status_code != 200:
            raise ArtifactPublishError(
                f"artifact publish returned HTTP {response.status_code}"
            )
        try:
            body = response.json()
            ref = ArtifactRef.model_validate(body)
        except (ValueError, ValidationError) as exc:
            raise ArtifactPublishError(
                "artifact publish returned an invalid reference"
            ) from exc
        return {
            "artifact_id": ref.artifact_id,
            "version": ref.version,
            "integrity": ref.integrity,
        }

    async def aclose(self) -> None:
        """Release the connection pool on the loop that served it."""
        await self._client.aclose()
