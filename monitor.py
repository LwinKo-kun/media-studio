import asyncio
import socket
import time
from typing import Callable
from fastapi import WebSocket
import psutil


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


LAN_IP = get_lan_ip()


def normalize_ip(ip: str | None) -> str:
    return (ip or "unknown").removeprefix("::ffff:")


def is_host_ip(ip: str | None) -> bool:
    return normalize_ip(ip) in {"127.0.0.1", "::1", "localhost", LAN_IP}


def parse_user_agent(ua: str) -> str:
    ua_l = ua.lower()
    os_name = (
        "Android" if "android" in ua_l
        else "iOS" if ("iphone" in ua_l or "ipad" in ua_l)
        else "Windows" if "windows" in ua_l
        else "macOS" if "mac os" in ua_l
        else "Linux" if "linux" in ua_l
        else "Device"
    )
    browser = (
        "Edge" if "edg" in ua_l
        else "Firefox" if "firefox" in ua_l
        else "Chrome" if "chrome" in ua_l
        else "Safari" if "safari" in ua_l
        else "Browser"
    )
    return f"{os_name} • {browser}"


class MonitorHub:
    def __init__(self, get_dl_bps: Callable[[], float], get_active_by_ip: Callable[[], dict[str, int]]):
        self.clients: dict[str, dict] = {}
        self._get_dl_bps = get_dl_bps
        self._get_active_by_ip = get_active_by_ip
        self._sampler_task: asyncio.Task | None = None

    def connected_devices(self) -> list[dict]:
        active_map = self._get_active_by_ip()
        grouped: dict[str, dict] = {}
        for c in self.clients.values():
            ip = c["ip"]
            if ip not in grouped:
                grouped[ip] = {
                    "ip": ip,
                    "device": c["device"],
                    "is_host": c["is_host"],
                    "tabs": 1,
                    "active_downloads": active_map.get(ip, 0),
                }
            else:
                grouped[ip]["tabs"] += 1
        return sorted(grouped.values(), key=lambda d: (not d["is_host"], d["ip"]))

    async def connect(self, client_id: str, ws: WebSocket, ip: str, user_agent: str) -> None:
        await ws.accept()
        clean_ip = normalize_ip(ip)
        self.clients[client_id] = {
            "ws": ws,
            "ip": clean_ip,
            "device": parse_user_agent(user_agent),
            "is_host": is_host_ip(clean_ip),
        }
        if self._sampler_task is None or self._sampler_task.done():
            self._sampler_task = asyncio.create_task(self._sample_loop())
        await self.broadcast_devices()

    async def disconnect(self, client_id: str) -> None:
        self.clients.pop(client_id, None)
        if not self.clients and self._sampler_task:
            self._sampler_task.cancel()
            self._sampler_task = None
        else:
            await self.broadcast_devices()

    async def broadcast(self, payload: dict, host_only: bool = False) -> None:
        stale = []
        for cid, client in list(self.clients.items()):
            if host_only and not client["is_host"]:
                continue
            try:
                await client["ws"].send_json(payload)
            except Exception:
                stale.append(cid)
        for cid in stale:
            self.clients.pop(cid, None)

    async def broadcast_devices(self) -> None:
        await self.broadcast({"type": "devices", "devices": self.connected_devices()}, host_only=True)

    async def _sample_loop(self) -> None:
        counters = psutil.net_io_counters()
        prev_bytes = counters.bytes_recv if counters else 0
        prev_time = time.monotonic()
        try:
            while self.clients:
                await asyncio.sleep(0.5)
                now = time.monotonic()
                counters = psutil.net_io_counters()
                curr_bytes = counters.bytes_recv if counters else prev_bytes
                net_bps = max(0.0, (curr_bytes - prev_bytes) / max(now - prev_time, 0.1))
                prev_bytes, prev_time = curr_bytes, now
                await self.broadcast({
                    "type": "telemetry",
                    "dl_bps": round(self._get_dl_bps(), 1),
                    "net_bps": round(net_bps, 1),
                })
        except asyncio.CancelledError:
            pass

    async def shutdown(self) -> None:
        if self._sampler_task:
            self._sampler_task.cancel()
        for client in list(self.clients.values()):
            try:
                await client["ws"].close()
            except Exception:
                pass
        self.clients.clear()