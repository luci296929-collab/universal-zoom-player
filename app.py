import ipaddress
import os
import socket
from urllib.parse import urlparse
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl
import yt_dlp

app = FastAPI(title="Universal Zoom Player Extractor", version="1.0.0")

origins = [x.strip() for x in os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:8080,http://127.0.0.1:8080"
).split(",") if x.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

class ExtractRequest(BaseModel):
    url: HttpUrl

def validate_public_http_url(raw: str) -> str:
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(400, "Only public HTTP/HTTPS URLs are accepted.")
    host = parsed.hostname.lower()
    if host in ("localhost",) or host.endswith((".localhost", ".local")):
        raise HTTPException(400, "Local network destinations are not allowed.")
    try:
        addresses = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
        for item in addresses:
            ip = ipaddress.ip_address(item[4][0])
            if not ip.is_global:
                raise HTTPException(400, "Private or non-public network destinations are not allowed.")
    except socket.gaierror:
        raise HTTPException(400, "Could not resolve host.")
    return raw

@app.get("/health")
def health():
    return {"ok": True, "service": "universal-zoom-extractor"}

@app.post("/api/extract")
def extract(req: ExtractRequest):
    raw = validate_public_http_url(str(req.url))
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": "best[protocol^=http][ext=mp4]/best[protocol^=http]/best",
        "socket_timeout": 15,
        "retries": 1,
        "extractor_retries": 1,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(raw, download=False)
        if not info:
            raise ValueError("No media information returned")
        if "entries" in info and info["entries"]:
            info = next((entry for entry in info["entries"] if entry), None)
        if not info:
            raise ValueError("No playable entry found")

        formats = info.get("formats") or []
        candidates = []
        for fmt in formats:
            media_url = fmt.get("url")
            protocol = (fmt.get("protocol") or "").lower()
            ext = (fmt.get("ext") or "").lower()
            if media_url and protocol in ("http", "https", "m3u8", "m3u8_native", "http_dash_segments"):
                candidates.append(fmt)

        # Prefer a combined audio/video progressive file, then HLS.
        candidates.sort(key=lambda f: (
            0 if f.get("acodec") not in (None, "none") and f.get("vcodec") not in (None, "none") else 1,
            0 if (f.get("ext") == "mp4") else 1,
            -(f.get("height") or 0)
        ))
        chosen = candidates[0] if candidates else None
        if not chosen and info.get("url"):
            chosen = {
                "url": info["url"], "protocol": info.get("protocol"),
                "ext": info.get("ext"), "acodec": info.get("acodec"),
                "vcodec": info.get("vcodec"), "height": info.get("height")
            }

        if not chosen:
            return {
                "ok": False,
                "extractable": False,
                "source_url": raw,
                "title": info.get("title"),
                "message": "No direct browser-playable media URL was found. Try the embedded source page."
            }

        protocol = (chosen.get("protocol") or "").lower()
        ext = (chosen.get("ext") or "").lower()
        media_url = chosen.get("url")
        is_hls = "m3u8" in protocol or ext == "m3u8" or ".m3u8" in media_url.lower()
        headers = chosen.get("http_headers") or info.get("http_headers") or {}

        # Return only safe, useful metadata. Do not expose cookies or authorization headers.
        safe_headers = {
            k: v for k, v in headers.items()
            if k.lower() in ("referer", "user-agent", "origin")
        }
        return {
            "ok": True,
            "extractable": True,
            "source_url": raw,
            "title": info.get("title"),
            "media_url": media_url,
            "media_type": "hls" if is_hls else (ext or "video"),
            "format": {
                "ext": chosen.get("ext"),
                "height": chosen.get("height"),
                "width": chosen.get("width"),
                "protocol": chosen.get("protocol"),
            },
            "headers": safe_headers,
            "note": "The browser may still reject this URL if the host requires headers or blocks cross-origin playback."
        }
    except HTTPException:
        raise
    except Exception as exc:
        # Do not return stack traces or internal server details to clients.
        raise HTTPException(
            status_code=422,
            detail="Extraction failed for this site. It may be unsupported, protected, or require browser authentication."
        ) from exc
