
const DEFAULT_API_BASE =
  "https://universal-zoom-player.onrender.com";

const $ = id => document.getElementById(id);

const setup = $("setup");
const player = $("player");
const video = $("video");
const iframe = $("iframe");
const stage = $("stage");
const gesture = $("gesture");
const toast = $("toast");

let apiBase =
  localStorage.getItem("uzp-api") || DEFAULT_API_BASE;

$("api").value = apiBase;

let zoom = 1;
let panX = 0;
let panY = 0;

let pointers = new Map();
let pinchDistance = 0;
let pinchZoom = 1;

let dragX = 0;
let dragY = 0;
let originX = 0;
let originY = 0;

let lastTap = 0;
let lastTapX = 0;

let toastTimer = null;
let hls = null;
let localObjectUrl = null;

let currentSourceUrl = "";
let currentMode = "direct";
let seeking = false;

function message(text) {
  toast.textContent = text;
  toast.classList.add("show");

  clearTimeout(toastTimer);

  toastTimer = setTimeout(() => {
    toast.classList.remove("show");
  }, 2500);
}

// ZOOM

function updateTransform() {
  zoom = Math.max(1, Math.min(5, zoom));

  if (zoom === 1) {
    panX = 0;
    panY = 0;
  }

  stage.style.transform =
    `translate3d(${panX}px,${panY}px,0) scale(${zoom})`;

  $("zoomReset").textContent =
    zoom.toFixed(1).replace(".0", "") + "×";
}

function changeZoom(delta) {
  zoom = Math.max(1, Math.min(5, zoom + delta));
  updateTransform();
}

function resetZoom() {
  zoom = 1;
  panX = 0;
  panY = 0;
  updateTransform();
}

