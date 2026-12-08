import asyncio
import glob
import json
from pathlib import Path
import time
from typing import Awaitable, Callable
from urllib.parse import parse_qs, quote, urlparse
import uuid
import psutil
import yt_dlp

BASE_DIR = Path(__file__).resolve().parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
TEMP_DIR = BASE_DIR / ".tmp"
SETTINGS_FILE = BASE_DIR / "settings.json"

DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_BROWSERS = {"chrome", "firefox", "edge", "brave", "opera", "safari"}


# --- File & Formatting Helpers ---

def format_bytes(size: float | int | None) -> str:
    if not size or size <= 0:
        return "Unknown"
    val = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.1f} {unit}" if unit in ("MB", "GB", "TB") else f"{val:.0f} {unit}"
        val /= 1024
    return "Unknown"


def resolve_safe_path(filename: str) -> Path | None:
    target = (DOWNLOAD_DIR / filename).resolve()
    return target if (target.parent == DOWNLOAD_DIR and target.is_file()) else None


def list_files(limit: int = 50) -> list[dict]:
    files = sorted(
        (f for f in DOWNLOAD_DIR.iterdir() if f.is_file() and not f.name.endswith((".part", ".ytdl"))),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:limit]
    return [
        {
            "filename": f.name,
            "ext": f.suffix.lstrip(".").upper() or "FILE",
            "size_text": format_bytes(f.stat().st_size),
            "download_url": f"/files/{quote(f.name)}",
        }
        for f in files
    ]


def delete_file(filename: str) -> bool:
    target = resolve_safe_path(filename)
    if not target:
        return False
    target.unlink(missing_ok=True)
    return True


def get_disk_info() -> dict:
    usage = psutil.disk_usage(str(DOWNLOAD_DIR))
    return {"free_text": format_bytes(usage.free), "used_percent": round(usage.percent, 1)}


def _load_limit() -> int:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return max(1, min(5, int(data.get("max_parallel", 2))))
    except (OSError, ValueError):
        return 2


def _save_limit(limit: int) -> int:
    val = max(1, min(5, int(limit)))
    SETTINGS_FILE.write_text(json.dumps({"max_parallel": val}, indent=2), encoding="utf-8")
    return val


# --- URL & Playlist Analyzer ---

def _is_playlist_url(url: str) -> bool:
    parsed = urlparse(url)
    if "/playlist" in parsed.path or "/sets/" in parsed.path:
        return True
    list_ids = parse_qs(parsed.query).get("list", [])
    return bool(list_ids and not list_ids[0].startswith("RD"))


def _estimate_bytes(fmt: dict | None, duration: float) -> int:
    if not fmt:
        return 0
    if fmt.get("filesize") or fmt.get("filesize_approx"):
        return int(fmt.get("filesize") or fmt.get("filesize_approx"))
    tbr = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    return int((float(tbr) * 1000 / 8) * duration) if (tbr and duration) else 0


def _format_duration(seconds: float) -> str:
    if not seconds:
        return ""
    hrs, rem = divmod(int(seconds), 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs}:{mins:02d}:{secs:02d}" if hrs else f"{mins}:{secs:02d}"


def _resolve_entry_url(entry: dict, extractor_key: str) -> str:
    raw = entry.get("webpage_url") or entry.get("url") or ""
    if raw.startswith(("http://", "https://")):
        return raw
    if raw and "youtube" in extractor_key.lower():
        return f"https://www.youtube.com/watch?v={raw}"
    return ""


