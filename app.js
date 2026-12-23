
"use strict";

// ==========================================
// UNIVERSAL ZOOM PLAYER
// Version 3.2
// ==========================================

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

// ==========================================
// SETTINGS
// ==========================================

let apiBase =
  localStorage.getItem("uzp-api") || DEFAULT_API_BASE;

$("api").value = apiBase;

// ==========================================
// PLAYER STATE
// ==========================================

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
let currentHeaders = {};
let currentProxyUrl = "";
let seeking = false;

// ==========================================
// NOTIFICATIONS
// ==========================================

function message(text) {
  toast.textContent = text;
  toast.classList.add("show");

  clearTimeout(toastTimer);

  toastTimer = setTimeout(() => {
    toast.classList.remove("show");
  }, 2500);
}

// ==========================================
// ZOOM AND PAN
// ==========================================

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
          pinchZoom *
          pointDistance(p[0], p[1]) /
          pinchDistance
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

  if (
    dt < 300 &&
    Math.abs(x - lastTapX) < 90
  ) {
    seekBy(x > innerWidth / 2 ? 10 : -10);
    lastTap = 0;

  } else {
    lastTap = now;
    lastTapX = x;
  }
});

gesture.addEventListener("pointercancel", endPointer);

// ==========================================
// VIDEO CONTROLS
// ==========================================

function seekBy(seconds) {
  if (!Number.isFinite(video.duration)) {
    message("Seeking unavailable");
    return;
  }

  video.currentTime = Math.max(
    0,
    Math.min(
      video.duration,
      video.currentTime + seconds
    )
  );
}

$("zoomIn").onclick = () => changeZoom(0.5);
$("zoomOut").onclick = () => changeZoom(-0.5);
$("zoomReset").onclick = resetZoom;

$("back10").onclick = () => seekBy(-10);
$("ahead10").onclick = () => seekBy(10);

