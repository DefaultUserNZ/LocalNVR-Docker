#!/usr/bin/env python3
"""LocalNVR - a local-only CCTV viewer for XMEye NVRs, ONVIF and RTSP cameras.

Runs a small web server (HTTP or HTTPS) for a browser on your LAN. Video is decoded in the browser
with hardware WebCodecs (H.264 / H.265). No cloud, no external tools.
"""
import base64
import datetime as dt
import hashlib
import json
import mimetypes
import os
import queue
import re
import socket
import ssl
import struct
import html
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, quote, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import xm  # noqa: E402
import rtsp  # noqa: E402
import onvif  # noqa: E402
from codecs_util import TrackState, MP4Writer, split_annexb  # noqa: E402


def error_text(e):
    """What to show people for an error: plain language for network problems,
    otherwise the error's own message."""
    return rtsp.net_error_text(e) or str(e) or e.__class__.__name__

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, 'static')
VERSION = '1.2.2'
# Per-user data (device list, passwords) lives outside the app so the app can be
# replaced/updated and the source tree never contains anyone's settings.
DATA_DIR = os.environ.get('LOCALNVR_DATA') or os.path.join(
    os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share'), 'LocalNVR')
CONFIG = os.path.join(DATA_DIR, 'config.json')
EXPORT_DIR = os.environ.get('LOCALNVR_EXPORTS') or os.path.join(DATA_DIR, 'exports')
PORT = int(os.environ.get('LOCALNVR_PORT', '8765'))
# Listen address. Defaults to loopback only; the Docker image sets 0.0.0.0.
BIND = os.environ.get('LOCALNVR_BIND', '127.0.0.1')
# HTTPS. Browsers only allow WebCodecs (the video decoder) on https:// pages or
# on http://localhost, so viewing from another machine needs TLS. With
# LOCALNVR_TLS=1 a self-signed certificate is created in DATA_DIR/tls unless
# LOCALNVR_TLS_CERT / LOCALNVR_TLS_KEY point at your own.
TLS = os.environ.get('LOCALNVR_TLS', '0').lower() in ('1', 'true', 'yes', 'on')
TLS_CERT = os.environ.get('LOCALNVR_TLS_CERT') or os.path.join(DATA_DIR, 'tls', 'cert.pem')
TLS_KEY = os.environ.get('LOCALNVR_TLS_KEY') or os.path.join(DATA_DIR, 'tls', 'key.pem')

# ---------------------------------------------------------------- config

cfg_lock = threading.Lock()


def load_config():
    try:
        with open(CONFIG) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {'devices': []}


def save_config(c):
    tmp = CONFIG + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(c, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG)


def get_device(dev_id):
    for d in load_config().get('devices', []):
        if d['id'] == dev_id:
            return d
    raise KeyError('Unknown device')


def public_device(d):
    p = {k: v for k, v in d.items() if k != 'password'}
    p['has_password'] = bool(d.get('password'))
    return p


def xm_conn(d):
    return xm.DVRIP(d['host'], d.get('port') or 34567, d.get('user') or 'admin', d.get('password') or '')


def local_dt(epoch):
    return dt.datetime.fromtimestamp(float(epoch))


# ---------------------------------------------------------------- sources

def open_source(d, ch, quality, stop):
    """Generator yielding (codec, nals, time) for a live channel.
    Sound comes through as ('audio', (format, [frames]), time)."""
    t = d.get('type')
    if t == 'xm' and d.get('live', 'dvrip') == 'dvrip':
        c = xm_conn(d)
        try:
            c.connect()
            c.open_monitor(ch, 'Main' if quality == 'main' else 'Extra')
            p = xm.XMFrameParser(audio=True)
            for chunk in c.media_chunks(idle_timeout=15):
                if stop():
                    return
                for fr in p.feed(chunk):
                    if fr.get('audio'):
                        fmt = {'codec': fr['codec'], 'rate': fr['rate'], 'channels': fr['channels']}
                        yield 'audio', (fmt, [fr['data']]), time.time()
                    else:
                        yield fr['codec'], split_annexb(fr['data']), time.time()
            raise RuntimeError('Live stream ended')
        finally:
            c.close()
    if t == 'xm':
        url = 'rtsp://%s:%s/user=%s&password=%s&channel=%d&stream=%d.sdp?real_stream' % (
            d['host'], d.get('rtsp_port') or 554, d.get('user') or 'admin', d.get('password') or '',
            ch + 1, 0 if quality == 'main' else 1)
        cli = rtsp.RTSPClient(url)
    else:
        chans = d.get('channels') or []
        if ch >= len(chans):
            raise RuntimeError('No such channel')
        c = chans[ch]
        url = (c.get('sub') if quality != 'main' else None) or c.get('main')
        if not url:
            raise RuntimeError('No stream address for this camera. Open Devices and click Reconnect')
        if url.lower().startswith(('http://', 'https://')):
            yield from mjpeg_source(url, d.get('user'), d.get('password'), stop)
            return
        cli = rtsp.RTSPClient(url, d.get('user'), d.get('password'))
    try:
        cli.open()
        first = True
        afmt = None
        for nals, _ts in cli.access_units():
            if stop():
                return
            if nals is None:  # audio
                if afmt is None:
                    afmt = {k: cli.audio[k] for k in ('codec', 'rate', 'channels', 'config') if k in cli.audio}
                yield 'audio', (afmt, _ts), time.time()
                continue
            if first:
                nals = cli.sprops + nals
                first = False
            yield cli.codec, nals, time.time()
    finally:
        cli.close()


def mjpeg_source(url, user, password, stop):
    """Read an HTTP multipart MJPEG stream (e.g. ESP32-CAM :81/stream).
    Yields ('jpeg', [jpeg_bytes], time)."""
    req = urllib.request.Request(url, headers={'User-Agent': 'LocalNVR'})
    if user or password:
        tok = base64.b64encode(('%s:%s' % (user or '', password or '')).encode()).decode()
        req.add_header('Authorization', 'Basic ' + tok)
    try:
        resp = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as e:
        raise RuntimeError('Camera refused stream (HTTP %s)' % e.code)
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(rtsp.net_error_text(e) or 'Camera not reachable (%s)' % getattr(e, 'reason', e))
    buf = bytearray()
    try:
        while not stop():
            chunk = resp.read1(65536) if hasattr(resp, 'read1') else resp.read(65536)
            if not chunk:
                raise RuntimeError('Camera closed the stream')
            buf += chunk
            while True:
                s = buf.find(b'\xff\xd8')
                if s < 0:
                    del buf[:max(0, len(buf) - 1)]
                    break
                e = buf.find(b'\xff\xd9', s + 2)
                if e < 0:
                    if s:
                        del buf[:s]
                    if len(buf) > 8 * 1024 * 1024:
                        buf.clear()
                    break
                yield 'jpeg', [bytes(buf[s:e + 2])], time.time()
                del buf[:e + 2]
    finally:
        resp.close()


# ---------------------------------------------------------------- live hub

class Subscriber:
    def __init__(self, audio=False):
        self.q = queue.Queue(maxsize=240)
        self.need_key = True
        self.audio = audio  # only full views ask for sound

    def put_ctrl(self, obj):
        try:
            self.q.put_nowait(('t', json.dumps(obj)))
        except queue.Full:
            self._flush()
            self.q.put_nowait(('t', json.dumps(obj)))

    def put_audio(self, t, data):
        # Sound only once the picture is running, and never at the picture's expense.
        if not self.audio or self.need_key or self.q.qsize() > 120:
            return
        try:
            self.q.put_nowait(('b', struct.pack('>Bd', 4, t) + data))
        except queue.Full:
            pass

    def put_frame(self, key, t, data, flags=0):
        if self.need_key and not key:
            return
        self.need_key = False
        if flags & 2 and self.q.qsize() > 4:
            return  # MJPEG: viewer is behind, just skip this picture
        try:
            self.q.put_nowait(('b', struct.pack('>Bd', (1 if key else 0) | flags, t) + data))
        except queue.Full:
            self._flush()
            self.need_key = True

    def _flush(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass


class LiveStream:
    def __init__(self, hub, key, dev_id, ch, quality):
        self.hub, self.key = hub, key
        self.dev_id, self.ch, self.quality = dev_id, ch, quality
        self.subs = set()
        self.lock = threading.Lock()
        self.config_msg = None
        self.audio_msg = None
        self.status = 'Connecting…'

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def add(self, sub):
        with self.lock:
            self.subs.add(sub)
            if self.config_msg:
                # Already streaming: the picture settings are all a new viewer
                # needs. Sending the 'Live' status too would print it over the video.
                sub.put_ctrl(self.config_msg)
                if self.audio_msg and sub.audio:
                    sub.put_ctrl(self.audio_msg)
            else:
                sub.put_ctrl({'type': 'status', 'text': self.status})

    def remove(self, sub):
        with self.lock:
            self.subs.discard(sub)

    def broadcast_ctrl(self, msg):
        with self.lock:
            for s in list(self.subs):
                s.put_ctrl(msg)

    def run(self):
        backoff = 2
        while True:
            if not self.subs and self.hub.drop(self.key, self):
                return
            try:
                d = get_device(self.dev_id)
                track, sent = None, 0
                for codec, nals, t in open_source(d, self.ch, self.quality, lambda: not self.subs):
                    if codec == 'audio':
                        fmt, frames = nals
                        msg = dict(fmt, type='audio')
                        with self.lock:
                            if msg != self.audio_msg:
                                self.audio_msg = msg
                                for s in self.subs:
                                    if s.audio:
                                        s.put_ctrl(msg)
                            for s in list(self.subs):
                                for fr in frames:
                                    s.put_audio(t, fr)
                        continue
                    if codec == 'jpeg':
                        if sent != -1:
                            sent = -1
                            self.config_msg = {'type': 'config', 'codec': 'jpeg'}
                            self.status = 'Live'
                            self.broadcast_ctrl(self.config_msg)
                            backoff = 2
                        with self.lock:
                            for s in list(self.subs):
                                s.put_frame(True, t, nals[0], flags=2)
                        continue
                    if track is None or track.codec != codec:
                        track = TrackState(codec)
                    res = track.process(nals)
                    if res is None:
                        continue
                    if track.version != sent:
                        sent = track.version
                        self.config_msg = dict(track.public_config(), type='config')
                        self.status = 'Live'
                        self.broadcast_ctrl(self.config_msg)
                        backoff = 2
                    sample, key = res
                    with self.lock:
                        for s in list(self.subs):
                            s.put_frame(key, t, sample)
            except Exception as e:  # noqa: BLE001
                raw = str(e) or e.__class__.__name__
                self.status = error_text(e)
                low = raw.lower()
                if 'locked' in low:
                    # retrying while locked keeps the lock going
                    self.status = 'NVR account locked after wrong passwords. Wait ~30 min (or reboot the NVR), then enter the correct password on the Devices tab'
                    backoff = 900
                elif 'password' in low:
                    # don't hammer the NVR: repeated bad logins lock the account
                    self.status += ' — fix it on the Devices tab'
                    backoff = 300
                self.broadcast_ctrl({'type': 'status', 'text': self.status, 'error': True})
            self.config_msg = None
            self.audio_msg = None
            for _ in range(int(backoff * 10)):
                time.sleep(0.1)
                if not self.subs:
                    break
            backoff = backoff if backoff >= 120 else min(backoff * 2, 30)


class Hub:
    def __init__(self):
        self.streams = {}
        self.lock = threading.Lock()

    def subscribe(self, dev_id, ch, quality, audio=False):
        try:  # cameras with a single URL: share one connection for HD and grid views
            d = get_device(dev_id)
            if d.get('type') != 'xm':
                c = (d.get('channels') or [])[ch]
                if not c.get('sub') or c.get('sub') == c.get('main'):
                    quality = 'sub'
        except (KeyError, IndexError):
            pass
        key = (dev_id, ch, quality)
        sub = Subscriber(audio)
        with self.lock:
            st = self.streams.get(key)
            new = st is None
            if new:
                st = self.streams[key] = LiveStream(self, key, dev_id, ch, quality)
            st.add(sub)
        if new:
            st.start()
        return st, sub

    def drop(self, key, st):
        """Remove a stream with no viewers. Returns False if someone joined meanwhile."""
        with self.lock:
            with st.lock:
                if st.subs:
                    return False
                if self.streams.get(key) is st:
                    del self.streams[key]
                return True


HUB = Hub()

# ---------------------------------------------------------------- recordings


def search_files(d, ch, begin, end):
    with xm_conn(d) as c:
        return c.search(ch, begin, end)


def iter_recording(d, f, stop):
    """Yield parsed frames (with absolute time) from one recording file."""
    c = xm_conn(d)
    try:
        c.connect()
        c.open_download(f)
        p = xm.XMFrameParser()
        for chunk in c.media_chunks(idle_timeout=20):
            if stop():
                return
            for fr in p.feed(chunk):
                yield fr, len(chunk)
                chunk = b''
            if chunk:
                yield None, len(chunk)
    finally:
        c.close()


class Playback:
    def __init__(self, ws, d, ch, start, speed):
        self.ws, self.d, self.ch = ws, d, ch
        self.target = start
        self.speed = speed
        self.paused = False
        self.gen = 0
        self.closed = False

    def command(self, msg):
        cmd = msg.get('cmd')
        if cmd == 'seek':
            self.target = float(msg['t'])
            self.gen += 1
        elif cmd == 'speed':
            self.speed = max(0.25, min(32.0, float(msg['speed'])))
        elif cmd == 'pause':
            self.paused = bool(msg.get('paused', True))

    def run(self):
        while not self.closed:
            gen = self.gen
            try:
                self._play(gen)
            except Exception as e:  # noqa: BLE001
                if self.closed:
                    return
                self.ws.send_json({'type': 'status', 'text': rtsp.net_error_text(e) or 'Playback error: %s' % e, 'error': True})
                traceback.print_exc()
                self._wait_seek(gen)
                continue
            if self.gen == gen:
                self.ws.send_json({'type': 'end'})
                self._wait_seek(gen)

    def _wait_seek(self, gen):
        while not self.closed and self.gen == gen:
            time.sleep(0.1)

    def _play(self, gen):
        stop = lambda: self.closed or self.gen != gen  # noqa: E731
        target = self.target
        self.ws.send_json({'type': 'status', 'text': 'Searching recordings…'})
        begin = local_dt(target) - dt.timedelta(hours=2)
        files = [f for f in search_files(self.d, self.ch, begin, local_dt(target) + dt.timedelta(days=1))
                 if f['end'].timestamp() > target]
        if not files:
            self.ws.send_json({'type': 'status', 'text': 'No recordings after this time', 'error': True})
            return
        track, sent = None, 0
        wall0 = media0 = None
        last_speed = self.speed
        for f in files:
            if stop():
                return
            started = False
            gop = []
            for fr, _n in iter_recording(self.d, f, stop):
                if fr is None or fr['time'] is None:
                    continue
                if track is None or track.codec != fr['codec']:
                    track = TrackState(fr['codec'])
                res = track.process(split_annexb(fr['data']))
                if res is None:
                    continue
                sample, key = res
                t = fr['time']
                if not started:
                    if key:
                        gop = []
                    gop.append((sample, key, t))
                    if t + 0.001 < target:
                        continue
                    started = True
                    batch = gop
                    gop = []
                else:
                    batch = [(sample, key, t)]
                for sample, key, t in batch:
                    if self.speed >= 8 and not key:
                        continue
                    while self.paused and not stop():
                        time.sleep(0.05)
                        wall0 = None
                    if stop():
                        return
                    if track.version != sent:
                        sent = track.version
                        self.ws.send_json(dict(track.public_config(), type='config'))
                    now = time.monotonic()
                    if wall0 is None or self.speed != last_speed:
                        wall0, media0, last_speed = now, t, self.speed
                    delay = (t - media0) / self.speed - (now - wall0)
                    if delay < -2 or delay > 10:
                        wall0, media0 = now, t
                        delay = 0
                    while delay > 0 and not stop():
                        time.sleep(min(delay, 0.05))
                        delay = (t - media0) / self.speed - (time.monotonic() - wall0)
                        if self.paused or self.speed != last_speed:
                            break
                    self.ws.send_frame(key, t, sample)
                    self.target = t
            target = f['end'].timestamp()


# ---------------------------------------------------------------- export jobs

JOBS = {}


def safe_name(s):
    return re.sub(r'[^\w\-. &()]+', '_', s).strip() or 'video'


class ExportJob:
    def __init__(self, d, ch, begin, end, fmt):
        self.id = uuid.uuid4().hex[:8]
        self.d, self.ch, self.begin, self.end, self.fmt = d, ch, begin, end, fmt
        self.state = 'queued'
        self.done_bytes = 0
        self.total_bytes = 0
        self.outputs = []
        self.error = None
        self.cancelled = False
        names = d.get('channels') or []
        chname = (names[ch].get('name') if ch < len(names) else None) or 'Channel %d' % (ch + 1)
        self.label = '%s - %s - %s' % (d.get('name', 'NVR'), chname, local_dt(begin).strftime('%Y-%m-%d %H.%M.%S'))
        JOBS[self.id] = self
        threading.Thread(target=self.run, daemon=True).start()

    def info(self):
        return {'id': self.id, 'label': self.label, 'state': self.state, 'error': self.error,
                'progress': (self.done_bytes / self.total_bytes) if self.total_bytes else 0,
                'outputs': self.outputs, 'begin': self.begin, 'end': self.end}

    def _new_path(self, part):
        os.makedirs(EXPORT_DIR, exist_ok=True)
        base = safe_name(self.label) + ('' if part == 1 else ' part%d' % part)
        return os.path.join(EXPORT_DIR, base)

    def run(self):
        try:
            self.state = 'searching'
            files = [f for f in search_files(self.d, self.ch, local_dt(self.begin) - dt.timedelta(hours=2),
                                             local_dt(self.end))
                     if f['end'].timestamp() > self.begin and f['begin'].timestamp() < self.end]
            if not files:
                raise RuntimeError('No recordings in that time range')
            self.total_bytes = sum(f['size'] for f in files) or 1
            self.state = 'downloading'
            track, ver, writer, part, raw = None, 0, None, 0, None
            started = False
            stop = lambda: self.cancelled  # noqa: E731
            for f in files:
                past_end = False
                for fr, n in iter_recording(self.d, f, stop):
                    self.done_bytes += n
                    if fr is None or fr['time'] is None:
                        continue
                    t = fr['time']
                    if t > self.end:
                        past_end = True
                        break
                    nals = split_annexb(fr['data'])
                    if track is None or track.codec != fr['codec']:
                        track = TrackState(fr['codec'])
                    if t < self.begin:
                        track.process(nals)
                        continue
                    if self.fmt == 'raw':
                        if not started and not fr['key']:
                            continue
                        started = True
                        if raw is None:
                            part += 1
                            path = self._new_path(part) + ('.h265' if fr['codec'] == 'h265' else '.h264')
                            raw = open(path + '.part', 'wb')
                        raw.write(b''.join(b'\x00\x00\x00\x01' + x for x in nals))
                        continue
                    res = track.process(nals)
                    if res is None:
                        continue
                    sample, key = res
                    if writer is None or track.version != ver:
                        if writer is not None and not key:
                            continue
                        if writer is not None:
                            out = writer.close()
                            if out:
                                self.outputs.append(out)
                        ver = track.version
                        part += 1
                        writer = MP4Writer(self._new_path(part) + '.mp4', track.config)
                    writer.add(sample, key, t)
                if self.cancelled:
                    raise RuntimeError('Cancelled')
                if past_end:
                    break
            if writer is not None:
                out = writer.close()
                if out:
                    self.outputs.append(out)
            if raw is not None:
                raw.close()
                os.replace(raw.name, raw.name[:-5])
                self.outputs.append(raw.name[:-5])
            if not self.outputs:
                raise RuntimeError('No video frames found in range')
            self.done_bytes = self.total_bytes
            self.state = 'done'
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.state = 'cancelled' if self.cancelled else 'error'
            self.error = error_text(e)


# ---------------------------------------------------------------- websocket

WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


class WS:
    def __init__(self, handler):
        self.h = handler
        self.sock = handler.connection
        self.lock = threading.Lock()
        self.closed = threading.Event()

    def send(self, opcode, data):
        n = len(data)
        if n < 126:
            hdr = struct.pack('>BB', 0x80 | opcode, n)
        elif n < 65536:
            hdr = struct.pack('>BBH', 0x80 | opcode, 126, n)
        else:
            hdr = struct.pack('>BBQ', 0x80 | opcode, 127, n)
        with self.lock:
            try:
                self.sock.sendall(hdr + data)
            except OSError:
                self.closed.set()

    def send_json(self, obj):
        self.send(1, json.dumps(obj).encode())

    def send_frame(self, key, t, sample):
        self.send(2, struct.pack('>Bd', 1 if key else 0, t) + sample)

    def recv(self):
        r = self.h.rfile
        try:
            b = r.read(2)
            if len(b) < 2:
                return None
            op, ln = b[0] & 0x0F, b[1] & 0x7F
            if ln == 126:
                ln = struct.unpack('>H', r.read(2))[0]
            elif ln == 127:
                ln = struct.unpack('>Q', r.read(8))[0]
            mask = r.read(4) if b[1] & 0x80 else b'\x00' * 4
            data = bytearray(r.read(ln))
            for i in range(len(data)):
                data[i] ^= mask[i & 3]
        except (OSError, struct.error):
            return None
        if op == 8:
            return None
        if op == 9:
            self.send(10, bytes(data))
            return self.recv()
        return op, bytes(data)

    def reader(self, on_msg=None):
        def loop():
            while True:
                m = self.recv()
                if m is None:
                    self.closed.set()
                    return
                if on_msg and m[0] == 1:
                    try:
                        on_msg(json.loads(m[1]))
                    except Exception:  # noqa: BLE001
                        pass
        threading.Thread(target=loop, daemon=True).start()


# ---------------------------------------------------------------- HTTP

ALLOWED_HOSTS = {'127.0.0.1:%d' % PORT, 'localhost:%d' % PORT}
# Extra Host values to accept (comma separated host:port), e.g. the NAS's
# address. '*' accepts any Host (no DNS-rebinding protection; LAN use only).
ALLOWED_HOSTS.update(h.strip() for h in os.environ.get('LOCALNVR_ALLOWED_HOSTS', '').split(',') if h.strip())
ANY_HOST = '*' in ALLOWED_HOSTS


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'LocalNVR'

    def log_message(self, *a):
        pass

    # -- helpers
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _err(self, msg, code=400):
        self._json({'error': msg}, code)

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n) or b'{}')

    def _host_ok(self):
        if not ANY_HOST and self.headers.get('Host') not in ALLOWED_HOSTS:
            self.send_error(403)
            return False
        return True

    def _csrf_ok(self):
        if self.headers.get('X-LocalNVR') != '1':
            self._err('Forbidden', 403)
            return False
        return True

    # -- routing
    def do_GET(self):
        if not self._host_ok():
            return
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path.startswith('/ws/'):
                return self._ws(u.path, q)
            if u.path == '/api/devices':
                return self._json([public_device(d) for d in load_config().get('devices', [])])
            if u.path == '/api/search':
                d = get_device(q['dev'])
                day = dt.datetime.strptime(q['date'], '%Y-%m-%d')
                files = search_files(d, int(q['ch']), day, day + dt.timedelta(hours=23, minutes=59, seconds=59))
                return self._json([{'name': f['name'], 'begin': f['begin'].timestamp(), 'end': f['end'].timestamp(),
                                    'event': f['event'], 'size': f['size']} for f in files])
            if u.path == '/api/jobs':
                return self._json([j.info() for j in sorted(JOBS.values(), key=lambda j: j.id)])
            if u.path == '/api/discover':
                return self._json(onvif.discover())
            if u.path in ('/exports', '/exports/'):
                return self._export_index()
            if u.path.startswith('/exports/'):
                return self._export_file(unquote(u.path[len('/exports/'):]))
            return self._static(u.path)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._err(error_text(e), 500)

    def do_POST(self):
        if not self._host_ok() or not self._csrf_ok():
            return
        path = urlsplit(self.path).path
        try:
            body = self._body()
            if path == '/api/devices':
                return self._save_device(body)
            m = re.fullmatch(r'/api/devices/([\w-]+)/probe', path)
            if m:
                return self._probe(m.group(1))
            if path == '/api/export':
                d = get_device(body['dev'])
                if d.get('type') != 'xm':
                    return self._err('Recordings are only available from XMEye NVRs')
                jobs = []
                for r in body['ranges']:
                    jobs.append(ExportJob(d, int(body['ch']), float(r[0]), float(r[1]),
                                          'raw' if body.get('format') == 'raw' else 'mp4').id)
                return self._json({'jobs': jobs})
            m = re.fullmatch(r'/api/jobs/(\w+)/cancel', path)
            if m:
                JOBS[m.group(1)].cancelled = True
                return self._json({'ok': True})
            if path == '/api/jobs/clear':
                for k in [k for k, j in JOBS.items() if j.state in ('done', 'error', 'cancelled')]:
                    del JOBS[k]
                return self._json({'ok': True})
            return self._err('Not found', 404)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._err(error_text(e), 500)

    def do_DELETE(self):
        if not self._host_ok() or not self._csrf_ok():
            return
        m = re.fullmatch(r'/api/devices/([\w-]+)', urlsplit(self.path).path)
        if not m:
            return self._err('Not found', 404)
        with cfg_lock:
            c = load_config()
            c['devices'] = [d for d in c.get('devices', []) if d['id'] != m.group(1)]
            save_config(c)
        return self._json({'ok': True})

    # -- devices
    def _save_device(self, body):
        with cfg_lock:
            c = load_config()
            devs = c.setdefault('devices', [])
            existing = next((d for d in devs if d['id'] == body.get('id')), None)
            d = existing if existing is not None else {'id': uuid.uuid4().hex[:8]}
            for k in ('name', 'group', 'type', 'host', 'port', 'user', 'live', 'rtsp_port', 'channels'):
                if k in body:
                    d[k] = body[k]
            if body.get('password'):
                d['password'] = body['password']
            elif body.get('clear_password'):
                d['password'] = ''
            d.setdefault('password', '')
            if existing is None:
                devs.append(d)
            save_config(c)
        return self._json(public_device(d))

    def _probe(self, dev_id):
        d = get_device(dev_id)
        t = d.get('type')
        if t == 'xm':
            with xm_conn(d) as c:
                n, si = c.channel_count()
                titles = c.channel_titles()
            old = d.get('channels') or []
            chans = []
            for i in range(n):
                name = (titles[i] if i < len(titles) and titles[i] else None) or \
                       (old[i].get('name') if i < len(old) else None) or 'Channel %d' % (i + 1)
                chans.append({'name': name})
            msg = '%d channels found (%s)' % (n, si.get('HardWare', 'XMEye device'))
        elif t == 'onvif':
            chans = onvif.stream_channels(d['host'], d.get('port') or 80, d.get('user') or '', d.get('password') or '')
            msg = '%d streams found' % len(chans)
        else:
            chans = d.get('channels') or []
            if not chans:
                return self._err('Add at least one RTSP URL first')
            ok, errs = 0, []
            for c in chans:
                try:
                    if c['main'].lower().startswith(('http://', 'https://')):
                        g = mjpeg_source(c['main'], d.get('user'), d.get('password'), lambda: False)
                        next(g)
                        g.close()
                    else:
                        cli = rtsp.RTSPClient(c['main'], d.get('user'), d.get('password'))
                        try:
                            cli.open()
                        finally:
                            cli.close()
                    ok += 1
                except Exception as e:  # noqa: BLE001
                    errs.append('%s: %s' % (c.get('name'), error_text(e)))
            msg = '%d of %d cameras connected' % (ok, len(chans)) + ('. ' + '; '.join(errs) if errs else '')
            if not ok:
                return self._err(msg)
        with cfg_lock:
            c = load_config()
            for dd in c['devices']:
                if dd['id'] == dev_id:
                    dd['channels'] = chans
            save_config(c)
        return self._json({'ok': True, 'message': msg, 'channels': chans})

    # -- websockets
    def _ws(self, path, q):
        origin = self.headers.get('Origin', '')
        if origin and not ANY_HOST and urlsplit(origin).netloc not in ALLOWED_HOSTS:
            self.send_error(403)
            return
        key = self.headers.get('Sec-WebSocket-Key')
        if not key:
            self.send_error(400)
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.send_response(101)
        self.send_header('Upgrade', 'websocket')
        self.send_header('Connection', 'Upgrade')
        self.send_header('Sec-WebSocket-Accept', accept)
        self.end_headers()
        self.close_connection = True
        ws = WS(self)
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if path == '/ws/live':
            self._ws_live(ws, q)
        elif path == '/ws/play':
            self._ws_play(ws, q)

    def _ws_live(self, ws, q):
        st, sub = HUB.subscribe(q['dev'], int(q['ch']), 'main' if q.get('q') == 'main' else 'sub',
                                audio=q.get('audio') == '1')
        ws.reader()
        try:
            while not ws.closed.is_set():
                try:
                    kind, data = sub.q.get(timeout=1)
                except queue.Empty:
                    continue
                ws.send(1 if kind == 't' else 2, data.encode() if kind == 't' else data)
        finally:
            st.remove(sub)

    def _ws_play(self, ws, q):
        try:
            d = get_device(q['dev'])
        except KeyError:
            ws.send_json({'type': 'status', 'text': 'Unknown device', 'error': True})
            return
        pb = Playback(ws, d, int(q['ch']), float(q['t']), float(q.get('speed') or 1))
        ws.reader(pb.command)
        th = threading.Thread(target=pb.run, daemon=True)
        th.start()
        ws.closed.wait()
        pb.closed = True

    # -- exports (download from the browser; there is no Finder in a container)
    def _export_index(self):
        os.makedirs(EXPORT_DIR, exist_ok=True)
        files = sorted((e for e in os.scandir(EXPORT_DIR) if e.is_file()), key=lambda e: e.stat().st_mtime, reverse=True)
        rows = ''.join('<tr><td><a href="/exports/%s" download>%s</a></td><td>%.1f MB</td><td>%s</td></tr>' % (
            quote(e.name), html.escape(e.name), e.stat().st_size / 1e6,
            dt.datetime.fromtimestamp(e.stat().st_mtime).strftime('%Y-%m-%d %H:%M')) for e in files)
        page = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>LocalNVR exports</title><link rel="stylesheet" href="/style.css">'
                '<body style="padding:16px"><h2>Exports</h2><table class="exports">'
                '<tr><th align=left>File</th><th align=left>Size</th><th align=left>Saved</th></tr>%s</table>%s</body>'
                % (rows, '' if files else '<p>No exports yet.</p>')).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(page)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(page)

    def _export_file(self, name):
        full = os.path.realpath(os.path.join(EXPORT_DIR, name))
        if os.path.dirname(full) != os.path.realpath(EXPORT_DIR) or not os.path.isfile(full):
            return self._err('Not found', 404)
        size = os.path.getsize(full)
        self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(full)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(size))
        self.send_header('Content-Disposition', "attachment; filename*=UTF-8''%s" % quote(os.path.basename(full)))
        self.end_headers()
        with open(full, 'rb') as f:
            shutil.copyfileobj(f, self.wfile, 1 << 20)

    # -- static
    def _static(self, path):
        if path in ('', '/'):
            path = '/index.html'
        full = os.path.realpath(os.path.join(STATIC, path.lstrip('/')))
        if not full.startswith(os.path.realpath(STATIC)) or not os.path.isfile(full):
            return self._err('Not found', 404)
        with open(full, 'rb') as f:
            data = f.read()
        self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(full)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(data)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    tls_ctx = None

    def finish_request(self, request, client_address):
        # With TLS on, the same port also answers plain http:// with a redirect
        # to https://, so a typed or bookmarked http address still works. This
        # runs in the per-connection thread, so a slow client can't block accept.
        if self.tls_ctx is not None:
            request.settimeout(10)
            first = request.recv(1, socket.MSG_PEEK)
            if not first:
                return
            if first != b'\x16':  # not a TLS handshake
                return self._redirect_to_https(request)
            request = self.tls_ctx.wrap_socket(request, server_side=True)
            request.settimeout(None)
        self.RequestHandlerClass(request, client_address, self)

    def _redirect_to_https(self, request):
        head = b''
        while b'\r\n\r\n' not in head and len(head) < 8192:
            chunk = request.recv(1024)
            if not chunk:
                break
            head += chunk
        m = re.search(rb'^[Hh]ost:[ \t]*([^\r\n]+)', head, re.M)
        lines = head.split(b'\r\n', 1)[0].split(b' ')
        host = (m.group(1).decode('latin-1').strip() if m else '127.0.0.1:%d' % PORT)
        target = lines[1].decode('latin-1') if len(lines) > 1 and lines[1].startswith(b'/') else '/'
        if not re.fullmatch(r'[\w.:\[\]-]+', host):
            host = '127.0.0.1:%d' % PORT
        loc = 'https://%s%s' % (host, target)
        request.sendall(('HTTP/1.1 301 Moved Permanently\r\nLocation: %s\r\nContent-Length: 0\r\n'
                         'Connection: close\r\n\r\n' % loc).encode('latin-1'))

    def handle_error(self, request, client_address):
        # Browsers drop TLS handshakes for an untrusted self-signed certificate
        # and abort media streams; these aren't worth a traceback.
        if isinstance(sys.exc_info()[1], (ssl.SSLError, ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def ensure_cert():
    """Create a self-signed certificate (10 years) on first start if none exists."""
    if os.path.exists(TLS_CERT) and os.path.exists(TLS_KEY):
        return
    os.makedirs(os.path.dirname(TLS_CERT), exist_ok=True)
    os.makedirs(os.path.dirname(TLS_KEY), exist_ok=True)
    names = ['localhost', socket.gethostname()] + [h.strip() for h in os.environ.get('LOCALNVR_TLS_NAMES', '').split(',') if h.strip()]
    san = ','.join(sorted({('IP:' if re.fullmatch(r'[\d.]+|[0-9a-fA-F:]+:[0-9a-fA-F:]*', n) else 'DNS:') + n
                           for n in names} | {'IP:127.0.0.1'}))
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-sha256', '-days', '3650',
                    '-subj', '/CN=LocalNVR', '-addext', 'subjectAltName=' + san,
                    '-keyout', TLS_KEY, '-out', TLS_CERT], check=True, capture_output=True)
    os.chmod(TLS_KEY, 0o600)
    print('Created self-signed certificate %s' % TLS_CERT, flush=True)


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(CONFIG):
        save_config({'devices': []})
    srv = Server((BIND, PORT), Handler)
    scheme = 'http'
    if TLS:
        ensure_cert()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        srv.tls_ctx = ctx
        scheme = 'https'
    print('LocalNVR %s listening on %s://%s:%d' % (VERSION, scheme, BIND, PORT), flush=True)
    print('Devices: %s  Exports: %s' % (CONFIG, EXPORT_DIR), flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