def analyze_url(url: str, browser: str | None = None) -> dict:
    want_playlist = _is_playlist_url(url)
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": not want_playlist,
        "extract_flat": "in_playlist" if want_playlist else False,
        "playlistend": 200,
        "source_address": "0.0.0.0",
        "socket_timeout": 30,
    }
    if browser and browser.lower() in ALLOWED_BROWSERS:
        opts["cookiesfrombrowser"] = (browser.lower(),)

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.sanitize_info(ydl.extract_info(url, download=False))

    # Playlist response (fast flat listing)
    if info.get("_type") == "playlist" and info.get("entries"):
        extractor_key = info.get("extractor_key", "Playlist")
        entries = []
        for idx, item in enumerate(info["entries"], start=1):
            if not item:
                continue
            title = item.get("title") or f"Item {idx}"
            entry_url = _resolve_entry_url(item, extractor_key)
            if not entry_url or title in ("[Deleted video]", "[Private video]"):
                continue
            entries.append({
                "index": idx,
                "title": title,
                "url": entry_url,
                "duration": _format_duration(float(item.get("duration") or 0)),
                "uploader": item.get("uploader") or item.get("channel") or "",
            })

        thumb = info.get("thumbnail")
        if not thumb and info.get("thumbnails"):
            thumb = info["thumbnails"][-1].get("url")
        if not thumb and info["entries"]:
            first = next((e for e in info["entries"] if e), {})
            thumbs = first.get("thumbnails") or []
            thumb = first.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)

        return {
            "is_playlist": True,
            "title": info.get("title", "Playlist"),
            "uploader": info.get("uploader") or info.get("channel") or f"{len(entries)} items",
            "duration": f"{len(entries)} videos",
            "thumbnail": thumb,
            "platform": extractor_key,
            "entries": entries,
            "videos": [],
            "audios": [],
            "subtitles": [],
            "preview": None,
        }

    # Single media response
    duration = float(info.get("duration") or 0)
    formats = info.get("formats") or []

    audio_streams = sorted(
        (f for f in formats if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")),
        key=lambda f: f.get("abr") or f.get("tbr") or 0,
        reverse=True,
    )
    best_audio = audio_streams[0] if audio_streams else None
    best_audio_bytes = _estimate_bytes(best_audio, duration)

    # Deduplicate video resolutions, preferring H.264 (avc1) for universal browser playback
    video_map: dict[tuple[int, int], dict] = {}
    for f in formats:
        vcodec, height = f.get("vcodec"), f.get("height")
        if not vcodec or vcodec == "none" or not height:
            continue
        fps = int(round(f.get("fps") or 30))
        fps_bucket = 60 if fps >= 50 else 30
        has_audio = f.get("acodec") not in (None, "none")
        v_est = _estimate_bytes(f, duration)
        est = (v_est + (0 if has_audio else best_audio_bytes)) if v_est else 0
        score = (
            3 if vcodec.startswith("avc1") else (2 if f.get("ext") == "mp4" else 1),
            f.get("tbr") or f.get("vbr") or 0,
        )
        key = (int(height), fps_bucket)

        if key not in video_map or score > video_map[key]["_score"]:
            video_map[key] = {
                "_score": score,
                "format_id": f["format_id"],
                "label": f"{height}p{fps_bucket if fps_bucket == 60 else ''}",
                "height": int(height),
                "fps": fps,
                "ext": "mp4",
                "codec": vcodec.split(".")[0].upper(),
                "has_audio": has_audio,
                "size_text": f"~{format_bytes(est)}" if est else "Unknown",
                "note": "Direct" if has_audio else "Merged MP4",
            }

    videos = sorted(video_map.values(), key=lambda x: (x["height"], x["fps"]), reverse=True)
    for v in videos:
        v.pop("_score", None)

    if not videos and formats:
        fb = formats[-1]
        est = _estimate_bytes(fb, duration)
        videos.append({
            "format_id": fb["format_id"],
            "label": fb.get("format_note") or "Best Quality",
            "height": 0,
            "ext": fb.get("ext", "mp4"),
            "codec": "AUTO",
            "has_audio": True,
            "size_text": f"~{format_bytes(est)}" if est else "Unknown",
            "note": "Original",
        })

    audios = []
    if best_audio:
        ext = best_audio.get("ext", "m4a")
        abr = int(round(best_audio.get("abr") or best_audio.get("tbr") or 128))
        audios.append({
            "format_id": best_audio["format_id"],
            "label": f"Original ({ext.upper()})",
            "bitrate": f"{abr} kbps",
            "audio_bitrate": "0",
            "size_text": f"~{format_bytes(best_audio_bytes)}" if best_audio_bytes else "Unknown",
        })
    for kbps in ("320", "192", "128"):
        est = int((int(kbps) * 1000 / 8) * duration) if duration else best_audio_bytes
        audios.append({
            "format_id": "bestaudio/best",
            "label": f"MP3 ({kbps} kbps)",
            "bitrate": f"{kbps} kbps",
            "audio_bitrate": kbps,
            "size_text": f"~{format_bytes(est)}" if est else "Unknown",
        })

    subtitles, seen = [], set()
    for is_auto, key in ((False, "subtitles"), (True, "automatic_captions")):
        for lang, tracks in (info.get(key) or {}).items():
            if lang == "live_chat" or lang in seen or not tracks:
                continue
            seen.add(lang)
            subtitles.append({
                "lang": lang,
                "name": tracks[0].get("name") or lang.upper(),
                "auto": is_auto,
                "type_label": "Auto-generated" if is_auto else "Manual",
            })

    preview = None
    if info.get("extractor_key") == "Youtube" and info.get("id"):
        preview = {"kind": "embed", "url": f"https://www.youtube.com/embed/{info['id']}?autoplay=1"}
    else:
        direct = next(
            (
                f for f in reversed(formats)
                if f.get("ext") == "mp4"
                and f.get("vcodec") not in (None, "none")
                and f.get("acodec") not in (None, "none")
                and str(f.get("protocol", "")).startswith("http")
                and f.get("url")
            ),
            None,
        )
        if direct:
            preview = {"kind": "video", "url": direct["url"]}

    return {
        "is_playlist": False,
        "title": info.get("title", "Untitled Media"),
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": _format_duration(duration),
        "thumbnail": info.get("thumbnail"),
        "platform": info.get("extractor_key", "Media"),
        "entries": [],
        "videos": videos,
        "audios": audios,
        "subtitles": subtitles,
        "preview": preview,
    }


# --- Queue Manager (Parallel Single + Serial Playlist) ---

def _build_ydl_opts(req: dict, progress_hook, postprocessor_hook) -> dict:
    prefix = f"{int(req['playlist_index']):02d} - " if req.get("playlist_index") else ""
    opts: dict = {
        "paths": {"home": str(DOWNLOAD_DIR), "temp": str(TEMP_DIR)},
        "outtmpl": f"{prefix}%(extractor_key)s - %(title).65s [%(id)s].%(ext)s",
        "noplaylist": True,
        "restrictfilenames": True,
        "quiet": True,
        "no_warnings": True,
        "source_address": "0.0.0.0",
        "concurrent_fragment_downloads": 3,
        "socket_timeout": 30,
        "retries": 10,
        "fragment_retries": 10,
        "extractor_retries": 5,
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [postprocessor_hook],
    }
    browser = req.get("browser")
    if browser and browser.lower() in ALLOWED_BROWSERS:
        opts["cookiesfrombrowser"] = (browser.lower(),)

    mode = req.get("mode", "video")
    if mode == "subtitle":
        sub_ext = req.get("sub_format") if req.get("sub_format") in ("srt", "vtt") else "srt"
        opts.update({
            "skip_download": True,
            "writesubtitles": not req.get("sub_auto", False),
            "writeautomaticsub": bool(req.get("sub_auto", False)),
            "subtitleslangs": [req.get("sub_lang") or "en"],
            "subtitlesformat": f"{sub_ext}/best",
            "postprocessors": [{"key": "FFmpegSubtitlesConvertor", "format": sub_ext}],
        })
    elif mode == "audio":
        if req.get("audio_bitrate") == "0":
            fmt_id = req.get("format_id")
            opts["format"] = f"{fmt_id}/bestaudio/best" if fmt_id else "bestaudio/best"
        else:
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": req.get("audio_bitrate") or "192",
            }]
    else:
        fmt_id = req.get("format_id")
        max_h = int(req.get("max_height") or 0)
        if max_h > 0:
            fallback = (
                f"bestvideo[height<={max_h}][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={max_h}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={max_h}]+bestaudio/best[height<={max_h}]/best"
            )
        else:
            fallback = (
                "bestvideo[vcodec^=avc1]+bestaudio[ext=m4a]/"
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo+bestaudio/best"
            )

        if fmt_id:
            opts["format"] = (
                f"{fmt_id}/{fallback}" if req.get("has_audio", True)
                else f"{fmt_id}+bestaudio[ext=m4a]/{fmt_id}+bestaudio/{fallback}"
            )
        else:
            opts["format"] = fallback
        opts["merge_output_format"] = "mp4"
    return opts


