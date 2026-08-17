"""control-panel FastAPI app.

Single origin: serves its own control-plane routes (auth/admin/admin_files/
resource/metrics), owns the data-plane (``compose()``), serves the user SPA at ``/`` and
``/sandbox`` and the admin SPA at ``/admin``, and runs the ext_proc EndpointPicker (``extproc.py``) that
agentgateway consults to steer runtime requests to the per-account agent-runner pod.
Runtime traffic does not pass through this app. No CORS (same-origin).
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

# Minimal containers may not register web font types; browsers refuse fonts
# served as application/octet-stream.
for _ext, _type in ((".woff2", "font/woff2"), (".woff", "font/woff"), (".ttf", "font/ttf"), (".otf", "font/otf")):
    mimetypes.add_type(_type, _ext)

from priva_common.body_limit import MaxBodySizeMiddleware
from priva_common.config import get_settings
from priva_common.logging import AccessLogMiddleware, configure_logging, get_app_logger, shutdown_logging

from .security_headers import SecurityHeadersMiddleware

logger = get_app_logger(__name__)


# Ceiling on a proxied request body. Generic proxy requests stream through; the
# single-request agent SSE protocol spools its body while the pod wakes. The global
# ceiling bounds both paths before runner route-level limits can inspect the body.
# It sits above the runner's own 100MB file cap so it never fires first.
MAX_PROXY_BODY_BYTES = 128 * 1024 * 1024
SSE_REQUEST_SPOOL_MEMORY_BYTES = 1024 * 1024
SSE_REQUEST_CHUNK_BYTES = 1024 * 1024
SSE_WAKE_STATUS_INTERVAL_SECONDS = 2.0

# The unauthenticated docs proxy relays an upstream bundle into this shared
# process. Bound it, and constrain the path it will fetch: no traversal, no
# scheme, no absolute path — just an ordinary relative asset name.
MAX_DOCS_BYTES = 16 * 1024 * 1024
# A character-class alone does NOT stop traversal: ".." is made entirely of
# permitted characters. Each segment must also not be "." or "..".
_DOCS_SEGMENT = re.compile(r"(?!\.{1,2}$)[A-Za-z0-9._~-]+")


def _safe_docs_path(sub: str) -> bool:
    return bool(sub) and all(_DOCS_SEGMENT.fullmatch(seg) for seg in sub.split("/"))


def _sse_event(event: str, data: dict) -> bytes:
    """Encode one compact, single-line SSE event."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n".encode("utf-8")

SPA_SHELL_CACHE_CONTROL = "no-cache"

SPA_ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"
TENANT_SYNC_INTERVAL_SECONDS = 60.0




async def _tenant_sync_loop() -> None:
    """Idempotent account -> AgentTenant repair backstop.

    A user can delete/re-apply a CR outside Control Panel. Re-reading the authoritative
    account/default records keeps identity and desired runtime snapshots complete without
    generating writes when nothing changed.
    """
    from .provisioner import sync_all_tenants

    while True:
        try:
            await asyncio.to_thread(sync_all_tenants)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("AgentTenant account sync failed: {}", exc)
        await asyncio.sleep(TENANT_SYNC_INTERVAL_SECONDS)


class SpaStaticFiles(StaticFiles):
    """Serve Vite SPA files with deployment-safe cache headers."""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = self._cache_control_for(full_path)
        return response

    @staticmethod
    def _cache_control_for(full_path) -> str:
        path = Path(full_path)
        if "assets" in path.parts:
            return SPA_ASSET_CACHE_CONTROL
        return SPA_SHELL_CACHE_CONTROL


