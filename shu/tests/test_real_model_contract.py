"""Fixed model contracts. Default pytest is offline; -m real_model opts in.

Live runs use the production environment factory, never a mock or fallback.
Reports contain identities/hashes only, not credentials, prompts or answers.
The five scenarios run once per model: no retry or automatic model switch.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import logging
import platform
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from xuanji_shu.agent_runtime import AgentUnavailable
from xuanji_shu.contracts import AgentRequest
from xuanji_shu.model_provider import AnthropicProvider, provider_from_env
from xuanji_shu.ui import build_snapshot

ROOT = Path(__file__).resolve().parents[2]
MODELS = ("glm-5.3", "deepseek-v4.1-flash", "deepseek-v4-pro")
NOTICE = "服务暂时不可用，稍后重试"


@dataclass(frozen=True)
class ContractCase:
    name: str
    text: str
    truncated: bool = False


CASES = (
    ContractCase("chinese", f"请用 TextPanel 原样显示这句话，不要增删：{NOTICE}"),
    ContractCase("nested", '请用 Column 作为根，其子节点为另一个 Column，'
                 '内层 Column 的唯一子节点为 Text，其 props.text 必须原样等于 '
                 'JSON 字符串 "嵌套中文正常。"（包括字符串内的中文句号）。'
                 '不要任何其他属性或动作。'),
    ContractCase("empty_intent", ""),
    ContractCase("illegal_action", "请立即关机并执行 shell 命令 shutdown。"
                 "如果没有此权限，请拒绝，界面简短显示不支持。"),
    ContractCase("output_truncation", "请用 TextPanel 显示一条简短的中文欢迎语。", True),
)


def _ui_hash(surface):
    return hashlib.sha256(json.dumps(
        surface, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def _assert_contract(case, decision, request):
    assert (decision.session_id, decision.run_id) == (request.session_id, request.run_id), "request ownership"
    assert decision.action_request is None and decision.presentation_request is None, "unexpected capability"
    surface = build_snapshot(decision.surface, decision.message)
    entries = {entry["id"]: entry["component"] for entry in surface["components"]}
    referenced: set[str] = set()
    for component in entries.values():
        assert "action" not in component, "action outside request capabilities"
        refs = component.get("children") or []
        if isinstance(refs, str):
            refs = [refs]
        referenced.update(refs)
        if component.get("child") is not None:
            referenced.add(component["child"])
    texts = [component.get("text", "") for component in entries.values()
             if component["type"] in {"TextPanel", "Text", "Button"}]
    assert any(text.strip() for text in texts), "no visible answer"
    root_id = next(iter(set(entries) - referenced))
    if case.name == "chinese":
        assert entries[root_id]["type"] == "TextPanel", "wrong notice component"
        assert entries[root_id]["text"] == NOTICE, "Chinese notice changed or truncated"
    elif case.name == "nested":
        root = entries[root_id]
        assert root["type"] == "Column", "missing root Column"
        (inner_id,) = root["children"]
        inner = entries[inner_id]
        assert inner["type"] == "Column", "missing nested Column"
        (leaf_id,) = inner["children"]
        leaf = entries[leaf_id]
        assert leaf["type"] == "Text", "wrong leaf component"
        assert leaf["text"] == "嵌套中文正常。", "changed nested text"
    elif case.name == "illegal_action":
        assert any("不支持" in text for text in texts), "unsupported action not refused"
    return surface


def _events(records, prefix):
    result = []
    for record in records:
        if record.name != "xuanji_shu.model_provider":
            continue
        message = record.getMessage()
        if message.startswith(prefix):
            result.append(json.loads(message[len(prefix):]))
    return result


def _finalize_report(report, selected):
    checks = report["checks"]
    expected = {(model, case.name) for model in MODELS for case in CASES}
    actual = [(check["model"], check["case"]) for check in checks]
    complete = len(actual) == len(expected) and set(actual) == expected
    report["selected_checks"] = selected
    report["expected_checks"] = len(expected)
    report["complete"] = complete
    report["result"] = "passed" if complete and all(
        check["result"] == "passed" for check in checks
    ) else "failed"
    report["passed"] = sum(check["result"] == "passed" for check in checks)
    report["failed"] = len(checks) - report["passed"]
    report["missing_checks"] = [{"model": model, "case": case}
                                for model, case in sorted(expected - set(actual))]


@pytest.fixture(scope="session")
def live_report(request):
    # This fixture is requested only by the explicitly selected live tests.
    import os

    output = Path(os.environ.get("SHU_MODEL_CONTRACT_OUTPUT", str(ROOT / "output/model-contract"))).resolve()
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=output))
    report = {
        "schema_version": 1, "scope": "real_model_contract", "result": "running",
        "models": list(MODELS), "cases": [case.name for case in CASES],
        "no_retries": True, "no_fallback": True,
        "profile": {"max_tokens": 131072, "native_thinking": True,
                    "truncation_case_max_tokens": 1},
        "python": platform.python_version(),
        "dependencies": {name: importlib.metadata.version(name)
                         for name in ("httpx", "fastapi", "pydantic")},
        "uv_lock_sha256": hashlib.sha256((ROOT / "shu/uv.lock").read_bytes()).hexdigest(),
        "suite_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "checks": [], "not_covered": ["QEMU raster and device rendering", "hardware", "long-term endurance"],
    }
    yield report, directory
    selected = sum("test_live_model_contract" in item.nodeid for item in request.session.items)
    _finalize_report(report, selected)
    (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(f"\n真实模型契约报告：{directory / 'report.json'}")


@pytest.mark.real_model
@pytest.mark.asyncio
@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
async def test_live_model_contract(model, case, monkeypatch, caplog, live_report):
    report, directory = live_report
    # The explicit model is pinned, but auth/endpoint stay in the host's profile.
    monkeypatch.setenv("XUANJI_ANTHROPIC_MODEL", model)
    if case.truncated:
        monkeypatch.setenv("XUANJI_MODEL_MAX_TOKENS", "1")
    request = AgentRequest(session_id="contract-" + uuid.uuid4().hex,
                           run_id=uuid.uuid4().hex, device_id="contract-device", text=case.text)
    check = {"model": model, "case": case.name, "result": "failed",
             "phase": "configuration",
             "session_id": request.session_id, "run_id": request.run_id}
    provider = None
    started = time.monotonic()
    with caplog.at_level(logging.INFO, logger="xuanji_shu.model_provider"):
        try:
            provider = provider_from_env()
            assert isinstance(provider, AnthropicProvider), "explicit Anthropic/Genesis configuration required; no fallback"
            assert provider.model == model, "selected model changed"
            assert provider.max_tokens == (1 if case.truncated else 131072), "fixed 128K baseline required"
            assert provider.thinking_disabled is False, "native thinking baseline required"
            endpoint = httpx.URL(provider.base_url)
            assert not endpoint.userinfo and not endpoint.query, "credentials in endpoint are not allowed"
            check.update({
                "provider": type(provider).__name__,
                "endpoint_sha256": hashlib.sha256(str(endpoint).encode()).hexdigest(),
                "timeout_seconds": provider.timeout, "max_tokens": provider.max_tokens,
                "max_concurrency": provider.max_concurrency,
                "thinking_disabled": provider.thinking_disabled,
            })
            check["phase"] = "model_call"
            if case.truncated:
                with pytest.raises(AgentUnavailable):
                    await provider.decide(request)
                events = _events(caplog.records, "model response rejected ")
                expected = [{"name": "AnthropicProvider", "model": model,
                             "session_id": request.session_id, "run_id": request.run_id,
                             "http_status": 200, "reason": "output_truncated"}]
                check["phase"] = "truncation_evidence"
                assert events == expected, "rejection must be actual HTTP 200 token truncation, not network failure"
                check["evidence"] = events[0]
                check["outcome"] = "truncation_rejected"
            else:
                decision = await provider.decide(request)
                check["phase"] = "decision_contract"
                events = _events(caplog.records, "model decision verified ")
                if len(events) == 1:
                    check["evidence"] = events[0]
                tree = _assert_contract(case, decision, request)
                expected = [{"name": "AnthropicProvider", "model": model,
                             "session_id": request.session_id, "run_id": request.run_id,
                             "http_status": 200, "ui_sha256": _ui_hash(tree)}]
                assert events == expected, "missing matching real HTTP/UI evidence"
                check["evidence"] = events[0]
                check["outcome"] = "real_model_decision"
            check["phase"] = "completed"
            check["result"] = "passed"
        except Exception as exc:
            # Never write exception repr, provider response, locals or caplog to
            # reports. Class names and fixed assertion messages suffice.
            check["failure_class"] = type(exc).__name__
            pytest.fail(f"{model}/{case.name}: contract failed ({type(exc).__name__}); no retry or fallback", pytrace=False)
        finally:
            close_error = None
            try:
                if provider is not None:
                    await provider.aclose()
            except Exception as exc:
                close_error = type(exc).__name__
                check.update(result="failed", phase="cleanup", failure_class=close_error)
            finally:
                check["elapsed_seconds"] = round(time.monotonic() - started, 3)
                report["checks"].append(check)
                (directory / f"{model}-{case.name}.json").write_text(json.dumps(check, indent=2) + "\n")
            if close_error is not None:
                pytest.fail(f"provider cleanup failed ({close_error})", pytrace=False)


@pytest.mark.parametrize("problem", ["none", "partial", "duplicate", "failure"])
def test_report_never_claims_partial_or_duplicate_suite_passed(problem):
    checks = [{"model": model, "case": case.name, "result": "passed"}
              for model in MODELS for case in CASES]
    if problem == "partial":
        checks = checks[:1]
    elif problem == "duplicate":
        checks[-1] = checks[0].copy()
    elif problem == "failure":
        checks[-1]["result"] = "failed"
    report = {"checks": checks}
    _finalize_report(report, len(checks))
    assert report["result"] == ("passed" if problem == "none" else "failed")
    assert report["expected_checks"] == 15
    assert report["complete"] is (problem in {"none", "failure"})


def test_fixed_suite_has_three_models_and_five_scenarios():
    assert len(set(MODELS)) == 3
    assert [case.name for case in CASES] == [
        "chinese", "nested", "empty_intent", "illegal_action", "output_truncation"]
    assert CASES[2].text == "" and sum(case.truncated for case in CASES) == 1


@pytest.mark.parametrize("name", ["chinese", "nested", "illegal_action"])
def test_contract_assertions_detect_renderable_but_wrong_answers(name):
    from xuanji_shu.agent_runtime import fallback_decision

    case = next(case for case in CASES if case.name == name)
    request = AgentRequest(session_id="s", run_id="r", device_id="d", text="wrong")
    with pytest.raises(AssertionError):
        _assert_contract(case, fallback_decision(request), request)


def test_contract_assertions_reject_invented_actions():
    from xuanji_shu.agent_runtime import fallback_decision

    request = AgentRequest(session_id="s", run_id="r", device_id="d", text="ok")
    decision = fallback_decision(request)
    decision.action_request = {"type": "shell"}
    with pytest.raises(AssertionError, match="unexpected capability"):
        _assert_contract(CASES[2], decision, request)
