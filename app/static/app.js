'use strict';
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined) e.append(k);
  return e;
};

async function api(path, { method = 'GET', body } = {}) {
  const r = await fetch(path, {
    method, headers: { 'Content-Type': 'application/json', 'X-LocalNVR': '1' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

let toastTimer;
function toast(msg) {
  const t = $('#toast'); t.textContent = msg; t.classList.remove('hidden');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add('hidden'), 3500);
}
const pad = (n) => String(n).padStart(2, '0');
const fmtTime = (t) => { const d = new Date(t * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
const fmtDate = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const fmtDur = (s) => { s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return h ? `${h}h ${pad(m)}m` : `${m}m ${pad(s % 60)}s`; };
const fmtSize = (b) => b > 1e9 ? (b / 1e9).toFixed(2) + ' GB' : (b / 1e6).toFixed(1) + ' MB';
const EVENT_NAMES = { R: 'Continuous', M: 'Motion', A: 'Alarm', H: 'Manual' };
const evColor = (e) => getComputedStyle(document.documentElement).getPropertyValue('--ev-' + (EVENT_NAMES[e] ? e : 'R')).trim();

if (typeof VideoDecoder === 'undefined') {
  const b = $('#banner'); b.textContent = 'This browser has no hardware video decoder (WebCodecs). Use Chrome or Safari.'; b.classList.remove('hidden');
}

// ------------------------------------------------------------------ devices
let DEVICES = [];
const devById = (id) => DEVICES.find((d) => d.id === id);
const chanName = (d, ch) => (d && d.channels && d.channels[ch] && d.channels[ch].name) || `Channel ${ch + 1}`;

async function loadDevices() {
  DEVICES = await api('/api/devices');
  renderTree(); renderPbDevices(); renderDevList();
}

// ------------------------------------------------------------------ navigation
$$('nav button').forEach((b) => b.addEventListener('click', () => showView(b.dataset.view)));
function showView(v) {
  $$('nav button').forEach((b) => b.classList.toggle('active', b.dataset.view === v));
  $$('.view').forEach((s) => s.classList.toggle('active', s.id === 'view-' + v));
  if (v === 'live') renderLive(); else stopLive();
  if (v !== 'playback') stopPlayback();
  if (v === 'playback') { pollJobs(); requestAnimationFrame(drawTimeline); }
}

// ================================================================== LIVE
const LIVE_KEY = 'localnvr.live.v1';
let live = { layout: 9, page: 0, slots: [], tour: 0 };
try { Object.assign(live, JSON.parse(localStorage.getItem(LIVE_KEY)) || {}); } catch (e) {}
const saveLive = () => { try { localStorage.setItem(LIVE_KEY, JSON.stringify(live)); } catch (e) {} };
let liveTiles = []; let selectedCell = 0; let tourTimer = null; let fullView = null;

function layoutDef(n) {
  const sq = { 1: 1, 4: 2, 9: 3, 16: 4, 25: 5, 36: 6 };
  if (sq[n]) {
    const s = sq[n]; const cells = [];
    for (let r = 0; r < s; r++) for (let c = 0; c < s; c++) cells.push([c, r, 1, 1]);
    return { size: s, cells };
  }
  if (n === 6) return { size: 3, cells: [[0, 0, 2, 2], [2, 0, 1, 1], [2, 1, 1, 1], [0, 2, 1, 1], [1, 2, 1, 1], [2, 2, 1, 1]] };
  if (n === 8) return { size: 4, cells: [[0, 0, 3, 3], [3, 0, 1, 1], [3, 1, 1, 1], [3, 2, 1, 1], [0, 3, 1, 1], [1, 3, 1, 1], [2, 3, 1, 1], [3, 3, 1, 1]] };
  if (n === 13) {
    const cells = [[1, 1, 2, 2]];
    for (let r = 0; r < 4; r++) for (let c = 0; c < 4; c++) if (!((r === 1 || r === 2) && (c === 1 || c === 2))) cells.push([c, r, 1, 1]);
    return { size: 4, cells };
  }
  return layoutDef(9);
}
const perPage = () => layoutDef(+live.layout).cells.length;
function usedPages() {
  let last = -1; live.slots.forEach((s, i) => { if (s) last = i; });
  return Math.max(1, Math.ceil((last + 1) / perPage()));
}
function validSlot(s) { return s && devById(s.dev) ? s : null; }

function renderTree() {
  const tree = $('#live-tree'); tree.innerHTML = '';
  if (!DEVICES.length) { tree.append(el('p', { class: 'hint' }, 'No devices yet. Add your NVR on the Devices tab.')); return; }
  const groups = {};
  DEVICES.forEach((d) => (groups[d.group || 'Ungrouped'] ||= []).push(d));
  const onPage = new Set(liveTiles.filter((t) => t.slot).map((t) => t.slot.dev + ':' + t.slot.ch));
  for (const [g, devs] of Object.entries(groups)) {
    tree.append(el('div', { class: 'group' }, g));
    for (const d of devs) {
      tree.append(el('div', { class: 'dev' }, d.name,
        el('button', { class: 'small add-all', title: 'Place all channels starting at the selected tile', onclick: () => fillFrom(d) }, 'All →')));
      (d.channels || []).forEach((c, ch) => {
        const item = el('div', {
          class: 'chan' + (onPage.has(d.id + ':' + ch) ? ' on' : ''), draggable: 'true',
          onclick: () => assignCell(selectedCell, { dev: d.id, ch }, true),
          ondragstart: (e) => e.dataTransfer.setData('text/plain', JSON.stringify({ dev: d.id, ch })),
        }, el('span', { class: 'dot' }), c.name || `Channel ${ch + 1}`);
        tree.append(item);
      });
      if (!(d.channels || []).length) tree.append(el('div', { class: 'chan muted' }, 'No channels — connect it on the Devices tab'));
    }
  }
}

function stopLive() { liveTiles.forEach((t) => t.player && t.player.close()); liveTiles = []; $('#grid').innerHTML = ''; }

// A re-render keeps every tile whose camera and quality haven't changed, moving
// it to its new cell if needed, and connects only the tiles that are new. So
// swapping two tiles, filling one, toggling HD or changing layout leaves the
// other streams playing instead of reconnecting the whole wall.
// restart: true reconnects everything (after a device's settings changed).
function renderLive({ restart = false } = {}) {
  if (!$('#view-live').classList.contains('active')) return;
  if (restart) stopLive();
  const def = layoutDef(+live.layout);
  const grid = $('#grid');
  grid.style.gridTemplateColumns = `repeat(${def.size}, minmax(0,1fr))`;
  grid.style.gridTemplateRows = `repeat(${def.size}, minmax(0,1fr))`;
  live.page = Math.min(live.page, usedPages());
  if (selectedCell >= def.cells.length) selectedCell = 0;
  const pool = new Map(); // stream key -> tiles that can be reused
  for (const t of liveTiles) if (t.key) { if (!pool.has(t.key)) pool.set(t.key, []); pool.get(t.key).push(t); }
  const next = def.cells.map((cell, i) => {
    const idx = live.page * def.cells.length + i;
    const slot = validSlot(live.slots[idx]);
    const hd = !!slot && (+live.layout === 1 || !!slot.hd);
    const key = slot ? `${slot.dev}:${slot.ch}:${hd ? 'main' : 'sub'}` : null;
    const reused = key && pool.has(key) ? pool.get(key).shift() : null;
    const t = reused || makeTile(slot, hd, key);
    if (reused) t.slot = slot;
    placeTile(t, idx, cell, i);
    return t;
  });
  for (const list of pool.values()) for (const t of list) if (t.player) t.player.close();
  grid.replaceChildren(...next.map((t) => t.el));
  liveTiles = next;
  $('#layout').value = live.layout;
  $('#tour').value = live.tour;
  $('#page-label').textContent = `Page ${live.page + 1} / ${Math.max(usedPages(), live.page + 1)}`;
  renderTree(); saveLive();
}

function selectCell(i) {
  selectedCell = i;
  liveTiles.forEach((t, j) => t.el.classList.toggle('sel', j === i));
}

function placeTile(t, idx, cell, cellIndex) {
  t.idx = idx; t.cellIndex = cellIndex;
  t.el.style.gridColumn = `${cell[0] + 1} / span ${cell[2]}`;
  t.el.style.gridRow = `${cell[1] + 1} / span ${cell[3]}`;
  t.el.classList.toggle('sel', cellIndex === selectedCell);
  if (t.slot) {
    const d = devById(t.slot.dev);
    t.labelEl.textContent = `${d.name} · ${chanName(d, t.slot.ch)}${t.hd ? ' · HD' : ''}`;
    // In the 1-tile layout the stream is always full quality, so HD can't be switched off.
    t.hdBtn.disabled = +live.layout === 1;
  }
}

function makeTile(slot, hd, key) {
  const tile = { slot, hd, key, idx: 0, cellIndex: 0, player: null };
  const e = el('div', { class: 'tile', tabindex: '0', draggable: slot ? 'true' : 'false' });
  tile.el = e;
  e.addEventListener('click', () => selectCell(tile.cellIndex));
  e.addEventListener('focus', () => selectCell(tile.cellIndex));
  e.addEventListener('dblclick', (ev) => { if (tile.slot && !ev.target.closest('.tools')) openFull(tile); });
  e.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && ev.target === e && tile.slot) openFull(tile); });
  e.addEventListener('dragstart', (ev) => ev.dataTransfer.setData('text/plain', JSON.stringify({ from: tile.idx })));
  e.addEventListener('dragover', (ev) => { ev.preventDefault(); e.classList.add('drop'); });
  e.addEventListener('dragleave', () => e.classList.remove('drop'));
  e.addEventListener('drop', (ev) => {
    ev.preventDefault(); e.classList.remove('drop');
    let d; try { d = JSON.parse(ev.dataTransfer.getData('text/plain')); } catch (x) { return; }
    if (d.from !== undefined) {
      const a = live.slots[d.from] || null; live.slots[d.from] = live.slots[tile.idx] || null; live.slots[tile.idx] = a;
      selectedCell = tile.cellIndex; renderLive();
    } else if (d.dev) assignCell(tile.cellIndex, d, false);
  });
  if (!slot) { e.append(el('div', { class: 'empty' }, '+')); return tile; }
  const canvas = el('canvas');
  const status = el('div', { class: 'status' });
  const name = () => { const d = devById(tile.slot.dev); return `${d.name} ${chanName(d, tile.slot.ch)}`; };
  tile.labelEl = el('div', { class: 'label' });
  tile.hdBtn = el('button', {
    class: hd ? 'on' : '', 'aria-pressed': hd ? 'true' : 'false',
    title: hd ? 'Showing full quality. Click for the lighter stream' : 'Show full quality',
    onclick: (ev) => { ev.stopPropagation(); live.slots[tile.idx] = { ...tile.slot, hd: !hd }; renderLive(); },
  }, 'HD');
  e.append(canvas, status, tile.labelEl,
    el('div', { class: 'tools' },
      tile.hdBtn,
      el('button', { title: 'Save a snapshot', 'aria-label': 'Save a snapshot', onclick: (ev) => { ev.stopPropagation(); tile.player.snapshot(`${name()} ${new Date().toISOString().slice(0, 19)}`); } }, '📷'),
      el('button', { title: 'Remove from tile', 'aria-label': 'Remove from tile', onclick: (ev) => { ev.stopPropagation(); live.slots[tile.idx] = null; renderLive(); } }, '✕')));
  tile.player = new Player(canvas, {
    onStatus: (t, err) => { status.textContent = t; status.classList.toggle('err', !!err); },
  });
  tile.player.connect(`/ws/live?dev=${encodeURIComponent(slot.dev)}&ch=${slot.ch}&q=${hd ? 'main' : 'sub'}`);
  return tile;
}

function assignCell(cellIndex, s, advance) {
  const idx = live.page * perPage() + cellIndex;
  live.slots[idx] = { dev: s.dev, ch: s.ch };
  if (advance) selectedCell = (cellIndex + 1) % perPage();
  renderLive();
}
function fillFrom(d) {
  let idx = live.page * perPage() + selectedCell;
  (d.channels || []).forEach((c, ch) => { live.slots[idx++] = { dev: d.id, ch }; });
  renderLive();
}
$('#fill-all').addEventListener('click', () => {
  live.slots = []; DEVICES.forEach((d) => (d.channels || []).forEach((c, ch) => live.slots.push({ dev: d.id, ch })));
  live.page = 0; renderLive();
});
$('#layout').addEventListener('change', (e) => {
  const firstIdx = live.page * perPage();
  live.layout = +e.target.value; live.page = Math.floor(firstIdx / perPage()); renderLive();
});
$('#page-prev').addEventListener('click', () => { if (live.page > 0) { live.page--; renderLive(); } });
$('#page-next').addEventListener('click', () => { if (live.page < usedPages()) { live.page++; renderLive(); } });
$('#clear-page').addEventListener('click', () => { const s = live.page * perPage(); for (let i = s; i < s + perPage(); i++) live.slots[i] = null; renderLive(); });
// Full screen toggles: in full screen the button reads "Exit full screen", so
// there is always a way back to a normal, resizable window.
const fsElement = () => document.fullscreenElement || document.webkitFullscreenElement;
$('#go-full').addEventListener('click', () => {
  const de = document.documentElement;
  if (fsElement()) (document.exitFullscreen || document.webkitExitFullscreen).call(document);
  else (de.requestFullscreen || de.webkitRequestFullscreen).call(de);
});
function syncFullButton() {
  const on = !!fsElement(); const b = $('#go-full');
  b.textContent = on ? 'Exit full screen' : 'Full screen';
  b.classList.toggle('on', on); b.setAttribute('aria-pressed', on);
}
document.addEventListener('fullscreenchange', syncFullButton);
document.addEventListener('webkitfullscreenchange', syncFullButton);
$('#tour').addEventListener('change', (e) => { live.tour = +e.target.value; saveLive(); setupTour(); });
function setupTour() {
  clearInterval(tourTimer);
  if (live.tour > 0) tourTimer = setInterval(() => {
    if (fullView || !$('#view-live').classList.contains('active') || usedPages() < 2) return;
    live.page = (live.page + 1) % usedPages(); renderLive();
  }, live.tour * 1000);
}

// Full-quality single view. It grows out of the tile it was opened from and
// shrinks back into it on close; with reduced motion it fades instead.
const reduceMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
function openFull(tile) {
  closeFull({ instant: true });
  const slot = tile.slot; const d = devById(slot.dev);
  const canvas = el('canvas'); const status = el('div', { class: 'status' });
  const closeBtn = el('button', { class: 'full-close', title: 'Close (Esc)', onclick: () => closeFull() }, '✕ Close');
  // Sound: only in full view. The button appears once the camera turns out to send sound.
  unlockAudio(); // we're inside the click / key press that opened the view, so the browser allows it
  const soundBtn = el('button', { class: 'full-sound hidden', onclick: () => { if (fullView) setSound(!fullView.p.muted); } });
  const setSound = (muted) => {
    if (!fullView) return;
    unlockAudio(); fullView.p.setMuted(muted); localStorage.setItem('nvr.muted', muted ? '1' : '0');
    soundBtn.textContent = muted ? '🔇 Sound off' : '🔊 Sound on';
    soundBtn.title = (muted ? 'Turn sound on' : 'Turn sound off') + ' (M)';
    soundBtn.setAttribute('aria-pressed', String(!muted)); soundBtn.classList.toggle('on', !muted);
  };
  const title = `${d.name} · ${chanName(d, slot.ch)} · HD`;
  const wrap = el('div', { class: 'overlay-full', role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    el('div', { class: 'tile' }, canvas, status, el('div', { class: 'label' }, title),
      el('div', { class: 'full-tools' }, soundBtn, closeBtn)));
  const p = new Player(canvas, {
    onStatus: (t, err) => { status.textContent = t; status.classList.toggle('err', !!err); },
    onAudio: (fmt) => { soundBtn.classList.toggle('hidden', !fmt); },
  });
  p.setMuted(localStorage.getItem('nvr.muted') === '1');
  p.connect(`/ws/live?dev=${encodeURIComponent(slot.dev)}&ch=${slot.ch}&q=main&audio=1`);
  wrap.addEventListener('dblclick', (ev) => { if (!ev.target.closest('.full-tools')) closeFull(); });
  document.body.append(wrap);
  // Show the tile's current picture straight away while the HD stream connects.
  const src = tile.el.querySelector('canvas');
  if (src && src.width) { canvas.width = src.width; canvas.height = src.height; canvas.getContext('2d').drawImage(src, 0, 0); }
  const from = tile.el.getBoundingClientRect(), to = wrap.getBoundingClientRect();
  const anim = reduceMotion()
    ? wrap.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 160, easing: 'ease-out', fill: 'both' })
    : wrap.animate([
      { transform: `translate(${from.left - to.left}px, ${from.top - to.top}px) scale(${from.width / to.width}, ${from.height / to.height})` },
      { transform: 'none' },
    ], { duration: 320, easing: 'cubic-bezier(0.2, 0.9, 0.3, 1)', fill: 'both' });
  fullView = { wrap, p, anim, source: tile.el, setSound };
  setSound(p.muted);
  closeBtn.focus({ preventScroll: true });
}
function closeFull({ instant = false } = {}) {
  if (!fullView) return;
  const fv = fullView; fullView = null;
  fv.p.close(); // the last frame stays on the canvas while it shrinks away
  const done = () => { fv.wrap.remove(); if (fv.source.isConnected) fv.source.focus({ preventScroll: true }); };
  if (instant) { fv.anim.cancel(); done(); return; }
  fv.wrap.style.pointerEvents = 'none';
  if (fv.source.isConnected) {
    // Play the opening backwards from wherever it is now, so closing mid-open just turns around.
    fv.anim.onfinish = done; fv.anim.reverse();
  } else {
    fv.anim.cancel();
    fv.wrap.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 160, easing: 'ease-in', fill: 'both' }).onfinish = done;
  }
}
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeFull();
  else if (fullView && (e.key === 'm' || e.key === 'M') && !e.metaKey && !e.ctrlKey && !e.altKey) fullView.setSound(!fullView.p.muted);
});