class DownloadManager:
    def __init__(self, on_change: Callable[[], Awaitable[None]], on_files_change: Callable[[], Awaitable[None]]):
        self.max_parallel: int = _load_limit()
        self.tasks: dict[str, dict] = {}
        self.active_ids: set[str] = set()
        self._on_change = on_change
        self._on_files_change = on_files_change
        self._last_emit = 0.0

    def _public_view(self, task: dict) -> dict:
        return {k: v for k, v in task.items() if k not in ("request", "temp_files")}

    def public_tasks(self) -> list[dict]:
        items = list(self.tasks.values())
        active = [t for t in items if t["status"] in ("downloading", "processing", "starting")]
        queued = [t for t in items if t["status"] == "queued"]
        done = [t for t in reversed(items) if t["status"] not in ("downloading", "processing", "starting", "queued")]
        return [self._public_view(t) for t in (*active, *queued, *done)]

    def total_download_bps(self) -> float:
        return sum(
            float(self.tasks[tid].get("speed_bps") or 0)
            for tid in self.active_ids
            if self.tasks[tid].get("status") == "downloading"
        )

    def active_count_by_ip(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for tid in self.active_ids:
            ip = self.tasks.get(tid, {}).get("client_ip")
            if ip:
                counts[ip] = counts.get(ip, 0) + 1
        return counts

    async def set_max_parallel(self, limit: int) -> int:
        self.max_parallel = _save_limit(limit)
        self._dispatch()
        await self._on_change()
        return self.max_parallel

    def _create_task(self, req: dict, client_ip: str, serial_group: str | None = None) -> dict:
        tid = uuid.uuid4().hex[:10]
        task = {
            "id": tid,
            "label": req.get("label") or req["url"],
            "client_ip": client_ip,
            "serial_group": serial_group,
            "status": "queued",
            "stage": "Queued",
            "percent": 0.0,
            "speed_bps": 0.0,
            "eta": "",
            "cancelled": False,
            "result": None,
            "error": None,
            "request": req,
            "temp_files": set(),
        }
        self.tasks[tid] = task
        return task

    async def enqueue(self, req: dict, client_ip: str) -> dict:
        task = self._create_task(req, client_ip)
        self._dispatch()
        await self._on_change()
        return self._public_view(task)

    async def enqueue_batch(self, items: list[dict], client_ip: str, serial: bool = True) -> list[dict]:
        group_id = f"pl_{uuid.uuid4().hex[:8]}" if serial else None
        created = [self._create_task(req, client_ip, serial_group=group_id) for req in items]
        self._dispatch()
        await self._on_change()
        return [self._public_view(t) for t in created]

    async def cancel(self, task_id: str) -> bool:
        task = self.tasks.get(task_id)
        if not task:
            return False
        task["cancelled"] = True
        if task["status"] == "queued":
            task.update({"status": "cancelled", "stage": "Cancelled", "speed_bps": 0.0})
        elif task["status"] in ("starting", "downloading", "processing"):
            task["stage"] = "Cancelling..."
        await self._on_change()
        return True

    async def cancel_all(self) -> int:
        count = 0
        for task in self.tasks.values():
            if task["status"] in ("queued", "starting", "downloading", "processing"):
                task["cancelled"] = True
                count += 1
                if task["status"] == "queued":
                    task.update({"status": "cancelled", "stage": "Cancelled", "speed_bps": 0.0})
                else:
                    task["stage"] = "Cancelling..."
        if count:
            await self._on_change()
        return count

    async def retry(self, task_id: str) -> bool:
        task = self.tasks.get(task_id)
        if not task or task["status"] not in ("error", "cancelled"):
            return False
        task.update({
            "status": "queued",
            "stage": "Queued",
            "percent": 0.0,
            "speed_bps": 0.0,
            "eta": "",
            "cancelled": False,
            "error": None,
            "result": None,
            "temp_files": set(),
        })
        self._dispatch()
        await self._on_change()
        return True

    async def dismiss(self, task_id: str) -> bool:
        if task_id not in self.tasks or task_id in self.active_ids:
            return False
        self.tasks.pop(task_id, None)
        await self._on_change()
        return True

    def _dispatch(self) -> None:
        active_groups = {
            self.tasks[tid].get("serial_group")
            for tid in self.active_ids
            if self.tasks[tid].get("serial_group")
        }
        while len(self.active_ids) < self.max_parallel:
            next_id = next(
                (
                    tid for tid, t in self.tasks.items()
                    if t["status"] == "queued"
                    and (not t.get("serial_group") or t["serial_group"] not in active_groups)
                ),
                None,
            )
            if not next_id:
                break
            self.active_ids.add(next_id)
            grp = self.tasks[next_id].get("serial_group")
            if grp:
                active_groups.add(grp)
            self.tasks[next_id].update({"status": "starting", "stage": "Starting..."})
            asyncio.create_task(self._run_worker(next_id))

    def _cleanup_temps(self, task: dict) -> None:
        for p_str in list(task.get("temp_files", ())):
            for c in (Path(p_str), Path(f"{p_str}.part"), Path(f"{p_str}.ytdl")):
                if c.is_file() and c.parent.resolve() in (DOWNLOAD_DIR, TEMP_DIR):
                    c.unlink(missing_ok=True)

    async def _run_worker(self, task_id: str) -> None:
        task = self.tasks[task_id]
        loop = asyncio.get_running_loop()

        def notify(force: bool = False) -> None:
            now = time.monotonic()
            if (force or (now - self._last_emit >= 0.25)) and not loop.is_closed():
                self._last_emit = now
                try:
                    loop.call_soon_threadsafe(lambda: asyncio.create_task(self._on_change()))
                except RuntimeError:
                    pass

        def check_cancel() -> None:
            if task["cancelled"]:
                raise yt_dlp.utils.DownloadCancelled("Cancelled by user")

        def progress_hook(d: dict) -> None:
            check_cancel()
            for key in ("tmpfilename", "filename"):
                if d.get(key):
                    task["temp_files"].add(d[key])

            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total:
                    pct = min(99.0, round((d.get("downloaded_bytes", 0) / total) * 100, 1))
                elif d.get("fragment_count"):
                    pct = min(99.0, round((d.get("fragment_index", 0) / d["fragment_count"]) * 100, 1))
                else:
                    pct = None

                info = d.get("info_dict") or {}
                v, a = info.get("vcodec"), info.get("acodec")
                stage = (
                    "Downloading video..." if (v and v != "none" and a == "none")
                    else "Downloading audio..." if (a and a != "none" and v == "none")
                    else "Downloading..."
                )
                eta = d.get("eta")
                eta_str = f"{int(eta)//60:02d}:{int(eta)%60:02d}" if eta is not None else ""
                task.update({
                    "status": "downloading",
                    "stage": stage,
                    "percent": pct,
                    "speed_bps": float(d.get("speed") or 0),
                    "eta": eta_str,
                })
                notify()
            elif d.get("status") == "finished":
                task.update({
                    "status": "processing",
                    "stage": "Finalizing...",
                    "percent": 99.0,
                    "speed_bps": 0.0,
                    "eta": "",
                })
                notify(force=True)

        def postprocessor_hook(d: dict) -> None:
            check_cancel()
            if d.get("status") == "started":
                task.update({
                    "status": "processing",
                    "stage": "FFmpeg processing...",
                    "percent": 99.0,
                    "speed_bps": 0.0,
                    "eta": "",
                })
                notify(force=True)

        def execute_sync() -> dict:
            check_cancel()
            req = task["request"]
            opts = _build_ydl_opts(req, progress_hook, postprocessor_hook)
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(req["url"], download=True)
                prepared = Path(ydl.prepare_filename(info))

                if req.get("mode") == "subtitle":
                    sub_ext = req.get("sub_format") if req.get("sub_format") in ("srt", "vtt") else "srt"
                    matches = sorted(
                        DOWNLOAD_DIR.glob(f"{glob.escape(prepared.stem)}*.{sub_ext}"),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    if not matches:
                        raise RuntimeError("Subtitle track unavailable for this media.")
                    final_path = matches[0]
                else:
                    requested = info.get("requested_downloads")
                    if requested and requested[0].get("filepath"):
                        final_path = Path(requested[0]["filepath"])
                    elif req.get("mode") == "audio":
                        final_path = prepared if req.get("audio_bitrate") == "0" else prepared.with_suffix(".mp3")
                    else:
                        final_path = prepared.with_suffix(".mp4")

                    if not final_path.exists():
                        matches = sorted(
                            DOWNLOAD_DIR.glob(f"{glob.escape(prepared.stem)}*"),
                            key=lambda p: p.stat().st_mtime,
                            reverse=True,
                        )
                        if not matches:
                            raise RuntimeError("Output file could not be located.")
                        final_path = matches[0]

                return {"filename": final_path.name, "download_url": f"/files/{quote(final_path.name)}"}

        try:
            result = await asyncio.to_thread(execute_sync)
            task.update({
                "status": "completed",
                "stage": "Completed",
                "percent": 100.0,
                "speed_bps": 0.0,
                "eta": "",
                "result": result,
            })
            await self._on_files_change()
        except yt_dlp.utils.DownloadCancelled:
            self._cleanup_temps(task)
            task.update({"status": "cancelled", "stage": "Cancelled", "speed_bps": 0.0, "eta": ""})
        except Exception as exc:
            self._cleanup_temps(task)
            task.update({"status": "error", "stage": "Failed", "speed_bps": 0.0, "eta": "", "error": str(exc)})
        finally:
            self.active_ids.discard(task_id)
            self._dispatch()
            await self._on_change()