const $ = (id) => document.getElementById(id);

const VIDEO_EXTS = new Set(["MP4", "WEBM", "MKV", "MOV"]);
const AUDIO_EXTS = new Set(["MP3", "M4A", "WAV", "OGG", "OPUS", "FLAC"]);
const TEXT_EXTS = new Set(["SRT", "VTT"]);

const state = {
  isHost: false,
  lanUrl: "",
  maxParallel: 2,
  analysis: null,
  url: "",
  filteredSubs: [],
  myTaskIds: new Set(),
  autoSavedIds: new Set(),
  taskSig: "",
};

const esc = (v) =>
  String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

const formatSpeed = (bps) =>
  !bps || bps < 1024 ? `${Math.round(bps || 0)} B/s`
  : bps < 1048576 ? `${(bps / 1024).toFixed(0)} KB/s`
  : `${(bps / 1048576).toFixed(2)} MB/s`;

function previewKind(ext) {
  const upper = String(ext || "").toUpperCase();
  if (VIDEO_EXTS.has(upper)) return "video";
  if (AUDIO_EXTS.has(upper)) return "audio";
  if (TEXT_EXTS.has(upper)) return "text";
  return null;
}

function showError(msg) {
  $("error-box").textContent = msg;
  $("error-box").classList.remove("hidden");
}

// --- 1. API & WebSocket ---

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function connectSocket(onMessage, onStatus) {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  let retryDelay = 1000;

  (function open() {
    onStatus("connecting");
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.onopen = () => {
      retryDelay = 1000;
      onStatus("online");
    };
    ws.onmessage = (e) => {
      try {
        onMessage(JSON.parse(e.data));
      } catch {}
    };
    ws.onclose = () => {
      onStatus("offline");
      setTimeout(open, retryDelay);
      retryDelay = Math.min(retryDelay * 1.5, 6000);
    };
  })();
}

// --- 2. On-Demand 60fps Speed Graph ---

class SpeedGraph {
  constructor(canvas, points = 60) {
    this.canvas = canvas;
    this.container = canvas.parentElement;
    this.ctx = canvas.getContext("2d");
    this.points = points;
    this.dl = new Array(points).fill(0);
    this.net = new Array(points).fill(0);
    this.targetDl = this.targetNet = this.smoothDl = this.smoothNet = 0;
    this.rafId = null;

    this._resize();
    new ResizeObserver(() => this._resize()).observe(this.container);
  }

  push(dlBps, netBps) {
    this.targetDl = Math.max(0, dlBps || 0);
    this.targetNet = Math.max(0, netBps || 0);
    this.dl.push(this.targetDl);
    this.net.push(this.targetNet);
    if (this.dl.length > this.points) this.dl.shift();
    if (this.net.length > this.points) this.net.shift();
    this.schedule();
  }

  schedule() {
    if (!this.rafId && !document.hidden) {
      this.rafId = requestAnimationFrame(() => this._tick());
    }
  }

