"""页数据 feed 端点（page-data-feed v1：卡片绑定同源轮询）契约。

ingest 是采集/演示源的唯一入口（词法 + 标量值 + 总量上限）；latest 是
制品页同源轮询的只读快照（ACAO:* 放行 opaque origin，未知 feed 缺席）。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from xuanji_shu.app import create_app


def test_ingest_and_latest_roundtrip():
    app = create_app(database_path=":memory:")
    with TestClient(app) as client:
        first = client.post("/v1/page-feeds/demo.coffee", json={
            "values": {"status": "制作中", "progress": 25},
        })
        assert first.status_code == 200
        assert first.json()["seq"] == 1
        second = client.post("/v1/page-feeds/demo.coffee", json={
            "values": {"status": "可取餐", "progress": 60},
        })
        assert second.json()["seq"] == 2

        snapshot = client.get("/v1/page-feeds/latest?feeds=demo.coffee")
        assert snapshot.status_code == 200
        body = snapshot.json()["feeds"]["demo.coffee"]
        assert body["seq"] == 2
        assert body["values"] == {"status": "可取餐", "progress": 60}
        # opaque origin 轮询依赖 CORS 放行（sandbox iframe Origin: null）
        assert snapshot.headers["access-control-allow-origin"] == "*"
        assert snapshot.headers["cache-control"] == "no-store"


def test_latest_batch_and_unknown_feed_absent():
    app = create_app(database_path=":memory:")
    with TestClient(app) as client:
        client.post("/v1/page-feeds/demo.coffee", json={"values": {"status": "制作中"}})
        body = client.get(
            "/v1/page-feeds/latest?feeds=demo.coffee,demo.flight").json()
        assert set(body["feeds"]) == {"demo.coffee"}


def test_ingest_rejects_malformed_payloads():
    app = create_app(database_path=":memory:")
    with TestClient(app) as client:
        cases = [
            ("/v1/page-feeds/BadFeed", {"values": {"a": 1}}),        # 大写 feed
            ("/v1/page-feeds/solo", {"values": {"a": 1}}),           # 单段 feed
            ("/v1/page-feeds/demo.coffee", {"values": {}}),          # 空值
            ("/v1/page-feeds/demo.coffee", {"values": {"A": 1}}),    # 大写字段
            ("/v1/page-feeds/demo.coffee",
             {"values": {f"f{i}": 1 for i in range(17)}}),           # 超字段预算
            ("/v1/page-feeds/demo.coffee",
             {"values": {"a": "x" * 65}}),                           # 超长字符串
            ("/v1/page-feeds/demo.coffee",
             {"values": {"a": {"nested": True}}}),                   # 非标量
        ]
        for url, payload in cases:
            assert client.post(url, json=payload).status_code == 422, url


def test_ingest_enforces_total_feed_budget():
    app = create_app(database_path=":memory:")
    with TestClient(app) as client:
        for index in range(64):
            resp = client.post(f"/v1/page-feeds/demo.f{index:02d}",
                               json={"values": {"a": 1}})
            assert resp.status_code == 200
        assert client.post("/v1/page-feeds/demo.overflow",
                           json={"values": {"a": 1}}).status_code == 429
        # 已知 feed 不受总量上限影响（latest-wins 刷新）
        assert client.post("/v1/page-feeds/demo.f00",
                           json={"values": {"a": 2}}).status_code == 200


def test_latest_rejects_malformed_query():
    app = create_app(database_path=":memory:")
    with TestClient(app) as client:
        assert client.get("/v1/page-feeds/latest").status_code == 422
        assert client.get("/v1/page-feeds/latest?feeds=").status_code == 422
        assert client.get("/v1/page-feeds/latest?feeds=Bad").status_code == 422
        assert client.get(
            "/v1/page-feeds/latest?feeds=" + ",".join(f"demo.f{i}" for i in range(9)),
        ).status_code == 422
