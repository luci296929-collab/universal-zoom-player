
import asyncio
import ipaddress
import os
import re
import socket
import time
import uuid
from urllib.parse import urljoin, urlparse

import httpx
import yt_dlp
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, HttpUrl
from playwright.async_api import async_playwright


VERSION = "3.2.0"
EXTRACTION_CACHE_TTL = 45
STREAM_TOKEN_TTL = 900
MAX_REDIRECTS = 5

app = FastAPI(
    title="Universal Zoom Player Extractor",
    version=VERSION
)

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


class ExtractRequest(BaseModel):
    url: HttpUrl


# Short-lived in-memory stores. They are cleared when the service restarts.
stream_tokens = {}
extraction_cache = {}
host_validation_cache = {}


def validate_public_url(url):
    parsed = urlparse(str(url))

    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only HTTP and HTTPS URLs are allowed.")

    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Invalid URL.")

    host = parsed.hostname.lower()

    if host == "localhost" or host.endswith(
        (".localhost", ".local", ".internal")
    ):
        raise ValueError("Local network URLs are not allowed.")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    cache_key = (host, port)
    now = time.time()

    cached = host_validation_cache.get(cache_key)

    if cached and cached["expires"] > now:
        if not cached["public"]:
            raise ValueError("Private network destinations are not allowed.")
        return str(url)

    try:
        addresses = socket.getaddrinfo(
            host,
            port,
            type=socket.SOCK_STREAM
        )

        if not addresses:
            raise ValueError("Could not resolve website hostname.")

        public = True

        for item in addresses:
            address = ipaddress.ip_address(item[4][0])

            if not address.is_global:
                public = False
                break

        host_validation_cache[cache_key] = {
            "public": public,
            "expires": now + 300
        }

        if not public:
            raise ValueError("Private network destinations are not allowed.")

    except socket.gaierror:
        raise ValueError("Could not resolve website hostname.")

    return str(url)


def media_type_from_url(url, content_type=""):
    parsed_path = urlparse(url).path.lower()
    mime = content_type.lower().split(";")[0].strip()

    if (
        parsed_path.endswith(".m3u8")
        or "mpegurl" in mime
        or "vnd.apple.mpegurl" in mime
    ):
        return "hls"

    if parsed_path.endswith(".mp4") or mime == "video/mp4":
        return "mp4"

    if parsed_path.endswith(".webm") or mime == "video/webm":
        return "webm"

    return None


def safe_playback_headers(headers):
    allowed = {"referer", "user-agent", "origin"}
    result = {}

    for key, value in (headers or {}).items():
        key = str(key).lower()
        value = str(value)

        if key in allowed and "\r" not in value and "\n" not in value:
            result[key] = value

    return result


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


def create_stream_token(result):
    cleanup_stores()

    token = uuid.uuid4().hex

    stream_tokens[token] = {
        "media_url": result["media_url"],
        "media_type": result["media_type"],
        "headers": safe_playback_headers(result.get("headers")),
        "source_url": result.get("source_url"),
        "expires": time.time() + STREAM_TOKEN_TTL
    }

    return token


