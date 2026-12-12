"""Offline startup deadline configuration shared by CLI and app factory."""

import pytest

from xuanji_shu.agent_client import resolved_agent_timeout
from xuanji_shu.cli import offline_provenance_log, shu_settings


@pytest.mark.parametrize("env, expected", [
    ({}, 25.0),
    ({"XUANJI_MODEL_TIMEOUT_S": "1"}, 25.0),
    ({"XUANJI_MODEL_TIMEOUT_S": "60"}, 65.0),
    ({"SHU_AGENT_TIMEOUT_S": "21"}, 21.0),
    ({"XUANJI_MODEL_TIMEOUT_S": "60", "SHU_AGENT_TIMEOUT_S": "66"}, 66.0),
])
def test_shu_settings_resolves_shared_budget(env, expected, monkeypatch):
    # An explicit mapping never inherits process environment or credentials.
    monkeypatch.setenv("XUANJI_MODEL_TIMEOUT_S", "invalid-inherited")
    assert resolved_agent_timeout(env) == expected
    assert shu_settings(env)["agent_timeout"] == expected


@pytest.mark.parametrize("name", ["XUANJI_MODEL_TIMEOUT_S", "SHU_AGENT_TIMEOUT_S"])
@pytest.mark.parametrize("value", ["", "0", "-1", "nan", "NaN", "inf", "-inf", "1e999", "marker-secret"])
def test_shu_settings_rejects_invalid_deadlines_safely(name, value):
    with pytest.raises(ValueError, match=name) as exc:
        shu_settings({name: value})
    assert "marker-secret" not in str(exc.value)
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ or exc.value.__context__ is None


@pytest.mark.parametrize("worker_timeout", ["25", "59", "60"])
def test_explicit_worker_deadline_must_exceed_model(worker_timeout):
    with pytest.raises(ValueError, match="SHU_AGENT_TIMEOUT_S must exceed"):
        shu_settings({"XUANJI_MODEL_TIMEOUT_S": "60", "SHU_AGENT_TIMEOUT_S": worker_timeout})


def test_offline_provenance_log_resolution():
    from xuanji_shu.cli import DEFAULT_PROVENANCE_LOG

    assert offline_provenance_log({}) == DEFAULT_PROVENANCE_LOG
    assert offline_provenance_log({"XUANJI_PROVENANCE_LOG": "  "}) is None
    assert offline_provenance_log(
        {"XUANJI_PROVENANCE_LOG": " /tmp/prov.jsonl "}) == "/tmp/prov.jsonl"


def test_shu_settings_uses_process_budget_when_mapping_omitted(monkeypatch):
    monkeypatch.setenv("XUANJI_MODEL_TIMEOUT_S", "60")
    monkeypatch.delenv("SHU_AGENT_TIMEOUT_S", raising=False)
    assert shu_settings()["agent_timeout"] == 65.0


def test_shu_settings_exposes_journal_mode_for_readback_harnesses():
    assert shu_settings({})["db_journal_mode"] == "WAL"
    # dual-QEMU e2e 从容器侧直读 DB 文件，必须用 DELETE 日志
    assert shu_settings({"SHU_DB_JOURNAL_MODE": "DELETE"})["db_journal_mode"] == "DELETE"


def test_budget_resolver_never_reads_credential_configuration():
    class BudgetOnlyEnvironment(dict):
        def get(self, name, default=None):
            assert name in {"XUANJI_MODEL_TIMEOUT_S", "SHU_AGENT_TIMEOUT_S"}
            return super().get(name, default)

    assert resolved_agent_timeout(BudgetOnlyEnvironment(XUANJI_MODEL_TIMEOUT_S="60")) == 65.0


