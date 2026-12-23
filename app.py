
import asyncio
import ipaddress
import os
import socket
import time
import uuid

from urllib.parse import urljoin, urlparse

import httpx
import yt_dlp

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response
from pydantic import BaseModel, HttpUrl
from playwright.async_api import async_playwright


# ==========================================
# UNIVERSAL ZOOM PLAYER
# BACKEND VERSION 3.2.1
# ==========================================

VERSION = "3.2.1"

EXTRACTION_CACHE_TTL = 45
STREAM_TOKEN_TTL = 900

MAX_REDIRECTS = 5


app = FastAPI(
    title="Universal Zoom Player Extractor",
    version=VERSION
)


# ==========================================
# CORS
# ==========================================

origins = [
    x.strip()
    for x in os.getenv(
        "ALLOWED_ORIGINS",
        "https://universal-zoom-player.luci296929.workers.dev"
    ).split(",")
    if x.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=[
        "Accept-Ranges",
        "Content-Length",
        "Content-Range",
        "Content-Type",
        "ETag",
        "Last-Modified"
    ]
)


# ==========================================
# REQUEST MODEL
# ==========================================

class ExtractRequest(BaseModel):
    url: HttpUrl


# ==========================================
# TEMPORARY STORAGE
# ==========================================

stream_tokens = {}
extraction_cache = {}
host_validation_cache = {}


# ==========================================
# PUBLIC URL VALIDATION
# ==========================================

def validate_public_url(url):

    parsed = urlparse(str(url))

    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            "Only HTTP and HTTPS URLs are allowed."
        )

    if not parsed.hostname:
        raise ValueError("Invalid URL.")

    if parsed.username or parsed.password:
        raise ValueError("Credentials in URLs are not allowed.")

    host = parsed.hostname.lower()

    if (
        host == "localhost"
        or host.endswith(
            (".localhost", ".local", ".internal")
        )
    ):
        raise ValueError(
            "Local network URLs are not allowed."
        )

    port = parsed.port or (
        443 if parsed.scheme == "https" else 80
    )

    cache_key = (host, port)
    now = time.time()

    cached = host_validation_cache.get(cache_key)

    if cached and cached["expires"] > now:

        if not cached["public"]:
            raise ValueError(
                "Private network destinations are not allowed."
            )

        return str(url)

    try:

        addresses = socket.getaddrinfo(
            host,
            port,
            type=socket.SOCK_STREAM
        )

        if not addresses:
            raise ValueError(
                "Could not resolve website hostname."
            )

        public = True

        for item in addresses:

            address = ipaddress.ip_address(
                item[4][0]
            )

            if not address.is_global:
                public = False
                break

        host_validation_cache[cache_key] = {
            "public": public,
            "expires": now + 300
        }

        if not public:
            raise ValueError(
                "Private network destinations are not allowed."
            )

    except socket.gaierror:
        raise ValueError(
            "Could not resolve website hostname."
        )

    return str(url)


# ==========================================
# MEDIA TYPE DETECTION
# ==========================================

def media_type_from_url(
    url,
    content_type=""
):

    parsed_path = urlparse(url).path.lower()

    mime = (
        content_type.lower()
        .split(";")[0]
        .strip()
    )

    if (
        parsed_path.endswith(".m3u8")
        or "mpegurl" in mime
        or "vnd.apple.mpegurl" in mime
    ):
        return "hls"

    if (
        parsed_path.endswith(".mp4")
        or mime == "video/mp4"
    ):
        return "mp4"

    if (
        parsed_path.endswith(".webm")
        or mime == "video/webm"
    ):
        return "webm"

    return None


# ==========================================
# SAFE PLAYBACK HEADERS
# ==========================================

def safe_playback_headers(headers):

    allowed = {
        "referer",
        "user-agent",
        "origin"
    }

    result = {}

    for key, value in (headers or {}).items():

        key = str(key).lower()
        value = str(value)

        if key not in allowed:
            continue

        if "\r" in value or "\n" in value:
            continue

        result[key] = value

    return result


# ==========================================
# CACHE CLEANUP
# ==========================================

def cleanup_stores():

    now = time.time()

    for token in list(stream_tokens):

        if stream_tokens[token]["expires"] <= now:
            stream_tokens.pop(token, None)

    for key in list(extraction_cache):

        if extraction_cache[key]["expires"] <= now:
            extraction_cache.pop(key, None)

    for key in list(host_validation_cache):

        if host_validation_cache[key]["expires"] <= now:
            host_validation_cache.pop(key, None)


# ==========================================
# CREATE SECURE STREAM TOKEN
# ==========================================

