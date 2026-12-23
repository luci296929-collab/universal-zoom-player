# Universal Zoom Player — installable PWA + extraction backend

A mobile-first video player with always-on pinch zoom, pan, double-tap seeking,
direct MP4/WebM/HLS playback, local-file playback, URL extraction through a
FastAPI + yt-dlp backend, and iframe fallback.

## Important limitations

- There is no universal extractor. `yt-dlp` supports many sites, but support
  changes and some sites will not work.
- DRM-protected, login-restricted, geo-restricted, or access-controlled streams
  are not bypassed.
- Some extracted streams expire quickly, require request headers/cookies, or
  block browser playback through CORS. The app falls back to the source page
  when direct playback fails.
- Iframe fallback only works when the site permits embedding. Many sites send
  `X-Frame-Options` or restrictive CSP headers.
- The backend is intentionally a separate service. A static PWA cannot safely
  run `yt-dlp` on its own.

## 1. Run the backend locally

Requires Python 3.10+.

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

Set `ALLOWED_ORIGINS` to your PWA origin when deploying, e.g.
`ALLOWED_ORIGINS=https://your-pwa.example`. For local testing, the default
allows localhost origins.

The extraction endpoint is `POST /api/extract` with JSON:
`{"url":"https://example.com/video"}`.

## 2. Serve the PWA

For local desktop testing, from `frontend` run:

```bash
python -m http.server 8080
```

Open `http://localhost:8080`. For Android on the same Wi-Fi, use your
computer's LAN IP, e.g. `http://192.168.1.20:8080`. The backend URL must also
be reachable from the phone. In `frontend/app.js`, change `API_BASE` to
`http://YOUR_COMPUTER_LAN_IP:8000`.

**Installability requires HTTPS** (except localhost). Deploy `frontend/` to
a static HTTPS host such as Cloudflare Pages, Netlify, or GitHub Pages.
Deploy `backend/` to a Python-capable HTTPS host or VPS. Then edit
`API_BASE` in `frontend/app.js` to the backend HTTPS URL and redeploy.

## 3. Install on Android

1. Open the deployed HTTPS PWA URL in Chrome.
2. Open Chrome's menu (⋮).
3. Tap **Install app** or **Add to Home screen**.
4. Launch it from the home screen.

## Backend deployment

A minimal Dockerfile is included. Build and run:

```bash
docker build -t universal-zoom-backend ./backend
docker run --rm -p 8000:8000 \
  -e ALLOWED_ORIGINS=https://your-pwa.example \
  universal-zoom-backend
```

For a public deployment, put the API behind HTTPS and configure a restrictive
CORS origin. Do not expose an unrestricted extraction endpoint to the public
internet without authentication, rate limiting, resource limits, and
network-level SSRF protection. The sample includes basic URL checks but is
not a hardened public multi-tenant service. Do not deploy it as an open proxy.

## Features

- Always-on pinch zoom (1×–5×) and one-finger pan after zooming
- Double-tap left/right to seek ±10 seconds
- Zoom + / − / reset
- Direct MP4, WebM, Ogg and HLS/M3U8 playback
- Local video file selection
- URL extraction via yt-dlp
- Iframe fallback when extraction fails or direct playback is unavailable
- PWA manifest, icons and offline app shell

## Notes

The service worker caches the app shell only, not video streams. HLS playback
uses hls.js where native HLS is unavailable. A media URL returned by the
extractor may fail in browser playback due to CORS or required headers; use
the **Open source page** fallback in that case.