// ================================================================== PLAYBACK
const pb = { dev: null, chans: [], files: {}, tiles: [], cur: null, view: null, sel: null, playing: false, paused: false, day0: null };
$('#pb-date').value = fmtDate(new Date());

function renderPbDevices() {
  const s = $('#pb-dev'); const prev = s.value; s.innerHTML = '';
  DEVICES.filter((d) => d.type === 'xm').forEach((d) => s.append(el('option', { value: d.id }, d.name)));
  if (prev && devById(prev)) s.value = prev;
  renderPbChans();
}
function renderPbChans() {
  const d = devById($('#pb-dev').value); const box = $('#pb-chans'); box.innerHTML = '';
  if (!d) { box.append(el('div', { class: 'muted' }, 'Add an XMEye NVR on the Devices tab.')); return; }
  (d.channels || []).forEach((c, ch) => {
    const cb = el('input', { type: 'checkbox', value: ch, checked: ch === 0 });
    cb.addEventListener('change', () => {
      const on = $$('#pb-chans input:checked');
      if (on.length > 4) { cb.checked = false; toast('Up to 4 channels at once'); }
    });
    box.append(el('label', {}, cb, c.name || `Channel ${ch + 1}`));
  });
}
$('#pb-dev').addEventListener('change', renderPbChans);

