// Decodes H.264/H.265 from the LocalNVR server with the browser's hardware
// decoder (WebCodecs) and draws frames onto a canvas.
'use strict';

function b64ToBytes(s) {
  const bin = atob(s); const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

// ------------------------------------------------------------------ sound
// One AudioContext for the page. Browsers only let it start from a click or
// key press, so call unlockAudio() from the event that opens a view with sound.
let audioCtx = null;
function unlockAudio() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  if (!audioCtx) audioCtx = new AC({ latencyHint: 'interactive' });
  if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
  return audioCtx;
}

// G.711 to linear PCM, as 256-entry lookup tables.
const MULAW = new Float32Array(256), ALAW = new Float32Array(256);
for (let i = 0; i < 256; i++) {
  let u = ~i & 0xff; let t = (((u & 0x0f) << 3) + 0x84) << ((u & 0x70) >> 4);
  MULAW[i] = ((u & 0x80) ? (0x84 - t) : (t - 0x84)) / 32768;
  let a = i ^ 0x55; let seg = (a & 0x70) >> 4; let v = (a & 0x0f) << 4;
  v = seg === 0 ? v + 8 : (seg === 1 ? v + 0x108 : (v + 0x108) << (seg - 1));
  ALAW[i] = ((a & 0x80) ? v : -v) / 32768;
}

class AudioOut {
  // fmt: { codec: 'pcmu' | 'pcma' | 'l16' | 'aac', rate, channels, config }
  constructor(fmt, muted) {
    this.fmt = fmt; this.ctx = audioCtx; this.next = 0; this.closed = false;
    this.ok = !!this.ctx;
    if (!this.ok) return;
    this.gain = this.ctx.createGain(); this.gain.connect(this.ctx.destination);
    this.setMuted(muted);
    if (fmt.codec === 'aac') {
      if (typeof AudioDecoder === 'undefined') { this.ok = false; return; }
      const cfg = fmt.config.match(/../g).map((h) => parseInt(h, 16));
      this.dec = new AudioDecoder({
        output: (d) => { this._fromAudioData(d); },
        error: () => { this.ok = false; },
      });
      try {
        this.dec.configure({ codec: 'mp4a.40.2', sampleRate: fmt.rate, numberOfChannels: fmt.channels, description: new Uint8Array(cfg) });
      } catch (e) { this.ok = false; }
      this.ts = 0;
    }
  }

  setMuted(m) {
    this.muted = m;
    if (this.gain) this.gain.gain.setTargetAtTime(m ? 0 : 1, this.ctx.currentTime, 0.015);
  }

  push(bytes) {
    if (!this.ok || this.closed) return;
    const f = this.fmt;
    if (f.codec === 'aac') {
      if (this.dec.state !== 'configured' || this.dec.decodeQueueSize > 20) return;
      try { this.dec.decode(new EncodedAudioChunk({ type: 'key', timestamp: this.ts, data: bytes })); } catch (e) { return; }
      this.ts += Math.round(1024 / f.rate * 1e6);
      return;
    }
    const ch = f.channels || 1;
    let planes;
    if (f.codec === 'l16') {
      const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      const n = Math.floor(bytes.byteLength / 2 / ch);
      planes = Array.from({ length: ch }, () => new Float32Array(n));
      for (let i = 0; i < n; i++) for (let c = 0; c < ch; c++) planes[c][i] = dv.getInt16((i * ch + c) * 2) / 32768;
    } else {
      const table = f.codec === 'pcma' ? ALAW : MULAW;
      const n = Math.floor(bytes.length / ch);
      planes = Array.from({ length: ch }, () => new Float32Array(n));
      for (let i = 0; i < n; i++) for (let c = 0; c < ch; c++) planes[c][i] = table[bytes[i * ch + c]];
    }
    this._play(planes, f.rate);
  }

  _fromAudioData(d) {
    if (this.closed) { d.close(); return; }
    const planes = [];
    for (let c = 0; c < d.numberOfChannels; c++) {
      const p = new Float32Array(d.numberOfFrames);
      d.copyTo(p, { planeIndex: c, format: 'f32-planar' });
      planes.push(p);
    }
    const rate = d.sampleRate; d.close();
    this._play(planes, rate);
  }

  _play(planes, rate) {
    if (!planes.length || !planes[0].length) return;
    const ctx = this.ctx;
    const buf = ctx.createBuffer(planes.length, planes[0].length, rate);
    planes.forEach((p, c) => buf.copyToChannel(p, c));
    const now = ctx.currentTime;
    // Keep about 150 ms queued: enough to ride out network jitter. If we fall
    // behind (or drift too far ahead), start again from now.
    if (this.next < now + 0.02 || this.next > now + 0.6) this.next = now + 0.15;
    const src = ctx.createBufferSource(); src.buffer = buf; src.connect(this.gain);
    src.start(this.next);
    this.next += buf.duration;
  }

  close() {
    this.closed = true;
    if (this.dec) { try { this.dec.close(); } catch (e) {} }
    if (this.gain) { try { this.gain.disconnect(); } catch (e) {} }
  }
}

class Player {
  constructor(canvas, { onStatus, onTime, onEnd, onAudio } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.onStatus = onStatus || (() => {});
    this.onTime = onTime || (() => {});
    this.onEnd = onEnd || (() => {});
    this.onAudio = onAudio || (() => {}); // called with the format when the camera sends sound
    this.audio = null; this.muted = false;
    this.ws = null; this.decoder = null; this.ready = false; this.waitKey = true;
    this.url = null; this.closed = false; this.retry = null; this.reconnect = true;
    this.lastTime = null;
  }

