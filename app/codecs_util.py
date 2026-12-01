"""H.264 / H.265 helpers: NAL splitting, parameter-set tracking, decoder
configuration for the browser (WebCodecs), and a small MP4 writer."""
import base64
import os
import struct


def split_annexb(data):
    """Split an Annex-B byte stream into NAL units (without start codes)."""
    nals = []
    n = len(data)
    i = data.find(b'\x00\x00\x01')
    if i < 0:
        return [bytes(data)] if data else []
    starts = []
    while i >= 0:
        starts.append(i + 3)
        i = data.find(b'\x00\x00\x01', i + 3)
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        # trim the leading zero of a 4-byte start code / trailing zeros
        while e > s and data[e - 1] == 0:
            e -= 1
        if e > s:
            nals.append(bytes(data[s:e]))
    return nals


def unescape(nal):
    out = bytearray()
    zeros = 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


class BitReader:
    def __init__(self, data, pos_bytes=0):
        self.d = data
        self.p = pos_bytes * 8

    def u(self, n):
        v = 0
        for _ in range(n):
            byte = self.d[self.p >> 3] if (self.p >> 3) < len(self.d) else 0
            v = (v << 1) | ((byte >> (7 - (self.p & 7))) & 1)
            self.p += 1
        return v

    def ue(self):
        z = 0
        while self.u(1) == 0 and z < 32:
            z += 1
        return (1 << z) - 1 + self.u(z)

    def se(self):
        v = self.ue()
        return (v + 1) // 2 if v & 1 else -(v // 2)


def h264_nal_type(n):
    return n[0] & 0x1F


def h265_nal_type(n):
    return (n[0] >> 1) & 0x3F


def h264_sps_size(sps):
    r = BitReader(unescape(sps), 1)
    profile = r.u(8); r.u(8); r.u(8); r.ue()
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = r.ue()
        if chroma == 3:
            r.u(1)
        r.ue(); r.ue(); r.u(1)
        if r.u(1):
            for i in range(8 if chroma != 3 else 12):
                if r.u(1):
                    last, nxt = 8, 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + r.se() + 256) % 256
                        last = nxt or last
    r.ue()
    poc = r.ue()
    if poc == 0:
        r.ue()
    elif poc == 1:
        r.u(1); r.se(); r.se()
        for _ in range(r.ue()):
            r.se()
    r.ue(); r.u(1)
    w = r.ue() + 1
    h = r.ue() + 1
    fmo = r.u(1)
    if not fmo:
        r.u(1)
    r.u(1)
    cl = cr = ct = cb = 0
    if r.u(1):
        cl, cr, ct, cb = r.ue(), r.ue(), r.ue(), r.ue()
    width = w * 16 - 2 * (cl + cr)
    height = (2 - fmo) * h * 16 - 2 * (2 - fmo) * (ct + cb)
    return width, height


def h265_sps_info(sps):
    d = unescape(sps)
    ptl = d[3:15]
    max_sub = (d[2] >> 1) & 7
    r = BitReader(d, 15)
    sub_prof, sub_lvl = [], []
    for _ in range(max_sub):
        sub_prof.append(r.u(1)); sub_lvl.append(r.u(1))
    if max_sub > 0:
        for _ in range(max_sub, 8):
            r.u(2)
    for i in range(max_sub):
        if sub_prof[i]:
            r.u(88)
        if sub_lvl[i]:
            r.u(8)
    r.ue()
    chroma = r.ue()
    if chroma == 3:
        r.u(1)
    w = r.ue(); h = r.ue()
    if r.u(1):
        sx = 1 if chroma == 3 else 2
        sy = 2 if chroma == 1 else 1
        l, rr, t, b = r.ue(), r.ue(), r.ue(), r.ue()
        w -= sx * (l + rr); h -= sy * (t + b)
    bd_l = r.ue(); bd_c = r.ue()
    return {'ptl': ptl, 'width': w, 'height': h, 'chroma': chroma,
            'bitdepth_luma': bd_l, 'bitdepth_chroma': bd_c, 'max_sub': max_sub}


def avcc_record(sps, pps):
    out = bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE0 | 1]) + struct.pack('>H', len(sps)) + sps
    out += bytes([1]) + struct.pack('>H', len(pps)) + pps
    return out


