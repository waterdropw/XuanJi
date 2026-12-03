"""mDNS/DNS-SD service publication for the Shu access gateway.

Shu advertises ``_xuanji-shu._tcp`` on startup and withdraws it on
shutdown (session-surface-protocol §12.1). Devices never scan the
network for Shu: they resolve this service and connect to ``/ws/v1``.

TXT records mirror the deployment reference (shu-deployment-reference
§7.1) so a device can validate protocol/path/site/cluster before
connecting::

    protocol=1  path=/ws/v1  site=<站点>  cluster=<边缘域>  instance=<枢实例>

Publication is best-effort: if ``zeroconf`` is unavailable or the host
has no usable multicast interface, Shu logs and keeps serving — the
QEMU ``10.0.2.2 + socat`` static path does not depend on discovery.
"""

from __future__ import annotations

import logging
import socket

logger = logging.getLogger(__name__)

SERVICE_TYPE = "_xuanji-shu._tcp.local."

try:  # optional dependency: mDNS is a production capability, not a test one
    from zeroconf import IPVersion, ServiceInfo, Zeroconf
except ImportError:  # pragma: no cover - exercised only without the extra
    IPVersion = ServiceInfo = Zeroconf = None  # type: ignore[assignment]


class ShuMdnsPublisher:
    """Publish/withdraw ``_xuanji-shu._tcp`` with protocol TXT metadata."""

    def __init__(
        self,
        port: int,
        *,
        site: str = "default",
        cluster: str = "default",
        instance: str | None = None,
        path: str = "/ws/v1",
        protocol_ver: str = "1",
    ) -> None:
        self._port = port
        self._site = site
        self._cluster = cluster
        self._instance = instance or socket.gethostname() or "xuanji-shu"
        self._path = path
        self._protocol_ver = protocol_ver
        self._zc: "Zeroconf | None" = None
        self._info: "ServiceInfo | None" = None

    @property
    def instance_name(self) -> str:
        return f"{self._instance}.{SERVICE_TYPE}"

    def start(self) -> bool:
        """Register the service; False when publishing is unavailable."""
        if Zeroconf is None:
            logger.warning("zeroconf not installed; mDNS publication disabled")
            return False
        props = {
            "protocol": self._protocol_ver,
            "path": self._path,
            "site": self._site,
            "cluster": self._cluster,
            "instance": self._instance,
        }
        self._zc = Zeroconf(ip_version=IPVersion.All)
        self._info = ServiceInfo(
            SERVICE_TYPE,
            self.instance_name,
            port=self._port,
            properties=props,
            server=f"{self._instance}.local.",
        )
        self._zc.register_service(self._info)
        logger.info(
            "mDNS published %s port=%d site=%s cluster=%s path=%s",
            self.instance_name, self._port, self._site, self._cluster,
            self._path,
        )
        return True

    def close(self) -> None:
        """Withdraw the service and release the zeroconf stack."""
        if self._zc is not None and self._info is not None:
            try:
                self._zc.unregister_service(self._info)
                logger.info("mDNS service withdrawn: %s", self.instance_name)
            finally:
                self._zc.close()
        self._zc = None
        self._info = None
