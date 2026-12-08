import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import uuid

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl
import uvicorn

from downloader import (
    DownloadManager,
    analyze_url,
    delete_file,
    get_disk_info,
    list_files,
    resolve_safe_path,
)
from monitor import LAN_IP, MonitorHub, is_host_ip, normalize_ip

PORT = 8000
BASE_DIR = Path(__file__).resolve().parent


async def _broadcast_tasks() -> None:
    await monitor.broadcast({"type": "tasks", "tasks": manager.public_tasks()})
    await monitor.broadcast_devices()


async def _broadcast_files() -> None:
    await monitor.broadcast({"type": "files", "files": list_files(), "disk": get_disk_info()})


manager = DownloadManager(on_change=_broadcast_tasks, on_files_change=_broadcast_files)
monitor = MonitorHub(
    get_dl_bps=manager.total_download_bps,
    get_active_by_ip=manager.active_count_by_ip,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    print("\n  Media Studio Ready")
    print(f"  ├─ Host:  http://127.0.0.1:{PORT}")
    print(f"  └─ Phone: http://{LAN_IP}:{PORT}\n")
    yield
    await monitor.shutdown()


app = FastAPI(title="Media Studio", lifespan=lifespan)


class AnalyzeBody(BaseModel):
    url: HttpUrl
    browser: str | None = None


class DownloadBody(BaseModel):
    url: HttpUrl
    label: str = ""
    mode: str = "video"
    format_id: str | None = None
    has_audio: bool = True
    max_height: int | None = None
    audio_bitrate: str = "192"
    sub_lang: str | None = None
    sub_auto: bool = False
    sub_format: str = "srt"
    browser: str | None = None


class PlaylistEntryBody(BaseModel):
    url: HttpUrl
    title: str
    index: int


class PlaylistDownloadBody(BaseModel):
    entries: list[PlaylistEntryBody]
    mode: str = "video"
    max_height: int | None = None
    audio_bitrate: str = "192"
    browser: str | None = None


class SettingsBody(BaseModel):
    max_parallel: int


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(BASE_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/app.js", include_in_schema=False)
async def app_js():
    return FileResponse(
        BASE_DIR / "app.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/api/bootstrap")
async def bootstrap(request: Request):
    ip = normalize_ip(request.client.host if request.client else "")
    host = is_host_ip(ip)
    return {
        "is_host": host,
        "lan_url": f"http://{LAN_IP}:{PORT}",
        "max_parallel": manager.max_parallel,
        "tasks": manager.public_tasks(),
        "files": list_files(),
        "disk": get_disk_info(),
        "devices": monitor.connected_devices() if host else [],
    }


@app.post("/api/analyze")
async def api_analyze(body: AnalyzeBody):
    try:
        return await asyncio.to_thread(analyze_url, str(body.url), body.browser)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/downloads")
async def api_enqueue(body: DownloadBody, request: Request):
    ip = normalize_ip(request.client.host if request.client else "unknown")
    payload = body.model_dump()
    payload["url"] = str(body.url)
    return await manager.enqueue(payload, client_ip=ip)


@app.post("/api/downloads/playlist")
async def api_enqueue_playlist(body: PlaylistDownloadBody, request: Request):
    if not body.entries:
        raise HTTPException(status_code=400, detail="Select at least one playlist item")
    ip = normalize_ip(request.client.host if request.client else "unknown")
    items = [
        {
            "url": str(e.url),
            "label": f"{e.index:02d} • {e.title}",
            "playlist_index": e.index,
            "mode": body.mode,
            "max_height": body.max_height,
            "audio_bitrate": body.audio_bitrate,
            "browser": body.browser,
        }
        for e in body.entries
    ]
    return await manager.enqueue_batch(items, client_ip=ip, serial=True)


@app.post("/api/downloads/cancel-all")
async def api_cancel_all():
    cancelled = await manager.cancel_all()
    return {"cancelled": cancelled}


@app.post("/api/downloads/{task_id}/cancel")
async def api_cancel(task_id: str):
    if not await manager.cancel(task_id):
        raise HTTPException(status_code=404, detail="Task not found")
    return {"ok": True}


@app.post("/api/downloads/{task_id}/retry")
async def api_retry(task_id: str):
    if not await manager.retry(task_id):
        raise HTTPException(status_code=400, detail="Task cannot be retried")
    return {"ok": True}


@app.delete("/api/downloads/{task_id}")
async def api_dismiss(task_id: str):
    if not await manager.dismiss(task_id):
        raise HTTPException(status_code=400, detail="Cannot dismiss active or missing task")
    return {"ok": True}


@app.patch("/api/settings")
async def api_settings(body: SettingsBody, request: Request):
    ip = normalize_ip(request.client.host if request.client else "")
    if not is_host_ip(ip):
        raise HTTPException(status_code=403, detail="Host laptop only")
    new_limit = await manager.set_max_parallel(body.max_parallel)
    await monitor.broadcast({"type": "settings", "max_parallel": new_limit})
    return {"max_parallel": new_limit}


@app.delete("/api/files/{filename}")
async def api_delete_file(filename: str):
    if not delete_file(filename):
        raise HTTPException(status_code=404, detail="File not found")
    await _broadcast_files()
    return {"ok": True}


@app.get("/files/{filename}")
async def serve_file(filename: str, inline: bool = False):
    target = resolve_safe_path(filename)
    if not target:
        raise HTTPException(status_code=404, detail="File not found")
    if inline:
        return FileResponse(path=target)
    return FileResponse(path=target, filename=target.name)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    cid = uuid.uuid4().hex[:8]
    ip = normalize_ip(ws.client.host if ws.client else "unknown")
    ua = ws.headers.get("user-agent", "")
    await monitor.connect(cid, ws, ip, ua)
    try:
        while True:
            await ws.receive_text()
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass
    finally:
        await monitor.disconnect(cid)


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=PORT, reload=False)