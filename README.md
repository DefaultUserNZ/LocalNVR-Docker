<p align="center"><img src="docs/icon.png" width="128" alt="LocalNVR icon"></p>

# LocalNVR for Docker

A fully local CCTV viewer that runs in a Docker container on Linux, on
Docker Desktop (Windows, Mac or Linux), or on a NAS such as Synology. It lets
you watch live cameras, and play back and export recordings stored on XMEye /
Xiongmai NVRs and DVRs, from any browser on your network. You don't need a
cloud account, and nothing leaves your network.

This is the Linux / Docker edition of
[LocalNVR for macOS](https://github.com/DefaultUserNZ/LocalNVR).

<p align="center"><img src="docs/screenshot.png" width="900" alt="LocalNVR live view in a browser with four cameras in the 4-tile layout (example images)"></p>

## Quick start: one command

You need Docker. Each command below builds the image straight from this
repository and then starts it.

**Docker Desktop (Windows, Mac or Linux), or any Linux machine with Docker:**

```bash
docker build -t localnvr https://github.com/DefaultUserNZ/LocalNVR-Docker.git#main && docker run -d --name localnvr --restart unless-stopped -p 8765:8765 -e TZ=Pacific/Auckland -v localnvr-data:/data -v localnvr-exports:/exports localnvr
```

**Synology NAS** (or any NAS): enable SSH (**Control Panel → Terminal & SNMP**),
log in with `ssh youradmin@your-nas`, and paste:

```bash
sudo mkdir -p /volume1/docker/localnvr && cd /volume1/docker/localnvr && curl -fsSL https://github.com/DefaultUserNZ/LocalNVR-Docker/archive/refs/heads/main.tar.gz | sudo tar xz --strip-components=1 && sudo docker build -t localnvr . && sudo docker run -d --name localnvr --restart unless-stopped -p 8765:8765 -e TZ=Pacific/Auckland -e PUID=$(id -u) -e PGID=$(id -g) -v /volume1/docker/localnvr/data:/data -v /volume1/docker/localnvr/exports:/exports localnvr
```

The Synology command keeps your settings and exports in the shared folder
`docker/localnvr`, where you can see them in File Station. It only needs `curl`
and `tar`, which DSM already has, so you don't need to install `git`.

In both commands, change `TZ=Pacific/Auckland` to
[your time zone](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones).
The time zone is used for recording search and for export file names.

Then open **`https://<your-computer-or-NAS-IP>:8765`** in Chrome, Edge, Safari
or Firefox, and go to **Devices → Add device**.

> **The first visit shows a certificate warning.** That's expected: LocalNVR
> creates its own self-signed certificate. Click **Advanced → Proceed**
> (Chrome/Edge) or **Show Details → visit this website** (Safari).
> HTTPS is required because browsers only allow the hardware video decoder on
> secure pages. A typed `http://` address is redirected to `https://`
> automatically.

### Synology Container Manager (no SSH)

1. Download this repository as a ZIP (**Code → Download ZIP**), unzip it, and
   upload the folder to `docker/localnvr` in File Station.
2. Edit `docker-compose.yml` there and set `TZ`. For `PUID`/`PGID`, use your
   user's IDs (run `id` over SSH; usually `1026` / `100` for the first admin).
3. Open **Container Manager → Project → Create**, choose the
   `docker/localnvr` folder, select **Use existing docker-compose.yml**, then
   **Next → Done**. The image builds and starts.

### Docker Compose

```bash
git clone https://github.com/DefaultUserNZ/LocalNVR-Docker.git && cd LocalNVR-Docker && docker compose up -d --build
```

### Prebuilt image

Every push to `main` is built for amd64, arm64 and armv7 and published as
`ghcr.io/defaultusernz/localnvr-docker:latest`. Each release is also published
under its version number, for example `ghcr.io/defaultusernz/localnvr-docker:1.2.1`.
To use it, replace the image name `localnvr` in the commands above with that
name and skip `docker build`.

## Features

- **Live view** in 1, 4, 6, 8, 9, 13, 16, 25 or 36 tile layouts, with paging,
  page cycling, drag-and-drop tiles, full screen and double-click full quality.
- **Sound** in the double-click full view, with a Sound on / off button (or the
  M key). Works with XMEye NVR audio and RTSP cameras that send G.711, L16 or
  AAC audio.
- **Many devices at once**: several NVRs, plus any number of standalone cameras.
- **Recordings** (XMEye / Xiongmai NVRs and DVRs): search by day and channel,
  a zoomable timeline coloured by event type, and playback at 0.5× to 16×.
- **Export** to MP4 or raw H.264/H.265, as whole files or as a time range across
  several channels. Download each export from its **Download MP4** link, or
  open **Exported files** to see them all. Exports are also saved in the
  `/exports` volume.
- **Camera types**
  - XMEye / Xiongmai NVRs and DVRs (DVR-IP protocol on port 34567, or RTSP)
  - ONVIF cameras and NVRs, with network discovery
  - Any RTSP camera (`rtsp://…`, H.264 or H.265)
  - MJPEG HTTP cameras, such as ESP32-CAM `http://…:81/stream`
- Video is decoded in your browser (WebCodecs, hardware accelerated), so the
  container does very little work. You don't need ffmpeg or a GPU, and a
  low-power NAS runs it fine.

## Screenshots

**Playback & Export:** search a day's recordings on up to four channels,
scrub the event timeline, and export a time range to MP4, then download it
from the browser.

<p align="center"><img src="docs/playback.png" width="900" alt="LocalNVR Playback and Export view with four channels, the event timeline and the recordings list (example images)"></p>

**Devices:** add XMEye NVRs, ONVIF cameras (with network discovery) and
RTSP / MJPEG cameras.

<p align="center"><img src="docs/devices.png" width="900" alt="LocalNVR Devices view with a device list and the Edit device form"></p>

## Settings

| Variable | Default in the image | What it does |
|---|---|---|
| `TZ` | `Etc/UTC` | Time zone for recording times and export names |
| `PUID` / `PGID` | `1000` / `1000` | User and group that own the files in `/data` and `/exports` |
| `LOCALNVR_PORT` | `8765` | Port inside the container |
| `LOCALNVR_TLS` | `1` | `1` = HTTPS with a self-signed certificate; `0` = plain HTTP (use it behind your own HTTPS reverse proxy) |
| `LOCALNVR_TLS_CERT` / `LOCALNVR_TLS_KEY` | `/data/tls/cert.pem`, `key.pem` | Use your own certificate instead |
| `LOCALNVR_TLS_NAMES` | | Extra host names or IPs for the self-signed certificate, comma separated |
| `LOCALNVR_ALLOWED_HOSTS` | `*` | Host names the server answers to. Set it, for example to `192.168.1.10:8765,nas.local:8765`, to turn on DNS-rebinding protection |
| `LOCALNVR_BIND` | `0.0.0.0` | Address to listen on |

| Volume | Contents |
|---|---|
| `/data` | `config.json` (devices, usernames, passwords; readable only by `PUID`) and `tls/` (the certificate) |
| `/exports` | Exported recordings |

**ONVIF discovery** finds cameras using multicast, which doesn't pass through
Docker's default bridge network. To use **Discover**, run the container with
`--network host` instead of `-p 8765:8765`, or uncomment `network_mode: host`
in `docker-compose.yml`. You can add devices by IP address without it.

## Security

- LocalNVR has **no login page**. Anyone who can reach port 8765 can view your
  cameras and see the device list. Keep it on your home or office network, and
  **don't port-forward it to the internet**. For remote access, use a VPN
  (WireGuard, Tailscale, Synology VPN Server).
- Camera passwords are stored only in `/data/config.json`, which only `PUID`
  can read.
- Requests that change anything must carry a custom header, which other
  websites can't send. That stops them from changing your settings through your
  browser.
- Nothing is sent to XMEye cloud servers or anywhere else.

> **Tip:** XMEye NVRs lock the account for about 30 minutes after a few wrong
> passwords. If you see "account locked", wait, or reboot the NVR. LocalNVR
> backs off automatically instead of retrying.

## Updating

Run the same one-line command again after removing the old container
(`docker rm -f localnvr`). Your devices and exports are kept in the volumes.
For Compose, run `git pull && docker compose up -d --build`.

## Run without Docker

LocalNVR uses only the Python standard library (Python 3.8+):

```bash
python3 app/server.py                                   # http://127.0.0.1:8765, this machine only
LOCALNVR_BIND=0.0.0.0 LOCALNVR_TLS=1 LOCALNVR_ALLOWED_HOSTS='*' python3 app/server.py   # LAN, HTTPS
```

Without Docker, settings are stored in `~/.local/share/LocalNVR/` and exports
in `~/.local/share/LocalNVR/exports/`. HTTPS needs the `openssl` command.

## Project layout

| Path | What |
|------|------|
| `app/server.py` | Web server: device config, live hub, playback, export jobs, HTTPS |
| `app/xm.py` | XMEye / Xiongmai DVR-IP ("Sofia") protocol client |
| `app/rtsp.py` | RTSP client: RTP over TCP, Basic/Digest auth, H.264/H.265 |
| `app/onvif.py` | ONVIF discovery and stream URIs |
| `app/codecs_util.py` | H.264/H.265 parsing and the MP4 writer |
| `app/static/` | Viewer UI (HTML/CSS/JS, WebCodecs player) |
| `Dockerfile`, `docker-entrypoint.sh`, `healthcheck.py` | Container image |
| `docker-compose.yml` | Compose / Synology Container Manager project |
| `.github/workflows/docker.yml` | Publishes the multi-arch image to GHCR |

## Disclaimer

This is an independent project, not affiliated with Xiongmai, XMEye or any
camera maker. Use it only with cameras and recorders you own or are
authorised to access.

## License

MIT. See [LICENSE](LICENSE).

The example camera images in `docs/screenshot.png` and `docs/playback.png` are frames from
"Fox (security camera footage)" by Mike's Birds, from
[Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Fox_(security_camera_footage)_(27965679324).jpg),
licensed [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0/).
They are cropped and overlaid with "Example image" text.