def create_stream_token(result):

    cleanup_stores()

    token = uuid.uuid4().hex

    stream_tokens[token] = {
        "media_url": result["media_url"],
        "media_type": result["media_type"],
        "headers": safe_playback_headers(
            result.get("headers")
        ),
        "source_url": result.get("source_url"),
        "expires": time.time() + STREAM_TOKEN_TTL
    }

    return token


# ==========================================
# PREPARE EXTRACTION RESULT
# ==========================================

def prepare_result(result, source_url):

    result = dict(result)

    result["source_url"] = source_url

    if result.get("media_type") in ("mp4", "webm"):

        token = create_stream_token(result)

        result["extract_id"] = token

        result["stream_path"] = (
            f"/api/stream/{token}"
        )

    return result


# ==========================================
# BROWSER EXTRACTION
# ==========================================

async def extract_with_browser(url):

    candidates = {}

    diagnostics = {
        "frames_seen": [],
        "play_controls_clicked": 0,
        "media_responses_seen": 0,
        "page_title": None
    }

    response_tasks = []

    async with async_playwright() as p:

        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--autoplay-policy=no-user-gesture-required"
            ]
        )

        context = await browser.new_context(
            viewport={
                "width": 1365,
                "height": 768
            },
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            )
        )

        page = await context.new_page()

        page.set_default_timeout(1800)

        # ----------------------------------
        # REQUEST ROUTING
        # ----------------------------------

        async def route_handler(route):

            request = route.request

            request_url = request.url

            if request.resource_type in (
                "image",
                "font"
            ):
                await route.abort()
                return

            if request_url.startswith(
                ("data:", "blob:", "about:")
            ):
                await route.continue_()
                return

            try:

                validate_public_url(request_url)

                await route.continue_()

            except Exception:

                await route.abort()

        await context.route(
            "**/*",
            route_handler
        )

        # ----------------------------------
        # NETWORK RESPONSE DETECTION
        # ----------------------------------

        async def record_response(response):

            try:

                if (
                    response.status < 200
                    or response.status >= 300
                ):
                    return

                content_type = response.headers.get(
                    "content-type",
                    ""
                )

                media_url = response.url

                media_type = media_type_from_url(
                    media_url,
                    content_type
                )

                if not media_type:
                    return

                request_headers = (
                    await response.request.all_headers()
                )

                candidates[media_url] = {
                    "url": media_url,
                    "type": media_type,
                    "headers": safe_playback_headers(
                        request_headers
                    ),
                    "content_type": content_type,
                    "status": response.status
                }

                diagnostics[
                    "media_responses_seen"
                ] += 1

            except Exception:
                pass

        def on_response(response):

            task = asyncio.create_task(
                record_response(response)
            )

            response_tasks.append(task)

        page.on("response", on_response)

        # ----------------------------------
        # VIDEO SOURCE DETECTION
        # ----------------------------------

        async def inspect_frames():

            for frame in list(page.frames):

                try:

                    sources = await frame.evaluate("""
                        () => {

                            const found = [];

                            document.querySelectorAll(
                                'video, video source, source'
                            ).forEach(el => {

                                if (el.currentSrc) {
                                    found.push(el.currentSrc);
                                }

                                if (el.src) {
                                    found.push(el.src);
                                }

                            });

                            return [...new Set(found)];
                        }
                    """)

                    for media_url in sources:

                        media_type = media_type_from_url(
                            media_url
                        )

                        if not media_type:
                            continue

                        candidates.setdefault(
                            media_url,
                            {
                                "url": media_url,
                                "type": media_type,
                                "headers": {
                                    "referer": url
                                },
                                "content_type": "",
                                "status": None
                            }
                        )

                except Exception:
                    pass

        # ----------------------------------
        # PAGE NAVIGATION
        # ----------------------------------

        try:

            try:

                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=16000
                )

            except Exception:
                pass

            try:

                diagnostics["page_title"] = (
                    await page.title()
                )

            except Exception:
                pass

            # ----------------------------------
            # PLAY BUTTON DETECTION
            # ----------------------------------

            selectors = [
                "button[aria-label*='play' i]",
                "button[title*='play' i]",
                "[role='button'][aria-label*='play' i]",
                ".plyr__control--overlaid",
                ".vjs-big-play-button",
                ".jw-icon-play",
                ".jw-display-icon-container",
                ".dplayer-play-icon",
                ".video-play-button"
            ]

            for frame in list(page.frames):

                try:

                    diagnostics["frames_seen"].append(
                        frame.url[:250]
                    )

                except Exception:
                    pass

                if candidates:
                    break

                for selector in selectors:

                    try:

                        locator = frame.locator(
                            selector
                        ).first

                        if await locator.is_visible():

                            await locator.click(
                                timeout=1200
                            )

                            diagnostics[
                                "play_controls_clicked"
                            ] += 1

                            break

                    except Exception:
                        continue

                if diagnostics[
                    "play_controls_clicked"
                ]:
                    break

            # ----------------------------------
            # HTML5 VIDEO PLAY
            # ----------------------------------

            for frame in list(page.frames):

                try:

                    await frame.evaluate("""
                        () => {

                            document.querySelectorAll(
                                'video'
                            ).forEach(v => {

                                v.muted = true;
                                v.preload = 'auto';

                                try {

                                    const p = v.play();

                                    if (p && p.catch) {
                                        p.catch(() => {});
                                    }

                                } catch (_) {}

                            });

                        }
                    """)

                except Exception:
                    pass

            # ----------------------------------
            # EARLY MEDIA DETECTION
            # ----------------------------------

            deadline = time.monotonic() + 8

            while (
                time.monotonic() < deadline
                and not candidates
            ):

                await inspect_frames()

                await asyncio.sleep(0.4)

            if not candidates:
                await inspect_frames()

        finally:

            if response_tasks:

                await asyncio.gather(
                    *response_tasks,
                    return_exceptions=True
                )

            await browser.close()

    # --------------------------------------
    # SELECT BEST MEDIA
    # --------------------------------------

    diagnostics["candidate_count"] = len(
        candidates
    )

    if not candidates:

        return {
            "ok": False,
            "extractable": False,
            "diagnostics": diagnostics
        }

    priority = {
        "mp4": 0,
        "hls": 1,
        "webm": 2
    }

    selected = sorted(
        candidates.values(),
        key=lambda item: priority.get(
            item["type"],
            9
        )
    )[0]

    return {
        "ok": True,
        "extractable": True,
        "title": diagnostics["page_title"],
        "media_url": selected["url"],
        "media_type": selected["type"],
        "headers": selected["headers"],
        "extraction_method": "playwright-v3.2.1",
        "diagnostics": diagnostics
    }


