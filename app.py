import asyncio
import ipaddress
import os
import re
import socket
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl
from playwright.async_api import async_playwright


app = FastAPI(
    title="Universal Zoom Player Extractor",
    version="3.1.0"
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
    parsed = urlparse(str(url))

    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only HTTP and HTTPS URLs are allowed.")

    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Invalid URL.")

    host = parsed.hostname.lower()

    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError("Local network URLs are not allowed.")

    try:
        addresses = socket.getaddrinfo(
            host,
            parsed.port or (443 if parsed.scheme == "https" else 80)
        )

        if not addresses:
            raise ValueError("Could not resolve website hostname.")

        for item in addresses:
            address = ipaddress.ip_address(item[4][0])

            if not address.is_global:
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

    return {
        key.lower(): value
        for key, value in headers.items()
        if key.lower() in allowed
    }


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
            args=["--no-sandbox", "--disable-dev-shm-usage"]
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
        page.set_default_timeout(3000)

        async def protect_route(route):
            request_url = route.request.url

            if request_url.startswith(("data:", "blob:", "about:")):
                await route.continue_()
                return

            try:
                validate_public_url(request_url)
                await route.continue_()
            except Exception:
                await route.abort()

        await context.route("**/*", protect_route)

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

                diagnostics["media_responses_seen"] += 1

                request_headers = await response.request.all_headers()

                candidates[media_url] = {
                    "url": media_url,
                    "type": media_type,
                    "headers": safe_playback_headers(request_headers),
                    "content_type": content_type,
                    "status": response.status
                }

            except Exception:
                pass

        def on_response(response):
            task = asyncio.create_task(record_response(response))
            response_tasks.append(task)

        page.on("response", on_response)

        try:
            try:
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=25000
                )
            except Exception:
                pass

            await page.wait_for_timeout(5000)

            try:
                diagnostics["page_title"] = await page.title()
            except Exception:
                pass

            # Inspect the page and its frames for recognised video controls.
            selectors = [
                "button[aria-label*='play' i]",
                "button[title*='play' i]",
                "[role='button'][aria-label*='play' i]",
                "[title*='play' i]",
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

                for selector in selectors:
                    if diagnostics["play_controls_clicked"] >= 5:
                        break

                    try:
                        locator = frame.locator(selector).first
                        count = await frame.locator(selector).count()

                        if count == 0:
                            continue

                        if not await locator.is_visible():
                            continue

                        await locator.click(timeout=2500)
                        diagnostics["play_controls_clicked"] += 1
                        await page.wait_for_timeout(2500)

                    except Exception:
                        continue

                if diagnostics["play_controls_clicked"] >= 5:
                    break

            # Try starting native HTML5 video elements.
            for frame in list(page.frames):
                try:
                    await frame.evaluate("""
                        () => {
                            document.querySelectorAll('video').forEach(v => {
                                v.muted = true;
                                v.preload = 'auto';
                                try {
                                    const result = v.play();
                                    if (result && result.catch) {
                                        result.catch(() => {});
                                    }
                                } catch (_) {}
                            });
                        }
                    """)
                except Exception:
                    pass

            # Allow player requests to arrive after the click.
            await page.wait_for_timeout(10000)

            # Inspect video and source elements in every accessible frame.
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
        "extraction_method": "playwright-v3.1",
        "diagnostics": diagnostics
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
        "version": "3.1.0",
        "browser_extraction": True,
        "interactive_player_detection": True
    }


@app.post("/api/extract")
async def extract(req: ExtractRequest):
    try:
        url = validate_public_url(str(req.url))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    browser_diagnostics = None

    try:
        result = await asyncio.wait_for(
            extract_with_browser(url),
            timeout=55
        )

        if result and result.get("extractable"):
            result["source_url"] = url
            return result

        if result:
            browser_diagnostics = result.get("diagnostics")

    except asyncio.TimeoutError:
        browser_diagnostics = {"error": "Browser extraction timed out."}

    except Exception as exc:
        browser_diagnostics = {
            "error": str(exc)[:300]
        }

    try:
        result = await asyncio.to_thread(
            extract_with_ytdlp,
            url
        )

        if result:
            result["source_url"] = url
            return result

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
            "The player may require an interaction, authentication, "
            "or may use DRM or an unsupported streaming format."
        ),
        "diagnostics": browser_diagnostics,
        "ytdlp_error": ytdlp_error
    }