  _resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = this.container.getBoundingClientRect();
    this.w = Math.max(Math.floor(rect.width), 1);
    this.h = Math.max(Math.floor(rect.height), 1);
    this.canvas.width = Math.round(this.w * dpr);
    this.canvas.height = Math.round(this.h * dpr);
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this._draw();
  }

  _drawLine(values, maxVal, stroke, topFill, bottomFill, dashed = false) {
    const { ctx, w, h } = this;
    const usableH = h - 16;
    const stepX = w / (values.length - 1);

    ctx.save();
    ctx.beginPath();
    values.forEach((v, i) => {
      const x = i * stepX;
      const y = h - 4 - (v / maxVal) * usableH;
      if (i === 0) ctx.moveTo(x, y);
      else {
        const px = (i - 1) * stepX;
        const py = h - 4 - (values[i - 1] / maxVal) * usableH;
        const cx = (px + x) / 2;
        ctx.bezierCurveTo(cx, py, cx, y, x, y);
      }
    });

    ctx.strokeStyle = stroke;
    ctx.lineWidth = 2;
    if (dashed) ctx.setLineDash([4, 4]);
    ctx.stroke();

    ctx.setLineDash([]);
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();

    const grad = ctx.createLinearGradient(0, 12, 0, h);
    grad.addColorStop(0, topFill);
    grad.addColorStop(1, bottomFill);
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.restore();
  }

  _draw() {
    const dlView = [...this.dl.slice(0, -1), this.smoothDl];
    const netView = [...this.net.slice(0, -1), this.smoothNet];
    const peak = Math.max(102400, ...dlView, ...netView) * 1.15;
    const isDark = document.documentElement.classList.contains("dark");
    const { ctx, w, h } = this;

    ctx.clearRect(0, 0, w, h);
    this._drawLine(netView, peak, "#06b6d4", "rgba(6,182,212,0.16)", "rgba(6,182,212,0)", true);
    this._drawLine(dlView, peak, "#6366f1", "rgba(99,102,241,0.32)", "rgba(99,102,241,0.02)");

    ctx.fillStyle = isDark ? "#71717a" : "#52525b";
    ctx.font = "10px ui-monospace, SFMono-Regular, monospace";
    ctx.fillText(formatSpeed(peak), 6, 12);
  }

  _tick() {
    this.rafId = null;
    this.smoothDl += (this.targetDl - this.smoothDl) * 0.2;
    this.smoothNet += (this.targetNet - this.smoothNet) * 0.2;
    this._draw();

    const moving =
      Math.abs(this.targetDl - this.smoothDl) > 2 ||
      Math.abs(this.targetNet - this.smoothNet) > 2;
    if (moving && !document.hidden) this.schedule();
  }
}

// --- 3. Media Preview Modal (Proper Media Teardown) ---

function closePreview() {
  const modal = $("preview-modal");
  const body = $("preview-body");
  if (!modal || !body) return;

  // Explicitly stop & unload video/audio/iframe so Chromium never keeps playing audio
  body.querySelectorAll("video, audio").forEach((el) => {
    try {
      el.pause();
      el.removeAttribute("src");
      el.load();
    } catch {}
  });
  body.querySelectorAll("iframe").forEach((el) => {
    el.src = "about:blank";
  });

  body.innerHTML = "";
  modal.classList.add("hidden");
}

async function openPreview({ title, url, kind }) {
  const modal = $("preview-modal");
  const body = $("preview-body");
  if (!modal || !body) return;

  closePreview();
  $("preview-modal-title").textContent = title || "Preview";
  modal.classList.remove("hidden");

  if (kind === "embed") {
    const iframe = document.createElement("iframe");
    iframe.src = url;
    iframe.className = "w-full aspect-video rounded";
    iframe.allow = "autoplay; fullscreen";
    iframe.allowFullscreen = true;
    body.appendChild(iframe);
  } else if (kind === "video") {
    const video = document.createElement("video");
    video.src = url;
    video.controls = true;
    video.autoplay = true;
    video.playsInline = true;
    video.className = "w-full max-h-[70vh] rounded bg-black";
    body.appendChild(video);
  } else if (kind === "audio") {
    const audio = document.createElement("audio");
    audio.src = url;
    audio.controls = true;
    audio.autoplay = true;
    audio.className = "w-full my-6";
    body.appendChild(audio);
  } else if (kind === "text") {
    const pre = document.createElement("pre");
    pre.className = "w-full max-h-[65vh] overflow-auto text-xs font-mono text-zinc-200 whitespace-pre-wrap p-2";
    pre.textContent = "Loading...";
    body.appendChild(pre);
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error();
      pre.textContent = await res.text();
    } catch {
      pre.textContent = "Could not load subtitle file.";
    }
  }
}

// --- 4. UI Renderers ---

