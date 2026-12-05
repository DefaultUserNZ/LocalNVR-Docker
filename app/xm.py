"""Client for the Xiongmai "DVR-IP" (NetSurveillance / Sofia) protocol used by
XMEye NVRs and DVRs on TCP port 34567. Talks to the NVR directly on the LAN;
no cloud involved.

Supports: login, system info, channel titles, live monitor, recording search,
and recording download (which is also used for playback).
"""
import datetime as dt
import hashlib
import json
import socket
import struct
import threading
import time

HDR = struct.Struct('<BBxxIIBBHI')  # head, version, session, seq, total, cur, msgid, length

MSG_LOGIN = 1000
MSG_KEEPALIVE = 1006
MSG_SYSINFO = 1020
MSG_CHANNEL_TITLE = 1048
MSG_MONITOR_START = 1410
MSG_MONITOR_CLAIM = 1413
MSG_MONITOR_DATA = 1412
MSG_PLAYBACK = 1420
MSG_PLAYBACK_CLAIM = 1424
MSG_PLAYBACK_DATA = 1426
MSG_FILE_QUERY = 1440

MEDIA_MSGS = (MSG_MONITOR_DATA, MSG_PLAYBACK_DATA)

RET_TEXT = {
    100: 'OK', 101: 'Unknown error', 102: 'Unsupported', 103: 'Illegal request',
    104: 'User already logged in', 105: 'User not logged in',
    106: 'Wrong username or password', 107: 'No permission', 108: 'Timeout',
    109: 'Search failed', 203: 'Wrong password', 204: 'Wrong password',
    205: 'User does not exist', 206: 'Account locked (too many attempts)',
    207: 'User blacklisted', 208: 'User already in use', 515: 'OK (upgrade)',
}

TIME_FMT = '%Y-%m-%d %H:%M:%S'


class XMError(Exception):
    pass


def sofia_hash(password):
    h = hashlib.md5(password.encode('utf-8')).digest()
    out = []
    for i in range(8):
        n = (h[2 * i] + h[2 * i + 1]) % 62
        out.append(chr(n + 48 if n < 10 else n + 55 if n < 36 else n + 61))
    return ''.join(out)


def _decode_json(payload):
    text = payload.rstrip(b'\x00\x0a\r ').decode('utf-8', errors='replace')
    if not text:
        return {}
    return json.loads(text)