# ==========================================
# YT-DLP FALLBACK
# ==========================================

def extract_with_ytdlp(url):

    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": (
            "best[protocol^=http][vcodec!=none]/best"
        ),
        "socket_timeout": 18,
        "retries": 1,
        "extractor_retries": 1,
        "cachedir": False
    }

    with yt_dlp.YoutubeDL(options) as ydl:

        info = ydl.extract_info(
            url,
            download=False
        )

    if not info:
        return None

    if info.get("entries"):

        info = next(
            (
                entry
                for entry in info["entries"]
                if entry
            ),
            None
        )

    if not info:
        return None

    formats = info.get("formats") or []

    choices = []

    for fmt in formats:

        media_url = fmt.get("url")

        protocol = (
            fmt.get("protocol") or ""
        ).lower()

        if not media_url:
            continue

        if protocol not in (
            "http",
            "https",
            "m3u8",
            "m3u8_native"
        ):
            continue

        if fmt.get("vcodec") == "none":
            continue

        choices.append(fmt)

    if choices:

        choices.sort(
            key=lambda f: (
                0 if f.get("ext") == "mp4" else 1,
                -(f.get("height") or 0)
            )
        )

        chosen = choices[0]

    elif info.get("url"):

        chosen = info

    else:
        return None

    media_url = chosen.get("url")

    if not media_url:
        return None

    protocol = (
        chosen.get("protocol")
        or info.get("protocol")
        or ""
    ).lower()

    ext = (
        chosen.get("ext")
        or info.get("ext")
        or ""
    ).lower()

    media_type = (
        "hls"
        if "m3u8" in protocol or ext == "m3u8"
        else ext or "video"
    )

    headers = (
        chosen.get("http_headers")
        or info.get("http_headers")
        or {}
    )

    return {
        "ok": True,
        "extractable": True,
        "title": info.get("title"),
        "media_url": media_url,
        "media_type": media_type,
        "headers": safe_playback_headers(headers),
        "extraction_method": "yt-dlp"
    }


# ==========================================
# HEALTH CHECK
# ==========================================

@app.get("/health")
def health():

    return {
        "ok": True,
        "service": "universal-zoom-extractor",
        "version": VERSION,
        "browser_extraction": True,
        "interactive_player_detection": True,
        "mp4_proxy": True,
        "range_requests": True
    }


# ==========================================
# EXTRACTION ENDPOINT
# ==========================================

@app.post("/api/extract")
async def extract(req: ExtractRequest):

    try:

        url = validate_public_url(
            str(req.url)
        )

    except Exception as exc:

        raise HTTPException(
            status_code=400,
            detail=str(exc)
        )

    cleanup_stores()

    # --------------------------------------
    # SHORT EXTRACTION CACHE
    # --------------------------------------

    cached = extraction_cache.get(url)

    if (
        cached
        and cached["expires"] > time.time()
    ):

        return prepare_result(
            cached["result"],
            url
        )

    browser_diagnostics = None

    # --------------------------------------
    # PLAYWRIGHT EXTRACTION
    # 