function renderParallel() {
  if (!state.isHost) return;
  $("parallel-box").classList.remove("hidden");
  $("parallel-box").classList.add("flex");
  $("parallel-btns").innerHTML = [1, 2, 3, 4, 5].map((n) => `
    <button type="button" data-limit="${n}"
      class="w-7 h-6 rounded text-xs font-mono font-semibold cursor-pointer ${
        n === state.maxParallel
          ? "bg-indigo-600 text-white"
          : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100"
      }">${n}</button>
  `).join("");
}

function renderDevices(devices) {
  if (!state.isHost) return;
  $("devices-card").classList.remove("hidden");
  $("device-count").textContent = `${devices.length} online`;
  $("devices-list").innerHTML = devices.map((d) => `
    <div class="flex items-center justify-between gap-2 px-3 py-2.5 text-xs">
      <div class="flex items-center gap-2 min-w-0">
        <span class="w-2 h-2 rounded-full bg-emerald-500 shrink-0"></span>
        <div class="min-w-0">
          <div class="font-semibold truncate flex items-center gap-1.5">
            <span>${esc(d.device)}</span>
            ${d.is_host ? '<span class="px-1.5 py-0.5 rounded font-mono text-[10px] bg-indigo-500/15 text-indigo-500">HOST</span>' : ""}
          </div>
          <div class="text-zinc-500 font-mono text-[11px]">${esc(d.ip)} &bull; ${d.tabs} tab${d.tabs > 1 ? "s" : ""}</div>
        </div>
      </div>
      <span class="shrink-0 font-mono text-[11px] text-zinc-500">${d.active_downloads ? `${d.active_downloads} active` : "Idle"}</span>
    </div>
  `).join("");
}

function taskMeta(t) {
  const pct = t.percent === null ? "Working..." : `${Math.max(0, Math.min(100, t.percent || 0))}%`;
  return [pct, t.speed_bps > 0 ? formatSpeed(t.speed_bps) : "", t.eta ? `ETA ${t.eta}` : ""].filter(Boolean).join(" • ");
}