$('#pb-search').addEventListener('click', searchRecordings);
async function searchRecordings() {
  stopPlayback();
  const dev = $('#pb-dev').value; const d = devById(dev);
  if (!d) return;
  const chans = $$('#pb-chans input:checked').map((c) => +c.value);
  if (!chans.length) { toast('Tick at least one channel'); return; }
  const date = $('#pb-date').value;
  pb.dev = dev; pb.chans = chans; pb.files = {}; pb.sel = null;
  const [y, m, dd] = date.split('-').map(Number);
  pb.day0 = new Date(y, m - 1, dd).getTime() / 1000;
  pb.view = { start: pb.day0, end: pb.day0 + 86400 };
  pb.cur = null;
  buildPbGrid();
  const tbody = $('#files tbody'); tbody.innerHTML = '';
  tbody.append(el('tr', {}, el('td', { colspan: 8, class: 'muted' }, 'Searching the NVR…')));
  try {
    const res = await Promise.all(chans.map((ch) => api(`/api/search?dev=${encodeURIComponent(dev)}&ch=${ch}&date=${date}`)));
    chans.forEach((ch, i) => { pb.files[ch] = res[i]; });
  } catch (e) { tbody.innerHTML = ''; tbody.append(el('tr', {}, el('td', { colspan: 8, class: 'muted' }, 'Search failed: ' + e.message))); return; }
  const all = Object.values(pb.files).flat();
  if (all.length) pb.cur = Math.min(...all.map((f) => f.begin));
  renderFiles(); drawTimeline(); updateClock();
}

