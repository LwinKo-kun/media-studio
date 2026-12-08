# Media Studio

A lightweight, self-hosted web interface for analyzing, previewing, and downloading video, audio, and subtitles from Youtube over your local network. Built with FastAPI, `yt-dlp`, FFmpeg, WebSockets, and Tailwind CSS with zero frontend build steps.

## Features

- **Format Analyzer & Size Estimates:** Inspects URLs before downloading to list deduplicated video resolutions (with combined video + audio size estimates), native/MP3 audio bitrates (320 / 192 / 128 kbps), and searchable `.SRT` / `.VTT` subtitles.
- **In-Browser Media Preview:** Preview YouTube embeds or direct streams before downloading, and stream saved video, audio, or subtitle files directly inside a modal with timeline scrubbing.
- **Real-Time Telemetry Graph:** 60fps HTML5 Canvas chart over a single WebSocket (`/ws`) displaying active `yt-dlp` download speed alongside total host network RX (`psutil`), automatically pausing redraws when idle.
- **Dynamic Parallel Queue:** Run 1–5 concurrent downloads (persisted to `settings.json`) with live progress bars, ETA, retry, and cancellation with automatic `.part` cleanup.
- **LAN & Mobile Support:** Host-only dashboard displays connected Wi-Fi devices, a scannable Phone QR modal, and a smart auto-save toggle (enabled by default on remote phones, disabled on the host to avoid duplicate copies).
- **Cookie Authentication:** Optional browser cookie pass-through (`firefox`, `chrome`, `brave`, `edge`) for age-restricted or login-gated links.
- **Storage Guard:** Monitors free host disk space and lets you download or delete saved files directly from the UI.

## Architecture

```mermaid
flowchart LR
    subgraph Clients["LAN Devices (Laptop / Phone)"]
        UI["index.html + app.js<br/>Tailwind UI & Canvas Graph"]
    end

    subgraph Server["FastAPI Server (main.py)"]
        REST["REST API<br/>/api/analyze, /api/downloads, /files"]
        WS["WebSocket Hub (/ws)<br/>monitor.py"]
        DM["DownloadManager<br/>downloader.py"]
    end

    subgraph System["Host System Tools"]
        YTDLP["yt-dlp + JS Runtime"]
        FFMPEG["FFmpeg"]
        DISK["downloads/ + settings.json"]
    end

    UI <-->|HTTP / Range Stream| REST
    UI <-->|500ms Telemetry & Events| WS
    REST --> DM
    DM <--> YTDLP
    DM <--> FFMPEG
    DM --> DISK
    WS -.->|psutil RX & Devices| Server
```

## Project Structure

```text
media-studio/
├── main.py            # FastAPI routes, WebSocket endpoint, static file serving
├── downloader.py      # yt-dlp analyzer, parallel download queue, file & disk helpers
├── monitor.py         # Connected LAN device registry & psutil speed sampler
├── index.html         # Responsive dark/light Tailwind UI & preview/QR modals
├── app.js             # WebSocket client, 60fps Canvas speed graph, DOM renderers
├── requirements.txt   # Python dependencies
├── LICENSE            # MIT License
└── downloads/         # Auto-created output directory (gitignored)
```

## Prerequisites

- **Python 3.10+**
- **FFmpeg** (required for merging 1080p+ video/audio streams, MP3 conversion, and subtitle conversion)
- **Deno** or **Node.js** (used by `yt-dlp` to solve YouTube player challenges)

Install system dependencies:

```bash
# Arch / CachyOS
sudo pacman -S ffmpeg deno

# Ubuntu / Debian
sudo apt install ffmpeg

# Windows (winget)
winget install Gyan.FFmpeg DenoLand.Deno

# macOS (Homebrew)
brew install ffmpeg deno
```

## Quick Start

```bash
git clone [https://github.com/LwinKo-kun/media-studio.git](https://github.com/LwinKo-kun/media-studio.git)
cd media-studio

python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1

pip install -r requirements.txt
python main.py
```

Open **`http://127.0.0.1:8000`** on your host machine.

> Use `http://127.0.0.1:8000` (not `0.0.0.0:8000`) on the host so the browser grants clipboard access for the **Paste** and **Copy LAN URL** buttons.

## Accessing from a Phone on Wi-Fi

1. Connect your laptop and phone to the same Wi-Fi network.
2. Allow inbound TCP port `8000` through your firewall if enabled (`sudo ufw allow 8000/tcp` on Linux, or allow private networks in Windows Defender Firewall).
3. Click **Phone QR** in the top bar on your laptop and scan the code, or open `http://<host-lan-ip>:8000` on your phone.

*Note: Changing the parallel download limit and viewing connected devices are restricted to the host machine (`127.0.0.1` / host LAN IP).*

## API Reference

| Method & Path | Description |
| :--- | :--- |
| `GET /api/bootstrap` | Initial state: host flag, LAN URL, parallel limit, tasks, saved files, disk stats, and connected devices |
| `POST /api/analyze` | Analyze a URL and return video, audio, subtitle options, and preview metadata |
| `POST /api/downloads` | Queue a video, audio, or subtitle download |
| `POST /api/downloads/{id}/cancel` | Cancel a queued or active download and remove `.part` temp files |
| `POST /api/downloads/{id}/retry` | Re-queue a failed or cancelled download |
| `DELETE /api/downloads/{id}` | Dismiss a non-active task from the queue |
| `PATCH /api/settings` | Update `max_parallel` (`1`–`5`, host only) |
| `GET /files/{filename}` | Download a file (append `?inline=1` for inline streaming and seeking) |
| `DELETE /api/files/{filename}` | Delete a saved file from `downloads/` |
| `WS /ws` | Live stream for speed telemetry, task progress, file changes, settings, and connected devices |

## Troubleshooting

- **Downloads fail after a platform update:** Activate `.venv` and update `yt-dlp`:
  ```bash
  pip install -U "yt-dlp[default]"
  ```
- **Missing 1080p / 4K options on YouTube:** Confirm both `ffmpeg` and `deno` (or `node`) are installed and available on your system `PATH`.
- **Login-restricted or age-gated posts:** Select a browser installed on the **host machine** in the Cookies dropdown (close the browser first on Windows if Chromium locks its cookie database).

## Disclaimer

This tool is intended strictly for personal archival of your own content, Creative Commons media, or material you have explicit permission to download. Respect copyright laws and the Terms of Service of the platforms you access.

## License

Licensed under the [MIT License](LICENSE).