function renderTasks(tasks) {
  $("queue-card").classList.toggle("hidden", !tasks.length);
  if (!tasks.length) {
    state.taskSig = "";
    $("queue-list").innerHTML = "";
    $("cancel-all-btn")?.classList.add("hidden");
    return;
  }

  const activeCount = tasks.filter((t) =>
    ["queued", "starting", "downloading", "processing"].includes(t.status)
  ).length;
  $("cancel-all-btn")?.classList.toggle("hidden", activeCount < 2);

  const autoSave = $("auto-save-toggle").checked;
  for (const t of tasks) {
    if (t.status === "completed" && t.result && state.myTaskIds.has(t.id) && !state.autoSavedIds.has(t.id)) {
      state.autoSavedIds.add(t.id);
      if (autoSave) {
        const a = document.createElement("a");
        a.href = t.result.download_url;
        a.download = t.result.filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }
    }
  }

  const sig = tasks.map((t) => `${t.id}:${t.status}`).join("|");
  if (sig === state.taskSig) {
    for (const t of tasks) {
      const card = $("queue-list").querySelector(`[data-task-id="${t.id}"]`);
      if (!card) continue;
      const pct = t.percent === null ? 100 : Math.max(0, Math.min(100, t.percent || 0));
      card.querySelector(".q-fill").style.width = `${pct}%`;
      card.querySelector(".q-stage").textContent = t.error || t.stage;
      card.querySelector(".q-meta").textContent = taskMeta(t);
    }
    return;
  }

  state.taskSig = sig;
  $("queue-list").innerHTML = tasks.map((t) => {
    const pct = t.percent === null ? 100 : Math.max(0, Math.min(100, t.percent || 0));
    const working = ["queued", "starting", "downloading", "processing"].includes(t.status);
    const barCls =
      t.status === "completed" ? "bg-emerald-500"
      : t.status === "error" || t.status === "cancelled" ? "bg-red-500"
      : "bg-indigo-500";
    const stageCls = t.status === "completed" ? "text-emerald-500" : t.status === "error" ? "text-red-500" : "";

    return `
      <div data-task-id="${t.id}" class="p-3 rounded-md border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-[#0a0c10] space-y-2">
        <div class="flex items-center justify-between gap-2">
          <span class="text-xs font-semibold truncate">${esc(t.label)}</span>
          <div class="flex items-center gap-1.5 shrink-0">
            ${working
              ? `<button data-task-action="cancel" data-id="${t.id}" class="px-2 py-0.5 text-[11px] font-semibold rounded border border-red-500/40 text-red-500 hover:bg-red-500/10 cursor-pointer">Cancel</button>`
              : `${t.status === "error" || t.status === "cancelled"
                  ? `<button data-task-action="retry" data-id="${t.id}" class="px-2 py-0.5 text-[11px] font-semibold rounded bg-indigo-600 text-white cursor-pointer">Retry</button>`
                  : ""}
                 <button data-task-action="dismiss" data-id="${t.id}" class="px-2 py-0.5 text-[11px] font-semibold rounded border border-zinc-300 dark:border-zinc-700 text-zinc-500 hover:text-zinc-200 cursor-pointer">Dismiss</button>`}
          </div>
        </div>
        <div class="w-full h-1.5 rounded-full bg-zinc-200 dark:bg-zinc-800 overflow-hidden">
          <div class="q-fill h-full ${barCls} transition-[width] duration-200 ${t.percent === null ? "animate-pulse" : ""}" style="width:${pct}%"></div>
        </div>
        <div class="flex justify-between gap-2 text-[11px] text-zinc-500">
          <span class="q-stage truncate ${stageCls}">${esc(t.error || t.stage)}</span>
          <span class="q-meta font-mono tabular-nums shrink-0">${esc(taskMeta(t))}</span>
        </div>
      </div>
    `;
  }).join("");
}

function renderFiles(files, disk) {
  if (disk) $("disk-badge").textContent = `${disk.free_text} free`;
  $("files-list").innerHTML = files.length
    ? files.map((f) => {
        const kind = previewKind(f.ext);
        return `
          <div class="flex items-center justify-between gap-3 py-2.5">
            <div class="min-w-0 flex-1">
              <a href="${esc(f.download_url)}" download class="block text-sm font-medium truncate hover:text-indigo-500">${esc(f.filename)}</a>
              <span class="text-[11px] text-zinc-500 font-mono">${esc(f.ext)} &bull; ${esc(f.size_text)}</span>
            </div>
            <div class="flex items-center gap-1.5 shrink-0">
              ${kind
                ? `<button type="button" data-preview-url="${esc(f.download_url)}?inline=1" data-preview-kind="${kind}" data-preview-title="${esc(f.filename)}"
                    class="px-2.5 py-1 text-xs font-semibold rounded border border-zinc-300 dark:border-zinc-700 hover:border-indigo-500 cursor-pointer">
                    Preview
                  </button>`
                : ""}
              <button type="button" data-delete-file="${encodeURIComponent(f.filename)}"
                class="px-2.5 py-1 text-xs font-semibold rounded border border-zinc-300 dark:border-zinc-700 text-red-500 hover:bg-red-500/10 cursor-pointer">
                Delete
              </button>
            </div>
          </div>
        `;
      }).join("")
    : `<p class="text-xs text-zinc-500 text-center py-6">No files downloaded yet.</p>`;
}

function switchTab(tab) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    const active = b.dataset.tab === tab;
    b.classList.toggle("border-indigo-500", active);
    b.classList.toggle("text-zinc-900", active);
    b.classList.toggle("dark:text-zinc-100", active);
    b.classList.toggle("border-transparent", !active);
    b.classList.toggle("text-zinc-500", !active);
  });
  $("tab-video").classList.toggle("hidden", tab !== "video");
  $("tab-audio").classList.toggle("hidden", tab !== "audio");
  $("tab-subtitle").classList.toggle("hidden", tab !== "subtitle");
}