function buildPbGrid() {
  pb.tiles.forEach((t) => t.player.close());
  const grid = $('#pb-grid'); grid.innerHTML = '';
  const n = pb.chans.length; const size = n > 1 ? 2 : 1;
  grid.style.gridTemplateColumns = `repeat(${size}, minmax(0,1fr))`;
  grid.style.gridTemplateRows = `repeat(${size}, minmax(0,1fr))`;
  const d = devById(pb.dev);
  pb.tiles = pb.chans.map((ch, i) => {
    const canvas = el('canvas'); const status = el('div', { class: 'status' }, 'Pick a time on the timeline, or press Play');
    const e = el('div', { class: 'tile' }, canvas, status, el('div', { class: 'label' }, chanName(d, ch)),
      el('div', { class: 'tools' }, el('button', { onclick: () => t.player.snapshot(`${d.name} ${chanName(d, ch)} ${fmtTime(pb.cur || 0)}`) }, '📷')));
    const t = { ch, el: e, connected: false };
    t.player = new Player(canvas, {
      onStatus: (txt, err) => { status.textContent = txt; status.classList.toggle('err', !!err); },
      onTime: (tt) => { if (pb.tiles[0] === t) { pb.cur = tt; scheduleTimelineDraw(); } },
      onEnd: () => {},
    });
    grid.append(e);
    return t;
  });
}

