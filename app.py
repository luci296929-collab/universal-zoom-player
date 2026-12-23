
import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl
from playwright.async_api import async_playwright

app = FastAPI(
    title="Universal Zoom Player Extractor",
    version="3.0.0"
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
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"]
)


class ExtractRequest(BaseModel):
    url: HttpUrl


def validate_public_url(url):
    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only HTTP and HTTPS URLs are allowed.")

    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Invalid URL.")

    host = parsed.hostname.lower()

    if host == "localhost" or host.endswith(
        (".localhost", ".local")
    ):
        raise ValueError("Local network URLs are not allowed.")

    try:
        addresses = socket.getaddrinfo(
            host,
            parsed.port or (443 if parsed.scheme == "https" else 80)
        )

        for item in addresses:
            address = ipaddress.ip_address(item[4][0])

            if not address.is_global:
                raise ValueError(
                    "Private network destinations are not allowed."
                )

    except socket.gaierror:
        raise ValueError("Could not resolve website hostname.")

    return url


async def browser_safe_url(url):
    try:
        await asyncio.to_thread(validate_public_url, url)
        return True
    except Exception:
        return False


def media_type_from_url(url, content_type=""):
    url_lower = url.lower().split("?")[0]
    mime = content_type.lower()

    if (
        ".m3u8" in url_lower
        or "mpegurl" in mime
    ):
        return "hls"

    if (
        ".mp4" in url_lower
        or "video/mp4" in mime
    ):
        return "mp4"

    if (
        ".webm" in url_lower
        or "video/webm" in mime
    ):
        return "webm"

    return None


def safe_playback_headers(headers):
    allowed = {
        "referer",
        "user-agent",
        "origin"
    }

    return {
        key: value
        for key, value in headers.items()
        if key.lower() in allowed
    }


async def extract_with_browser(url):
    candidates = {}
    page_title = None

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage"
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

        # Block private/local network requests from the page.
        async def protect_route(route):
            request_url = route.request.url

            if request_url.startswith(("data:", "blob:", "about:")):
                await route.continue_()
                return

            if not await browser_safe_url(request_url):
                await route.abort()
                return

            await route.continue_()

        await context.route("**/*", protect_route)

        async def record_response(response):
            try:
                if response.status < 200 or response.status >= 300:
                    return

                request = response.request
                media_url = response.url
                content_type = response.headers.get(
                    "content-type", ""
                )

                media_type = media_type_from_url(
                    media_url,
                    content_type
                )

                if not media_type:
                    return

                # Ignore partial video segments and unrelated files.
                if any(
                    marker in media_url.lower()
                    for marker in (
                        ".ts?",
                        ".m4s",
                        ".mp4a",
                        ".key"
                    )
                ):
                    return

                headers = await request.all_headers()

                candidates[media_url] = {
                    "url": media_url,
                    "type": media_type,
                    "headers": safe_playback_headers(headers),
                    "content_type": content_type,
                    "status": response.status
                }

            except Exception:
                pass

        page.on("response", record_response)

        try:
            try:
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=25000
                )
            except Exception:
                # Some video pages never finish loading.
                pass

            # Give JavaScript players time to create media requests.
            await page.wait_for_timeout(9000)

            # Ask existing HTML5 video elements to begin loading.
            try:
                await page.evaluate("""
                    async () => {
                        const videos = [...document.querySelectorAll('video')];

                        for (const video of videos) {
                            video.muted = true;
                            video.preload = 'auto';

                            try {
                                await video.play();
                            } catch (_) {}
                        }
                    }
                """)

                await page.wait_for_timeout(5000)

            except Exception:
                pass

            try:
                page_title = await page.title()
            except Exception:
                pass

            # Also inspect video/source elements in the DOM.
            try:
                dom_sources = await page.evaluate("""
                    () => {
                        const urls = [];

                        document.querySelectorAll(
                            'video, video source, source'
                        ).forEach(element => {
                            if (element.currentSrc) {
                                urls.push(element.currentSrc);
                            }

                            if (element.src) {
                                urls.push(element.src);
                            }
                        });

                        return [...new Set(urls)];
                    }
                """)

                for media_url in dom_sources:
                    media_type = media_type_from_url(media_url)

                    if media_type:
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

        finally:
            await browser.close()

    if not candidates:
        return None

    # Prefer MP4, then HLS, then WebM.
    priority = {
        "mp4": 0,
        "hls": 1,
        "webm": 2
    }

    selected = sorted(
        candidates.values(),
        key=lambda item: priority.get(item["type"], 9)
    )[0]

    return {
        "ok": True,
        "extractable": True,
        "title": page_title,
        "media_url": selected["url"],
        "media_type": selected["type"],
        "headers": selected["headers"],
        "extraction_method": "playwright",
        "note": (
            "Browser-detected media URL. Playback may still depend "
            "on temporary tokens, cookies, CORS and host restrictions."
        )
    }


def extract_with_ytdlp(url):
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": "best[protocol^=http][vcodec!=none]/best",
        "socket_timeout": 25,
        "retries": 2,
        "extractor_retries": 2,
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
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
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
        "version": "3.0.0",
        "browser_extraction": True
    }


@app.post("/api/extract")
async def extract(req: ExtractRequest):
    try:
        url = validate_public_url(str(req.url))
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc)
        )

    # First attempt: browser network detection.
    try:
        result = await asyncio.wait_for(
            extract_with_browser(url),
            timeout=45
        )

        if result:
            result["source_url"] = url
            return result

    except Exception:
        pass

    # Second attempt: yt-dlp.
    try:
        result = await asyncio.to_thread(
            extract_with_ytdlp,
            url
        )

        if result:
            result["source_url"] = url
            return result

    except Exception:
        pass

    return {
        "ok": False,
        "extractable": False,
        "source_url": url,
        "message": (
            "No supported MP4 or HLS stream was detected. "
            "The website may require a manual play action, "
            "authentication, DRM, or browser interaction."
        )
    }