function pointDistance(a, b) {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function updatePointer(e) {
  pointers.set(e.pointerId, {
    x: e.clientX,
    y: e.clientY
  });
}

gesture.addEventListener("pointerdown", e => {
  if (currentMode === "iframe") return;

  e.preventDefault();
  gesture.setPointerCapture(e.pointerId);
  updatePointer(e);

  if (pointers.size === 2) {
    const p = [...pointers.values()];
    pinchDistance = pointDistance(p[0], p[1]);
    pinchZoom = zoom;
  } else if (pointers.size === 1) {
    dragX = e.clientX;
    dragY = e.clientY;
    originX = panX;
    originY = panY;
  }
});

gesture.addEventListener("pointermove", e => {
  if (currentMode === "iframe") return;
  if (!pointers.has(e.pointerId)) return;

  e.preventDefault();
  updatePointer(e);

  if (pointers.size === 2) {
    const p = [...pointers.values()];

    if (pinchDistance > 0) {
      zoom = Math.max(
        1,
        Math.min(
          5,
          pinchZoom * pointDistance(p[0], p[1]) / pinchDistance
        )
      );

      updateTransform();
    }
  } else if (pointers.size === 1 && zoom > 1) {
    panX = originX + e.clientX - dragX;
    panY = originY + e.clientY - dragY;
    updateTransform();
  }
});

function endPointer(e) {
  pointers.delete(e.pointerId);

  if (pointers.size === 1) {
    const p = [...pointers.values()][0];

    dragX = p.x;
    dragY = p.y;
    originX = panX;
    originY = panY;
  }
}

gesture.addEventListener("pointerup", e => {
  if (currentMode === "iframe") return;

  const now = Date.now();
  const x = e.clientX;
  const dt = now - lastTap;

  endPointer(e);

  if (dt < 300 && Math.abs(x - lastTapX) < 90) {
    seekBy(x > innerWidth / 2 ? 10 : -10);
    lastTap = 0;
  } else {
    lastTap = now;
    lastTapX = x;
  }
});

gesture.addEventListener("pointercancel", endPointer);

// VIDEO CONTROLS

function seekBy(seconds) {
  if (!Number.isFinite(video.duration)) {
    message("Seeking unavailable");
    return;
  }

  video.currentTime = Math.max(
    0,
    Math.min(video.duration, video.currentTime + seconds)
  );
}

$("zoomIn").onclick = () => changeZoom(0.5);
$("zoomOut").onclick = () => changeZoom(-0.5);
$("zoomReset").onclick = resetZoom;

$("back10").onclick = () => seekBy(-10);
$("ahead10").onclick = () => seekBy(10);

$("playPause").onclick = () => {
  if (currentMode === "iframe") {
    message("Use the embedded player's Play button");
    return;
  }

  if (video.paused) {
    video.play().catch(() => message("Tap play to start"));
  } else {
    video.pause();
  }
};

video.addEventListener("play", () => {
  $("playPause").textContent = "Ⅱ";
});

video.addEventListener("pause", () => {
  $("playPause").textContent = "▶";
});

function fmt(t) {
  if (!Number.isFinite(t)) return "0:00";

  return Math.floor(t / 60) + ":" +
    String(Math.floor(t % 60)).padStart(2, "0");
}

video.addEventListener("timeupdate", () => {
  if (!seeking && Number.isFinite(video.duration)) {
    $("seek").value =
      video.currentTime / video.duration * 1000;
  }

  $("clock").textContent =
    fmt(video.currentTime) + " / " + fmt(video.duration);
});

$("seek").addEventListener("input", e => {
  if (
    currentMode === "direct" &&
    Number.isFinite(video.duration)
  ) {
    seeking = true;
    video.currentTime =
      video.duration * Number(e.target.value) / 1000;
  }
});

$("seek").addEventListener("change", () => {
  seeking = false;
});

$("fullScreen").onclick = () => {
  if (currentMode === "iframe") {
    iframe.requestFullscreen?.();
    return;
  }

  if (document.fullscreenElement) {
    document.exitFullscreen?.();
  } else {
    player.requestFullscreen?.();
  }
};

$("changeUrl").onclick = () => {
  stopPlayback();
  player.classList.add("hidden");
  setup.classList.remove("hidden");
};

// STOP PLAYBACK

function stopPlayback() {
  video.pause();
  video.removeAttribute("src");
  video.load();

  iframe.src = "about:blank";

  if (hls) {
    hls.destroy();
    hls = null;
  }

  if (localObjectUrl) {
    URL.revokeObjectURL(localObjectUrl);
    localObjectUrl = null;
  }

  stage.classList.remove("iframe-mode");
  pointers.clear();
}

// DIRECT VIDEO PLAYBACK

function showDirect(url, type) {
  currentMode = "direct";
  currentSourceUrl = url;

  stage.classList.remove("iframe-mode");

  $("modeLabel").textContent =
    "Direct " + (type || "video").toUpperCase();

  iframe.style.display = "none";
  video.style.display = "block";

  if (type === "hls" || /\.m3u8/i.test(url)) {
    if (window.Hls && Hls.isSupported()) {
      hls = new Hls();

      hls.loadSource(url);
      hls.attachMedia(video);

      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        video.play().catch(() => message("Tap play to start"));
      });

      hls.on(Hls.Events.ERROR, (_, data) => {
        if (data.fatal) message("HLS playback error");
      });
    } else if (
      video.canPlayType("application/vnd.apple.mpegurl")
    ) {
      video.src = url;
      video.play().catch(() => message("Tap play to start"));
    } else {
      throw new Error("HLS is not supported by this browser.");
    }
  } else {
    video.src = url;
    video.play().catch(() => message("Tap play to start"));
  }
}

// IFRAME PLAYBACK

function showIframe(url) {
  currentMode = "iframe";
  currentSourceUrl = url;

  $("modeLabel").textContent = "Website Embed";

  video.pause();
  video.style.display = "none";

  // Remove the gesture layer so taps reach Streamtape.
  stage.classList.add("iframe-mode");

  pointers.clear();

  iframe.style.display = "block";
  iframe.removeAttribute("sandbox");

  iframe.setAttribute(
    "allow",
    "autoplay; fullscreen; picture-in-picture; encrypted-media"
  );

  iframe.setAttribute("allowfullscreen", "");

  iframe.setAttribute(
    "referrerpolicy",
    "strict-origin-when-cross-origin"
  );

  iframe.src = url;

  $("status").textContent =
    "Tap the Streamtape Play button";
}