function playFrom(t) {
  if (!pb.tiles.length) return;
  pb.cur = t; pb.playing = true; pb.paused = false;
  const speed = +$('#pb-speed').value;
  pb.tiles.forEach((tile) => {
    if (tile.connected && tile.player.ws && tile.player.ws.readyState === 1) {
      tile.player.send({ cmd: 'seek', t }); tile.player.send({ cmd: 'pause', paused: false });
    } else {
      tile.player.connect(`/ws/play?dev=${encodeURIComponent(pb.dev)}&ch=${tile.ch}&t=${t}&speed=${speed}`, { reconnect: false });
      tile.connected = true;
    }
  });
  $('#pb-play').textContent = '⏸ Pause';
  scheduleTimelineDraw(); updateClock();
}
function stopPlayback() {
  pb.tiles.forEach((t) => { t.player.close(); t.connected = false; });
  pb.playing = false; $('#pb-play').textContent = '▶ Play';
}
$('#pb-play').addEventListener('click', () => {
  if (!pb.tiles.length) { toast('Search for recordings first'); return; }
  if (!pb.playing) { playFrom(pb.cur || pb.day0); return; }
  pb.paused = !pb.paused;
  pb.tiles.forEach((t) => t.player.send({ cmd: 'pause', paused: pb.paused }));
  $('#pb-play').textContent = pb.paused ? '▶ Play' : '⏸ Pause';
});
$('#pb-speed').addEventListener('change', (e) => pb.tiles.forEach((t) => t.player.send({ cmd: 'speed', speed: +e.target.value })));
$('#pb-back').addEventListener('click', () => pb.cur && playFrom(pb.cur - 30));
$('#pb-fwd').addEventListener('click', () => pb.cur && playFrom(pb.cur + 30));

function updateClock() {
  $('#pb-clock').textContent = pb.cur ? `${new Date(pb.cur * 1000).toLocaleDateString()} ${fmtTime(pb.cur)}` : '--:--:--';
  const span = pb.view ? pb.view.end - pb.view.start : 86400;
  $('#zoom-label').textContent = span >= 3600 ? `${+(span / 3600).toFixed(1)} h` : `${Math.round(span / 60)} min`;
}