function renderSubtitles(query = "") {
  const q = query.toLowerCase();
  state.filteredSubs = (state.analysis?.subtitles || []).filter(
    (s) => s.name.toLowerCase().includes(q) || s.lang.toLowerCase().includes(q)
  );
  $("sub-list").innerHTML = state.filteredSubs.length
    ? state.filteredSubs.map((s, i) => `
        <div class="flex items-center justify-between gap-2 px-3 py-2.5 hover:bg-zinc-100 dark:hover:bg-[#161a23]">
          <div class="min-w-0">
            <div class="text-sm font-semibold truncate">${esc(s.name)}</div>
            <div class="text-xs text-zinc-500">${esc(s.lang)} &bull; ${esc(s.type_label)}</div>
          </div>
          <button data-dl-type="subtitle" data-idx="${i}"
            class="px-3 py-1 text-xs font-semibold text-white rounded-md bg-indigo-600 hover:bg-indigo-500 cursor-pointer shrink-0">
            Download
          </button>
        </div>
      `).join("")
    : `<p class="text-xs text-zinc-500 text-center py-6">No matching subtitles.</p>`;
}

function updatePlaylistCount() {
  const checked = $("pl-list").querySelectorAll("input[type=checkbox]:checked").length;
  const total = state.analysis?.entries?.length || 0;
  $("pl-count").textContent = `${checked} / ${total} selected`;
  $("pl-toggle-all").checked = checked > 0 && checked === total;
  $("pl-download-btn").disabled = checked === 0;
}

function renderPlaylist(entries) {
  $("pl-list").innerHTML = entries.map((item, i) => `
    <label class="flex items-center justify-between gap-3 px-3 py-2 hover:bg-zinc-100 dark:hover:bg-[#161a23] cursor-pointer">
      <div class="flex items-center gap-2.5 min-w-0">
        <input type="checkbox" data-pl-idx="${i}" checked class="w-4 h-4 accent-indigo-600 shrink-0 cursor-pointer" />
        <span class="text-xs font-mono text-zinc-500 shrink-0">${String(item.index).padStart(2, "0")}</span>
        <span class="text-xs sm:text-sm font-medium truncate">${esc(item.title)}</span>
      </div>
      <span class="text-[11px] font-mono text-zinc-500 shrink-0">${esc(item.duration)}</span>
    </label>
  `).join("");
  updatePlaylistCount();
}

// --- 5. Event Wiring & Bootstrap ---

const graph = new SpeedGraph($("speed-canvas"));

const syncTheme = () => {
  $("theme-btn").textContent = document.documentElement.classList.contains("dark") ? "Light" : "Dark";
};
syncTheme();
$("theme-btn").addEventListener("click", () => {
  localStorage.setItem("ms-theme", document.documentElement.classList.toggle("dark") ? "dark" : "light");
  syncTheme();
  graph.schedule();
});

$("prev-thumb").addEventListener("error", () => $("thumb-wrap").classList.add("hidden"));
$("thumb-wrap").addEventListener("click", () => {
  if (state.analysis?.preview) {
    openPreview({ title: state.analysis.title, ...state.analysis.preview });
  }
});

$("preview-close-btn").addEventListener("click", closePreview);
$("preview-modal").addEventListener("click", (e) => {
  if (e.target === $("preview-modal")) closePreview();
});

$("auto-save-toggle").addEventListener("change", (e) => localStorage.setItem("ms-autosave", String(e.target.checked)));
document.querySelectorAll(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
$("sub-search").addEventListener("input", (e) => renderSubtitles(e.target.value));

$("parallel-btns").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-limit]");
  if (!btn) return;
  try {
    await api("/api/settings", { method: "PATCH", body: JSON.stringify({ max_parallel: Number(btn.dataset.limit) }) });
  } catch (err) {
    showError(err.message);
  }
});

