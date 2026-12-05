"""Minimal RTSP client (RTP over TCP, Basic/Digest auth) producing H.264 / H.265
access units. Pure Python, no external tools."""
import base64
import errno
import hashlib
import os
import re
import socket
import struct
import threading
import time
from urllib.parse import urlsplit, unquote


class RTSPError(Exception):
    pass


_OFFLINE = {getattr(errno, n) for n in ('EHOSTDOWN', 'EHOSTUNREACH', 'ENETUNREACH', 'ENETDOWN') if hasattr(errno, n)}


def net_error_text(e):
    """Plain-language text for a network error, for the person watching, not
    for a log. Returns None for errors that aren't about reaching a camera."""
    reason = getattr(e, 'reason', None)  # urllib.error.URLError wraps the real error
    if isinstance(reason, BaseException):
        e = reason
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "Camera didn't answer in time. Check it's switched on and on the same network"
    if isinstance(e, ConnectionRefusedError):
        return 'Camera refused the connection. Check the IP address and port on the Devices tab'
    if isinstance(e, socket.gaierror):
        return 'Camera address not found. Check the address on the Devices tab'
    if isinstance(e, OSError) and e.errno in _OFFLINE:
        return 'Camera is offline or unreachable. Check its power and network connection'
    return None


class RTSPClient:
    def __init__(self, url, user=None, password=None, timeout=8):
        u = urlsplit(url)
        if u.scheme.lower() not in ('rtsp', 'rtsps'):
            raise RTSPError('Not an rtsp:// URL')
        self.user = unquote(u.username) if u.username else (user or '')
        self.password = unquote(u.password) if u.password else (password or '')
        self.host = u.hostname
        self.port = u.port or 554
        netloc = self.host + (':%d' % u.port if u.port else '')
        self.url = 'rtsp://%s%s' % (netloc, u.path or '/') + ('?' + u.query if u.query else '')
        self.timeout = timeout
        self.cseq = 0
        self.session = None
        self.auth = None
        self.sock = self.f = None
        self.send_lock = threading.Lock()
        self.codec = None
        self.sprops = []
        self.audio = None          # {'codec', 'rate', 'channels', 'config'} if the camera sends audio
        self.audio_control = None
        self.keepalive_every = 25
        self._stop = threading.Event()

    # ---------- RTSP messaging ----------
    def _auth_header(self, method, uri):
        if not self.auth:
            return ''
        if self.auth['scheme'] == 'basic':
            tok = base64.b64encode(('%s:%s' % (self.user, self.password)).encode()).decode()
            return 'Authorization: Basic %s\r\n' % tok
        a = self.auth
        ha1 = hashlib.md5(('%s:%s:%s' % (self.user, a['realm'], self.password)).encode()).hexdigest()
        ha2 = hashlib.md5(('%s:%s' % (method, uri)).encode()).hexdigest()
        resp = hashlib.md5(('%s:%s:%s' % (ha1, a['nonce'], ha2)).encode()).hexdigest()
        return ('Authorization: Digest username="%s", realm="%s", nonce="%s", uri="%s", response="%s"\r\n'
                % (self.user, a['realm'], a['nonce'], uri, resp))

    def _send(self, method, uri, extra=''):
        self.cseq += 1
        msg = '%s %s RTSP/1.0\r\nCSeq: %d\r\nUser-Agent: LocalNVR\r\n' % (method, uri, self.cseq)
        if self.session:
            msg += 'Session: %s\r\n' % self.session
        msg += self._auth_header(method, uri) + extra + '\r\n'
        with self.send_lock:
            self.sock.sendall(msg.encode())

    def _read_response(self, first=None):
        line = first if first is not None else self.f.readline()
        if not line:
            raise RTSPError('Camera closed the connection')
        status = line.decode(errors='replace').strip()
        headers = {}
        while True:
            h = self.f.readline()
            if not h or h in (b'\r\n', b'\n'):
                break
            k, _, v = h.decode(errors='replace').partition(':')
            headers[k.strip().lower()] = v.strip()
        body = b''
        cl = int(headers.get('content-length', 0) or 0)
        if cl:
            body = self.f.read(cl)
        try:
            code = int(status.split()[1])
        except (IndexError, ValueError):
            code = 0
        return code, headers, body

    def _skip_interleaved_until_response(self):
        while True:
            c = self.f.read(1)
            if not c:
                raise RTSPError('Camera closed the connection')
            if c == b'$':
                hdr = self.f.read(3)
                self.f.read(struct.unpack('>H', hdr[1:3])[0])
            elif c == b'R':
                return self._read_response(b'R' + self.f.readline())

    def request(self, method, uri, extra=''):
        for attempt in range(2):
            self._send(method, uri, extra)
            code, headers, body = self._skip_interleaved_until_response()
            if code == 401 and attempt == 0:
                self._parse_auth(headers.get('www-authenticate', ''))
                continue
            return code, headers, body
        return code, headers, body

    def _parse_auth(self, h):
        if not self.user and not self.password:
            raise RTSPError('Camera needs a username and password')
        if 'digest' in h.lower():
            realm = re.search(r'realm="([^"]*)"', h)
            nonce = re.search(r'nonce="([^"]*)"', h)
            self.auth = {'scheme': 'digest', 'realm': realm.group(1) if realm else '',
                         'nonce': nonce.group(1) if nonce else ''}
        else:
            self.auth = {'scheme': 'basic'}

    # ---------- session setup ----------
    def open(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), self.timeout)
        except OSError as e:
            raise RTSPError(net_error_text(e) or 'Camera not reachable (%s)' % (e.strerror or e))
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.f = self.sock.makefile('rb', buffering=256 * 1024)
        code, h, body = self.request('DESCRIBE', self.url, 'Accept: application/sdp\r\n')
        if code == 401:
            raise RTSPError('Wrong username or password')
        if code != 200:
            raise RTSPError('Camera refused stream (DESCRIBE %s)' % code)
        base = h.get('content-base') or h.get('content-location') or self.url
        sdp = body.decode(errors='replace')
        control = self._parse_sdp(sdp)
        self._parse_audio(sdp)

        def track_url(control):
            if control.startswith('rtsp://'):
                return control
            if control in ('', '*'):
                return base
            return base.rstrip('/') + '/' + control
        track = track_url(control)
        code, h, _ = self.request('SETUP', track, 'Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n')
        if code != 200:
            raise RTSPError('Camera refused stream (SETUP %s)' % code)
        sess = h.get('session', '')
        self.session = sess.split(';')[0].strip()
        m = re.search(r'timeout=(\d+)', sess)
        if m:
            self.keepalive_every = max(5, int(m.group(1)) // 2)
        if self.audio:
            # Sound is optional: if the camera won't send it, carry on with video only.
            try:
                code, _h, _ = self.request('SETUP', track_url(self.audio_control),
                                           'Transport: RTP/AVP/TCP;unicast;interleaved=2-3\r\n')
            except RTSPError:
                code = 0
            if code != 200:
                self.audio = None
        code, h, _ = self.request('PLAY', base, 'Range: npt=0.000-\r\n')
        if code != 200:
            raise RTSPError('Camera refused stream (PLAY %s)' % code)
        self.sock.settimeout(15)
        threading.Thread(target=self._keepalive, args=(base,), daemon=True).start()

    def _keepalive(self, base):
        while not self._stop.wait(self.keepalive_every):
            try:
                self._send('GET_PARAMETER', base)
            except OSError:
                return

    def _parse_sdp(self, sdp):
        video = None
        for block in re.split(r'(?m)^m=', sdp)[1:]:
            if block.startswith('video'):
                video = block
                break
        if video is None:
            raise RTSPError('No video track offered')
        rm = re.search(r'a=rtpmap:\d+\s+([A-Za-z0-9]+)/', video)
        enc = rm.group(1).upper() if rm else 'H264'
        if enc in ('H265', 'HEVC'):
            self.codec = 'h265'
        elif enc == 'H264':
            self.codec = 'h264'
        else:
            raise RTSPError('Unsupported video codec %s' % enc)
        fm = re.search(r'a=fmtp:\d+\s+(.*)', video)
        if fm:
            params = dict(p.strip().split('=', 1) for p in fm.group(1).split(';') if '=' in p)
            for k in ('sprop-vps', 'sprop-sps', 'sprop-pps'):
                if k in params:
                    self.sprops.append(_b64(params[k]))
            if 'sprop-parameter-sets' in params:
                self.sprops += [_b64(x) for x in params['sprop-parameter-sets'].split(',')]
        cm = re.search(r'a=control:\s*(\S+)', video)
        return cm.group(1) if cm else ''

    def _parse_audio(self, sdp):
        """Find an audio track we can play: G.711 (PCMU/PCMA), L16 or AAC."""
        for block in re.split(r'(?m)^m=', sdp)[1:]:
            if not block.startswith('audio'):
                continue
            pts = block.split('\n', 1)[0].split()[3:]
            if not pts:
                continue
            pt = pts[0]
            rm = re.search(r'a=rtpmap:%s\s+([A-Za-z0-9\-_.]+)/(\d+)(?:/(\d+))?' % re.escape(pt), block)
            if rm:
                enc, rate, chans = rm.group(1).upper(), int(rm.group(2)), int(rm.group(3) or 1)
            elif pt in ('0', '8'):  # static payload types need no rtpmap
                enc, rate, chans = ('PCMU' if pt == '0' else 'PCMA'), 8000, 1
            else:
                continue
            info = {'rate': rate, 'channels': chans}
            if enc in ('PCMU', 'PCMA', 'L16'):
                info['codec'] = enc.lower()
            elif enc == 'MPEG4-GENERIC':
                fm = re.search(r'a=fmtp:%s\s+(.*)' % re.escape(pt), block)
                params = {}
                if fm:
                    params = {k.strip().lower(): v.strip() for k, _, v in
                              (p.partition('=') for p in fm.group(1).split(';')) if k.strip()}
                if params.get('mode', '').lower() != 'aac-hbr' or not params.get('config'):
                    continue
                info.update(codec='aac', config=params['config'].lower(),
                            sizelength=int(params.get('sizelength', 13)),
                            indexlength=int(params.get('indexlength', 3)))
            else:
                continue
            cm = re.search(r'a=control:\s*(\S+)', block)
            if not cm:  # can't set up a second track without its own control URL
                return
            self.audio = info
            self.audio_control = cm.group(1)
            return

    def _audio_frames(self, payload):
        """RTP audio payload -> list of frames for the browser."""
        a = self.audio
        if a['codec'] != 'aac':
            return [payload]
        # RFC 3640 AAC-hbr: 16-bit AU-headers-length (in bits), AU headers, then the AUs.
        if len(payload) < 2:
            return []
        hbits = struct.unpack('>H', payload[:2])[0]
        hbytes = (hbits + 7) // 8
        per = a['sizelength'] + a['indexlength']
        if not per:
            return []
        bits = int.from_bytes(payload[2:2 + hbytes], 'big') if hbytes else 0
        sizes = []
        for i in range(hbits // per):
            h = (bits >> (hbytes * 8 - (i + 1) * per)) & ((1 << per) - 1)
            sizes.append(h >> a['indexlength'])
        out, off = [], 2 + hbytes
        for n in sizes:
            if n <= 0 or off + n > len(payload):
                break
            out.append(payload[off:off + n])
            off += n
        return out

    def close(self):
        self._stop.set()
        try:
            if self.sock and self.session:
                self._send('TEARDOWN', self.url)
        except OSError:
            pass
        try:
            self.sock.close()
        except Exception:
            pass

    # ---------- media ----------
    def access_units(self):
        """Yield (list_of_nals, rtp_time_seconds) for video, and
        (None, list_of_audio_frames) for audio when the camera sends it."""
        cur_ts = None
        nals = []
        fu = None
        last_seq = None
        f = self.f
        while not self._stop.is_set():
            c = f.read(1)
            if not c:
                raise RTSPError('Stream ended')
            if c != b'$':
                if c == b'R':
                    self._read_response(b'R' + f.readline())
                continue
            hdr = f.read(3)
            if len(hdr) < 3:
                raise RTSPError('Stream ended')
            ch, ln = hdr[0], struct.unpack('>H', hdr[1:3])[0]
            pkt = f.read(ln)
            if ch == 2 and self.audio and len(pkt) >= 12:
                b0 = pkt[0]
                off = 12 + 4 * (b0 & 0x0F)
                if b0 & 0x10 and len(pkt) >= off + 4:
                    off += 4 + 4 * struct.unpack('>H', pkt[off + 2:off + 4])[0]
                end = len(pkt) - (pkt[-1] if b0 & 0x20 else 0)
                frames = self._audio_frames(pkt[off:end]) if end > off else []
                if frames:
                    yield None, frames
                continue
            if ch != 0 or len(pkt) < 12:
                continue
            b0, b1, seq, ts = struct.unpack('>BBHI', pkt[:8])
            marker = b1 & 0x80
            off = 12 + 4 * (b0 & 0x0F)
            if b0 & 0x10:
                if len(pkt) < off + 4:
                    continue
                off += 4 + 4 * struct.unpack('>H', pkt[off + 2:off + 4])[0]
            end = len(pkt)
            if b0 & 0x20:
                end -= pkt[-1]
            payload = pkt[off:end]
            if last_seq is not None and seq != (last_seq + 1) & 0xFFFF:
                fu = None  # lost a packet: drop partial fragment
            last_seq = seq
            if cur_ts is not None and ts != cur_ts and nals:
                yield nals, cur_ts / 90000.0
                nals = []
            cur_ts = ts
            if not payload:
                continue
            if self.codec == 'h264':
                t = payload[0] & 0x1F
                if 1 <= t <= 23:
                    nals.append(payload)
                elif t == 24:
                    i = 1
                    while i + 2 <= len(payload):
                        n = struct.unpack('>H', payload[i:i + 2])[0]
                        nals.append(payload[i + 2:i + 2 + n]); i += 2 + n
                elif t == 28 and len(payload) > 2:
                    h = payload[1]
                    if h & 0x80:
                        fu = bytearray([(payload[0] & 0xE0) | (h & 0x1F)]) + payload[2:]
                    elif fu is not None:
                        fu += payload[2:]
                    if h & 0x40 and fu is not None:
                        nals.append(bytes(fu)); fu = None
            else:
                t = (payload[0] >> 1) & 0x3F
                if t == 48:
                    i = 2
                    while i + 2 <= len(payload):
                        n = struct.unpack('>H', payload[i:i + 2])[0]
                        nals.append(payload[i + 2:i + 2 + n]); i += 2 + n
                elif t == 49 and len(payload) > 3:
                    h = payload[2]
                    if h & 0x80:
                        fu = bytearray([(payload[0] & 0x81) | ((h & 0x3F) << 1), payload[1]]) + payload[3:]
                    elif fu is not None:
                        fu += payload[3:]
                    if h & 0x40 and fu is not None:
                        nals.append(bytes(fu)); fu = None
                else:
                    nals.append(payload)
            if marker and nals:
                yield nals, ts / 90000.0
                nals = []
                cur_ts = None


def _b64(s):
    s = s.strip()
    return base64.b64decode(s + '=' * (-len(s) % 4))
