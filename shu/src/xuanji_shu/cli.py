"""Console entry points: ``xuanji-shu`` and ``xuanji-agent``.

Both commands read their configuration from the environment and listen on
the loopback interface by default so a dev box never exposes a control
channel by accident. Each app releases its own HTTP resources in its
lifespan — the Shu server closes its ``AgentClient``, the agent worker
closes its provider — so shutdown always happens on the event loop that
created them, and neither entry point spins up another loop afterwards.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import importlib.util
import logging

import httpx
import uvicorn

from .agent_app import create_app as create_agent_app
from .agent_client import AgentClient, resolved_agent_timeout
from .agent_runtime import AgentRuntime
from .app import configure_logging, create_app as create_shu_app
from .artifacts import ArtifactStore
from .artifact_publisher import ArtifactPublisher
from .mdns_publish import ShuMdnsPublisher
from .model_provider import (
    DEFAULT_PROVENANCE_LOG,
    DEFAULT_PUBLISH_BASE_URL,
    provider_from_env,
)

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
        "db_journal_mode": source.get("SHU_DB_JOURNAL_MODE", "WAL"),
        "agent_url": source.get("SHU_AGENT_URL", DEFAULT_AGENT_URL),
        "agent_timeout": resolved_agent_timeout(source),
        "host": source.get("SHU_HOST", DEFAULT_HOST),
        "port": int(source.get("SHU_PORT", str(DEFAULT_SHU_PORT))),
        "artifact_dir": source.get("SHU_ARTIFACT_DIR", "xuanji-artifacts"),
        "artifact_base_url": source.get("SHU_ARTIFACT_BASE_URL", ""),
    }


def agent_settings(env: dict[str, str] | None = None) -> dict:
    """Resolve the agent worker settings from ``env`` (defaults: loopback)."""
    source = os.environ if env is None else env
    return {
        "host": source.get("SHU_HOST", DEFAULT_HOST),
        "port": int(source.get("SHU_AGENT_PORT", str(DEFAULT_AGENT_PORT))),
    }


def offline_provenance_log(env: dict[str, str] | None = None) -> str | None:
    """Provenance path for the offline runtime; empty string disables it."""
    source = os.environ if env is None else env
    raw = source.get("XUANJI_PROVENANCE_LOG", DEFAULT_PROVENANCE_LOG)
    return raw.strip() or None


def service_source_identity(role: str) -> dict:
    """Identify loaded package sources without paths or code in the event."""
    expected = Path(__file__).resolve().parent
    files = {}
    for name, module in list(sys.modules.items()):
        if name != "xuanji_shu" and not name.startswith("xuanji_shu."):
            continue
        filename = getattr(module, "__file__", None)
        if not filename:
            raise RuntimeError("service module source unavailable")
        path = Path(filename)
        if path.suffix == ".pyc":
            path = Path(importlib.util.source_from_cache(str(path)))
        path = path.resolve()
        if path.suffix != ".py" or not path.is_relative_to(expected):
            raise RuntimeError("service module outside expected source directory")
        files[path.relative_to(expected).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"role": role, "files": dict(sorted(files.items()))}


def log_service_source(role: str) -> None:
    logger = logging.getLogger("xuanji_shu.service_evidence")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())
    logger.propagate = False
    logger.info("service source identity %s", json.dumps(service_source_identity(role), sort_keys=True))


def _maybe_enable_debugpy() -> None:
    """Enable debugpy remote debugging when ``SHU_DEBUGPY`` is set.

    The value is the listen port (default ``5678``). The debugger waits
    for the client to attach before continuing, so set
    ``SHU_DEBUGPY_WAIT=1`` to block startup until attached.
    """
    port_str = os.environ.get("SHU_DEBUGPY", "").strip()
    if not port_str:
        return
    try:
        import debugpy
    except ImportError:
        logger = logging.getLogger(__name__)
        logger.warning("SHU_DEBUGPY set but debugpy is not installed")
        return
    port = int(port_str)
    debugpy.listen(("127.0.0.1", port))
    logger = logging.getLogger(__name__)
    logger.info("debugpy listening on 127.0.0.1:%d", port)
    if os.environ.get("SHU_DEBUGPY_WAIT", "").strip() in {"1", "true", "yes"}:
        logger.info("waiting for debugger to attach...")
        debugpy.wait_for_client()
        logger.info("debugger attached")


def run_shu() -> None:
    """Serve the Shu app (``/health`` + ``/ws/v1``)."""
    configure_logging()
    _maybe_enable_debugpy()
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
    # 页面制品托管（G1）：端侧展示容器经 artifact_base_url 加载制品；
    # QEMU 开发链路应设 SHU_ARTIFACT_BASE_URL=http://10.0.2.2:<port>
    artifact_base_url = (
        settings["artifact_base_url"]
        or f"http://127.0.0.1:{settings['port']}"
    )
    app = create_shu_app(
        database_path=settings["database_path"],
        agent_client=AgentClient(
            settings["agent_url"], timeout=settings["agent_timeout"]
        ),
        mdns_publisher=publisher,
        artifact_store=ArtifactStore(settings["artifact_dir"]),
        artifact_base_url=artifact_base_url,
        db_journal_mode=settings["db_journal_mode"],
    )
    log_service_source("shu")
    uvicorn.run(app, host=settings["host"], port=settings["port"])


def run_shu_dev() -> None:
    """Development server with auto-reload and debug logging.

    Enables uvicorn's ``--reload`` (watches ``shu/src``) and sets
    ``SHU_LOG_LEVEL=DEBUG`` unless already configured.
    """
    os.environ.setdefault("SHU_LOG_LEVEL", "DEBUG")
    configure_logging()
    _maybe_enable_debugpy()
    settings = shu_settings()
    publisher = None
    if os.environ.get("SHU_MDNS", "1") != "0":
        publisher = ShuMdnsPublisher(
            settings["port"],
            site=os.environ.get("SHU_SITE", DEFAULT_SITE),
            cluster=os.environ.get("SHU_CLUSTER", DEFAULT_CLUSTER),
            instance=os.environ.get("SHU_INSTANCE") or None,
        )
    artifact_base_url = (
        settings["artifact_base_url"]
        or f"http://127.0.0.1:{settings['port']}"
    )
    app = create_shu_app(
        database_path=settings["database_path"],
        agent_client=AgentClient(
            settings["agent_url"], timeout=settings["agent_timeout"]
        ),
        mdns_publisher=publisher,
        artifact_store=ArtifactStore(settings["artifact_dir"]),
        artifact_base_url=artifact_base_url,
        db_journal_mode=settings["db_journal_mode"],
    )
    log_service_source("shu")
    uvicorn.run(
        "xuanji_shu.app:create_app",
        factory=True,
        host=settings["host"],
        port=settings["port"],
        reload=True,
        reload_dirs=["shu/src"],
        log_level="debug",
    )


def run_agent() -> None:
    """Serve the agent worker; its lifespan releases the provider."""
    configure_logging()
    _maybe_enable_debugpy()
    settings = agent_settings()
    # Only this safe evidence logger is enabled; HTTP debug logs can expose
    # headers and user content and must not be enabled for model acceptance.
    import logging

    evidence_logger = logging.getLogger("xuanji_shu.model_provider")
    evidence_logger.setLevel(logging.INFO)
    evidence_logger.addHandler(logging.StreamHandler())
    evidence_logger.propagate = False
    provider = provider_from_env()
    if provider is None:
        evidence_logger.info("model provider offline")
        # 离线运行时保留页面命令能力（G1 无模型全链路验证）：发布通道
        # 指向本机枢；发布失败时页面命令降级为纯文本，不影响其它回答
        publisher = ArtifactPublisher(
            os.environ.get("SHU_ARTIFACT_API_URL", DEFAULT_PUBLISH_BASE_URL)
        )
        runtime = AgentRuntime(
            provider=None, publisher=publisher,
            provenance_log=offline_provenance_log(),
        )
    else:
        # Hash the normalized endpoint; never log the URL, credentials, env,
        # request content or provider __dict__. These are effective settings.
        try:
            endpoint = str(httpx.URL(provider.base_url)).rstrip("/")
        except (httpx.InvalidURL, ValueError):
            raise ValueError("model provider endpoint cannot be normalized") from None
        evidence_logger.info("model provider configured %s", json.dumps({
            "name": type(provider).__name__, "model": provider.model,
            "max_tokens": provider.max_tokens, "timeout_seconds": provider.timeout,
            "max_concurrency": provider.max_concurrency,
            "thinking_disabled": getattr(provider, "thinking_disabled", False),
            "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
        }, sort_keys=True, allow_nan=False))
        # 模型草稿的制品发布由 provider 自己的通道负责（见 model_provider）；
        # runtime 也保留发布通道，供模型不可用时的离线兜底发布兜底页/卡片。
        publisher = ArtifactPublisher(
            os.environ.get("SHU_ARTIFACT_API_URL", DEFAULT_PUBLISH_BASE_URL)
        )
        runtime = AgentRuntime(
            provider=provider, publisher=publisher,
            provenance_log=offline_provenance_log(),
        )
    app = create_agent_app(runtime)
    log_service_source("agent")
    uvicorn.run(app, host=settings["host"], port=settings["port"])


def run_agent_dev() -> None:
    """Development agent worker with auto-reload and debug logging."""
    os.environ.setdefault("SHU_LOG_LEVEL", "DEBUG")
    configure_logging()
    _maybe_enable_debugpy()
    settings = agent_settings()
    evidence_logger = logging.getLogger("xuanji_shu.model_provider")
    evidence_logger.setLevel(logging.DEBUG)
    evidence_logger.addHandler(logging.StreamHandler())
    evidence_logger.propagate = False
    provider = provider_from_env()
    if provider is None:
        evidence_logger.info("model provider offline")
        publisher = ArtifactPublisher(
            os.environ.get("SHU_ARTIFACT_API_URL", DEFAULT_PUBLISH_BASE_URL)
        )
        runtime = AgentRuntime(
            provider=None, publisher=publisher,
            provenance_log=offline_provenance_log(),
        )
    else:
        try:
            endpoint = str(httpx.URL(provider.base_url)).rstrip("/")
        except (httpx.InvalidURL, ValueError):
            raise ValueError("model provider endpoint cannot be normalized") from None
        evidence_logger.info("model provider configured %s", json.dumps({
            "name": type(provider).__name__, "model": provider.model,
            "max_tokens": provider.max_tokens, "timeout_seconds": provider.timeout,
            "max_concurrency": provider.max_concurrency,
            "thinking_disabled": getattr(provider, "thinking_disabled", False),
            "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
        }, sort_keys=True, allow_nan=False))
        # 同上：保留离线兜底的发布通道，模型不可用时仍能显示页面/卡片。
        publisher = ArtifactPublisher(
            os.environ.get("SHU_ARTIFACT_API_URL", DEFAULT_PUBLISH_BASE_URL)
        )
        runtime = AgentRuntime(
            provider=provider, publisher=publisher,
            provenance_log=offline_provenance_log(),
        )
    app = create_agent_app(runtime)
    log_service_source("agent")
    uvicorn.run(
        "xuanji_shu.agent_app:app",
        host=settings["host"],
        port=settings["port"],
        reload=True,
        reload_dirs=["shu/src"],
        log_level="debug",
    )
