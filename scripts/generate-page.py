#!/usr/bin/env python3
"""Host-side page generation lab for prompt tuning (no QEMU).

Runs the *production* generation path against a local Shu artifact server:

  real provider (ANTHROPIC_BASE_URL/MODEL or XUANJI_*) -> page_draft
  -> locked engine + page artifacts published to POST /v1/artifacts
  -> printed browser URL (top-level page, host WebGL2)

The page is served by the real ``create_app`` artifact routes, so engine
content-type, versioned URLs and the relative ``../threejs-engine/v1`` import
are identical to what the device consumes. Use ``--prompt-file`` to A/B
system prompts without editing the code.

Examples:
  uv run --project shu python scripts/generate-page.py \\
      --request "生成一个三维能量核心展示页" --open

  uv run --project shu python scripts/generate-page.py \\
      --request "..." --prompt-file /tmp/prompt-a.txt --out output/pagegen-lab
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shu" / "src"))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from xuanji_shu import model_provider as provider_module  # noqa: E402
from xuanji_shu.app import create_app  # noqa: E402
from xuanji_shu.artifacts import ArtifactStore  # noqa: E402
from xuanji_shu.contracts import AgentRequest  # noqa: E402
from xuanji_shu.model_provider import PAGE_RENDER_TOOL, provider_from_env  # noqa: E402


def start_artifact_server(store: ArtifactStore, base_url: str, port: int):
    app = create_app(artifact_store=store, artifact_base_url=base_url)
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        try:
            httpx.get(f"{base_url}/health", timeout=0.5)
            return thread
        except httpx.HTTPError:
            time.sleep(0.1)
    raise SystemExit("local artifact server did not start")


async def generate(request_text: str):
    provider = provider_from_env()
    if provider is None:
        raise SystemExit(
            "no model credentials: set ANTHROPIC_* / XUANJI_ANTHROPIC_* "
            "or XUANJI_GENESIS_CONFIG")
    try:
        request = AgentRequest(
            session_id="prompt-lab",
            run_id=f"lab-{int(time.time())}",
            device_id="local-browser",
            text=request_text,
            allowed_tools=[PAGE_RENDER_TOOL],
            ui_catalog=["TextPanel", "Column", "Text", "Button"],
        )
        started = time.monotonic()
        decision = await provider.decide(request)
        latency = time.monotonic() - started
        return decision, latency, getattr(provider, "model", None)
    finally:
        await provider.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, help="页面生成请求文本")
    parser.add_argument("--prompt-file",
                        help="覆盖系统提示词（prompt A/B 调优，不改代码）")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--out", default="output/pagegen-lab")
    parser.add_argument("--open", action="store_true", help="用默认浏览器打开")
    args = parser.parse_args()

    if args.prompt_file:
        provider_module._SYSTEM_PROMPT = Path(args.prompt_file).read_text(
            encoding="utf-8")

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    store = ArtifactStore(outdir / "artifacts")
    base_url = f"http://127.0.0.1:{args.port}"
    thread = start_artifact_server(store, base_url, args.port)
    # 生产发布通道指向本地樞：引擎与页面制品都经真实 /v1/artifacts 路由。
    os.environ["SHU_ARTIFACT_API_URL"] = base_url

    decision, latency, model = asyncio.run(generate(args.request))
    artifact = decision.artifact_request.artifact if decision.artifact_request else None
    summary = {
        "model": model,
        "latency_s": round(latency, 2),
        "message": decision.message,
        "artifact": artifact.model_dump() if artifact else None,
    }
    if artifact is None:
        print(json.dumps({**summary, "note": "text-only decision (no page_draft)"},
                         ensure_ascii=False, indent=2))
        return 1
    resolved = store.resolve(artifact.artifact_id, artifact.version,
                             expected_integrity=artifact.integrity)
    html = resolved["content"].decode("utf-8")
    page_file = outdir / f"{artifact.artifact_id}-v{artifact.version}.html"
    page_file.write_text(html, encoding="utf-8")
    url = f"{base_url}{store.url_path(artifact.artifact_id, artifact.version)}"
    summary.update({
        "url": url,
        "html_bytes": len(html.encode()),
        "engine_referenced": ("../threejs-engine/v" in html
                              or "/threejs-engine/v" in html),
        "page_file": str(page_file),
    })
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.open:
        webbrowser.open(url)
    print(f"页面：{url}")
    print("本地制品服务运行中，Ctrl-C 退出（页面在宿主浏览器用本机 GPU 渲染）")
    try:
        while thread.is_alive():
            thread.join(timeout=1)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
