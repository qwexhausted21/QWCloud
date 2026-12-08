import json
import os
from urllib.parse import quote

from anyio import CancelScope, to_thread
from fastapi import APIRouter, Depends, Request
from python_multipart.exceptions import MultipartParseError
from starlette.requests import ClientDisconnect
from starlette.responses import Response, StreamingResponse

from .files import BLOCK, FileError, file_errors, filename, path_parts
from .uploads import Upload, bad_multipart, boundary_for

router = APIRouter(prefix="/api/files")
MAX_JSON = 64 * 1024


def csrf(request: Request):
    if request.headers.getlist("x-qwc-csrf") != ["1"]:
        raise FileError(403, "X-QWC-CSRF: 1 required")


async def fields(request: Request, *names: str) -> dict:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise FileError(415, "Expected application/json")
    data = bytearray()
    try:
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_JSON:
                raise FileError(413, "Request too large")
            data.extend(chunk)
        payload = json.loads(data.decode("utf-8"))
        if isinstance(payload, dict) and payload.keys() == set(names) and all(
            isinstance(value, str) for value in payload.values()
        ):
            return payload
    except (ValueError, RecursionError, ClientDisconnect):
        pass
    raise FileError(422, "Invalid file operation request")


@router.get("")
def listing(request: Request, path: str = ""):
    return {"items": request.app.state.files.listing(path_parts(path))}


@router.get("/meta")
def get_metadata(request: Request, path: str = ""):
    return request.app.state.files.get(path_parts(path))


@router.get("/search")
def search(request: Request, q: str, path: str = ""):
    if len(q) > 1024:
        raise FileError(400, "Invalid search query")
    return {"items": request.app.state.files.listing(path_parts(path), q.casefold())}


class FileDownload(StreamingResponse):
    def __init__(self, fd: int, size: int, name: str):
        self.fd = fd
        self.size = size
        super().__init__(self.blocks(), media_type="application/octet-stream", headers={
            "Content-Length": str(size),
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "X-Content-Type-Options": "nosniff",
        })

    async def blocks(self):
        remaining = self.size
        while remaining:
            chunk = await to_thread.run_sync(os.read, self.fd, min(BLOCK, remaining))
            if not chunk:
                return
            remaining -= len(chunk)
            yield chunk

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            os.close(self.fd)


@router.get("/download")
def download(request: Request, path: str = ""):
    parts = path_parts(path, root=False)
    fd, size = request.app.state.files.download(parts)
    return FileDownload(fd, size, parts[-1])


@router.post("/mkdir", status_code=201, dependencies=[Depends(csrf)])
async def mkdir(request: Request):
    payload = await fields(request, "path")
    return await to_thread.run_sync(request.app.state.files.mkdir, path_parts(payload["path"], root=False))


@router.post("/rename", dependencies=[Depends(csrf)])
async def rename(request: Request):
    payload = await fields(request, "path", "name")
    parts = path_parts(payload["path"], root=False)
    dest = path_parts("/".join(parts[:-1] + (filename(payload["name"]),)), root=False)
    return await to_thread.run_sync(request.app.state.files.transfer, parts, dest)


@router.post("/move", dependencies=[Depends(csrf)])
async def move(request: Request):
    payload = await fields(request, "path", "destination")
    parts = path_parts(payload["path"], root=False)
    dest = path_parts(payload["destination"], root=False)
    return await to_thread.run_sync(request.app.state.files.transfer, parts, dest)


@router.post("/copy", status_code=201, dependencies=[Depends(csrf)])
async def copy(request: Request):
    payload = await fields(request, "path", "destination")
    parts = path_parts(payload["path"], root=False)
    dest = path_parts(payload["destination"], root=False)
    return await to_thread.run_sync(lambda: request.app.state.files.transfer(parts, dest, copy=True))


@router.delete("", status_code=204, dependencies=[Depends(csrf)])
def remove(request: Request, path: str = ""):
    request.app.state.files.remove(path_parts(path, root=False))
    return Response(status_code=204)


@router.post("/upload", status_code=201, dependencies=[Depends(csrf)])
async def upload(request: Request, path: str = ""):
    boundary = boundary_for(request.headers.get("content-type", ""))
    length = request.headers.get("content-length", "")
    files = request.app.state.files
    if length and (not length.isascii() or not length.isdecimal()):
        raise bad_multipart()
    length = length.lstrip("0")
    batch = Upload(files, path_parts(path), boundary)
    if len(length) > len(str(batch.request_limit)):
        raise FileError(413, "Upload limit exceeded")
    with file_errors():
        try:
            await to_thread.run_sync(batch.start, int(length or "0"))
            async for chunk in request.stream():
                for start in range(0, len(chunk), BLOCK):
                    await to_thread.run_sync(batch.feed, chunk[start:start + BLOCK])
            return {"items": await to_thread.run_sync(batch.publish)}
        except (MultipartParseError, ClientDisconnect):
            raise bad_multipart() from None
        finally:
            with CancelScope(shield=True):
                await to_thread.run_sync(batch.close)