  connect(url, { reconnect = true } = {}) {
    this.close();
    this.closed = false; this.url = url; this.reconnect = reconnect;
    this._open();
  }

  _open() {
    if (this.closed) return;
    this.onStatus('Connecting…');
    const ws = new WebSocket(new URL(this.url, location.href).href.replace(/^http/, 'ws'));
    ws.binaryType = 'arraybuffer';
    ws.onmessage = (e) => {
      if (typeof e.data === 'string') this._ctrl(JSON.parse(e.data));
      else this._frame(e.data);
    };
    ws.onclose = () => {
      if (this.ws !== ws || this.closed) return;
      this.ready = false;
      if (this.reconnect) {
        this.onStatus('Reconnecting…', true);
        this.retry = setTimeout(() => this._open(), 3000);
      }
    };
    this.ws = ws;
  }

  send(obj) { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(obj)); }

  close() {
    this.closed = true;
    clearTimeout(this.retry);
    if (this.ws) { try { this.ws.close(); } catch (e) {} this.ws = null; }
    if (this.decoder) { try { this.decoder.close(); } catch (e) {} this.decoder = null; }
    if (this.audio) { this.audio.close(); this.audio = null; }
    this.ready = false;
  }

  setMuted(m) { this.muted = m; if (this.audio) this.audio.setMuted(m); }

  async _ctrl(m) {
    if (m.type === 'config') await this._configure(m);
    else if (m.type === 'audio') {
      if (this.audio) this.audio.close();
      this.audio = new AudioOut(m, this.muted);
      this.onAudio(this.audio.ok ? m : null);
    }
    else if (m.type === 'status') this.onStatus(m.text, !!m.error);
    else if (m.type === 'end') { this.onStatus('End of recordings'); this.onEnd(); }
  }

  async _configure(m) {
    this.ready = false;
    if (m.codec === 'jpeg') {
      if (this.decoder) { try { this.decoder.close(); } catch (e) {} this.decoder = null; }
      this.jpeg = true; this.ready = true; this.onStatus('');
      return;
    }
    this.jpeg = false;
    if (typeof VideoDecoder === 'undefined') {
      this.onStatus('This browser cannot decode video (use Chrome or Safari)', true); return;
    }
    const config = {
      codec: m.codec, codedWidth: m.width, codedHeight: m.height,
      description: b64ToBytes(m.description), optimizeForLatency: true,
    };
    try {
      const sup = await VideoDecoder.isConfigSupported(config);
      if (!sup.supported) {
        this.onStatus(`${m.codec.startsWith('hvc') ? 'H.265' : 'H.264'} ${m.width}×${m.height} not supported by this browser`, true);
        return;
      }
    } catch (e) { /* some browsers throw for unknown strings; try anyway */ }
    if (this.decoder) { try { this.decoder.close(); } catch (e) {} }
    this.config = config;
    this.decoder = new VideoDecoder({
      output: (f) => this._draw(f),
      error: (e) => { this.onStatus('Decoder error, recovering…', true); this._reset(); },
    });
    this.decoder.configure(config);
    this.waitKey = true; this.ready = true;
    this.onStatus('');
  }

  _reset() {
    try {
      if (this.decoder && this.decoder.state !== 'closed') { this.decoder.reset(); this.decoder.configure(this.config); }
      else if (this.config) {
        this.decoder = new VideoDecoder({ output: (f) => this._draw(f), error: () => this._reset() });
        this.decoder.configure(this.config);
      }
    } catch (e) {}
    this.waitKey = true;
  }

  _frame(buf) {
    if (new Uint8Array(buf, 0, 1)[0] & 4) { if (this.audio) this.audio.push(new Uint8Array(buf, 9)); return; }
    if (this.jpeg && this.ready) { this._jpeg(buf); return; }
    if (!this.ready || !this.decoder || this.decoder.state !== 'configured') return;
    const dv = new DataView(buf);
    const key = (dv.getUint8(0) & 1) === 1;
    const t = dv.getFloat64(1);
    if (this.waitKey && !key) return;
    if (this.decoder.decodeQueueSize > 25) { this.waitKey = true; return; }
    this.waitKey = false;
    try {
      this.decoder.decode(new EncodedVideoChunk({
        type: key ? 'key' : 'delta', timestamp: Math.round(t * 1e6), data: new Uint8Array(buf, 9),
      }));
    } catch (e) { this._reset(); }
  }

  _jpeg(buf) {
    if (this.jpegBusy) return; // still drawing the previous picture: skip this one
    this.jpegBusy = true;
    const t = new DataView(buf).getFloat64(1);
    createImageBitmap(new Blob([new Uint8Array(buf, 9)], { type: 'image/jpeg' }))
      .then((bmp) => {
        if (this.canvas.width !== bmp.width || this.canvas.height !== bmp.height) { this.canvas.width = bmp.width; this.canvas.height = bmp.height; }
        this.ctx.drawImage(bmp, 0, 0); bmp.close();
        this.lastTime = t; this.onTime(t);
      })
      .catch(() => {})
      .finally(() => { this.jpegBusy = false; });
  }

  _draw(frame) {
    const w = frame.displayWidth, h = frame.displayHeight;
    if (this.canvas.width !== w || this.canvas.height !== h) { this.canvas.width = w; this.canvas.height = h; }
    this.ctx.drawImage(frame, 0, 0, w, h);
    const t = frame.timestamp / 1e6;
    frame.close();
    this.lastTime = t;
    this.onTime(t);
  }

  snapshot(name) {
    this.canvas.toBlob((b) => {
      if (!b) return;
      const a = document.createElement('a');
      a.href = URL.createObjectURL(b); a.download = name + '.png'; a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    }, 'image/png');
  }
}