def hvcc_record(vps, sps, pps, info):
    ptl = info['ptl']
    out = bytes([1]) + ptl
    out += struct.pack('>H', 0xF000) + bytes([0xFC, 0xFC | (info['chroma'] & 3),
                                              0xF8 | (info['bitdepth_luma'] & 7),
                                              0xF8 | (info['bitdepth_chroma'] & 7)])
    out += struct.pack('>H', 0)
    out += bytes([((info['max_sub'] + 1) << 3) | 0x04 | 3])
    arrays = [(32, vps), (33, sps), (34, pps)]
    out += bytes([len(arrays)])
    for t, nal in arrays:
        out += bytes([0x80 | t]) + struct.pack('>H', 1) + struct.pack('>H', len(nal)) + nal
    return out


def h265_codec_string(ptl):
    space = ptl[0] >> 6
    tier = (ptl[0] >> 5) & 1
    prof = ptl[0] & 0x1F
    compat = int.from_bytes(ptl[1:5], 'big')
    rev = int('{:032b}'.format(compat)[::-1], 2)
    cons = list(ptl[5:11])
    while cons and cons[-1] == 0:
        cons.pop()
    s = 'hvc1.%s%d.%X.%s%d' % (('', 'A', 'B', 'C')[space], prof, rev, 'H' if tier else 'L', ptl[11])
    s += ''.join('.%X' % c for c in cons)
    return s


class TrackState:
    """Tracks parameter sets for one video stream and converts access units
    into length-prefixed samples plus a decoder config."""

    def __init__(self, codec=None):
        self.codec = codec
        self.vps = self.sps = self.pps = None
        self.config = None
        self.version = 0

    def add_param_sets(self, nals):
        for n in nals:
            self._param(n)
        self._maybe_config()

    def _param(self, n):
        if not n:
            return False
        if self.codec == 'h264':
            t = h264_nal_type(n)
            if t == 7:
                self.sps = n; return True
            if t == 8:
                self.pps = n; return True
        else:
            t = h265_nal_type(n)
            if t == 32:
                self.vps = n; return True
            if t == 33:
                self.sps = n; return True
            if t == 34:
                self.pps = n; return True
        return False

    def _maybe_config(self):
        try:
            if self.codec == 'h264' and self.sps and self.pps:
                key = (self.sps, self.pps)
                if self.config and self.config['_key'] == key:
                    return
                w, h = h264_sps_size(self.sps)
                desc = avcc_record(self.sps, self.pps)
                self.config = {'_key': key, 'codec': 'avc1.%02X%02X%02X' % (self.sps[1], self.sps[2], self.sps[3]),
                               'fourcc': b'avc1', 'boxtype': b'avcC', 'width': w, 'height': h, 'description': desc}
                self.version += 1
            elif self.codec == 'h265' and self.vps and self.sps and self.pps:
                key = (self.vps, self.sps, self.pps)
                if self.config and self.config['_key'] == key:
                    return
                info = h265_sps_info(self.sps)
                desc = hvcc_record(self.vps, self.sps, self.pps, info)
                self.config = {'_key': key, 'codec': h265_codec_string(info['ptl']),
                               'fourcc': b'hvc1', 'boxtype': b'hvcC', 'width': info['width'],
                               'height': info['height'], 'description': desc}
                self.version += 1
        except Exception:  # malformed SPS: wait for the next one
            pass

    def process(self, nals):
        """Return (sample_bytes, is_key) or None if not decodable yet."""
        key = False
        parts = []
        for n in nals:
            if not n or self._param(n):
                continue
            if self.codec == 'h264':
                t = h264_nal_type(n)
                if t == 9:
                    continue
                if t == 5:
                    key = True
            else:
                t = h265_nal_type(n)
                if t == 35:
                    continue
                if 16 <= t <= 21:
                    key = True
            parts.append(struct.pack('>I', len(n)) + n)
        self._maybe_config()
        if not parts or not self.config:
            return None
        return b''.join(parts), key

    def public_config(self):
        c = self.config
        return {'codec': c['codec'], 'width': c['width'], 'height': c['height'],
                'description': base64.b64encode(c['description']).decode()}


# ---------------- MP4 writer ----------------

def _box(t, *parts):
    payload = b''.join(parts)
    return struct.pack('>I', 8 + len(payload)) + t + payload


def _full(t, ver, flags, *parts):
    return _box(t, struct.pack('>I', (ver << 24) | flags), *parts)


