// Decodes H.264/H.265 from the LocalNVR server with the browser's hardware
// decoder (WebCodecs) and draws frames onto a canvas.
'use strict';

function b64ToBytes(s) {
  const bin = atob(s); const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

class Player {
  constructor(canvas, { onStatus, onTime, onEnd } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.onStatus = onStatus || (() => {});
    this.onTime = onTime || (() => {});
    this.onEnd = onEnd || (() => {});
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
    this.ready = false;
  }

  async _ctrl(m) {
    if (m.type === 'config') await this._configure(m);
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
