# Changelog

## 1.1.1-docker — 2026-12-01
Linux / Docker edition, based on LocalNVR 1.1.1 for macOS.
- Runs on any Docker host: Docker Desktop, Linux servers, Synology and other NAS boxes.
  Built on `python:3.11-slim`, for amd64, arm64 and armv7.
- HTTPS on by default with a self-signed certificate created on first start, so
  video decoding (WebCodecs) works from any machine on your LAN. Plain `http://`
  on the same port redirects to `https://`.
- Exports are downloaded from the browser: a **Download MP4** link on each
  finished export, and an **Exported files** page at `/exports/`.
- Settings via environment variables: `LOCALNVR_BIND`, `LOCALNVR_PORT`, `LOCALNVR_TLS`,
  `LOCALNVR_TLS_CERT`, `LOCALNVR_TLS_KEY`, `LOCALNVR_TLS_NAMES`, `LOCALNVR_ALLOWED_HOSTS`,
  `LOCALNVR_DATA`, `LOCALNVR_EXPORTS`, `PUID`, `PGID`, `TZ`.
- Removed the macOS app, the Xcode project and the "Show in Finder" actions.