def _repo_root() -> Path | None:
    """Locate the monorepo root relative to this file (dev checkout only)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "web" / "user").exists() or (parent / "priva" / "web").exists():
            return parent
    return None


def _dist_dir(env_var: str, bundled_subdir: str, *repo_candidates: str) -> Path:
    """Resolve a built SPA dist dir.

    Order: explicit env override -> bundled package data (``_web/<subdir>``, present in
    the installed wheel) -> dev repo checkout (the first existing ``repo_candidates``).
    The package-data hop is what makes ``priva-cloud control-panel`` self-contained
    outside the repo.
    """
    raw = os.environ.get(env_var)
    if raw:
        return Path(raw).expanduser()

    bundled = Path(__file__).resolve().parent / "_web" / bundled_subdir
    if bundled.exists():
        return bundled

    root = _repo_root()
    if root is not None:
        for rel in repo_candidates:
            cand = root / rel
            if cand.exists():
                return cand

    # Nothing found; return the bundled path so the caller's existence check logs a
    # clear "dist not found" warning pointing at the package-data location.
    return bundled


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # Fail loudly if this pod has no signing identity: the fallback is an
        # ephemeral in-process keypair, which makes every token this service
        # mints unverifiable by its peers while readiness stays green.
        from priva_common.service_identity import assert_configured
        assert_configured(signing=True)
        configure_logging(settings)

        # gRPC transport: CP is a data-plane *client* (data-spine runs as its own
        # pod). Only compose in-process when explicitly configured for it.
        if settings.dataspine.transport == "in_process":
            from priva_data_spine import compose
            compose()
        logger.info(
            "data-plane transport={}, backend={}, dsn={}",
            settings.dataspine.transport,
            settings.dataspine.backend,
            settings.dataspine.grpc_dsn,
        )

        # Start the ext_proc EPP server (the routing brain agentgateway calls).
        from .extproc import start_extproc_server
        extproc_server = await start_extproc_server(settings)
        tenant_sync_task = asyncio.create_task(
            _tenant_sync_loop(), name="agenttenant-account-sync")

        from priva_common.user_store import get_user_store
        try:
            users = get_user_store().list_users()
            logger.info("control-panel ready: users={}, extproc={}", len(users), settings.edge.extproc_port)
        except Exception as exc:
            logger.warning("user listing failed at boot: {}", exc)

        try:
            yield
        finally:
            tenant_sync_task.cancel()
            try:
                await tenant_sync_task
            except asyncio.CancelledError:
                pass
            try:
                extproc_server.close()
                await extproc_server.wait_closed()
            except Exception:
                pass
            logger.info("control-panel shutdown complete")
            shutdown_logging()

    app = FastAPI(
        title="Priva control-panel",
        version=settings.app_version,
        docs_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.edge.hsts_enabled,
                       csp_enforce=settings.edge.csp_enforce)
    # Outermost: refuse an oversized body while it is still arriving, before any
    # parser or proxy buffer touches it.
    app.add_middleware(MaxBodySizeMiddleware, max_bytes=MAX_PROXY_BODY_BYTES)
    if settings.edge.allowed_hosts:
        # Host-header allowlist (unset => off, so dev/minikube access by IP still
        # works). Blocks Host-header poisoning of any absolute URL we emit.
        #
        # The kubelet dials the readiness probe at the pod IP, so its Host header
        # can never appear in a hostname allowlist — without these entries,
        # configuring allowed_hosts at all takes the control-panel permanently
        # NotReady and with it the SPA, /api/* and the EPP.
        probe_hosts = ["localhost", "127.0.0.1"]
        pod_ip = os.environ.get("POD_IP", "").strip()
        if pod_ip:
            probe_hosts.append(pod_ip)
        app.add_middleware(TrustedHostMiddleware,
                           allowed_hosts=[*settings.edge.allowed_hosts, *probe_hosts])

    @app.get("/health", include_in_schema=False)
    async def health():
        # Self-reported downstream connectivity (control-panel's own data-spine dep)
        # for the admin System Map — keeps the per-service /health contract uniform.
        # Fail-soft + off-loaded so a slow data-spine never stalls the probe.
        import asyncio

        deps = []
        try:
            from priva_common.dataplane import get_client
            ok, detail = await asyncio.to_thread(lambda: get_client().admin.readyz())
            deps.append({"name": "data-spine", "ok": bool(ok), "detail": (detail or "")[:120]})
        except Exception as e:  # pragma: no cover - data-spine optional locally
            deps.append({"name": "data-spine", "ok": False, "detail": str(e)[:120]})

        return {"status": "ok", "service": "control-panel", "deps": deps,
                "time": datetime.now(timezone.utc).isoformat()}

    # The admin SPA is mounted at "/admin" (StaticFiles serves only "/admin/..."),
    # so a bare "/admin" with no trailing slash 404s. Redirect it to "/admin/".
    @app.get("/admin", include_in_schema=False)
    async def _admin_index_redirect():
        return RedirectResponse(url="/admin/")

    # Same story for the user SPA's /sandbox alias (it is also served at "/").
    @app.get("/sandbox", include_in_schema=False)
    async def _sandbox_index_redirect():
        return RedirectResponse(url="/sandbox/")

    # The agent-runner's OpenAPI docs (/sandbox/apidocs + the schema under it) are served
    # HERE, not via the InferencePool: the GIE/EPP response path buffers bodies to ~8KB,
    # which truncates the ~91KB schema. The schema is account-independent, so we proxy it
    # from ANY ready runner (full body, like the SPA bundles this app already serves). The
    # SPA's "API Doc" link opens /sandbox/apidocs in a new tab — a tokenless top-level nav,
    # so this is unauthenticated; it exposes only the API shape, never user data. Must
    # register BEFORE the "/sandbox" static mount so the SPA mount doesn't shadow it.
    @app.get("/sandbox/apidocs", include_in_schema=False)
    @app.get("/sandbox/apidocs/{sub:path}", include_in_schema=False)
    async def _sandbox_docs_proxy(sub: str = ""):
        from . import provisioner
        endpoint = await asyncio.to_thread(provisioner.any_ready_runner_endpoint)
        if not endpoint:
            return Response("agent sandbox is waking, retry in a moment", status_code=503)
        # `sub` is attacker-controlled and this route is unauthenticated. httpx
        # normalises dot segments, so an unguarded join lets an anonymous caller
        # steer the upstream request off /sandbox/apidocs to any path on the
        # runner pod. Allow only plain relative asset paths.
        if sub and not _safe_docs_path(sub):
            return Response("not found", status_code=404)
        url = f"http://{endpoint}/sandbox/apidocs" + (f"/{sub}" if sub else "")
        try:
            # trust_env=False: in-cluster pod-to-pod hop must not honor any host/system proxy.
            async with httpx.AsyncClient(trust_env=False, timeout=15.0) as cx:
                r = await cx.get(url)
                if len(r.content) > MAX_DOCS_BYTES:
                    return Response("docs bundle too large", status_code=502)
        except Exception as exc:
            return Response(f"docs upstream unavailable: {exc}", status_code=502)
        # Forward caching headers so the browser caches the ~3.7MB Scalar bundle instead
        # of re-fetching it (and this app re-proxying it) on every docs open.
        passthru = {k: v for k, v in r.headers.items()
                    if k.lower() in ("cache-control", "etag", "last-modified")}
        return Response(content=r.content, status_code=r.status_code, headers=passthru,
                        media_type=r.headers.get("content-type"))

    async def _spool_sse_request(request: Request):
        """Consume an agent-run request before opening its lifecycle response.

        Once StreamingResponse starts, Starlette's disconnect listener owns the ASGI receive
        channel, so the request body must already be safe to replay later when the pod is
        ready. Keep ordinary JSON in memory and roll large image payloads to /tmp instead of
        retaining up to the global proxy limit in the shared control-panel process.
        """
        spool = tempfile.SpooledTemporaryFile(max_size=SSE_REQUEST_SPOOL_MEMORY_BYTES)
        try:
            async for chunk in request.stream():
                spool.write(chunk)
            spool.seek(0)
            return spool
        except BaseException:
            spool.close()
            raise

    async def _stream_agent_run_with_wake(
        request: Request,
        user,
        provisioner,
    ) -> StreamingResponse:
        """Own one SSE response across sandbox wake and the relayed agent run.

        The client submits exactly once. Control Panel emits lifecycle events while the
        shared wake task runs, then dials the ready pod and relays its existing SSE bytes on
        the same response. Since HTTP 200 is already committed, every post-admission failure
        is represented by ``stream_error`` rather than an out-of-band HTTP retry contract.
        """
        from priva_common.runner_token import mint

        spool = await _spool_sse_request(request)
        query = request.url.query
        content_type = request.headers.get("content-type")
        declared = request.headers.get("content-length")
        wake_timeout_ms = int(float(get_settings().kubernetes.wake_timeout_seconds) * 1000)

        async def request_body():
            while True:
                chunk = await asyncio.to_thread(spool.read, SSE_REQUEST_CHUNK_BYTES)
                if not chunk:
                    return
                yield chunk

        async def stream():
            started = time.monotonic()
            upstream = None
            client = None
            try:
                yield _sse_event("stream_open", {"state": "accepted"})

                endpoint = None
                try:
                    async for state, candidate in provisioner.watch_wake(
                        user.account_id,
                        status_interval_seconds=SSE_WAKE_STATUS_INTERVAL_SECONDS,
                    ):
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        if state == "waking":
                            yield _sse_event("sandbox_status", {
                                "state": "waking",
                                "elapsed_ms": elapsed_ms,
                                "timeout_ms": wake_timeout_ms,
                            })
                        elif state == "ready":
                            endpoint = candidate
                            yield _sse_event("sandbox_status", {
                                "state": "ready",
                                "elapsed_ms": elapsed_ms,
                            })
                        elif state == "timeout":
                            yield _sse_event("stream_error", {
                                "code": "SANDBOX_START_TIMEOUT",
                                "stage": "sandbox",
                                "message": "Agent sandbox did not become ready before the startup timeout",
                                "fatal": True,
                                "retryable": True,
                            })
                            return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("SSE sandbox wake failed account={}: {}", user.account_id, exc)
                    yield _sse_event("stream_error", {
                        "code": "SANDBOX_START_FAILED",
                        "stage": "sandbox",
                        "message": "Agent sandbox failed to start",
                        "fatal": True,
                        "retryable": True,
                    })
                    return

                if not endpoint:
                    yield _sse_event("stream_error", {
                        "code": "SANDBOX_START_FAILED",
                        "stage": "sandbox",
                        "message": "Agent sandbox did not provide a ready endpoint",
                        "fatal": True,
                        "retryable": True,
                    })
                    return

                url = f"http://{endpoint}/api/sandbox/agent/run/stream"
                if query:
                    url += f"?{query}"
                headers = {
                    "X-Priva-Runner-Token": mint(user.account_id, user.username),
                    "Accept": "text/event-stream",
                }
                if content_type:
                    headers["Content-Type"] = content_type
                if declared and declared.isdigit():
                    headers["Content-Length"] = declared

                timeout = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)
                client = httpx.AsyncClient(trust_env=False, timeout=timeout)
                try:
                    upstream_request = client.build_request(
                        "POST", url, headers=headers, content=request_body())
                    upstream = await client.send(upstream_request, stream=True)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("SSE runner dial failed account={}: {}", user.account_id, exc)
                    yield _sse_event("stream_error", {
                        "code": "RUNNER_CONNECT_FAILED",
                        "stage": "run",
                        "message": "Unable to connect to the ready agent sandbox",
                        "fatal": True,
                        "retryable": True,
                    })
                    return

                if upstream.status_code >= 400:
                    detail = (await upstream.aread()).decode("utf-8", errors="replace")[:1000]
                    yield _sse_event("stream_error", {
                        "code": "RUN_REJECTED",
                        "stage": "run",
                        "message": detail or f"Agent run was rejected with HTTP {upstream.status_code}",
                        "status": upstream.status_code,
                        "fatal": True,
                        "retryable": upstream.status_code >= 500,
                    })
                    return

                if "text/event-stream" not in upstream.headers.get("content-type", "").lower():
                    yield _sse_event("stream_error", {
                        "code": "INVALID_UPSTREAM_RESPONSE",
                        "stage": "run",
                        "message": "Agent sandbox returned a non-SSE response",
                        "fatal": True,
                        "retryable": True,
                    })
                    return

                try:
                    async for chunk in upstream.aiter_raw():
                        yield chunk
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("SSE runner stream failed account={}: {}", user.account_id, exc)
                    yield _sse_event("stream_error", {
                        "code": "UPSTREAM_STREAM_CLOSED",
                        "stage": "run",
                        "message": "Agent sandbox stream closed unexpectedly",
                        "fatal": True,
                        "retryable": True,
                    })
            finally:
                if upstream is not None:
                    await upstream.aclose()
                if client is not None:
                    await client.aclose()
                spool.close()

        return StreamingResponse(
            stream(),
            status_code=200,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    # Large sandbox reads and multipart uploads are fetched HERE, not via the InferencePool, for the
    # same reason as /sandbox/apidocs: the GIE/EPP response path buffers bodies
    # to ~8KB (agentgateway hardcodes the EPP ext_proc to FullDuplexStreamed —
    # not a tunable buffer, no upstream fix), which truncates any response larger
    # than that (workflow session transcripts run 35-300KB, file previews up to
    # 1MB, big skill/log/listing bodies) and breaks JSON.parse on the client
    # ("Unterminated string"). This shared helper rides the "/" catch-all
    # (control-panel face, no ext_proc), so it returns the full body. It re-does
    # the EPP's per-account steering: auth the user's bearer token, wake their
    # pod, mint a per-account runner token, and proxy the allowed method — so a caller
    # reaches only their OWN pod. SSE callers (Accept: text/event-stream) branch to
    # _stream_runner_response below and are relayed chunk by chunk instead of buffered.
    async def _proxy_runner_request(request: Request, sandbox_path: str, method: str = "GET") -> Response:
        from . import provisioner
        from .services.auth import authenticate_raw_token
        from priva_common.runner_token import mint

        auth = request.headers.get("authorization", "")
        token = auth[7:] if auth.lower().startswith("bearer ") else None
        try:
            user = await authenticate_raw_token(token, request.headers.get("x-user-name"))
        except HTTPException as exc:
            if exc.status_code == 403:  # lifecycle gate fired: revoked, not unauthenticated
                return Response("account access revoked", status_code=403)
            user = None
        except Exception:
            user = None
        if user is None or not getattr(user, "account_id", None):
            return Response("Authentication required", status_code=401)
        if getattr(user, "status", "active") != "active":
            return Response("account access revoked", status_code=403)

        accept = request.headers.get("accept")
        if (method == "POST" and sandbox_path == "agent/run/stream"
                and "text/event-stream" in (accept or "").lower()):
            return await _stream_agent_run_with_wake(request, user, provisioner)

        try:
            endpoint = await provisioner.wake_and_wait(user.account_id)
        except Exception as exc:
            return Response(f"agent sandbox unavailable: {exc}", status_code=503)
        if not endpoint:
            return Response("agent sandbox is waking, retry in a moment", status_code=503)

        qs = request.url.query
        url = f"http://{endpoint}/api/sandbox/{sandbox_path}" + (f"?{qs}" if qs else "")
        headers = {"X-Priva-Runner-Token": mint(user.account_id, user.username)}
        content_type = request.headers.get("content-type")
        if content_type:
            headers["Content-Type"] = content_type
        if accept:
            headers["Accept"] = accept

        # Relay the request body as a STREAM. Buffering it here meant an upload
        # was resident in the shared control plane in full before a single byte
        # reached the pod — the whole allowed size, per concurrent request, in a
        # process every tenant shares. The ceiling itself is enforced upstream of
        # this by MaxBodySizeMiddleware, which counts bytes on the ASGI receive
        # channel, so cutting the buffer here loses no protection.
        body = request.stream() if method != "GET" else None
        declared = request.headers.get("content-length")
        if body is not None and declared and declared.isdigit():
            # Forward a known length so the pod sees an ordinary sized body
            # rather than a chunked one (httpx only falls back to
            # Transfer-Encoding: chunked when the length is unknown), which also
            # keeps the runner's own cheap Content-Length pre-check working.
            headers["Content-Length"] = declared

        # SSE must not be buffered: the caller needs events as they happen, and an
        # agent run outlives any sane total timeout. Hand it to the streaming path.
        if "text/event-stream" in (accept or "").lower():
            return await _stream_runner_response(url, headers, body, method, sse=True)

        # Relayed, not buffered. `r.content` held the pod's ENTIRE response in the
        # shared control-plane process before answering — and this lane exists to
        # carry large bodies (file downloads are capped at 100MB, transcripts run
        # to hundreds of KB), so that was the whole allowed size resident per
        # concurrent reader, in a process every tenant shares.
        return await _stream_runner_response(url, headers, body, method)

    async def _stream_runner_response(url: str, headers: dict, body, method: str,
                                      *, sse: bool = False) -> Response:
        """Relay the pod's response to the caller chunk by chunk.

        Used for every response on this lane. ``sse=True`` additionally disables
        the read timeout and sets the no-buffering headers a live event stream
        needs; ordinary responses keep a bounded read timeout.

        SSE on the /api/sandbox lane is truncated like any other body: agentgateway
        hardcodes the GIE EPP ext_proc to FullDuplexStreamed and ignores our
        mode_override, so a run's event stream is cut at ~8KB and the client never
        sees `result` (ADR 0003 exempted "streams/SSE/WS", but that reasoning only
        holds for WS — after the upgrade those bytes tunnel past ext_proc, while SSE
        is an ordinary response body). This lane rides the "/" catch-all, which has
        no ext_proc at all.

        read=None because the gap between two events is the model thinking, not a
        stalled socket; the run's own limits bound it. The client going away
        cancels this generator, which closes the upstream connection and lets the
        runner tear the run down.
        """
        # read=None for SSE: the gap between two events is the model thinking,
        # not a stalled socket. Ordinary responses keep a real read timeout.
        timeout = httpx.Timeout(connect=10.0, read=None if sse else 30.0,
                                write=30.0, pool=10.0)
        cx = httpx.AsyncClient(trust_env=False, timeout=timeout)
        try:
            req = cx.build_request(method, url, headers=headers, content=body)
            r = await cx.send(req, stream=True)
        except Exception as exc:
            await cx.aclose()
            return Response(f"runner upstream unavailable: {exc}", status_code=502)

        # An error reply is a small one-shot body, not a stream — read it whole so
        # the caller gets the message instead of an empty stream.
        if r.status_code >= 400:
            try:
                detail = await r.aread()
            finally:
                await r.aclose()
                await cx.aclose()
            return Response(content=detail, status_code=r.status_code,
                            media_type=r.headers.get("content-type", "application/json"))

        async def relay():
            try:
                async for chunk in r.aiter_raw():
                    yield chunk
            finally:
                await r.aclose()
                await cx.aclose()

        passthru: dict[str, str] = {}
        if sse:
            # No intermediary may buffer or cache a live event stream.
            passthru = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        else:
            # Forward a known length so the browser still gets a real progress
            # bar on downloads instead of a chunked response of unknown size.
            for k in ("content-length", "content-disposition", "cache-control", "etag"):
                if k in r.headers:
                    passthru[k] = r.headers[k]

        return StreamingResponse(
            relay(),
            status_code=r.status_code,
            media_type=r.headers.get(
                "content-type", "text/event-stream" if sse else "application/json"),
            headers=passthru,
        )

    # Generic large-body-safe read lane: any GET /api/cp-proxy/<path> is proxied to
    # the caller's pod at /api/sandbox/<path>. Not under /api/sandbox, so Gateway-API
    # most-specific-prefix routing sends it to the "/" catch-all (control-panel)
    # automatically — no deploy/gateway change needed. The SPA points its >8KB-risk
    # reads here (web/shared/api/client.js sandboxRead).
    @app.get("/api/cp-proxy/{sandbox_path:path}", include_in_schema=False)
    async def _cp_proxy_get(sandbox_path: str, request: Request):
        if ".." in sandbox_path:  # defense-in-depth: no path escape above /api/sandbox/
            return Response("invalid path", status_code=400)
        return await _proxy_runner_request(request, sandbox_path)

    @app.post("/api/cp-proxy/{sandbox_path:path}", include_in_schema=False)
    async def _cp_proxy_post(sandbox_path: str, request: Request):
        if ".." in sandbox_path:
            return Response("invalid path", status_code=400)
        return await _proxy_runner_request(request, sandbox_path, method="POST")

    # Back-compat alias for the original session-transcript proxy, now sharing the
    # helper above (the SPA's primary path is the generic /api/cp-proxy lane).
    @app.get("/api/session-history/{session_id}/messages", include_in_schema=False)
    async def _session_messages_proxy(session_id: str, request: Request):
        return await _proxy_runner_request(request, f"agent/sessions/{session_id}/messages")

    # --- CP-served routers ---
    from .routers.auth import router as auth_router
    from .routers.admin import router as admin_router
    from .routers.admin_files import router as admin_files_router
    from .routers.admin_scheduler import router as admin_scheduler_router
    from .routers.hook_policy import router as hook_policy_router
    from .routers.metrics import router as metrics_router
    from .routers.console import router as console_router
    from .routers.terminal import router as terminal_router

    # Per-user agent-runtime state (usage overview/stats/analytics + agent audit)
    # is served by the agent-runner from its /workspace PVC, not here. The CP only
    # retains control-plane audit, exposed at GET /api/auth/audit (auth router).
    # console_router: admin web terminal INTO control-plane pods (k8s exec bridge).
    # (The old /api/resource/models proxy is gone — the model-list connection test
    # is served pod-side at /api/sandbox/credentials/models, alongside the creds.)
    for r in (auth_router, admin_router, admin_files_router, admin_scheduler_router,
              hook_policy_router, metrics_router, console_router, terminal_router):
        app.include_router(r)

    # Runtime routes (/api/sandbox/* and /api/terminal/ws) are NOT served by CP:
    # agentgateway routes them to the per-account pod via the InferencePool, steered
    # by CP's ext_proc EPP (extproc.py).

    # --- SPA static serving: admin at /admin, the user SPA at /sandbox AND the "/"
    # catch-all. Most-specific mounts must register first; "/" stays last. The same
    # build is served at both user paths — index.html uses absolute /assets/... refs
    # (vite base "/"), which the "/" mount serves, so both /sandbox/ and / work. ---
    admin_dist = _dist_dir("PRIVA_WEB_DIST_ADMIN", "dist-admin", "web/admin/dist")
    user_dist = _dist_dir("PRIVA_WEB_DIST", "dist", "web/user/dist")
    if admin_dist.exists():
        app.mount("/admin", SpaStaticFiles(directory=admin_dist, html=True), name="admin-spa")
        logger.info("admin SPA mounted at /admin from {}", admin_dist)
    else:
        logger.warning("admin SPA dist not found at {} (run `npm run build:admin`)", admin_dist)
    if user_dist.exists():
        app.mount("/sandbox", SpaStaticFiles(directory=user_dist, html=True), name="user-spa-sandbox")
        app.mount("/", SpaStaticFiles(directory=user_dist, html=True), name="user-spa")
        logger.info("user SPA mounted at /sandbox and / from {}", user_dist)
    else:
        logger.warning("user SPA dist not found at {} (run `npm run build`)", user_dist)

    return app


app = create_app()