def prepare_result(result, source_url):
    result = dict(result)
    result["source_url"] = source_url

    if result.get("media_type") in ("mp4", "webm"):
        token = create_stream_token(result)
        result["extract_id"] = token
        result["stream_path"] = f"/api/stream/{token}"

    return result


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
            viewport={"width": 1365, "height": 768},
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            )
        )

        page = await context.new_page()
        page.set_default_timeout(1800)

        # Avoid spending time downloading decorative resources.
        async def route_handler(route):
            request = route.request
            request_url = request.url

            if request.resource_type in ("image", "font"):
                await route.abort()
                return

            if request_url.startswith(("data:", "blob:", "about:")):
                await route.continue_()
                return

            try:
                validate_public_url(request_url)
                await route.continue_()
            except Exception:
                await route.abort()

        await context.route("**/*", route_handler)

        async def record_response(response):
            try:
                if response.status < 200 or response.status >= 300:
                    return

                content_type = response.headers.get("content-type", "")
                media_url = response.url

                media_type = media_type_from_url(
                    media_url,
                    content_type
                )

                if not media_type:
                    return

                request_headers = await response.request.all_headers()

                candidates[media_url] = {
                    "url": media_url,
                    "type": media_type,
                    "headers": safe_playback_headers(request_headers),
                    "content_type": content_type,
                    "status": response.status
                }

                diagnostics["media_responses_seen"] += 1

            except Exception:
                pass

        def on_response(response):
            task = asyncio.create_task(record_response(response))
            response_tasks.append(task)

        page.on("response", on_response)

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

        async def inspect_frames():
            for frame in list(page.frames):
                try:
                    sources = await frame.evaluate("""
                        () => {
                            const found = [];

                            document.querySelectorAll(
                                'video, video source, source'
                            ).forEach(el => {
                                if (el.currentSrc) found.push(el.currentSrc);
                                if (el.src) found.push(el.src);
                            });

                            return [...new Set(found)];
                        }
                    """)

                    for media_url in sources:
                        media_type = media_type_from_url(media_url)

                        if media_type:
                            candidates.setdefault(
                                media_url,
                                {
                                    "url": media_url,
                                    "type": media_type,
                                    "headers": {"referer": url},
                                    "content_type": "",
                                    "status": None
                                }
                            )

                except Exception:
                    pass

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
                diagnostics["page_title"] = await page.title()
            except Exception:
                pass

            for frame in list(page.frames):
                try:
                    diagnostics["frames_seen"].append(frame.url[:250])
                except Exception:
                    pass

                if candidates:
                    break

                for selector in selectors:
                    try:
                        locator = frame.locator(selector).first

                        if await locator.is_visible():
                            await locator.click(timeout=1200)
                            diagnostics["play_controls_clicked"] += 1
                            break

                    except Exception:
                        continue

                if diagnostics["play_controls_clicked"]:
                    break

            # Ask native HTML5 players to start.
            for frame in list(page.frames):
                try:
                    await frame.evaluate("""
                        () => {
                            document.querySelectorAll('video').forEach(v => {
                                v.muted = true;
                                v.preload = 'auto';

                                try {
                                    const p = v.play();
                                    if (p && p.catch) p.catch(() => {});
                                } catch (_) {}
                            });
                        }
                    """)
                except Exception:
                    pass

            # Poll for a short time and stop immediately once media is found.
            deadline = time.monotonic() + 8

            while time.monotonic() < deadline and not candidates:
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

    diagnostics["candidate_count"] = len(candidates)

    if not candidates:
        return {
            "ok": False,
            "extractable": False,
            "diagnostics": diagnostics
        }

    priority = {"mp4": 0, "hls": 1, "webm": 2}

    selected = sorted(
        candidates.values(),
        key=lambda item: priority.get(item["type"], 9)
    )[0]

    return {
        "ok": True,
        "extractable": True,
        "title": diagnostics["page_title"],
        "media_url": selected["url"],
        "media_type": selected["type"],
        "headers": selected["headers"],
        "extraction_method": "playwright-v3.2",
        "diagnostics": diagnostics
    }