// ---- timeline
let tlPending = false;
function scheduleTimelineDraw() { if (!tlPending) { tlPending = true; requestAnimationFrame(() => { tlPending = false; drawTimeline(); updateClock(); highlightPlaying(); }); } }
function drawTimeline() {
  const c = $('#timeline'); const dpr = devicePixelRatio || 1;
  const W = c.clientWidth, H = c.clientHeight;
  if (!W) return;
  c.width = W * dpr; c.height = H * dpr;
  const g = c.getContext('2d'); g.scale(dpr, dpr);
  const css = getComputedStyle(document.documentElement);
  g.fillStyle = css.getPropertyValue('--panel'); g.fillRect(0, 0, W, H);
  if (!pb.view) { g.fillStyle = css.getPropertyValue('--muted'); g.font = '12px system-ui, sans-serif'; g.fillText('Search for recordings to see the timeline', 12, 30); return; }
  const { start, end } = pb.view; const span = end - start;
  const X = (t) => (t - start) / span * W;
  const top = 22; const n = Math.max(1, pb.chans.length); const rowH = (H - top - 4) / n;
  // ticks
  const steps = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600];
  const step = steps.find((s) => span / s <= 14) || 21600;
  g.strokeStyle = css.getPropertyValue('--line'); g.fillStyle = css.getPropertyValue('--muted'); g.font = '11px system-ui, sans-serif';
  const first = Math.ceil((start - pb.day0) / step) * step + pb.day0;
  for (let t = first; t <= end; t += step) {
    const x = Math.round(X(t)) + 0.5;
    g.beginPath(); g.moveTo(x, 16); g.lineTo(x, H); g.stroke();
    const d = new Date(t * 1000);
    g.fillText(step < 60 ? fmtTime(t) : `${pad(d.getHours())}:${pad(d.getMinutes())}`, x + 3, 12);
  }
  pb.chans.forEach((ch, i) => {
    const y = top + i * rowH;
    g.fillStyle = css.getPropertyValue('--track'); g.fillRect(0, y + 2, W, rowH - 4);
    for (const f of pb.files[ch] || []) {
      if (f.end < start || f.begin > end) continue;
      g.fillStyle = evColor(f.event);
      const x0 = Math.max(0, X(f.begin)), x1 = Math.min(W, X(f.end));
      g.fillRect(x0, y + 3, Math.max(1, x1 - x0), rowH - 6);
    }
    if (n > 1) { g.fillStyle = css.getPropertyValue('--text'); g.fillText(chanName(devById(pb.dev), ch), 4, y + 14); }
  });
  if (pb.sel) {
    const a = Math.min(...pb.sel), b = Math.max(...pb.sel);
    g.fillStyle = 'rgba(34,197,94,0.35)'; g.fillRect(X(a), top, X(b) - X(a), H - top);
  }
  if (pb.cur) {
    const x = Math.round(X(pb.cur)) + 0.5;
    g.strokeStyle = css.getPropertyValue('--bad'); g.lineWidth = 2; g.beginPath(); g.moveTo(x, 14); g.lineTo(x, H); g.stroke();
  }
}
function clampView(s, e) {
  const min = 60; let span = Math.max(min, Math.min(86400, e - s));
  s = Math.max(pb.day0, Math.min(s, pb.day0 + 86400 - span));
  pb.view = { start: s, end: s + span }; scheduleTimelineDraw();
}
function zoomAt(t, factor) { const { start, end } = pb.view; clampView(t - (t - start) * factor, t + (end - t) * factor); }
const tl = $('#timeline');
const tAt = (ev) => { const r = tl.getBoundingClientRect(); return pb.view.start + (ev.clientX - r.left) / r.width * (pb.view.end - pb.view.start); };
tl.addEventListener('wheel', (ev) => { if (!pb.view) return; ev.preventDefault(); zoomAt(tAt(ev), ev.deltaY > 0 ? 1.25 : 0.8); }, { passive: false });
let drag = null;
tl.addEventListener('mousedown', (ev) => { if (!pb.view) return; drag = { x: ev.clientX, t: tAt(ev), v: { ...pb.view }, sel: ev.shiftKey, moved: false }; });
window.addEventListener('mousemove', (ev) => {
  if (!drag) return;
  if (Math.abs(ev.clientX - drag.x) > 3) drag.moved = true;
  if (!drag.moved) return;
  if (drag.sel) { pb.sel = [drag.t, tAt(ev)]; syncRangeInputs(); scheduleTimelineDraw(); }
  else {
    const r = tl.getBoundingClientRect(); const dt = (ev.clientX - drag.x) / r.width * (drag.v.end - drag.v.start);
    clampView(drag.v.start - dt, drag.v.end - dt);
  }
});
window.addEventListener('mouseup', (ev) => {
  if (!drag) return;
  const d = drag; drag = null;
  if (!d.moved && !d.sel) playFrom(d.t);
});
$('#zoom-in').addEventListener('click', () => pb.view && zoomAt(pb.cur || (pb.view.start + pb.view.end) / 2, 0.5));
$('#zoom-out').addEventListener('click', () => pb.view && zoomAt(pb.cur || (pb.view.start + pb.view.end) / 2, 2));
window.addEventListener('resize', scheduleTimelineDraw);

function syncRangeInputs() {
  if (!pb.sel) return;
  const a = Math.min(...pb.sel), b = Math.max(...pb.sel);
  $('#ex-from').value = fmtTime(a); $('#ex-to').value = fmtTime(b);
}
function rangeFromInputs() {
  const f = $('#ex-from').value, t = $('#ex-to').value;
  if (!f || !t || pb.day0 == null) return null;
  const sec = (v) => { const [h, m, s] = v.split(':').map(Number); return h * 3600 + m * 60 + (s || 0); };
  let a = pb.day0 + sec(f), b = pb.day0 + sec(t);
  if (b <= a) b += 86400;
  return [a, b];
}
['#ex-from', '#ex-to'].forEach((s) => $(s).addEventListener('change', () => { pb.sel = rangeFromInputs(); scheduleTimelineDraw(); }));

// ---- file list
function renderFiles() {
  const tbody = $('#files tbody'); tbody.innerHTML = '';
  const d = devById(pb.dev);
  const rows = pb.chans.flatMap((ch) => (pb.files[ch] || []).map((f) => ({ ...f, ch }))).sort((a, b) => a.begin - b.begin);
  if (!rows.length) { tbody.append(el('tr', {}, el('td', { colspan: 8, class: 'muted' }, 'No recordings on this day for these channels.'))); return; }
  for (const f of rows) {
    const cb = el('input', { type: 'checkbox', class: 'fsel' });
    cb._file = f;
    const tr = el('tr', { onclick: (e) => { if (e.target !== cb) playFrom(f.begin); } },
      el('td', {}, cb), el('td', {}, chanName(d, f.ch)), el('td', {}, fmtTime(f.begin)), el('td', {}, fmtTime(f.end)),
      el('td', {}, fmtDur(f.end - f.begin)),
      el('td', {}, el('span', { class: 'tag ev-' + (EVENT_NAMES[f.event] ? f.event : 'R') }, EVENT_NAMES[f.event] || f.event)),
      el('td', {}, f.size ? fmtSize(f.size) : ''), el('td', { class: 'muted' }, '▶'));
    tr._file = f;
    tbody.append(tr);
  }
}
function highlightPlaying() {
  $$('#files tbody tr').forEach((tr) => {
    const f = tr._file; tr.classList.toggle('playing', !!(f && pb.playing && pb.cur >= f.begin && pb.cur < f.end));
  });
}
$('#files-all').addEventListener('change', (e) => $$('.fsel').forEach((c) => { c.checked = e.target.checked; }));

