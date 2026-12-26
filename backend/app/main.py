"""Varden – application entry point."""
from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import (APP_NAME, BEDROCK_HOST, BEDROCK_PORT, PROXY_HOST, PROXY_PORT, STATIC_DIR, VERSION,
                     VOICE_HOST, VOICE_PORT, ensure_dirs)

ensure_dirs()

from . import api, auth, net  # noqa: E402  (data dirs must exist first)
from .backups import BackupManager  # noqa: E402
from .auth_lobby import AuthLobby  # noqa: E402
from .bedrock import BedrockProxy  # noqa: E402
from .manager import Manager  # noqa: E402
from .proxy import MinecraftProxy  # noqa: E402
from .voice import VoiceProxy  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
log = logging.getLogger("varden")


@asynccontextmanager
async def lifespan(app: FastAPI):
    manager = Manager()
    manager.migrate_setup_state(has_users=not auth.setup_required())
    manager.backups = BackupManager(manager)
    manager.voice = VoiceProxy(manager, VOICE_HOST, VOICE_PORT)
    manager.proxy = MinecraftProxy(manager, PROXY_HOST, PROXY_PORT, VOICE_HOST, VOICE_PORT)
    manager.auth_lobby = AuthLobby(manager)
    manager.bedrock = BedrockProxy(manager, BEDROCK_HOST, BEDROCK_PORT)
    api.manager = manager
    await manager.auth_lobby.start()
    await manager.proxy.start()
    await manager.voice.start()
    await manager.startup()
    manager.bedrock.launch()
    log.info("%s %s ready – %d server(s) configured", APP_NAME, VERSION, len(manager.instances))
    try:
        yield
    finally:
        log.info("Shutting down – stopping servers gracefully…")
        await manager.bedrock.close()
        await manager.auth_lobby.stop()
        await manager.shutdown()
        await manager.proxy.stop()
        await manager.voice.stop()
        api.export_jobs.close()
        await net.close()


app = FastAPI(title=APP_NAME, version=VERSION, lifespan=lifespan, docs_url="/api/docs", redoc_url=None,
              openapi_url="/api/openapi.json")


_SERVER_MUTATION_RE = re.compile(r"^/api/(?:servers|updates/servers)/([^/]+)(?:/(.*))?$")


def _notify_server_mutation(path: str) -> None:
    """Invalidate cached folder sizes in memory after a mutating panel call for a server."""
    m = _SERVER_MUTATION_RE.match(path)
    if not m:
        return
    sid = m.group(1)
    rest = (m.group(2) or "").strip("/")
    if rest in ("export", "public-page", "backups") or rest.startswith("export/"):
        return
    if rest.startswith("backups/") and not rest.endswith("/restore"):
        return
    mgr = getattr(api, "manager", None)
    inst = mgr.instances.get(sid) if mgr else None
    if inst is not None:
        api.notify_files_changed(inst)


# The only writes open to visitors who are not signed in.
_PUBLIC_WRITE_RE = re.compile(r"^/api/(?:auth/(?:setup|login|logout)|public/servers/[^/]+/start)$")
_PUBLIC_BODY_LIMIT = 16 * 1024


def _refuse_before_body(request: Request, path: str) -> JSONResponse | None:
    """Refuse a write nobody is entitled to before its body is read.

    FastAPI parses the body first and runs the login check of the endpoint second, so without this
    an anonymous upload would be received and written to the disk in full before the 401."""
    if not _PUBLIC_WRITE_RE.match(path):
        if auth.verify_token(request.cookies.get(auth.COOKIE)):
            return None
        return JSONResponse({"detail": "Wymagane logowanie"}, status_code=401)
    size = request.headers.get("content-length", "0")
    if "transfer-encoding" in request.headers or not size.isdecimal() or int(size) > _PUBLIC_BODY_LIMIT:
        return JSONResponse({"detail": "Zapytanie jest za duże"}, status_code=413)
    return None


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    path = request.scope["path"]
    writes = request.method not in ("GET", "HEAD", "OPTIONS")
    if path.startswith("/api/") and writes:
        # CSRF protection: state-changing API calls must carry a custom header, which browsers
        # never attach to cross-site form posts and which CORS blocks for foreign origins.
        if request.headers.get("x-requested-with") != "varden":
            return JSONResponse({"detail": "Brak nagłówka X-Requested-With"}, status_code=403)
        if refused := _refuse_before_body(request, path):
            return refused
    response = await call_next(request)
    if response.status_code < 400 and writes:
        _notify_server_mutation(path)
    if path.startswith("/map/"):
        response.headers.update(api.MAP_HEADERS)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.exception_handler(httpx.HTTPError)
@app.exception_handler(net.DownloadError)
async def upstream_error(request: Request, exc: Exception):
    """Modrinth, Mojang, Adoptium… refused or did not answer: a message instead of an internal error."""
    status, detail = net.explain(exc)
    log.warning("%s %s: %s", request.method, request.scope["path"], detail)
    return JSONResponse({"detail": detail}, status_code=status)


app.include_router(api.router)
app.include_router(api.public_router)


@app.get("/api/health")
async def health():
    return {"ok": True, "version": VERSION}


# ----------------------------------------------------------------- SPA
if (STATIC_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa(full_path: str):
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    candidate = (STATIC_DIR / full_path).resolve()
    if full_path and candidate.is_file() and candidate.is_relative_to(Path(STATIC_DIR).resolve()):
        return FileResponse(candidate)
    index = STATIC_DIR / "index.html"
    if index.exists():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"detail": "Frontend not built. Run `npm run build` in /frontend."}, status_code=503)