// STREAMTAPE URL HANDLING

function getStreamtapeEmbed(url) {
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();

    if (!/(^|\.)streamtape\.[a-z.]+$/i.test(host)) {
      return null;
    }

    const match = parsed.pathname.match(
      /^\/(?:v|e)\/([A-Za-z0-9_-]+)/
    );

    if (!match) return null;

    return "https://streamtape.com/e/" + match[1];
  } catch {
    return null;
  }
}

// DIRECT URL CHECK

function directUrl(url) {
  try {
    const host = new URL(url).hostname.toLowerCase();

    if (host.includes("streamtape.")) return false;

    return /\.(mp4|webm|ogg|m3u8)(?:$|\?)/i.test(url);
  } catch {
    return false;
  }
}

// BACKEND EXTRACTION

async function extract(url) {
  apiBase = $("api").value.trim().replace(/\/+$/, "");

  localStorage.setItem("uzp-api", apiBase);

  if (!apiBase) {
    throw new Error("Enter your backend URL.");
  }

  const controller = new AbortController();

  const timer = setTimeout(() => {
    controller.abort();
  }, 45000);

  try {
    const response = await fetch(apiBase + "/api/extract", {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({ url }),
      signal: controller.signal
    });

    const data = await response.json();

    if (!response.ok) {
      throw new Error(
        typeof data.detail === "string"
          ? data.detail
          : "Extraction failed"
      );
    }

    return data;
  } finally {
    clearTimeout(timer);
  }
}

// MAIN URL HANDLER

async function startUrl(raw) {
  let parsed;

  try {
    parsed = new URL(raw.trim());
  } catch {
    message("Enter a valid URL");
    return;
  }

  if (!["http:", "https:"].includes(parsed.protocol)) {
    message("Only HTTP and HTTPS links are supported");
    return;
  }

  const url = parsed.href;

  stopPlayback();
  resetZoom();

  setup.classList.add("hidden");
  player.classList.remove("hidden");

  currentSourceUrl = url;

  // Streamtape embed
  const embedUrl = getStreamtapeEmbed(url);

  if (embedUrl) {
    showIframe(embedUrl);

    $("status").textContent =
      "Streamtape loaded. Tap its Play button.";

    return;
  }

  // Direct video
  if (directUrl(url)) {
    showDirect(
      url,
      /\.m3u8/i.test(url) ? "hls" : "video"
    );

    return;
  }

  // Backend extraction
  $("modeLabel").textContent = "Extracting…";
  $("status").textContent =
    "Trying to extract a playable video URL…";

  try {
    const result = await extract(url);

    if (result.ok && result.media_url) {
      showDirect(result.media_url, result.media_type);
      message("Video extracted successfully");
    } else {
      showIframe(url);
      message("Using website fallback");
    }
  } catch (err) {
    showIframe(url);

    $("status").textContent =
      err.message + " — using website fallback.";

    message("Extraction unavailable");
  }
}

// BUTTON EVENTS

$("playUrl").onclick = () => {
  startUrl($("url").value);
};

$("url").addEventListener("keydown", e => {
  if (e.key === "Enter") {
    startUrl($("url").value);
  }
});

$("openSource").onclick = () => {
  if (currentSourceUrl) {
    window.open(currentSourceUrl, "_blank", "noopener");
  }
};

// LOCAL VIDEO

$("localFile").onchange = e => {
  const file = e.target.files?.[0];

  if (!file) return;

  stopPlayback();
  resetZoom();

  setup.classList.add("hidden");
  player.classList.remove("hidden");

  localObjectUrl = URL.createObjectURL(file);

  showDirect(localObjectUrl, "local video");
};

// VIDEO ERRORS

video.addEventListener("error", () => {
  if (
    currentMode === "direct" &&
    currentSourceUrl &&
    !currentSourceUrl.startsWith("blob:")
  ) {
    message("Video playback failed");
  }
});

// SERVICE WORKER

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("./sw.js")
      .catch(() => {});
  });
}