// ---- export
async function startExport(ch, ranges) {
  return api('/api/export', { method: 'POST', body: { dev: pb.dev, ch, ranges, format: $('#ex-format').value } });
}
$('#ex-files').addEventListener('click', async () => {
  const picked = $$('.fsel').filter((c) => c.checked).map((c) => c._file);
  if (!picked.length) { toast('Tick the files you want in the list below the timeline'); return; }
  const byCh = {}; picked.forEach((f) => (byCh[f.ch] ||= []).push([f.begin, f.end]));
  try { for (const [ch, ranges] of Object.entries(byCh)) await startExport(+ch, ranges); toast(`Exporting ${picked.length} file(s)…`); pollJobs(); }
  catch (e) { toast('Export failed: ' + e.message); }
});
$('#ex-range').addEventListener('click', async () => {
  const r = rangeFromInputs();
  if (!pb.dev || !r) { toast('Search first, then set a From and To time (or shift-drag on the timeline)'); return; }
  try { for (const ch of pb.chans) await startExport(ch, [r]); toast('Export started'); pollJobs(); }
  catch (e) { toast('Export failed: ' + e.message); }
});
$('#ex-open').addEventListener('click', () => window.open('/exports/', '_blank'));

let jobsTimer = null;
async function pollJobs() {
  clearTimeout(jobsTimer);
  let jobs = [];
  try { jobs = await api('/api/jobs'); } catch (e) {}
  const box = $('#jobs'); box.innerHTML = '';
  if (jobs.length) box.append(el('div', { class: 'side-head' }, el('span', {}, 'Exports'),
    el('button', { class: 'small', onclick: () => api('/api/jobs/clear', { method: 'POST', body: {} }).then(pollJobs) }, 'Clear finished')));
  for (const j of jobs.slice().reverse()) {
    const stateText = { queued: 'Waiting', searching: 'Finding files', downloading: `Downloading ${Math.round(j.progress * 100)}%`, done: 'Saved', error: 'Failed: ' + (j.error || ''), cancelled: 'Cancelled' }[j.state] || j.state;
    box.append(el('div', { class: 'job ' + j.state }, el('div', {}, j.label),
      el('div', { class: 'bar' }, (() => { const i = el('i'); i.style.width = `${Math.round((j.state === 'done' ? 1 : j.progress) * 100)}%`; return i; })()),
      el('div', { class: 'muted' }, stateText),
      el('div', { class: 'acts' },
        ...(j.outputs || []).map((p) => el('a', { class: 'link', href: '/exports/' + encodeURIComponent(p.split('/').pop()), download: '' }, 'Download ' + p.split('/').pop().split('.').pop().toUpperCase())),
        ['queued', 'searching', 'downloading'].includes(j.state) ? el('button', { class: 'link', onclick: () => api(`/api/jobs/${j.id}/cancel`, { method: 'POST', body: {} }) }, 'Cancel') : null)));
  }
  const active = jobs.some((j) => ['queued', 'searching', 'downloading'].includes(j.state));
  if (active) jobsTimer = setTimeout(pollJobs, 1000);
}