class DVRIP:
    def __init__(self, host, port=34567, user='admin', password='', timeout=8):
        self.host, self.port = host, int(port or 34567)
        self.user, self.password = user or 'admin', password or ''
        self.timeout = timeout
        self.sock = None
        self.session = 0
        self.seq = 0
        self.alive_interval = 20
        self.send_lock = threading.Lock()
        self._ka_stop = threading.Event()
        self.info = {}

    # ---------- transport ----------
    def connect(self):
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        r = self.request(MSG_LOGIN, {
            'EncryptType': 'MD5', 'LoginType': 'DVRIP-Web',
            'PassWord': sofia_hash(self.password), 'UserName': self.user,
        })
        ret = r.get('Ret')
        if ret not in (100, 515):
            self.close()
            raise XMError('Login failed: %s' % RET_TEXT.get(ret, 'code %s' % ret))
        self.session = int(str(r.get('SessionID', '0')), 16)
        self.alive_interval = int(r.get('AliveInterval') or 20)
        self.info = r
        return r

    def close(self):
        self._ka_stop.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *a):
        self.close()

    def send(self, msgid, data):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8') + b'\x0a\x00'
        with self.send_lock:
            pkt = HDR.pack(255, 0, self.session, self.seq, 0, 0, msgid, len(body)) + body
            self.seq += 1
            self.sock.sendall(pkt)

    def _recvn(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise XMError('Connection closed by device')
            buf += chunk
        return bytes(buf)

    def recv_packet(self):
        head, _ver, _sess, _seq, _tot, _cur, msgid, ln = HDR.unpack(self._recvn(20))
        if head != 255:
            raise XMError('Bad packet header from device')
        return msgid, (self._recvn(ln) if ln else b'')

    def request(self, msgid, data):
        self.send(msgid, data)
        while True:
            mid, payload = self.recv_packet()
            if mid in MEDIA_MSGS:
                continue
            try:
                return _decode_json(payload)
            except ValueError:
                continue

    def sid(self):
        return '0x%08X' % self.session

    def start_keepalive(self):
        self._ka_stop.clear()

        def loop():
            while not self._ka_stop.wait(max(5, self.alive_interval)):
                try:
                    self.send(MSG_KEEPALIVE, {'Name': 'KeepAlive', 'SessionID': self.sid()})
                except OSError:
                    return
        threading.Thread(target=loop, daemon=True).start()

    # ---------- info ----------
    def system_info(self):
        r = self.request(MSG_SYSINFO, {'Name': 'SystemInfo', 'SessionID': self.sid()})
        return r.get('SystemInfo', {})

    def channel_titles(self):
        try:
            r = self.request(MSG_CHANNEL_TITLE, {'Name': 'ChannelTitle', 'SessionID': self.sid()})
            t = r.get('ChannelTitle')
            return t if isinstance(t, list) else []
        except (XMError, OSError, ValueError):
            return []

    def channel_count(self):
        si = self.system_info()
        n = int(si.get('VideoInChannel') or 0) + int(si.get('DigChannel') or 0)
        if not n:
            n = int(self.info.get('ChannelNum') or 0)
        return n, si

    # ---------- recordings ----------
    def search(self, channel, begin, end, kind='h264', event='*'):
        """Return all recording files on `channel` between datetimes begin..end."""
        results, seen = [], set()
        cur = begin
        for _ in range(200):  # device pages 64 entries at a time
            r = self.request(MSG_FILE_QUERY, {
                'Name': 'OPFileQuery', 'SessionID': self.sid(),
                'OPFileQuery': {
                    'BeginTime': cur.strftime(TIME_FMT), 'EndTime': end.strftime(TIME_FMT),
                    'Channel': int(channel), 'DriverTypeMask': '0x0000FFFF',
                    'Event': event, 'StreamType': '0x00000000', 'Type': kind,
                },
            })
            if r.get('Ret') != 100:
                break
            page = r.get('OPFileQuery') or []
            new = [f for f in page if f.get('FileName') not in seen]
            for f in new:
                seen.add(f.get('FileName'))
                results.append(parse_file_entry(f))
            if len(page) < 64 or not new:
                break
            last = max(parse_time(f['EndTime']) for f in new)
            if last <= cur:
                break
            cur = last
        results.sort(key=lambda f: f['begin'])
        return results

    def open_monitor(self, channel, stream='Main'):
        params = {'Channel': int(channel), 'CombinMode': 'NONE',
                  'StreamType': stream, 'TransMode': 'TCP'}
        r = self.request(MSG_MONITOR_CLAIM, {
            'Name': 'OPMonitor', 'SessionID': self.sid(),
            'OPMonitor': {'Action': 'Claim', 'Parameter': params}})
        if r.get('Ret') != 100:
            raise XMError('Live view refused: %s' % RET_TEXT.get(r.get('Ret'), r.get('Ret')))
        self.send(MSG_MONITOR_START, {
            'Name': 'OPMonitor', 'SessionID': self.sid(),
            'OPMonitor': {'Action': 'Start', 'Parameter': params}})
        self.start_keepalive()

    def open_download(self, file_entry):
        def body(action, speed):
            return {
                'Name': 'OPPlayBack', 'SessionID': self.sid(),
                'OPPlayBack': {
                    'Action': action,
                    'Parameter': {
                        'PlayMode': 'ByName', 'FileName': file_entry['name'],
                        'StreamType': 0, 'Value': 0, 'TransMode': 'TCP',
                        'IntelligentPlayBackEvent': '', 'IntelligentPlayBackSpeed': speed,
                    },
                    'StartTime': file_entry['begin_s'], 'EndTime': file_entry['end_s'],
                },
            }
        r = self.request(MSG_PLAYBACK_CLAIM, body('Claim', 2031619))
        if r.get('Ret') != 100:
            raise XMError('Recording access refused: %s' % RET_TEXT.get(r.get('Ret'), r.get('Ret')))
        self.send(MSG_PLAYBACK, body('DownloadStart', 0))
        self.start_keepalive()

    def media_chunks(self, idle_timeout=15):
        """Yield raw media bytes until the device signals the end."""
        self.sock.settimeout(idle_timeout)
        while True:
            try:
                msgid, payload = self.recv_packet()
            except socket.timeout:
                return
            if msgid in MEDIA_MSGS:
                if not payload:
                    return
                yield payload
            else:
                try:
                    j = _decode_json(payload)
                except ValueError:
                    continue
                txt = json.dumps(j)
                if 'End' in txt and ('Download' in txt or 'Play' in txt):
                    return
                if msgid in (MSG_PLAYBACK + 1, MSG_PLAYBACK_CLAIM + 1) and j.get('Ret') not in (None, 100):
                    return


def parse_time(s):
    return dt.datetime.strptime(s, TIME_FMT)


def parse_file_entry(f):
    name = f.get('FileName', '')
    event = 'R'
    if '[' in name:
        tag = name[name.find('[') + 1:name.find(']')]
        event = tag[:1] or 'R'
    try:
        size_kb = int(str(f.get('FileLength', '0')), 16) if str(f.get('FileLength', '')).startswith('0x') \
            else int(f.get('FileLength') or 0)
    except ValueError:
        size_kb = 0
    return {
        'name': name, 'begin_s': f['BeginTime'], 'end_s': f['EndTime'],
        'begin': parse_time(f['BeginTime']), 'end': parse_time(f['EndTime']),
        'size': size_kb * 1024, 'event': event,
    }


# ---------- media stream parsing ----------

def _xm_datetime(v):
    try:
        return dt.datetime(((v >> 26) & 0x3F) + 2000, (v >> 22) & 0xF, (v >> 17) & 0x1F,
                           (v >> 12) & 0x1F, (v >> 6) & 0x3F, v & 0x3F)
    except ValueError:
        return None


CODEC_BY_ID = {2: 'h264', 3: 'h265'}


def codec_from_header(media, payload):
    """Codec of an I-frame. Newer firmware sets flag bits in the high nibble
    (e.g. 0x12 / 0x13), so use the low nibble, then fall back to sniffing the
    first NAL unit (H.265 VPS/SPS = 0x40/0x42, H.264 SPS = 0x67/0x27)."""
    c = CODEC_BY_ID.get(media) or CODEC_BY_ID.get(media & 0x0F)
    if c:
        return c
    i = payload.find(b'\x00\x00\x01', 0, 64)
    if i >= 0 and i + 3 < len(payload):
        b = payload[i + 3]
        if (b >> 1) & 0x3F in (32, 33, 34):
            return 'h265'
        if b & 0x1F in (7, 8, 5):
            return 'h264'
    return None


AUDIO_BY_ID = {0x0A: 'pcmu', 0x0E: 'pcma'}
AUDIO_RATES = {2: 8000}


class XMFrameParser:
    """Turns the device's framed media byte stream into video frames.

    Each frame starts with 00 00 01 Fx:
      FC = video I-frame (16 byte header), FD = video P-frame (8),
      FA = audio (8), F9 = info (8), FE = jpeg (16).

    With audio=True, audio frames are returned too, as dicts with 'audio': True.
    """

    def __init__(self, audio=False):
        self.audio = audio
        self.buf = bytearray()
        self.codec = None
        self.fps = 25
        self.width = self.height = 0
        self.last_key_time = None
        self.frames_since_key = 0

    def feed(self, data):
        self.buf += data
        out = []
        b = self.buf
        pos = 0
        while True:
            if len(b) - pos < 8:
                break
            if not (b[pos] == 0 and b[pos + 1] == 0 and b[pos + 2] == 1 and b[pos + 3] in (0xFC, 0xFD, 0xFA, 0xF9, 0xFE)):
                nxt = self._resync(b, pos + 1)
                if nxt < 0:
                    pos = max(pos, len(b) - 3)
                    break
                pos = nxt
                continue
            kind = b[pos + 3]
            if kind in (0xFC, 0xFE):
                if len(b) - pos < 16:
                    break
                media, fps, w, h, dtv, ln = struct.unpack_from('<BBBBII', b, pos + 4)
                hl = 16
            elif kind == 0xFD:
                (ln,) = struct.unpack_from('<I', b, pos + 4)
                hl = 8
            else:
                _m, _n, ln = struct.unpack_from('<BBH', b, pos + 4)
                hl = 8
            if ln > 8 * 1024 * 1024:
                pos += 4
                continue
            if len(b) - pos < hl + ln:
                break
            payload = bytes(b[pos + hl:pos + hl + ln])
            pos += hl + ln
            if kind == 0xFC:
                self.codec = codec_from_header(media, payload) or self.codec
                if fps:
                    self.fps = fps
                self.width, self.height = w * 8, h * 8
                self.last_key_time = _xm_datetime(dtv) or self.last_key_time
                self.frames_since_key = 0
                out.append(self._frame(payload, True))
            elif kind == 0xFD:
                self.frames_since_key += 1
                out.append(self._frame(payload, False))
            elif kind == 0xFA and self.audio:
                out.append(self._audio(_m, _n, payload))
        del b[:pos]
        return [f for f in out if f is not None]

    @staticmethod
    def _resync(b, start):
        i = start
        while True:
            i = b.find(b'\x00\x00\x01', i)
            if i < 0 or i + 3 >= len(b):
                return -1
            if b[i + 3] in (0xFC, 0xFD, 0xFA, 0xF9, 0xFE):
                return i
            i += 1

    @staticmethod
    def _audio(media, rate, payload):
        """G.711 audio, 8 kHz mono. 0x0A (10) is mu-law (checked against a real
        NVR); 0x0E (14) is A-law. Other formats are skipped."""
        codec = AUDIO_BY_ID.get(media)
        if codec is None or not payload:
            return None
        return {'audio': True, 'codec': codec, 'rate': AUDIO_RATES.get(rate, 8000), 'channels': 1, 'data': payload}

    def _frame(self, payload, key):
        if self.codec is None:
            return None
        t = None
        if self.last_key_time is not None:
            t = self.last_key_time.timestamp() + self.frames_since_key / float(self.fps or 25)
        return {'codec': self.codec, 'data': payload, 'key': key, 'time': t}