_MATRIX = struct.pack('>9I', 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


class MP4Writer:
    TIMESCALE = 90000

    def __init__(self, path, config):
        self.path = path
        self.cfg = config
        self.f = open(path + '.part', 'wb')
        self.f.write(_box(b'ftyp', b'isom', struct.pack('>I', 512), b'isomiso2mp41'))
        self.mdat_pos = self.f.tell()
        self.f.write(struct.pack('>I', 1) + b'mdat' + struct.pack('>Q', 0))
        self.sizes, self.offsets, self.times, self.keys = [], [], [], []

    def add(self, sample, key, t):
        if not self.sizes and not key:
            return
        self.offsets.append(self.f.tell())
        self.f.write(sample)
        self.sizes.append(len(sample))
        self.times.append(t)
        if key:
            self.keys.append(len(self.sizes))

    @property
    def count(self):
        return len(self.sizes)

    def close(self):
        end = self.f.tell()
        self.f.seek(self.mdat_pos + 8)
        self.f.write(struct.pack('>Q', end - self.mdat_pos))
        self.f.seek(end)
        if not self.sizes:
            self.f.close()
            os.remove(self.path + '.part')
            return None
        ts = self.TIMESCALE
        deltas = []
        for i in range(len(self.times)):
            if i + 1 < len(self.times):
                d = int(round((self.times[i + 1] - self.times[i]) * ts))
                if d <= 0 or d > ts * 5:
                    d = deltas[-1] if deltas else ts // 25
            else:
                d = deltas[-1] if deltas else ts // 25
            deltas.append(d)
        duration = sum(deltas)
        stts_entries = []
        for d in deltas:
            if stts_entries and stts_entries[-1][1] == d:
                stts_entries[-1][0] += 1
            else:
                stts_entries.append([1, d])
        c = self.cfg
        w, h = c['width'], c['height']
        sample_entry = _box(c['fourcc'], b'\x00' * 6, struct.pack('>HHH', 1, 0, 0), b'\x00' * 12,
                            struct.pack('>HHIIIH', w, h, 0x480000, 0x480000, 0, 1),
                            b'\x00' * 32, struct.pack('>Hh', 0x18, -1),
                            _box(c['boxtype'], c['description']))
        stbl = _box(b'stbl',
                    _full(b'stsd', 0, 0, struct.pack('>I', 1), sample_entry),
                    _full(b'stts', 0, 0, struct.pack('>I', len(stts_entries)),
                          b''.join(struct.pack('>II', n, d) for n, d in stts_entries)),
                    _full(b'stss', 0, 0, struct.pack('>I', len(self.keys)),
                          b''.join(struct.pack('>I', k) for k in self.keys)),
                    _full(b'stsc', 0, 0, struct.pack('>IIII', 1, 1, 1, 1)),
                    _full(b'stsz', 0, 0, struct.pack('>II', 0, len(self.sizes)),
                          b''.join(struct.pack('>I', s) for s in self.sizes)),
                    _full(b'co64', 0, 0, struct.pack('>I', len(self.offsets)),
                          b''.join(struct.pack('>Q', o) for o in self.offsets)))
        minf = _box(b'minf', _full(b'vmhd', 0, 1, b'\x00' * 8),
                    _box(b'dinf', _full(b'dref', 0, 0, struct.pack('>I', 1), _full(b'url ', 0, 1))),
                    stbl)
        mdia = _box(b'mdia',
                    _full(b'mdhd', 0, 0, struct.pack('>IIIIHH', 0, 0, ts, duration, 0x55C4, 0)),
                    _full(b'hdlr', 0, 0, b'\x00' * 4, b'vide', b'\x00' * 12, b'Video\x00'),
                    minf)
        tkhd = _full(b'tkhd', 0, 3, struct.pack('>IIIII', 0, 0, 1, 0, duration), b'\x00' * 8,
                     struct.pack('>hhhH', 0, 0, 0, 0), _MATRIX, struct.pack('>II', w << 16, h << 16))
        mvhd = _full(b'mvhd', 0, 0, struct.pack('>IIIIIH', 0, 0, ts, duration, 0x10000, 0x100),
                     b'\x00' * 10, _MATRIX, b'\x00' * 24, struct.pack('>I', 2))
        self.f.write(_box(b'moov', mvhd, _box(b'trak', tkhd, mdia)))
        self.f.close()
        os.replace(self.path + '.part', self.path)
        return self.path