$("playPause").onclick = () => {
  if (currentMode === "iframe") {
    message("Use the website's own player controls");
    return;
  }

  if (video.paused) {
    video.play().catch(() => {
      message("Tap Play to start");
    });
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

// ==========================================
// TIME DISPLAY
// ==========================================

function fmt(t) {
  if (!Number.isFinite(t)) return "0:00";

  return (
    Math.floor(t / 60) +
    ":" +
    String(Math.floor(t % 60)).padStart(2, "0")
  );
}

video.addEventListener("timeupdate", () => {
  if (
    !seeking &&
    Number.isFinite(video.duration)
  ) {
    $("seek").value =
      video.currentTime / video.duration * 1000;
  }

  $("clock").textContent =
    fmt(video.currentTime) +
    " / " +
    fmt(video.duration);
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

// ==========================================
// FULLSCREEN
// ==========================================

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

// ==========================================
// BACK BUTTON
// ==========================================

$("changeUrl").onclick = () => {
  stopPlayback();

  player.classList.add("hidden");
  setup.classList.remove("hidden");
};

// ==========================================
// STOP PLAYBACK
// ==========================================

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

  currentHeaders = {};
  currentProxyUrl = "";
  currentMode = "direct";
  seeking = false;

  $("seek").value = 0;
  $("clock").textContent = "0:00 / 0:00";

  iframe.style.display = "none";
  video.style.display = "block";
}

// ==========================================
// DIRECT VIDEO PLAYBACK
// ==========================================

function showDirect(url, type, headers = {}) {
  if (!url) {
    throw new Error("No media URL received");
  }

  currentMode = "direct";
  currentHeaders = headers || {};

  stage.classList.remove("iframe-mode");

  iframe.style.display = "none";
  video.style.display = "block";

  video.pause();
  video.removeAttribute("src");
  video.load();

  if (hls) {
    hls.destroy();
    hls = null;
  }

  const isHLS =
    type === "hls" ||
    /\.m3u8(?:$|\?)/i.test(url);

  $("modeLabel").textContent =
    isHLS ? "Direct HLS" : "Direct Video";

  if (isHLS) {
    playHLS(url, currentHeaders);
  } else {
    playMP4(url);
  }
}

// ==========================================
// MP4 / WEBM PLAYBACK
// ==========================================

function playMP4(url) {
  video.preload = "metadata";
  video.src = url;
  video.load();

  video.play().catch(() => {
    message("Tap Play to start video");
  });

  $("status").textContent =
    currentProxyUrl
      ? "Playing through backend proxy. Seeking is supported."
      : "Direct video playback";
}

// ==========================================
// HLS / M3U8 PLAYBACK
// ==========================================

function playHLS(url, headers = {}) {
  if (window.Hls && Hls.isSupported()) {
    const config = {
      enableWorker: true,
      lowLatencyMode: false
    };

    if (Object.keys(headers).length) {
      config.xhrSetup = xhr => {
        Object.entries(headers).forEach(([key, value]) => {
          xhr.setRequestHeader(key, value);
        });
      };
    }

    hls = new Hls(config);

    hls.loadSource(url);
    hls.attachMedia(video);

    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      video.play().catch(() => {
        message("Tap Play to start");
      });
    });

    hls.on(Hls.Events.ERROR, (_, data) => {
      if (data.fatal) {
        $("status").textContent =
          "HLS playback failed. The host may block browser requests.";

        message("HLS playback error");
      }
    });

  } else if (
    video.canPlayType("application/vnd.apple.mpegurl")
  ) {
    video.src = url;

    video.play().catch(() => {
      message("Tap Play to start");
    });

  } else {
    throw new Error(
      "This browser does not support HLS playback."
    );
  }
}

// ==========================================
// WEBSITE IFRAME FALLBACK
// ==========================================

function showIframe(url) {
  currentMode = "iframe";

  $("modeLabel").textContent = "Website Embed";

  video.pause();
  video.style.display = "none";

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
    "Using original website player. Playback depends on the website.";
}

// ==========================================
// STREAMTAPE URL DETECTION
// ==========================================

function isStreamtape(url) {
  try {
    const host = new URL(url).hostname.toLowerCase();
    return /(^|\.)streamtape\.[a-z.]+$/i.test(host);
  } catch {
    return false;
  }
}

function getStreamtapeEmbed(url) {
  try {
    const parsed = new URL(url);

    if (!isStreamtape(url)) return null;

    const match = parsed.pathname.match(
      /^\/(?:v|e)\/([A-Za-z0-9_-]+)/
    );

    if (!match) return null;

    return "https://streamtape.com/e/" + match[1];

  } catch {
    return null;
  }
}

// ==========================================
// DIRECT URL DETECTION
// ==========================================

function directUrl(url) {
  try {
    const host = new URL(url).hostname.toLowerCase();

    if (host.includes("streamtape.")) {
      return false;
    }

    return /\.(mp4|webm|ogg|m3u8)(?:$|\?)/i.test(url);

  } catch {
    return false;
  }
}

// ==========================================
// BACKEND EXTRACTION
// ==========================================

async function extract(url) {
  apiBase = $("api").value.trim().replace(/\/+$/, "");

  localStorage.setItem("uzp-api", apiBase);

  if (!apiBase) {
    throw new Error("Enter your backend URL.");
  }

  const controller = new AbortController();

  const timer = setTimeout(() => {
    controller.abort();
  }, 75000);

  try {
    const response = await fetch(
      apiBase + "/api/extract",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json"
        },
        body: JSON.stringify({ url }),
        signal: controller.signal
      }
    );

    let data;

    try {
      data = await response.json();
    } catch {
      throw new Error("Backend returned an invalid response.");
    }

    if (!response.ok) {
      throw new Error(
        typeof data.detail === "string"
          ? data.detail
          : "Extraction failed."
      );
    }

    if (!data.ok || !data.media_url) {
      throw new Error(
        data.message || "No playable media URL was found."
      );
    }

    return data;

  } catch (err) {
    if (err.name === "AbortError") {
      throw new Error("Extraction timed out.");
    }

    throw err;

  } finally {
    clearTimeout(timer);
  }
}