def extract_with_ytdlp(url):
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": "best[protocol^=http][vcodec!=none]/best",
        "socket_timeout": 18,
        "retries": 1,
        "extractor_retries": 1,
        "cachedir": False
    }

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)

    if not info:
        return None

    if info.get("entries"):
        info = next(
            (entry for entry in info["entries"] if entry),
            None
        )

    if not info:
        return None

    formats = info.get("formats") or []
    choices = []

    for fmt in formats:
        media_url = fmt.get("url")
        protocol = (fmt.get("protocol") or "").lower()

        if not media_url:
            continue

        if protocol not in ("http", "https", "m3u8", "m3u8_native"):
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
        chosen.get("protocol") or info.get("protocol") or ""
    ).lower()

    ext = (
        chosen.get("ext") or info.get("ext") or ""
    ).lower()

    media_type = (
        "hls" if "m3u8" in protocol or ext == "m3u8"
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


@app.post("/api/extract")
async def extract(req: ExtractRequest):
    try:
        url = validate_public_url(str(req.url))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    cleanup_stores()

    cached = extraction_cache.get(url)

    if cached and cached["expires"] > time.time():
        return prepare_result(cached["result"], url)

    browser_diagnostics = None

    try:
        result = await asyncio.wait_for(
            extract_with_browser(url),
            timeout=28
        )

        if result and result.get("extractable"):
            result["source_url"] = url
            extraction_cache[url] = {
                "result": result,
                "expires": time.time() + EXTRACTION_CACHE_TTL
            }
            return prepare_result(result, url)

        if result:
            browser_diagnostics = result.get("diagnostics")

    except asyncio.TimeoutError:
        browser_diagnostics = {
            "error": "Browser extraction timed out."
        }

    except Exception as exc:
        browser_diagnostics = {
            "error": str(exc)[:300]
        }

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(extract_with_ytdlp, url),
            timeout=22
        )

        if result:
            result["source_url"] = url
            extraction_cache[url] = {
                "result": result,
                "expires": time.time() + EXTRACTION_CACHE_TTL
            }
            return prepare_result(result, url)

    except asyncio.TimeoutError:
        ytdlp_error = "yt-dlp extraction timed out."
    except Exception as exc:
        ytdlp_error = str(exc)[:300]
    else:
        ytdlp_error = "No media returned."

    return {
        "ok": False,
        "extractable": False,
        "source_url": url,
        "message": (
            "No supported media stream was detected. "
            "The player may require authentication, a manual interaction, "
            "or may use DRM or an unsupported streaming format."
        ),
        "diagnostics": browser_diagnostics,
        "ytdlp_error": ytdlp_error
    }


async def open_upstream(media_url, headers, range_header):
    current_url = validate_public_url(media_url)

    request_headers = {
        "user-agent": headers.get(
            "user-agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
        )
    }

    for key in ("referer", "origin"):
        if headers.get(key):
            request_headers[key] = headers[key]

    if range_header:
        request_headers["range"] = range_header

    timeout = httpx.Timeout(
        connect=15,
        read=60,
        write=20,
        pool=15
    )

    client = httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False
    )

    try:
        for _ in range(MAX_REDIRECTS + 1):
            validate_public_url(current_url)

            request = client.build_request(
                "GET",
                current_url,
                headers=request_headers
            )

            response = await client.send(request, stream=True)

            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                await response.aclose()

                if not location:
                    raise HTTPException(
                        status_code=502,
                        detail="Media server returned an invalid redirect."
                    )

                current_url = urljoin(current_url, location)
                continue

            return client, response

        raise HTTPException(
            status_code=502,
            detail="Too many media server redirects."
        )

    except Exception:
        await client.aclose()
        raise


def proxy_response_headers(upstream):
    result = {
        "Accept-Ranges": upstream.headers.get("accept-ranges", "bytes")
    }

    for name in (
        "content-type",
        "content-length",
        "content-range",
        "etag",
        "last-modified"
    ):
        value = upstream.headers.get(name)

        if value:
            result[name] = value

    result["Cache-Control"] = "no-store"
    return result


@app.api_route(
    "/api/stream/{token}",
    methods=["GET", "HEAD"]
)
async def stream_media(token: str, request: Request):
    cleanup_stores()

    entry = stream_tokens.get(token)

    if not entry or entry["expires"] <= time.time():
        raise HTTPException(
            status_code=404,
            detail="Stream link expired. Extract the video again."
        )

    # HEAD is useful for some clients, but the player normally uses GET.
    if request.method == "HEAD":
        return StreamingResponse(
            iter(()),
            status_code=200,
            headers={"Accept-Ranges": "bytes"}
        )

    range_header = request.headers.get("range")

    client, upstream = await open_upstream(
        entry["media_url"],
        entry["headers"],
        range_header
    )

    if upstream.status_code not in (200, 206):
        status = upstream.status_code
        await upstream.