$("cancel-all-btn").addEventListener("click", async () => {
  try {
    await api("/api/downloads/cancel-all", { method: "POST" });
  } catch (err) {
    showError(err.message);
  }
});

$("queue-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-task-action]");
  if (!btn) return;
  btn.disabled = true;
  const { taskAction, id } = btn.dataset;
  try {
    if (taskAction === "cancel") await api(`/api/downloads/${id}/cancel`, { method: "POST" });
    if (taskAction === "retry") await api(`/api/downloads/${id}/retry`, { method: "POST" });
    if (taskAction === "dismiss") await api(`/api/downloads/${id}`, { method: "DELETE" });
  } catch (err) {
    btn.disabled = false;
    showError(err.message);
  }
});

$("files-list").addEventListener("click", async (e) => {
  const prevBtn = e.target.closest("button[data-preview-url]");
  if (prevBtn) {
    openPreview({
      title: prevBtn.dataset.previewTitle,
      url: prevBtn.dataset.previewUrl,
      kind: prevBtn.dataset.previewKind,
    });
    return;
  }

  const btn = e.target.closest("button[data-delete-file]");
  if (!btn) return;
  btn.disabled = true;
  try {
    await api(`/api/files/${btn.dataset.deleteFile}`, { method: "DELETE" });
  } catch (err) {
    btn.disabled = false;
    showError(err.message);
  }
});

$("pl-list").addEventListener("change", updatePlaylistCount);
$("pl-toggle-all").addEventListener("change", (e) => {
  $("pl-list").querySelectorAll("input[type=checkbox]").forEach((cb) => {
    cb.checked = e.target.checked;
  });
  updatePlaylistCount();
});

$("pl-download-btn").addEventListener("click", async () => {
  const entries = [...$("pl-list").querySelectorAll("input[type=checkbox]:checked")]
    .map((cb) => state.analysis.entries[Number(cb.dataset.plIdx)])
    .filter(Boolean);
  if (!entries.length) return;

  const [mode, val] = $("pl-quality").value.split(":");
  const payload = {
    entries: entries.map(({ url, title, index }) => ({ url, title, index })),
    mode,
    max_height: mode === "video" ? Number(val) : null,
    audio_bitrate: mode === "audio" ? val : "192",
    browser: $("browser-select").value || null,
  };

  $("pl-download-btn").disabled = true;
  try {
    const tasks = await api("/api/downloads/playlist", { method: "POST", body: JSON.stringify(payload) });
    tasks.forEach((t) => {
      if (t?.id) state.myTaskIds.add(t.id);
    });
  } catch (err) {
    showError(err.message);
  } finally {
    updatePlaylistCount();
  }
});

$("formats-card").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-dl-type]");
  if (!btn || !state.analysis) return;

  const type = btn.dataset.dlType;
  const idx = Number(btn.dataset.idx);
  const base = { url: state.url, browser: $("browser-select").value || null };
  let payload = null;

  if (type === "video") {
    const v = state.analysis.videos[idx];
    if (v) {
      payload = {
        ...base,
        mode: "video",
        format_id: v.format_id,
        has_audio: v.has_audio,
        max_height: v.height || null,
        label: `${v.label} • ${state.analysis.title}`,
      };
    }
  } else if (type === "audio") {
    const a = state.analysis.audios[idx];
    if (a) {
      payload = {
        ...base,
        mode: "audio",
        format_id: a.format_id,
        audio_bitrate: a.audio_bitrate,
        label: `${a.label} • ${state.analysis.title}`,
      };
    }
  } else if (type === "subtitle") {
    const s = state.filteredSubs[idx];
    if (s) {
      payload = {
        ...base,
        mode: "subtitle",
        sub_lang: s.lang,
        sub_auto: s.auto,
        sub_format: $("sub-format").value,
        label: `${s.name} Sub • ${state.analysis.title}`,
      };
    }
  }

  if (payload) {
    btn.disabled = true;
    try {
      const task = await api("/api/downloads", { method: "POST", body: JSON.stringify(payload) });
      if (task?.id) state.myTaskIds.add(task.id);
    } catch (err) {
      showError(err.message);
    } finally {
      setTimeout(() => { btn.disabled = false; }, 400);
    }
  }
});