// ==========================================
// MEDIA TYPE DETECTION
// ==========================================

function detectMediaType(result) {
  const type = (
    result.media_type ||
    result.ext ||
    ""
  ).toLowerCase();

  if (
    type === "hls" ||
    type === "m3u8" ||
    type.includes("m3u8") ||
    /\.m3u8(?:$|\?)/i.test(result.media_url)
  ) {
    return "hls";
  }

  if (type === "webm") return "webm";
  if (type === "mp4") return "mp4";

  return type || "video";
}

// ==========================================
// MAIN URL HANDLER
// ==========================================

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

  // STEP 1: Direct media URL.
  if (directUrl(url)) {
    try {
      showDirect(
        url,
        /\.m3u8/i.test(url) ? "hls" : "video"
      );

      return;

    } catch (err) {
      message(err.message);
    }
  }

  // STEP 2: Backend extraction.
  $("modeLabel").textContent = "Extracting…";
  $("status").textContent =
    "Looking for a playable MP4 or HLS stream…";

  try {
    const result = await extract(url);
    const mediaType = detectMediaType(result);

    let playbackUrl = result.media_url;
    let playbackHeaders = result.headers || {};

    // MP4/WebM uses the backend proxy when available.
    if (
      result.stream_path &&
      ["mp4", "webm"].includes(mediaType)
    ) {
      playbackUrl =
        apiBase.replace(/\/+$/, "") +
        result.stream_path;

      playbackHeaders = {};
      currentProxyUrl = playbackUrl;

      $("modeLabel").textContent = "Proxied Video";

    } else {
      currentProxyUrl = "";
    }

    showDirect(
      playbackUrl,
      mediaType,
      playbackHeaders
    );

    $("status").textContent =
      "Extraction successful: " +
      mediaType.toUpperCase() +
      ". " +
      (result.title || "");

    if (currentProxyUrl) {
      $("status").textContent +=
        " Backend proxy enabled; seeking supported.";
    }

    message("Video extracted successfully");

  } catch (err) {
    // STEP 3: Original website fallback.
    currentProxyUrl = "";

    const embedUrl =
      getStreamtapeEmbed(url) || url;

    showIframe(embedUrl);

    $("status").textContent =
      err.message + " Original website fallback.";

    message("Extraction unavailable");
  }
}

// ==========================================
// URL BUTTON
// ==========================================

$("playUrl").onclick = () => {
  startUrl($("url").value);
};

$("url").addEventListener("keydown", e => {
  if (e.key === "Enter") {
    startUrl($("url").value);
  }
});

// ==========================================
// OPEN ORIGINAL WEBSITE
// ==========================================

$("openSource").onclick = () => {
  if (currentSourceUrl) {
    window.open(
      currentSourceUrl,
      "_blank",
      "noopener"
    );
  }
};

// ==========================================
// LOCAL VIDEO FILE
// ==========================================

$("localFile").onchange = e => {
  const file = e.target.files?.[0];

  if (!file) return;

  stopPlayback();
  resetZoom();

  setup.classList.add("hidden");
  player.classList.remove("hidden");

  localObjectUrl = URL.createObjectURL(file);
  currentSourceUrl = "";

  showDirect(localObjectUrl, "local video");

  $("status").textContent = "Playing local video";
};

// ==========================================
// VIDEO ERROR HANDLING
// ==========================================

video.addEventListener("error", () => {
  if (
    currentMode === "direct" &&
    currentSourceUrl &&
    !currentSourceUrl.startsWith("blob:")
  ) {
    $("status").textContent =
      currentProxyUrl
        ? "Backend proxy playback failed. The media link may have expired or the host may have blocked the request."
        : "Video playback failed. The URL may have expired, require headers, or be blocked by CORS.";

    message("Video playback failed");
  }
});

// ==========================================
// SERVICE WORKER
// ==========================================

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("./sw.js")
      .catch(err => {
        console.error(
          "Service worker registration failed:",
          err
        );
      });
  });
}

console.log("Universal Zoom Player v3.2 loaded");
