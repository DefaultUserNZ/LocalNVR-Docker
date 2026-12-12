# Changelog

## 1.2.2-docker — 2026-12-12
Based on LocalNVR 1.2.2 for macOS.
- Fix: some ONVIF cameras were added with blank stream addresses, so their
  tiles showed "Not an rtsp:// URL". After updating, open **Devices** and click
  **Reconnect** on the camera.
- A channel with no stream address now says so, and how to fix it.

## 1.2.1-docker — 2026-12-06
Based on LocalNVR 1.2.1 for macOS: live view fixes and sound.
- **Sound in full view.** Double-click a camera to hear it. A Sound on / Sound
  off button (or the M key) mutes it, and the browser remembers the choice.
  Works with XMEye NVR audio (G.711) and RTSP cameras that send G.711, L16 or
  AAC audio. Tiles in the grid stay silent.
- The **Full screen** button changes to **Exit full screen** while in full screen.
- Streams keep playing when you change the layout, swap tiles or edit devices,
  instead of reconnecting every tile.
- Clearer connection errors, such as "Camera didn't answer in time", instead of
  raw network error text. Error badges are grey with a red dot.
- Full view opens from the tile you double-clicked, has a Close button, and
  returns focus to the tile when it closes. Esc closes it at any point.
- Tiles can be selected with the keyboard (Tab, then Enter for full view), and
  the HD button shows whether it is on.
- Fixed "Live" being drawn over the video when a running stream is added to a tile.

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
