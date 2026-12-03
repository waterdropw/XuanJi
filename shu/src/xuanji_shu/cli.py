"""Console entry points: ``xuanji-shu`` and ``xuanji-agent``.

Both commands read their configuration from the environment and listen on
the loopback interface by default so a dev box never exposes a control
channel by accident. Each app releases its own HTTP resources in its
lifespan — the Shu server closes its ``AgentClient``, the agent worker
closes its provider — so shutdown always happens on the event loop that
created them, and neither entry point spins up another loop afterwards.
"""

from __future__ import annotations

import os

import uvicorn

from .agent_app import create_app as create_agent_app
from .agent_client import DEFAULT_TIMEOUT_SECONDS, AgentClient
from .agent_runtime import AgentRuntime
from .app import create_app as create_shu_app
from .mdns_publish import ShuMdnsPublisher
from .model_provider import provider_from_env

DEFAULT_DB_PATH = "xuanji-shu.db"
DEFAULT_AGENT_URL = "http://127.0.0.1:8001"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_SHU_PORT = 8000
DEFAULT_AGENT_PORT = 8001
DEFAULT_SITE = "default"
DEFAULT_CLUSTER = "default"


def shu_settings(env: dict[str, str] | None = None) -> dict:
    """Resolve the Shu server settings from ``env`` (defaults: loopback)."""
    source = os.environ if env is None else env
    return {
        "database_path": source.get("SHU_DB_PATH", DEFAULT_DB_PATH),
        "agent_url": source.get("SHU_AGENT_URL", DEFAULT_AGENT_URL),
        "agent_timeout": float(
            source.get("SHU_AGENT_TIMEOUT_S", str(DEFAULT_TIMEOUT_SECONDS))
        ),
        "host": source.get("SHU_HOST", DEFAULT_HOST),
        "port": int(source.get("SHU_PORT", str(DEFAULT_SHU_PORT))),
    }


def agent_settings(env: dict[str, str] | None = None) -> dict:
    """Resolve the agent worker settings from ``env`` (defaults: loopback)."""
    source = os.environ if env is None else env
    return {
        "host": source.get("SHU_HOST", DEFAULT_HOST),
        "port": int(source.get("SHU_AGENT_PORT", str(DEFAULT_AGENT_PORT))),
    }


def run_shu() -> None:
    """Serve the Shu app (``/health`` + ``/ws/v1``)."""
    settings = shu_settings()
    publisher = None
    if os.environ.get("SHU_MDNS", "1") != "0":
        # 服务发布（session-surface-protocol §12.1）：启动时发布、停止时撤销。
        # QEMU slirp 不支持多播，开发环境可 SHU_MDNS=0 显式关闭
        publisher = ShuMdnsPublisher(
            settings["port"],
            site=os.environ.get("SHU_SITE", DEFAULT_SITE),
            cluster=os.environ.get("SHU_CLUSTER", DEFAULT_CLUSTER),
            instance=os.environ.get("SHU_INSTANCE") or None,
        )
    app = create_shu_app(
        database_path=settings["database_path"],
        agent_client=AgentClient(
            settings["agent_url"], timeout=settings["agent_timeout"]
        ),
        mdns_publisher=publisher,
    )
    uvicorn.run(app, host=settings["host"], port=settings["port"])


def run_agent() -> None:
    """Serve the agent worker; its lifespan releases the provider."""
    settings = agent_settings()
    provider = provider_from_env()
    app = create_agent_app(AgentRuntime(provider=provider))
    uvicorn.run(app, host=settings["host"], port=settings["port"])
