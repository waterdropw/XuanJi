"""mDNS/DNS-SD 服务发布（session-surface-protocol §12.1 前置条件 1）。"""

import pytest


def test_publisher_registers_and_withdraws_service():
    pytest.importorskip("zeroconf")
    from xuanji_shu.mdns_publish import ShuMdnsPublisher

    publisher = ShuMdnsPublisher(
        18000, site="lab", cluster="edge-1", instance="shu-test-e2e"
    )
    assert publisher.instance_name == "shu-test-e2e._xuanji-shu._tcp.local."
    assert publisher.start() is True
    publisher.close()


def test_publisher_without_zeroconf_stays_silent(monkeypatch):
    """zeroconf 缺席时发布降级为 no-op，Shu 继续服务（QEMU 静态回退可用）。"""
    import xuanji_shu.mdns_publish as mdns_publish

    monkeypatch.setattr(mdns_publish, "Zeroconf", None)
    publisher = mdns_publish.ShuMdnsPublisher(8000)
    assert publisher.start() is False
    publisher.close()  # 未发布时关闭也必须安全
