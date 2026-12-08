import json
import logging
import platform
import re
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path

from anyio import to_thread
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from .api_files import router as files_router
from .files import FileError, Files
from .store import MAX_PASSWORD, MAX_USERNAME, SESSION_SECONDS, ConfigurationError, Store

logger = logging.getLogger("uvicorn.error")
SESSION_COOKIE = "__Host-qwc_session"
SESSION_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_LOGIN_BODY = 16 * 1024
COOKIE_OPTIONS = {"secure": True, "httponly": True, "samesite": "strict", "path": "/"}
FRONTEND_DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        store = Store.from_env()
        store.initialize()
        files = await to_thread.run_sync(Files, store.storage_dir)
    except ConfigurationError as exc:
        logger.error("QWCloud startup: %s", exc)
        raise RuntimeError("QWCloud configuration failed") from None
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        raise RuntimeError("Unable to initialize QWCloud runtime storage") from None
    app.state.store = store
    app.state.files = files
    logger.info("QWCloud backend initialized")
    try:
        yield
    finally:
        files.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def prevent_caching(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(OSError)
@app.exception_handler(sqlite3.Error)
async def runtime_unavailable(_request: Request, _exc: Exception):
    logger.error("QWCloud runtime storage unavailable")
    return JSONResponse({"detail": "Service unavailable"}, status_code=503)


@app.exception_handler(FileError)
async def file_error(_request: Request, exc: FileError):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status)


def require_json(request: Request):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected application/json")


async def read_credentials(request: Request, _json: None = Depends(require_json)) -> tuple[bytes, bytes]:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_LOGIN_BODY:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    try:
        payload = json.loads(body.decode("utf-8"))
        if isinstance(payload, dict) and payload.keys() == {"username", "password"}:
            username, password = payload["username"], payload["password"]
            if (
                isinstance(username, str) and 0 < len(username) <= MAX_USERNAME
                and isinstance(password, str) and 0 < len(password) <= MAX_PASSWORD
            ):
                return username.encode(), password.encode()
    except (ValueError, RecursionError):
        pass
    raise HTTPException(422, "Invalid login request")


def session_token(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not SESSION_FORMAT.fullmatch(token):
        raise HTTPException(401, "Authentication required")
    return token


def require_owner(request: Request, token: str = Depends(session_token)):
    if not request.app.state.store.has_session(token, int(time.time())):
        raise HTTPException(401, "Authentication required")


app.include_router(files_router, dependencies=[Depends(require_owner)])


@app.post("/api/auth/login")
def login(
    request: Request,
    response: Response,
    credentials: tuple[bytes, bytes] = Depends(read_credentials),
):
    store = request.app.state.store
    if not store.authenticate(*credentials):
        raise HTTPException(401, "Invalid credentials")
    token = store.create_session(int(time.time()))
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, **COOKIE_OPTIONS)
    logger.info("Owner signed in")
    return {"status": "ok"}


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, token: str = Depends(session_token), _json: None = Depends(require_json)):
    if not request.app.state.store.revoke_session(token, int(time.time())):
        raise HTTPException(401, "Authentication required")
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, **COOKIE_OPTIONS)
    logger.info("Owner signed out")
    return response


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/system", dependencies=[Depends(require_owner)])
def system(request: Request):
    total, used, free = request.app.state.files.disk_usage()
    return {
        "server": {"service": "QWCloud", "os": platform.system(), "architecture": platform.machine()},
        "storage": {"total_bytes": total, "used_bytes": used, "free_bytes": free},
    }


def build_file(path: Path) -> Path:
    try:
        # Refuse symlinks, including a symlinked dist or assets directory.
        if path.resolve(strict=True) == path and path.is_file():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    raise HTTPException(404, "Not found")


@app.api_route("/", methods=["GET", "HEAD"])
def frontend_index():
    return FileResponse(build_file(FRONTEND_DIST / "index.html"))


@app.api_route("/assets/{asset_path:path}", methods=["GET", "HEAD"])
def frontend_asset(asset_path: str):
    parts = asset_path.split("/")
    if any(not part or part.startswith(".") or "\\" in part for part in parts):
        raise HTTPException(404, "Not found")
    build_file(FRONTEND_DIST / "index.html")
    asset = build_file(FRONTEND_DIST.joinpath("assets", *parts))
    return FileResponse(asset, headers={"X-Content-Type-Options": "nosniff"})