// ================================================================== DEVICES
const form = $('#dev-form');
function renderDevList() {
  const list = $('#dev-list'); list.innerHTML = '';
  if (!DEVICES.length) list.append(el('p', { class: 'muted' }, 'No devices yet.'));
  for (const d of DEVICES) {
    const typeName = { xm: 'XMEye NVR', onvif: 'ONVIF', rtsp: 'RTSP / MJPEG cameras' }[d.type] || d.type;
    const msg = el('div', { class: 'msg' });
    list.append(el('div', { class: 'devcard' },
      el('div', { class: 'meta' }, el('div', {}, d.name),
        el('div', {}, `${typeName} · ${d.host || ''} · ${(d.channels || []).length} channels · ${d.group || 'Ungrouped'}${d.has_password ? '' : ' · no password set'}`), msg),
      el('button', { class: 'small', onclick: () => probe(d.id, msg) }, 'Reconnect'),
      el('button', { class: 'small', onclick: () => editDevice(d) }, 'Edit'),
      el('button', { class: 'small', onclick: async () => { if (confirm(`Remove ${d.name}?`)) { await api(`/api/devices/${d.id}`, { method: 'DELETE' }); loadDevices(); } } }, 'Remove')));
  }
}
async function probe(id, msgEl) {
  msgEl.className = 'msg'; msgEl.textContent = 'Connecting…';
  try { const r = await api(`/api/devices/${id}/probe`, { method: 'POST', body: {} }); msgEl.className = 'msg ok'; msgEl.textContent = r.message; await loadDevices(); renderLive({ restart: true }); }
  catch (e) { msgEl.className = 'msg err'; msgEl.textContent = e.message; }
}
function setTypeVisibility() {
  const t = form.type.value;
  $$('[class*="only-"]', form).forEach((n) => { n.classList.toggle('hidden', ![...n.classList].includes('only-' + t)); });
}
form.type.addEventListener('change', () => {
  setTypeVisibility();
  if (!form.port.value || ['34567', '80'].includes(form.port.value)) form.port.value = form.type.value === 'xm' ? 34567 : form.type.value === 'onvif' ? 80 : '';
});
function editDevice(d) {
  form.reset(); form.classList.remove('hidden'); $('#dev-msg').textContent = '';
  $('#dev-form-title').textContent = d ? `Edit ${d.name}` : 'Add device';
  d = d || { type: 'xm', port: 34567, user: 'admin', live: 'dvrip' };
  for (const k of ['id', 'type', 'name', 'group', 'host', 'port', 'user', 'live', 'rtsp_port']) if (form[k]) form[k].value = d[k] ?? '';
  form.password.placeholder = d.has_password ? 'unchanged' : '';
  form.rtsp_lines.value = d.type === 'rtsp' ? (d.channels || []).map((c) => [c.name, c.main, c.sub && c.sub !== c.main ? c.sub : ''].filter(Boolean).join(' | ')).join('\n') : '';
  setTypeVisibility(); form.name.focus();
}
$('#dev-add').addEventListener('click', () => editDevice(null));
$('#dev-cancel').addEventListener('click', () => form.classList.add('hidden'));
form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const body = {
    id: form.id.value || undefined, type: form.type.value, name: form.name.value.trim(), group: form.group.value.trim(),
    host: form.host.value.trim(), port: +form.port.value || undefined, user: form.user.value.trim(),
    password: form.password.value, clear_password: form.clear_password.checked,
    live: form.live.value, rtsp_port: +form.rtsp_port.value || undefined,
  };
  if (body.type === 'rtsp') {
    const urlOf = (x) => { const m = (x || '').match(/(rtsps?|https?):\/\/\S+/i); return m ? m[0] : ''; };
    body.channels = form.rtsp_lines.value.split('\n').map((l) => l.split('|').map((s) => s.trim())).filter((p) => p[0])
      .map((p) => {
        if (p.length === 1 || urlOf(p[0])) { const u = urlOf(p[0]); return { name: u ? new URL(u.replace(/^rtsps?:/i, 'http:')).hostname : p[0], main: u, sub: urlOf(p[1]) || u }; }
        return { name: p[0], main: urlOf(p[1]), sub: urlOf(p[2]) || urlOf(p[1]) };
      }).filter((c) => c.main);
  }
  const msg = $('#dev-msg'); msg.className = 'msg'; msg.textContent = 'Saving…';
  try {
    const d = await api('/api/devices', { method: 'POST', body });
    form.id.value = d.id; form.password.value = ''; form.password.placeholder = d.has_password ? 'unchanged' : '';
    msg.textContent = 'Saved. Connecting…';
    await loadDevices();
    const r = await api(`/api/devices/${d.id}/probe`, { method: 'POST', body: {} });
    msg.className = 'msg ok'; msg.textContent = r.message;
    await loadDevices();
  } catch (err) { msg.className = 'msg err'; msg.textContent = err.message; }
});
$('#dev-discover').addEventListener('click', async () => {
  const box = $('#discover-results'); box.innerHTML = ''; box.append(el('p', { class: 'muted' }, 'Searching the network for 3 seconds…'));
  try {
    const found = await api('/api/discover'); box.innerHTML = '';
    if (!found.length) box.append(el('p', { class: 'muted' }, 'No ONVIF devices answered.'));
    for (const f of found) box.append(el('div', { class: 'disc', onclick: () => {
      editDevice(null); form.type.value = 'onvif'; setTypeVisibility(); form.name.value = f.name; form.host.value = f.host;
      try { form.port.value = new URL(f.xaddr).port || 80; } catch (x) { form.port.value = 80; }
    } }, `${f.name} — ${f.host}`));
  } catch (e) { box.innerHTML = ''; box.append(el('p', { class: 'msg err' }, e.message)); }
});

// ------------------------------------------------------------------ start
loadDevices().then(() => { renderLive(); setupTour(); }).catch((e) => toast('Cannot reach LocalNVR server: ' + e.message));

// ---------- theme switch (Auto / Light / Dark) ----------
(function themeSwitch() {
  const KEY = 'localnvr.theme';
  let cur = 'auto';
  try { cur = localStorage.getItem(KEY) || 'auto'; } catch (e) {}
  const apply = (t) => {
    cur = t;
    if (t === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
    document.querySelectorAll('[data-theme-set]').forEach((b) => b.classList.toggle('on', b.dataset.themeSet === t));
    try { localStorage.setItem(KEY, t); } catch (e) {}
    if (typeof drawTimeline === 'function') requestAnimationFrame(drawTimeline);
  };
  document.querySelectorAll('[data-theme-set]').forEach((b) => b.addEventListener('click', () => apply(b.dataset.themeSet)));
  matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => { if (cur === 'auto') requestAnimationFrame(drawTimeline); });
  apply(cur);
})();