@pytest.mark.parametrize("name", ["AnthropicProvider", "OpenAICompatibleProvider"])
def test_agent_logs_only_safe_effective_configuration(monkeypatch, name):
    import hashlib
    import json
    import logging
    import httpx
    from xuanji_shu import cli

    provider = type(name, (), {})()
    provider.model = "test-model"
    provider.base_url = "https://PRIVATE.EXAMPLE:443/private-endpoint/"
    provider.max_tokens = 131072
    provider.timeout = 60.0
    provider.max_concurrency = 2
    provider._api_key = "synthetic-secret"
    if name == "AnthropicProvider":
        provider.thinking_disabled = True
    records = []
    logger = logging.getLogger("xuanji_shu.model_provider")
    monkeypatch.setattr(logger, "info", lambda fmt, *args: records.append(fmt % args))
    monkeypatch.setattr(logger, "addHandler", lambda handler: None)
    monkeypatch.setattr(logger, "setLevel", lambda level: None)
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(cli, "provider_from_env", lambda: provider)
    monkeypatch.setattr(cli, "AgentRuntime", lambda **kwargs: kwargs)
    monkeypatch.setattr(cli, "create_agent_app", lambda runtime: runtime)
    served = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kwargs: served.append(app))
    cli.run_agent()
    assert len(served) == 1
    runtime_kwargs = served[0]
    assert runtime_kwargs["provider"] is provider
    # 模型不可用时要能回退离线生成，runtime 必须保留制品发布通道。
    assert isinstance(runtime_kwargs["publisher"], cli.ArtifactPublisher)
    assert "provenance_log" in runtime_kwargs
    assert len(records) == 1 and records[0].startswith("model provider configured ")
    config = json.loads(records[0].split("model provider configured ", 1)[1])
    assert config == {
        "name": name, "model": "test-model", "max_tokens": 131072,
        "timeout_seconds": 60.0, "max_concurrency": 2,
        "thinking_disabled": name == "AnthropicProvider",
        "endpoint_sha256": hashlib.sha256(
            str(httpx.URL(provider.base_url)).rstrip("/").encode()).hexdigest(),
    }
    assert "synthetic-secret" not in records[0]
    assert "private-endpoint" not in records[0]
    assert "private.example" not in records[0].lower()
    assert "model decision verified" not in records[0]


def test_agent_logs_explicit_offline_without_starting_server(monkeypatch):
    import logging
    from xuanji_shu import cli

    records = []
    logger = logging.getLogger("xuanji_shu.model_provider")
    monkeypatch.setattr(logger, "info", lambda fmt, *args: records.append(fmt % args))
    monkeypatch.setattr(logger, "addHandler", lambda handler: None)
    monkeypatch.setattr(logger, "setLevel", lambda level: None)
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(cli, "provider_from_env", lambda: None)
    monkeypatch.setattr(cli, "AgentRuntime", lambda **kwargs: kwargs)
    monkeypatch.setattr(cli, "create_agent_app", lambda runtime: runtime)
    monkeypatch.setattr(cli.uvicorn, "run", lambda *args, **kwargs: None)
    cli.run_agent()
    assert records == ["model provider offline"]


@pytest.mark.parametrize("role", ["shu", "agent"])
def test_loaded_service_sources_have_safe_real_hashes(role, monkeypatch):
    import hashlib
    import json
    import logging
    from pathlib import Path
    from xuanji_shu import cli

    records = []
    logger = logging.getLogger("xuanji_shu.service_evidence")
    monkeypatch.setattr(logger, "info", lambda fmt, *args: records.append(fmt % args))
    monkeypatch.setattr(logger, "addHandler", lambda handler: None)
    monkeypatch.setattr(logger, "setLevel", lambda level: None)
    monkeypatch.setattr(logger, "propagate", False)
    cli.log_service_source(role)
    event = json.loads(records[0].split("service source identity ", 1)[1])
    assert event["role"] == role
    expected = Path(cli.__file__).resolve().parent
    assert event["files"]["cli.py"] == hashlib.sha256((expected / "cli.py").read_bytes()).hexdigest()
    for name, digest in event["files"].items():
        assert not Path(name).is_absolute()
        assert digest == hashlib.sha256((expected / name).read_bytes()).hexdigest()
    assert str(expected) not in records[0]


def test_loaded_service_rejects_foreign_module(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    from xuanji_shu import cli

    monkeypatch.setitem(sys.modules, "xuanji_shu.foreign", SimpleNamespace(__file__=str(tmp_path / "foreign.py")))
    with pytest.raises(RuntimeError, match="outside expected"):
        cli.service_source_identity("agent")
