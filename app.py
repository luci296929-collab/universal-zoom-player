
import ipaddress
import os
import socket
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl

app = FastAPI(
    title="Universal Zoom Player Extractor",
    version="2.0.0"
)

origins = [
    x.strip()
    for x in os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:8080,http://127.0.0.1:8080"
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


def validate_public_http_url(raw: str) -> str:
    parsed = urlparse(raw)

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(
            400,
            "Only public HTTP/HTTPS URLs are accepted."
        )

    host = parsed.hostname.lower()

    if host == "localhost" or host.endswith(
        (".localhost", ".local")
    ):
        raise HTTPException(
            400,
            "Local network destinations are not allowed."
        )

    try:
        addresses = socket.getaddrinfo(
            host,
            parsed.port or (
                443 if parsed.scheme == "https" else 80
            )
        )

        for item in addresses:
            ip = ipaddress.ip_address(item[4][0])

            if not ip.is_global:
                raise HTTPException(
                    400,
                    "Private or non-public network destinations are not allowed."
                )

    except socket.gaierror:
        raise HTTPException(
            400,
            "Could not resolve the website."
        )

    return raw


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": "universal-zoom-extractor",
        "version": "2.0.0"
    }


def choose_format(info):
    formats = info.get("formats") or []

    candidates = []

    for fmt in formats:
        media_url = fmt.get("url")
        protocol = (fmt.get("protocol") or "").lower()

        if not media_url:
            continue

        if protocol not in (
            "http",
            "https",
            "m3u8",
            "m3u8_native",
            "http_dash_segments"
        ):
            continue

        candidates.append(fmt)

    if not candidates and info.get("url"):
        return info

    def score(fmt):
        has_video = fmt.get("vcodec") not in (None, "none")
        has_audio = fmt.get("acodec") not in (None, "none")
        is_mp4 = fmt.get("ext") == "mp4"
        is_hls = "m3u8" in (
            fmt.get("protocol") or ""
        ).lower()

        return (
            0 if has_video and has_audio else 1,
            0 if is_mp4 else 1,
            0 if is_hls else 1,
            -(fmt.get("height") or 0)
        )

    candidates.sort(key=score)

    return candidates[0] if candidates else None


def extract_video(raw):
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": "best[protocol^=http][vcodec!=none]/best",
        "socket_timeout": 25,
        "retries": 2,
        "extractor_retries": 2,
        "ignoreerrors": False,
        "nocheckcertificate": False,
        "cachedir": False,
    }

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(
            raw,
            download=False
        )

    if not info:
        raise ValueError("No media information found.")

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
        raise ValueError("No playable video found.")

    chosen = choose_format(info)

    if not chosen:
        return {
            "ok": False,
            "extractable": False,
            "title": info.get("title"),
            "message": "No direct MP4 or HLS stream was found."
        }

    media_url = chosen.get("url") or info.get("url")

    if not media_url:
        raise ValueError("The extractor returned no media URL.")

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

    is_hls = (
        "m3u8" in protocol
        or ext == "m3u8"
        or ".m3u8" in media_url.lower()
    )

    headers = (
        chosen.get("http_headers")
        or info.get("http_headers")
        or {}
    )

    safe_headers = {
        key: value
        for key, value in headers.items()
        if key.lower() in (
            "referer",
            "user-agent",
            "origin"
        )
    }

    return {
        "ok": True,
        "extractable": True,
        "title": info.get("title"),
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "media_url": media_url,
        "media_type": "hls" if is_hls else (ext or "video"),
        "format": {
            "ext": ext,
            "height": chosen.get("height"),
            "width": chosen.get("width"),
            "protocol": protocol
        },
        "headers": safe_headers,
        "note": (
            "Playback depends on browser support, CORS, "
            "temporary URL validity and any required request headers."
        )
    }


@app.post("/api/extract")
def extract(req: ExtractRequest):
    raw = validate_public_http_url(str(req.url))

    try:
        result = extract_video(raw)

        result["source_url"] = raw

        return result

    except HTTPException:
        raise

    except Exception:
        raise HTTPException(
            status_code=422,
            detail=(
                "Extraction failed. This website may be unsupported, "
                "protected, login-restricted or unavailable."
            )
        )