$("paste-btn").addEventListener("click", async () => {
  try {
    const txt = (await navigator.clipboard.readText()).trim();
    if (txt) {
      $("url-input").value = txt;
      $("analyze-form").requestSubmit();
    }
  } catch {
    $("url-input").focus();
  }
});

$("analyze-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("error-box").classList.add("hidden");
  $("analyze-btn").disabled = true;
  $("analyze-btn").textContent = "Analyzing...";

  try {
    state.url = $("url-input").value.trim();
    const data = await api("/api/analyze", {
      method: "POST",
      body: JSON.stringify({ url: state.url, browser: $("browser-select").value || null }),
    });
    state.analysis = data;

    $("prev-platform").textContent = data.platform;
    $("prev-title").textContent = data.title;
    $("prev-uploader").textContent = data.uploader;
    $("prev-duration").textContent = data.duration || "";
    $("prev-duration").classList.toggle("hidden", !data.duration);
    $("thumb-wrap").classList.toggle("hidden", !data.thumbnail);
    if (data.thumbnail) $("prev-thumb").src = data.thumbnail;
    else $("prev-thumb").removeAttribute("src");

    const playable = Boolean(data.preview);
    $("thumb-play").classList.toggle("hidden", !playable);
    $("thumb-wrap").classList.toggle("cursor-pointer", playable);
    $("preview-card").classList.remove("hidden");

    if (data.is_playlist) {
      $("formats-card").classList.add("hidden");
      $("playlist-card").classList.remove("hidden");
      renderPlaylist(data.entries || []);
      return;
    }
    $("playlist-card").classList.add("hidden");

    $("tab-btn-video").textContent = `Video (${data.videos.length})`;
    $("tab-btn-audio").textContent = `Audio (${data.audios.length})`;
    $("tab-btn-subtitle").textContent = `Subtitles (${data.subtitles.length})`;

    $("tab-video").innerHTML = data.videos.length
      ? data.videos.map((v, i) => `
          <div class="flex items-center justify-between gap-2 px-3 py-2.5 hover:bg-zinc-100 dark:hover:bg-[#161a23]">
            <div class="min-w-0">
              <div class="text-sm font-semibold flex items-center gap-1.5">
                <span>${esc(v.label)}</span>
                <span class="px-1.5 py-0.5 rounded font-mono text-[10px] bg-indigo-500/15 text-indigo-600 dark:text-indigo-400">${esc(v.ext.toUpperCase())}</span>
              </div>
              <div class="text-xs text-zinc-500">${esc(v.codec)} &bull; ${esc(v.note)}</div>
            </div>
            <div class="flex items-center gap-3 shrink-0">
              <span class="text-xs font-mono tabular-nums text-zinc-500 dark:text-zinc-400">${esc(v.size_text)}</span>
              <button data-dl-type="video" data-idx="${i}" class="px-3 py-1 text-xs font-semibold text-white rounded-md bg-indigo-600 hover:bg-indigo-500 cursor-pointer">Download</button>
            </div>
          </div>
        `).join("")
      : `<p class="text-xs text-zinc-500 text-center py-6">No video streams — check Audio tab.</p>`;

    $("tab-audio").innerHTML = data.audios.map((a, i) => `
      <div class="flex items-center justify-between gap-2 px-3 py-2.5 hover:bg-zinc-100 dark:hover:bg-[#161a23]">
        <div>
          <div class="text-sm font-semibold">${esc(a.label)}</div>
          <div class="text-xs text-zinc-500">${esc(a.bitrate)}</div>
        </div>
        <div class="flex items-center gap-3 shrink-0">
          <span class="text-xs font-mono tabular-nums text-zinc-500 dark:text-zinc-400">${esc(a.size_text)}</span>
          <button data-dl-type="audio" data-idx="${i}" class="px-3 py-1 text-xs font-semibold text-white rounded-md bg-indigo-600 hover:bg-indigo-500 cursor-pointer">Download</button>
        </div>
      </div>
    `).join("");

    $("sub-search").value = "";
    renderSubtitles();
    $("formats-card").classList.remove("hidden");
    switchTab(data.videos.length ? "video" : "audio");
  } catch (err) {
    showError(err.message);
  } finally {
    $("analyze-btn").disabled = false;
    $("analyze-btn").textContent = "Analyze";
  }
});

