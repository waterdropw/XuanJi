"""Generation Lab server: profile browsing, sandboxed preview, run history.

Security posture (local developer tool):

* binds loopback by default; remote binding requires an explicit opt-in and
  a fixed lab token;
* every ``/api/*`` request except artifact content requires ``X-Lab-Token``;
* generated pages render in a sandboxed iframe without ``allow-same-origin``,
  so they cannot read the lab UI, its token, or the API-key fields;
* artifact content is public within the lab origin and CORS-enabled so the
  sandboxed page can import the locked engine module;
* model credentials are used per request and never stored or logged.

The lab publishes artifacts through the same ``POST /v1/artifacts`` contract
and serves them at the same ``/artifacts/<id>/v<version>`` paths as Shu, so
relative engine imports (``../threejs-engine/vN``) resolve exactly as in
production.
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import re
import secrets
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from .. import profiles
from ..artifacts import ArtifactStore
from ..contracts import AgentRequest
from ..model_provider import (
    PAGE_RENDER_TOOL,
    AnthropicProvider,
    OpenAICompatibleProvider,
)
from ..web_runtime import a2ui, threejs
from ..web_runtime.threejs import scene_template
from .lint import lint_system_prompt
from .runs import RunStore
from .ui import HTML_PAGE

logger = logging.getLogger(__name__)

DEFAULT_ARTIFACT_DIR = "xuanji-artifacts-lab"
DEFAULT_UI_CATALOG = ["TextPanel", "Column", "Text", "Button"]
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

ProviderFactory = Callable[[Any, profiles.GenerationProfile], Any]


class GenerateRequest(BaseModel):
    provider: str = "anthropic"
    model: str = "deepseek-chat"
    base_url: str = "https://api.deepseek.com/anthropic"
    api_key: str = ""
    auth_token: str = ""
    temperature: float = 0.7  # reserved; providers currently use defaults
    max_tokens: int = Field(default=8192, ge=1, le=128 * 1024)
    timeout: int = Field(default=60, ge=5, le=300)
    system_prompt: str = ""
    profile_ref: str = ""
    prompt: str


class LintRequest(BaseModel):
    system_prompt: str = ""


class QemuVerifyRequest(BaseModel):
    artifact_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    version: int = Field(ge=1)


class ArtifactPublishBody(BaseModel):
    artifact_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    content: str = Field(min_length=1)
    content_type: str = "text/html; charset=utf-8"


class SpecRenderRequest(BaseModel):
    spec: dict[str, Any]
    name: str = ""


class SpecDraftRequest(BaseModel):
    spec: dict[str, Any]


class PromptLabServer:
    """Local generation workbench (not a production control plane)."""

    def __init__(
        self,
        artifact_dir: str | Path = DEFAULT_ARTIFACT_DIR,
        *,
        token: str | None = None,
        base_url: str = "http://127.0.0.1:8080",
        qemu_base_url: str | None = None,
        run_db: str | Path | None = None,
        provider_factory: ProviderFactory | None = None,
    ) -> None:
        self.artifact_dir = Path(artifact_dir)
        self.artifact_store = ArtifactStore(self.artifact_dir)
        self.drafts_dir = self.artifact_dir / "specs"
        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        self.provenance_path = self.artifact_dir / "provenance.jsonl"
        self.runs = RunStore(run_db or (self.artifact_dir / "lab-runs.db"))
        self.token = token or secrets.token_urlsafe(24)
        self.base_url = base_url.rstrip("/")
        self.qemu_base_url = (qemu_base_url or "http://10.0.2.2:8080").rstrip("/")
        self.registry = profiles.ProfileRegistry()
        self._provider_factory: ProviderFactory = (
            provider_factory or self._build_provider)
        self._qemu_jobs: dict[str, dict[str, Any]] = {}
        self.app = FastAPI(title="XuanJi Generation Lab")
        self._setup_routes()

    # -- security ------------------------------------------------------------

    def _check_token(self, request: Request) -> None:
        supplied = request.headers.get("x-lab-token", "")
        if not secrets.compare_digest(supplied, self.token):
            raise HTTPException(status_code=403, detail="invalid lab token")

    # -- routes --------------------------------------------------------------

    def _setup_routes(self) -> None:
        @self.app.get("/", response_class=HTMLResponse)
        async def index() -> HTMLResponse:
            return HTMLResponse(
                HTML_PAGE.replace("__LAB_TOKEN_JSON__", json.dumps(self.token)),
                headers={
                    "X-Frame-Options": "DENY",
                    "Cache-Control": "no-store",
                    "Referrer-Policy": "no-referrer",
                },
            )

        @self.app.get("/api/profiles")
        async def list_profiles(request: Request) -> dict[str, Any]:
            self._check_token(request)
            return {"profiles": [
                {
                    "id": profile.id,
                    "version": profile.version,
                    "name": profile.name,
                    "description": profile.description,
                    "integrity": profile.integrity,
                }
                for profile in self.registry.list_profiles()
            ]}

        @self.app.get("/api/profiles/{profile_id}/{version}")
        async def get_profile(
            profile_id: str, version: int, request: Request,
        ) -> dict[str, Any]:
            self._check_token(request)
            try:
                profile = self.registry.get(profile_id, version)
            except ValueError as exc:
                raise HTTPException(status_code=404, detail="profile not found") from exc
            return {
                "id": profile.id,
                "version": profile.version,
                "name": profile.name,
                "description": profile.description,
                "integrity": profile.integrity,
                "system_prompt": profile.system_prompt,
            }

        @self.app.get("/api/template")
        async def template_info(request: Request) -> dict[str, Any]:
            self._check_token(request)
            return {
                "name": scene_template.TEMPLATE_NAME,
                "version": scene_template.TEMPLATE_VERSION,
                "engine": scene_template.TEMPLATE_ENGINE,
                "examples": scene_template.example_names(),
                "schema": scene_template.SPEC_SCHEMA,
            }

        @self.app.get("/api/specs")
        async def list_specs(request: Request) -> dict[str, Any]:
            self._check_token(request)
            return {"specs": self._list_specs()}

        @self.app.get("/api/specs/{name}")
        async def get_spec(name: str, request: Request) -> dict[str, Any]:
            self._check_token(request)
            try:
                source, spec = self._load_spec(name)
            except (ValueError, OSError):
                raise HTTPException(status_code=404, detail="spec not found") from None
            return {"name": name, "source": source, "spec": spec}

        @self.app.post("/api/specs/render")
        async def render_spec(
            body: SpecRenderRequest, request: Request,
        ) -> dict[str, Any]:
            self._check_token(request)
            return self._render_spec(body)

        @self.app.post("/api/specs/drafts/{name}")
        async def save_draft(
            name: str, body: SpecDraftRequest, request: Request,
        ) -> dict[str, Any]:
            self._check_token(request)
            return self._save_draft(name, body.spec)

        @self.app.delete("/api/specs/drafts/{name}")
        async def delete_draft(name: str, request: Request) -> dict[str, Any]:
            self._check_token(request)
            return self._delete_draft(name)

        @self.app.post("/api/lint")
        async def lint(body: LintRequest, request: Request) -> dict[str, Any]:
            self._check_token(request)
            return {"issues": lint_system_prompt(body.system_prompt)}

        @self.app.post("/api/generate")
        async def generate(body: GenerateRequest, request: Request) -> dict[str, Any]:
            self._check_token(request)
            return await self._generate(body)

        @self.app.get("/api/runs")
        async def list_runs(request: Request, limit: int = 30) -> dict[str, Any]:
            self._check_token(request)
            return {"runs": self.runs.list(limit)}

        @self.app.get("/api/runs/{run_id}")
        async def get_run(run_id: str, request: Request) -> dict[str, Any]:
            self._check_token(request)
            run = self.runs.get(run_id)
            if run is None:
                raise HTTPException(status_code=404, detail="run not found")
            return run

        @self.app.post("/v1/artifacts")
        async def publish_artifact(
            body: ArtifactPublishBody, request: Request,
        ) -> dict[str, Any]:
            # Same contract the model provider uses. Server-side publishers
            # carry no Origin; a browser cross-origin POST is rejected.
            if request.headers.get("origin") is not None:
                raise HTTPException(status_code=403, detail="browser publish rejected")
            try:
                meta = self.artifact_store.publish(
                    body.artifact_id, body.content, body.content_type)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="invalid artifact") from exc
            return {
                "artifact_id": meta["artifact_id"],
                "version": meta["version"],
                "integrity": meta["integrity"],
            }

        @self.app.get("/artifacts/{artifact_id}/v{version}")
        async def artifact_content(artifact_id: str, version: int) -> Response:
            return self._artifact_response(artifact_id, version)

        @self.app.get("/api/artifact/{artifact_id}/{version}")
        async def legacy_artifact_content(
            artifact_id: str, version: int,
        ) -> Response:
            return self._artifact_response(artifact_id, version)

        @self.app.post("/api/qemu/verify")
        async def qemu_verify(
            body: QemuVerifyRequest, request: Request,
        ) -> dict[str, Any]:
            self._check_token(request)
            return self._start_qemu(body)

        @self.app.get("/api/qemu/jobs/{job_id}")
        async def qemu_job(job_id: str, request: Request) -> dict[str, Any]:
            self._check_token(request)
            job = self._qemu_jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="job not found")
            return self._qemu_job_status(job)

    # -- generation ----------------------------------------------------------

    async def _generate(self, body: GenerateRequest) -> dict[str, Any]:
        try:
            profile = profiles.resolve_profile(
                body.profile_ref or None, self.registry)
        except (ValueError, RuntimeError):
            raise HTTPException(status_code=400, detail="invalid profile reference") from None
        try:
            provider = self._provider_factory(body, profile)
        except ValueError:
            raise HTTPException(status_code=400, detail="model credentials required") from None

        run_id = uuid.uuid4().hex
        request = AgentRequest(
            session_id="generation-lab",
            run_id=run_id,
            device_id="generation-lab",
            text=body.prompt,
            allowed_tools=[PAGE_RENDER_TOOL],
            ui_catalog=list(DEFAULT_UI_CATALOG),
        )
        started = time.monotonic()
        try:
            decision = await provider.decide(request)
        except Exception as exc:
            latency_ms = round((time.monotonic() - started) * 1000)
            provenance = self._last_provenance(run_id)
            self.runs.record(
                run_id=run_id,
                provider=body.provider, model=body.model, prompt=body.prompt,
                system_prompt=body.system_prompt,
                profile_ref=body.profile_ref,
                profile_id=profile.id, profile_version=profile.version,
                profile_integrity=profile.integrity,
                prompt_override=bool(provenance.get("prompt_override"))
                if provenance else bool(body.system_prompt.strip()),
                outcome="error", page_kind=(provenance or {}).get("page_kind", "none"),
                degrade_reason=(provenance or {}).get("degrade_reason"),
                latency_ms=latency_ms, provenance=provenance,
                error=type(exc).__name__,
            )
            logger.warning("lab generation failed (%s)", type(exc).__name__)
            raise HTTPException(
                status_code=500,
                detail=f"generation failed ({type(exc).__name__})",
            ) from exc
        finally:
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()

        latency_ms = round((time.monotonic() - started) * 1000)
        provenance = self._last_provenance(run_id)
        artifact = decision.artifact_request.artifact if decision.artifact_request else None
        page_kind = (provenance or {}).get("page_kind")
        if page_kind is None:
            page_kind = "artifact" if artifact is not None else "none"
        outcome = (provenance or {}).get("outcome")
        if outcome is None:
            outcome = "published" if artifact is not None else "text_only"
        prompt_override = bool(
            provenance.get("prompt_override") if provenance
            else body.system_prompt.strip())
        lint = lint_system_prompt(body.system_prompt.strip() or profile.system_prompt)

        self.runs.record(
            run_id=run_id,
            provider=body.provider, model=body.model, prompt=body.prompt,
            system_prompt=body.system_prompt,
            profile_ref=body.profile_ref,
            profile_id=profile.id, profile_version=profile.version,
            profile_integrity=profile.integrity,
            prompt_override=prompt_override,
            outcome=outcome, page_kind=page_kind,
            degrade_reason=(provenance or {}).get("degrade_reason"),
            artifact_id=artifact.artifact_id if artifact else None,
            artifact_version=artifact.version if artifact else None,
            artifact_integrity=artifact.integrity if artifact else None,
            latency_ms=latency_ms, message=decision.message,
            surface=decision.surface, provenance=provenance,
        )

        result: dict[str, Any] = {
            "run_id": run_id,
            "session_id": decision.session_id,
            "message": decision.message,
            "surface": decision.surface,
            "model": body.model,
            "latency_seconds": round(latency_ms / 1000, 2),
            "outcome": outcome,
            "page_kind": page_kind,
            "degrade_reason": (provenance or {}).get("degrade_reason"),
            "prompt_override": prompt_override,
            "profile": {
                "id": profile.id,
                "version": profile.version,
                "integrity": profile.integrity,
            },
            "lint": lint,
            "provenance": provenance,
        }
        if artifact is not None:
            result["artifact_request"] = {
                "artifact": {
                    "artifact_id": artifact.artifact_id,
                    "version": artifact.version,
                    "integrity": artifact.integrity,
                }
            }
        return result

    def _build_provider(self, body: GenerateRequest, profile: profiles.GenerationProfile):
        common = {
            "model": body.model,
            "base_url": body.base_url,
            "timeout": body.timeout,
            "max_tokens": body.max_tokens,
            "publish_base_url": self.base_url,
            "system_prompt": body.system_prompt.strip() or None,
            "profile": profile,
            "provenance_log": self.provenance_path,
        }
        if body.provider == "anthropic":
            if body.auth_token:
                return AnthropicProvider(auth_token=body.auth_token, **common)
            if body.api_key:
                return AnthropicProvider(api_key=body.api_key, **common)
            raise ValueError("anthropic credentials required")
        if body.provider == "openai":
            if not body.api_key:
                raise ValueError("openai credentials required")
            return OpenAICompatibleProvider(api_key=body.api_key, **common)
        raise ValueError("unsupported provider")

    # -- spec assets and drafts ---------------------------------------------

    _SPEC_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")

    def _reserved_spec(self, name: str) -> bool:
        return name == "default" or name in scene_template.example_names()

    def _draft_path(self, name: str) -> Path:
        if not self._SPEC_NAME.match(name):
            raise ValueError("invalid spec name")
        return self.drafts_dir / f"{name}.json"

    def _list_specs(self) -> list[dict[str, Any]]:
        specs = [{
            "name": "default", "source": "default",
            "title": scene_template.DEFAULT_SPEC.get("title"),
        }]
        for name in scene_template.example_names():
            specs.append({
                "name": name, "source": "example",
                "title": scene_template.load_example(name).get("title"),
            })
        for path in sorted(self.drafts_dir.glob("*.json")):
            name = path.stem
            if not self._SPEC_NAME.match(name):
                continue
            try:
                spec = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            specs.append({
                "name": name, "source": "draft",
                "title": spec.get("title") if isinstance(spec, dict) else None,
            })
        return specs

    def _load_spec(self, name: str) -> tuple[str, dict[str, Any]]:
        if name == "default":
            return "default", copy.deepcopy(scene_template.DEFAULT_SPEC)
        if name in scene_template.example_names():
            return "example", scene_template.load_example(name)
        path = self._draft_path(name)
        if not path.is_file():
            raise ValueError("spec not found")
        spec = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise ValueError("draft is not an object")
        return "draft", spec

    def _render_spec(self, body: SpecRenderRequest) -> dict[str, Any]:
        name = body.name.strip()
        if name and not self._SPEC_NAME.match(name):
            raise HTTPException(status_code=400, detail="invalid spec name")
        try:
            normalized = scene_template.validate_scene_spec(body.spec)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"spec invalid: {str(exc)[:300]}",
            ) from None
        engine = self.artifact_store.publish(
            threejs.ENGINE_ARTIFACT_ID,
            threejs.engine_bytes().decode("utf-8"),
            content_type=threejs.ENGINE_CONTENT_TYPE,
        )
        engine_import = f"../{engine['artifact_id']}/v{engine['version']}"
        renderer = self.artifact_store.publish(
            a2ui.RENDERER_ARTIFACT_ID,
            a2ui.renderer_bytes().decode("utf-8"),
            content_type=a2ui.RENDERER_CONTENT_TYPE,
        )
        renderer_import = (f"../{renderer['artifact_id']}"
                           f"/v{renderer['version']}")
        try:
            html = scene_template.build_scene_page_html(
                engine_import, renderer_import, normalized)
            meta = self.artifact_store.publish(
                "spec-" + (name or "preview"), html)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"spec page invalid: {str(exc)[:300]}",
            ) from None
        return {
            "name": name or "preview",
            "title": normalized.get("title"),
            "artifact": {
                "artifact_id": meta["artifact_id"],
                "version": meta["version"],
                "integrity": meta["integrity"],
            },
            "spec": normalized,
        }

    def _save_draft(self, name: str, spec: dict[str, Any]) -> dict[str, Any]:
        if self._reserved_spec(name):
            raise HTTPException(status_code=409, detail="draft name is reserved")
        try:
            path = self._draft_path(name)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid draft name") from None
        try:
            normalized = scene_template.validate_scene_spec(spec)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"spec invalid: {str(exc)[:300]}",
            ) from None
        temporary = path.with_suffix(".tmp")
        try:
            temporary.write_text(
                json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary.replace(path)
        except OSError:
            raise HTTPException(status_code=500, detail="failed to save draft") from None
        return {"name": name, "source": "draft", "title": normalized.get("title")}

    def _delete_draft(self, name: str) -> dict[str, Any]:
        if self._reserved_spec(name):
            raise HTTPException(status_code=409, detail="draft name is reserved")
        try:
            path = self._draft_path(name)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid draft name") from None
        try:
            path.unlink()
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="draft not found") from None
        except OSError:
            raise HTTPException(status_code=500, detail="failed to delete draft") from None
        return {"deleted": name}

    def _last_provenance(self, run_id: str) -> dict[str, Any] | None:
        try:
            with self.provenance_path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 64 * 1024))
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            return None
        for line in reversed(text.splitlines()):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("run_id") == run_id:
                return record
        return None

    # -- artifacts -----------------------------------------------------------

    def _artifact_response(self, artifact_id: str, version: int) -> Response:
        try:
            resolved = self.artifact_store.resolve(artifact_id, version)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="artifact not found") from exc
        return Response(
            content=resolved["content"],
            media_type=resolved["content_type"],
            headers={
                # Sandboxed iframe is an opaque origin: module imports of the
                # locked engine are cross-origin and need this header.
                "Access-Control-Allow-Origin": "*",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    # -- QEMU jobs -----------------------------------------------------------

    def _start_qemu(self, body: QemuVerifyRequest) -> dict[str, Any]:
        try:
            self.artifact_store.resolve(body.artifact_id, body.version)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="artifact not found") from exc
        if any(job["status"] == "running" for job in self._qemu_jobs.values()):
            raise HTTPException(status_code=409, detail="a QEMU verification is already running")
        root = Path.cwd()
        if not (root / "Makefile").is_file():
            raise HTTPException(
                status_code=409,
                detail="QEMU verification requires the source checkout (run from repo root)",
            )
        job_id = uuid.uuid4().hex
        log_dir = self.artifact_dir / "qemu-logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{job_id}.log"
        artifact_url = (
            f"{self.qemu_base_url}/artifacts/{body.artifact_id}/v{body.version}")
        command = [
            "make", "e2e-shu",
            "SHU_PAGE_GEN_ONLY=1",
            f"SHU_PAGE_URL={artifact_url}",
            f"SHU_ARTIFACT_BASE_URL={self.qemu_base_url}",
        ]
        try:
            with log_path.open("wb") as log:
                process = subprocess.Popen(
                    command, cwd=root, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            logger.warning("qemu verification failed to start (%s)", type(exc).__name__)
            raise HTTPException(status_code=500, detail="failed to start QEMU") from exc
        self._qemu_jobs[job_id] = {
            "id": job_id,
            "status": "running",
            "pid": process.pid,
            "process": process,
            "log": str(log_path),
            "artifact_url": artifact_url,
            "command": " ".join(command),
        }
        return {
            "status": "started",
            "job_id": job_id,
            "pid": process.pid,
            "log": str(log_path),
            "artifact_url": artifact_url,
            "command": " ".join(command),
        }

    def _qemu_job_status(self, job: dict[str, Any]) -> dict[str, Any]:
        process = job["process"]
        if job["status"] == "running":
            code = process.poll()
            if code is not None:
                job["status"] = "succeeded" if code == 0 else "failed"
                job["exit_code"] = code
        tail = ""
        try:
            text = Path(job["log"]).read_text(encoding="utf-8", errors="replace")
            tail = text[-2000:]
        except OSError:
            pass
        return {
            "id": job["id"],
            "status": job["status"],
            "pid": job["pid"],
            "exit_code": job.get("exit_code"),
            "log": job["log"],
            "artifact_url": job["artifact_url"],
            "tail": tail,
        }


def create_lab_app(**kwargs: Any) -> FastAPI:
    """Build a lab app; useful for tests and embedding."""
    return PromptLabServer(**kwargs).app


def main() -> None:
    parser = argparse.ArgumentParser(description="XuanJi Generation Lab")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--artifact-dir", default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--qemu-base-url", default=None,
                        help="guest-reachable base URL (default http://10.0.2.2:<port>)")
    args = parser.parse_args()

    loopback = args.host in LOOPBACK_HOSTS
    if not loopback:
        if os.environ.get("XUANJI_LAB_ALLOW_REMOTE") != "1":
            parser.error("non-loopback host requires XUANJI_LAB_ALLOW_REMOTE=1")
        if not os.environ.get("XUANJI_LAB_TOKEN"):
            parser.error("non-loopback host requires XUANJI_LAB_TOKEN")

    token = os.environ.get("XUANJI_LAB_TOKEN") or secrets.token_urlsafe(24)
    base_url = f"http://127.0.0.1:{args.port}"
    qemu_base_url = args.qemu_base_url or f"http://10.0.2.2:{args.port}"
    server = PromptLabServer(
        args.artifact_dir, token=token, base_url=base_url,
        qemu_base_url=qemu_base_url,
    )
    print(f"璇玑 Generation Lab: http://{args.host}:{args.port}")
    print(f"artifact dir: {args.artifact_dir} · run db: {server.runs.path}")
    uvicorn.run(server.app, host=args.host, port=args.port, log_level="warning")