let qrRendered = false;
$("qr-open-btn").addEventListener("click", () => {
  $("qr-modal").classList.remove("hidden");
  $("qr-url-text").textContent = state.lanUrl;
  if (window.QRCode) {
    $("qr-container").classList.remove("hidden");
    if (!qrRendered) {
      new window.QRCode($("qr-container"), { text: state.lanUrl, width: 176, height: 176 });
      qrRendered = true;
    }
  } else {
    $("qr-container").classList.add("hidden");
  }
});
$("qr-close-btn").addEventListener("click", () => $("qr-modal").classList.add("hidden"));
$("qr-modal").addEventListener("click", (e) => {
  if (e.target === $("qr-modal")) $("qr-modal").classList.add("hidden");
});
$("qr-copy-btn").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(state.lanUrl);
    $("qr-copy-btn").textContent = "Copied!";
    setTimeout(() => { $("qr-copy-btn").textContent = "Copy LAN URL"; }, 1500);
  } catch {
    $("qr-copy-btn").textContent = "Copy manually above";
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closePreview();
    $("qr-modal").classList.add("hidden");
  }
});

(async function init() {
  try {
    const boot = await api("/api/bootstrap");
    state.isHost = boot.is_host;
    state.lanUrl = boot.lan_url;
    state.maxParallel = boot.max_parallel;
    boot.tasks.forEach((t) => {
      if (t.status === "completed") state.autoSavedIds.add(t.id);
    });

    const savedPref = localStorage.getItem("ms-autosave");
    $("auto-save-toggle").checked = savedPref !== null ? savedPref === "true" : !state.isHost;

    if (state.isHost) {
      $("qr-open-btn").classList.remove("hidden");
      renderParallel();
      renderDevices(boot.devices);
    }
    renderTasks(boot.tasks);
    renderFiles(boot.files, boot.disk);
  } catch (err) {
    showError(`Bootstrap failed: ${err.message}`);
  }

  connectSocket(
    (msg) => {
      if (msg.type === "telemetry") {
        $("dl-speed-val").textContent = formatSpeed(msg.dl_bps);
        $("net-speed-val").textContent = formatSpeed(msg.net_bps);
        graph.push(msg.dl_bps, msg.net_bps);
      } else if (msg.type === "tasks") {
        renderTasks(msg.tasks);
      } else if (msg.type === "files") {
        renderFiles(msg.files, msg.disk);
      } else if (msg.type === "devices") {
        renderDevices(msg.devices);
      } else if (msg.type === "settings") {
        state.maxParallel = msg.max_parallel;
        renderParallel();
      }
    },
    (s) => {
      $("ws-dot").className = `w-2 h-2 rounded-full ${
        s === "online" ? "bg-emerald-500" : s === "offline" ? "bg-red-500" : "bg-amber-400"
      }`;
      $("ws-text").textContent = s === "online" ? "Live" : s === "offline" ? "Reconnecting" : "Connecting";
    }
  );
})();