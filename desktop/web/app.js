/* Neutron desktop frontend — vanilla JS, no external dependencies. */
'use strict';

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------
const WORDMARK =
  '█▄ █ █▀▀ █ █ ▀█▀ █▀▄ █▀█ █▄ █\n' +
  '█ ▀█ █▀▀ █ █  █  █▀▄ █ █ █ ▀█\n' +
  '▀  ▀ ▀▀▀ ▀▀▀  ▀  ▀ ▀ ▀▀▀ ▀  ▀';

const SPINNER = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏';
const FS_TOOLS = new Set([
  'list_dir', 'read_text_file', 'create_folder', 'write_text_file', 'move_or_rename', 'delete_path',
]);
const NOTICE_GLYPH = { info: '◈', ok: '✓', warn: '!', danger: '✗', muted: '·' };
const TOOL_COLLAPSED = 400;
const TOOL_COLLAPSED_PANEL = 900;
const TOOL_EXPANDED = 6000;
const COMMAND_SET = new Set(['/new', '/help', '/clear', '/sidebar', '/keys', '/exit', '/quit']);
const REGEX_MD_HEADING = /^(#{1,4})\s+(.*)$/;
const REGEX_MD_UL = /^\s*[-*+]\s+/;
const REGEX_MD_OL = /^\s*\d+[.)]\s+/;
const REGEX_MD_HR = /^\s*([-*_])\s*(\1\s*){2,}$/;

// ---------------------------------------------------------------------------
// State + DOM helpers
// ---------------------------------------------------------------------------
const state = {
  bo: null,
  chats: [],
  activeId: '',
  activeChat: null,
  phase: 'idle',
  phaseLabel: '',
  phaseSince: performance.now(),
  spinnerIndex: 0,
  busy: false,
  recentTools: [],
  pendingCards: [],
  history: [],
  historyIndex: null,
  historyDraft: '',
  paletteOpen: false,
  paletteItems: [],
  paletteIndex: 0,
  chatSidebarPref: null,
  chatSidebarVisible: true,
  sidebarPref: null,
  sidebarVisible: false,
  approval: null,
  help: null,
  confirm: null,
  loggingIn: false,
  exiting: false,
  streamEl: null,
  streamBody: null,
  streamBuf: '',
  streamRaf: null,
};

let els = {};

function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'html') node.innerHTML = v;
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else node.setAttribute(k, v);
    }
  }
  for (const c of children.flat(4)) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function clip(text, limit) {
  const value = String(text);
  return value.length <= limit ? value : value.slice(0, limit - 1) + '…';
}

function flat(text) {
  return String(text).replace(/\s+/g, ' ').trim();
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

async function apiCall(name, ...args) {
  try {
    if (!window.pywebview || !window.pywebview.api || typeof window.pywebview.api[name] !== 'function') {
      return null;
    }
    return await window.pywebview.api[name](...args);
  } catch (err) {
    console.error('Neutron API call failed:', name, err);
    return null;
  }
}

// ---------------------------------------------------------------------------
// Markdown (self-contained, escapes raw HTML)
// ---------------------------------------------------------------------------
function renderInline(text) {
  let s = esc(text);
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (_m, c) => {
    codes.push(c);
    return `\u0000${codes.length - 1}\u0000`;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/__([^_]+)__/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*\w])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/(^|[^_\w])_([^_\n]+)_(?=[^_\w]|$)/g, '$1<em>$2</em>');
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/\u0000(\d+)\u0000/g, (_m, i) => `<code>${codes[Number(i)]}</code>`);
  return s;
}

function renderMarkdown(src) {
  const lines = String(src || '').replace(/\r\n/g, '\n').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      const lang = line.trim().slice(3).trim();
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
      i++;
      out.push(`<div class="md-code">${lang ? `<div class="md-code-head"><span>${esc(lang)}</span></div>` : ''}<pre><code${lang ? ` data-lang="${esc(lang)}"` : ''}>${esc(buf.join('\n'))}</code></pre></div>`);
      continue;
    }
    if (!line.trim()) { i++; continue; }
    let m = REGEX_MD_HEADING.exec(line);
    if (m) {
      const lvl = m[1].length;
      out.push(`<h${lvl}>${renderInline(m[2])}</h${lvl}>`);
      i++;
      continue;
    }
    if (REGEX_MD_HR.test(line)) { out.push('<hr>'); i++; continue; }
    if (/^\s*>\s?/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
      out.push(`<blockquote>${renderMarkdown(buf.join('\n'))}</blockquote>`);
      continue;
    }
    if (REGEX_MD_UL.test(line)) {
      const items = [];
      while (i < lines.length && REGEX_MD_UL.test(lines[i])) {
        let item = lines[i++].replace(REGEX_MD_UL, '');
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !REGEX_MD_UL.test(lines[i]) && !REGEX_MD_OL.test(lines[i])) {
          item += ' ' + lines[i++].trim();
        }
        items.push(`<li>${renderInline(item)}</li>`);
      }
      out.push(`<ul>${items.join('')}</ul>`);
      continue;
    }
    if (REGEX_MD_OL.test(line)) {
      const items = [];
      while (i < lines.length && REGEX_MD_OL.test(lines[i])) {
        let item = lines[i++].replace(REGEX_MD_OL, '');
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !REGEX_MD_OL.test(lines[i]) && !REGEX_MD_UL.test(lines[i])) {
          item += ' ' + lines[i++].trim();
        }
        items.push(`<li>${renderInline(item)}</li>`);
      }
      out.push(`<ol>${items.join('')}</ol>`);
      continue;
    }
    const buf = [line];
    i++;
    while (
      i < lines.length && lines[i].trim() &&
      !/^\s*```/.test(lines[i]) && !REGEX_MD_HEADING.test(lines[i]) &&
      !REGEX_MD_UL.test(lines[i]) && !REGEX_MD_OL.test(lines[i]) &&
      !/^\s*>\s?/.test(lines[i]) && !REGEX_MD_HR.test(lines[i])
    ) {
      buf.push(lines[i++]);
    }
    out.push(`<p>${renderInline(buf.join('\n')).replace(/\n/g, '<br>')}</p>`);
  }
  return out.join('\n');
}

// ---------------------------------------------------------------------------
// Interactive 3D atom (local Canvas 2D pseudo-3D, CSP-safe)
// ---------------------------------------------------------------------------
class AtomScene {
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.opts = opts;
    this.layout = opts.layout || 'hero';
    this.yaw = opts.yaw ?? 0.42;
    this.pitch = opts.pitch ?? -0.42;
    this.targetYaw = this.yaw;
    this.targetPitch = this.pitch;
    this.velYaw = 0;
    this.velPitch = 0;
    this.zoom = 1;
    this.targetZoom = 1;
    this.pulse = 0;
    this.dragging = false;
    this.pointerId = null;
    this.lastX = 0;
    this.lastY = 0;
    this.downT = 0;
    this.moved = 0;
    this.hover = false;
    this.hoverX = 0;
    this.hoverY = 0;
    this.smoothHoverX = 0;
    this.smoothHoverY = 0;
    this.autoSpin = opts.autoSpin !== false;
    this.spinSpeed = opts.spinSpeed ?? 0.22;
    this.reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    this.w = 0;
    this.h = 0;
    this.dpr = 1;
    this.cx = 0;
    this.cy = 0;
    this.scale = 1;
    this.lastT = performance.now();
    this._seed = 20261229;

    this.dust = [];
    for (let i = 0; i < 46; i++) {
      const th = this.rand() * Math.PI * 2;
      const ph = Math.acos(2 * this.rand() - 1);
      const r = 0.85 + this.rand() * 0.95;
      this.dust.push({
        x: r * Math.sin(ph) * Math.cos(th),
        y: r * Math.cos(ph) * 0.75,
        z: r * Math.sin(ph) * Math.sin(th),
        size: 0.7 + this.rand() * 1.3,
        a: 0.12 + this.rand() * 0.3,
        tw: this.rand() * Math.PI * 2,
        sp: 0.4 + this.rand() * 0.9,
      });
    }

    this.nucleus = [];
    const cols = [[242, 134, 92], [255, 208, 172], [139, 156, 255], [106, 212, 224], [255, 255, 255]];
    for (let i = 0; i < 13; i++) {
      const th = this.rand() * Math.PI * 2;
      const ph = Math.acos(2 * this.rand() - 1);
      const r = 0.035 + this.rand() * 0.21;
      this.nucleus.push({
        x: r * Math.sin(ph) * Math.cos(th),
        y: r * Math.cos(ph) * 0.9,
        z: r * Math.sin(ph) * Math.sin(th),
        r: 0.042 + this.rand() * 0.03,
        col: cols[i % cols.length],
      });
    }

    this.rings = [
      { radius: 0.7, euler: [0.92, 0.0, 0.3], col: [242, 134, 92], speed: 0.85, phase: 0.4 },
      { radius: 0.88, euler: [-0.5, 0.72, 0.1], col: [139, 156, 255], speed: -0.62, phase: 2.2 },
      { radius: 0.56, euler: [0.18, -0.62, 1.15], col: [106, 212, 224], speed: 1.15, phase: 4.1 },
    ].map((r) => {
      const u = this.rotFixed([1, 0, 0], r.euler);
      const v = this.rotFixed([0, 0, 1], r.euler);
      return Object.assign({}, r, { u, v });
    });

    this.bind();
    this.raf = requestAnimationFrame((t) => this.frame(t));
  }

  rand() {
    this._seed = (Math.imul(this._seed, 1664525) + 1013904223) >>> 0;
    return this._seed / 4294967296;
  }

  rotFixed(p, e) {
    const [x, y, z] = p;
    const [rx, ry, rz] = e;
    const x1 = x * Math.cos(ry) + z * Math.sin(ry);
    const z1 = -x * Math.sin(ry) + z * Math.cos(ry);
    const y1 = y * Math.cos(rx) - z1 * Math.sin(rx);
    const z2 = y * Math.sin(rx) + z1 * Math.cos(rx);
    const x2 = x1 * Math.cos(rz) - y1 * Math.sin(rz);
    const y2 = x1 * Math.sin(rz) + y1 * Math.cos(rz);
    return [x2, y2, z2];
  }

  project(x, y, z, yaw, pitch) {
    const cy = Math.cos(yaw);
    const sy = Math.sin(yaw);
    const cp = Math.cos(pitch);
    const sp = Math.sin(pitch);
    const x1 = x * cy + z * sy;
    const z1 = -x * sy + z * cy;
    const y2 = y * cp - z1 * sp;
    const z2 = y * sp + z1 * cp;
    const fov = 4.1;
    const persp = fov / (fov + z2);
    return {
      x: this.cx + x1 * this.scale * persp,
      y: this.cy - y2 * this.scale * persp,
      z: z2,
      s: persp,
    };
  }

  ringPoint(ring, angle, yaw, pitch) {
    const ca = Math.cos(angle) * ring.radius;
    const cb = Math.sin(angle) * ring.radius;
    const x = ring.u[0] * ca + ring.v[0] * cb;
    const y = ring.u[1] * ca + ring.v[1] * cb;
    const z = ring.u[2] * ca + ring.v[2] * cb;
    return this.project(x, y, z, yaw, pitch);
  }

  bind() {
    const c = this.canvas;
    c.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      this.dragging = true;
      this.pointerId = e.pointerId;
      this.lastX = e.clientX;
      this.lastY = e.clientY;
      this.downT = performance.now();
      this.moved = 0;
      this.velYaw = 0;
      this.velPitch = 0;
      try { c.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      try { c.focus({ preventScroll: true }); } catch (_) { /* ignore */ }
      e.preventDefault();
    });
    c.addEventListener('pointermove', (e) => {
      const rect = c.getBoundingClientRect();
      this.hover = true;
      this.hoverX = ((e.clientX - rect.left) / Math.max(1, rect.width) - 0.5) * 2;
      this.hoverY = ((e.clientY - rect.top) / Math.max(1, rect.height) - 0.5) * 2;
      if (!this.dragging || e.pointerId !== this.pointerId) return;
      const dx = e.clientX - this.lastX;
      const dy = e.clientY - this.lastY;
      this.lastX = e.clientX;
      this.lastY = e.clientY;
      this.moved += Math.abs(dx) + Math.abs(dy);
      this.targetYaw += dx * 0.008;
      this.targetPitch = Math.max(-1.32, Math.min(1.32, this.targetPitch + dy * 0.006));
      this.velYaw = dx * 0.008;
      this.velPitch = dy * 0.006;
      if (this.moved > 4) this.pulse = Math.max(this.pulse, 0.18);
    });
    const end = (e) => {
      if (!this.dragging) return;
      if (e && e.pointerId !== undefined && e.pointerId !== this.pointerId) return;
      this.dragging = false;
      this.pointerId = null;
      try { c.releasePointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      if (this.moved < 6 && performance.now() - this.downT < 420) {
        this.pulse = 1;
        this.velYaw += (Math.random() - 0.5) * 0.05;
      }
    };
    c.addEventListener('pointerup', end);
    c.addEventListener('pointercancel', end);
    c.addEventListener('pointerleave', () => { this.hover = false; });
    c.addEventListener('wheel', (e) => {
      e.preventDefault();
      this.targetZoom = Math.max(0.76, Math.min(1.38, this.targetZoom - Math.sign(e.deltaY) * 0.07));
    }, { passive: false });
    c.addEventListener('dblclick', () => {
      this.targetYaw = this.opts.yaw ?? 0.42;
      this.targetPitch = this.opts.pitch ?? -0.42;
      this.targetZoom = 1;
      this.pulse = 0.6;
    });
    c.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowLeft') { e.preventDefault(); this.targetYaw -= 0.22; }
      else if (e.key === 'ArrowRight') { e.preventDefault(); this.targetYaw += 0.22; }
      else if (e.key === 'ArrowUp') { e.preventDefault(); this.targetPitch = Math.max(-1.32, this.targetPitch - 0.14); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); this.targetPitch = Math.min(1.32, this.targetPitch + 0.14); }
      else if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); this.pulse = 1; }
      else if (e.key === '0') {
        e.preventDefault();
        this.targetYaw = this.opts.yaw ?? 0.42;
        this.targetPitch = this.opts.pitch ?? -0.42;
        this.targetZoom = 1;
      }
    });
  }

  frame(now) {
    this.raf = requestAnimationFrame((t) => this.frame(t));
    const dt = Math.min(0.05, Math.max(0.001, (now - this.lastT) / 1000));
    this.lastT = now;
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (this.w !== rect.width || this.h !== rect.height || this.dpr !== dpr) {
      this.w = rect.width;
      this.h = rect.height;
      this.dpr = dpr;
      this.canvas.width = Math.round(rect.width * dpr);
      this.canvas.height = Math.round(rect.height * dpr);
    }

    if (!this.dragging) {
      const spin = this.reduced ? 0.015 : this.spinSpeed;
      if (this.autoSpin) this.targetYaw += dt * spin * (1 + this.pulse * 2.2);
      if (Math.abs(this.velYaw) > 0.00004 || Math.abs(this.velPitch) > 0.00004) {
        this.targetYaw += this.velYaw;
        this.targetPitch = Math.max(-1.32, Math.min(1.32, this.targetPitch + this.velPitch));
        const damp = Math.pow(0.9, dt * 60);
        this.velYaw *= damp;
        this.velPitch *= damp;
      }
    }
    const follow = 1 - Math.exp(-dt * (this.dragging ? 20 : 9));
    this.yaw += (this.targetYaw - this.yaw) * follow;
    this.pitch += (this.targetPitch - this.pitch) * follow;
    this.zoom += (this.targetZoom - this.zoom) * (1 - Math.exp(-dt * 10));
    this.smoothHoverX += (this.hoverX - this.smoothHoverX) * (1 - Math.exp(-dt * 6));
    this.smoothHoverY += (this.hoverY - this.smoothHoverY) * (1 - Math.exp(-dt * 6));
    this.pulse *= Math.exp(-dt * 2.4);
    if (this.pulse < 0.002) this.pulse = 0;
    this.draw(now / 1000);
  }

  draw(t) {
    const ctx = this.ctx;
    const w = this.w;
    const h = this.h;
    if (!ctx || w < 2 || h < 2) return;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    if (this.layout === 'login') {
      if (w >= 980) {
        this.cx = w * 0.19;
        this.cy = h * 0.5;
        this.scale = Math.min(w * 0.19, h * 0.3, 230) * this.zoom;
      } else {
        this.cx = w * 0.5;
        this.cy = h * 0.42;
        this.scale = Math.min(w * 0.42, h * 0.28, 190) * this.zoom;
      }
    } else {
      this.cx = w / 2;
      this.cy = h / 2;
      this.scale = Math.min(w, h) * 0.36 * this.zoom;
    }

    const yaw = this.yaw + this.smoothHoverX * 0.16;
    const pitch = this.pitch + this.smoothHoverY * 0.1;
    const cx = this.cx;
    const cy = this.cy;

    // Ambient halo
    const haloR = Math.min(w, h) * (0.3 + this.pulse * 0.1) * this.zoom;
    const halo = ctx.createRadialGradient(cx, cy, 0, cx, cy, Math.max(20, haloR * 1.5));
    halo.addColorStop(0, `rgba(242,134,92,${0.1 + this.pulse * 0.12})`);
    halo.addColorStop(0.45, `rgba(139,156,255,${0.055 + this.pulse * 0.05})`);
    halo.addColorStop(1, 'rgba(11,13,19,0)');
    ctx.fillStyle = halo;
    ctx.beginPath();
    ctx.arc(cx, cy, Math.max(20, haloR * 1.5), 0, Math.PI * 2);
    ctx.fill();

    // Dust
    for (const d of this.dust) {
      const ang = t * 0.05 * d.sp;
      const ca = Math.cos(ang);
      const sa = Math.sin(ang);
      const x = d.x * ca + d.z * sa;
      const z = -d.x * sa + d.z * ca;
      const p = this.project(x, d.y, z, yaw, pitch);
      const tw = 0.6 + 0.4 * Math.sin(t * 1.3 + d.tw);
      ctx.fillStyle = `rgba(185,195,255,${(d.a * tw).toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(p.x, p.y, Math.max(0.4, d.size * p.s), 0, Math.PI * 2);
      ctx.fill();
    }

    // Orbit rings
    const segments = 72;
    ctx.lineCap = 'round';
    for (const ring of this.rings) {
      ctx.lineWidth = this.layout === 'hero' ? 1.1 : 1.25;
      for (let i = 0; i < segments; i++) {
        const a0 = (i / segments) * Math.PI * 2;
        const a1 = ((i + 1) / segments) * Math.PI * 2;
        const p0 = this.ringPoint(ring, a0, yaw, pitch);
        const p1 = this.ringPoint(ring, a1, yaw, pitch);
        const z = (p0.z + p1.z) / 2;
        const depth = 1 - Math.min(1, Math.max(0, (z + 0.9) / 1.8));
        const alpha = 0.13 + depth * 0.3;
        ctx.strokeStyle = `rgba(${ring.col[0]},${ring.col[1]},${ring.col[2]},${alpha.toFixed(3)})`;
        ctx.beginPath();
        ctx.moveTo(p0.x, p0.y);
        ctx.lineTo(p1.x, p1.y);
        ctx.stroke();
      }
    }

    // Pulse wave
    if (this.pulse > 0.01) {
      const k = 1 - this.pulse;
      const r = (0.24 + k * 1.12) * this.scale;
      ctx.strokeStyle = `rgba(255,208,172,${(this.pulse * 0.45).toFixed(3)})`;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.stroke();
    }

    // Nucleus (far first)
    const coreGlow = ctx.createRadialGradient(cx, cy, 0, cx, cy, Math.max(8, 34 * this.zoom * (this.scale / 85)));
    coreGlow.addColorStop(0, `rgba(255,224,196,${(0.42 + this.pulse * 0.35).toFixed(3)})`);
    coreGlow.addColorStop(0.55, 'rgba(242,134,92,0.16)');
    coreGlow.addColorStop(1, 'rgba(242,134,92,0)');
    ctx.fillStyle = coreGlow;
    ctx.beginPath();
    ctx.arc(cx, cy, Math.max(8, 34 * this.zoom * (this.scale / 85)), 0, Math.PI * 2);
    ctx.fill();

    const nucleons = this.nucleus
      .map((n) => {
        const x = n.x;
        const y = n.y * Math.cos(t * 0.35) - n.z * Math.sin(t * 0.35);
        const z = n.y * Math.sin(t * 0.35) + n.z * Math.cos(t * 0.35);
        return { n, p: this.project(x, y, z, yaw, pitch) };
      })
      .sort((a, b) => b.p.z - a.p.z);
    for (const item of nucleons) {
      const n = item.n;
      const p = item.p;
      const r = Math.max(1.2, n.r * this.scale * p.s);
      ctx.fillStyle = `rgba(${n.col[0]},${n.col[1]},${n.col[2]},0.18)`;
      ctx.beginPath();
      ctx.arc(p.x, p.y, r * 2.1, 0, Math.PI * 2);
      ctx.fill();
      const g = ctx.createRadialGradient(p.x - r * 0.35, p.y - r * 0.35, r * 0.1, p.x, p.y, r);
      g.addColorStop(0, 'rgba(255,255,255,0.95)');
      g.addColorStop(0.35, `rgba(${n.col[0]},${n.col[1]},${n.col[2]},1)`);
      g.addColorStop(1, `rgba(${Math.round(n.col[0] * 0.55)},${Math.round(n.col[1] * 0.55)},${Math.round(n.col[2] * 0.55)},0.95)`);
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
      ctx.fill();
    }

    // Electrons with trails
    const speedMul = (this.reduced ? 0.25 : 1) * (1 + this.pulse * 1.5);
    for (const ring of this.rings) {
      const angle = ring.phase + t * ring.speed * speedMul;
      const dir = Math.sign(ring.speed) || 1;
      for (let k = 7; k >= 1; k--) {
        const pp = this.ringPoint(ring, angle - dir * k * 0.045, yaw, pitch);
        const a = 0.26 * (1 - k / 8);
        ctx.fillStyle = `rgba(${ring.col[0]},${ring.col[1]},${ring.col[2]},${a.toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(pp.x, pp.y, Math.max(0.8, 2.4 * pp.s * (1 - k / 10)), 0, Math.PI * 2);
        ctx.fill();
      }
      const p = this.ringPoint(ring, angle, yaw, pitch);
      const er = Math.max(2, 0.05 * this.scale * p.s);
      ctx.save();
      ctx.shadowColor = `rgba(${ring.col[0]},${ring.col[1]},${ring.col[2]},0.95)`;
      ctx.shadowBlur = 14;
      ctx.fillStyle = `rgba(${ring.col[0]},${ring.col[1]},${ring.col[2]},0.9)`;
      ctx.beginPath();
      ctx.arc(p.x, p.y, er * 1.15, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = 'rgba(255,255,255,0.96)';
      ctx.beginPath();
      ctx.arc(p.x, p.y, er * 0.48, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }
}

// ---------------------------------------------------------------------------
// Transcript rendering
// ---------------------------------------------------------------------------
function scrollToEnd() {
  requestAnimationFrame(() => {
    if (els.transcript) els.transcript.scrollTop = els.transcript.scrollHeight;
  });
}

function updateHero() {
  if (!els.hero || !els.messages) return;
  els.hero.classList.toggle('hidden', els.messages.childElementCount > 0);
}

function addNotice(text, tone) {
  const t = NOTICE_GLYPH[tone] ? tone : 'info';
  els.messages.append(h('div', { class: `notice ${t}` },
    h('span', { class: 'ng', text: NOTICE_GLYPH[t] }),
    h('span', { class: 'nt', text: String(text) })));
  scrollToEnd();
}

function addUserMessage(text) {
  els.messages.append(h('div', { class: 'msg-user' },
    h('span', { class: 'ug', text: '❯' }),
    h('span', { class: 'u-text', text: String(text) })));
  updateHero();
  scrollToEnd();
}

function addAssistantMessage(markdown) {
  const body = h('div', { class: 'assistant-body' });
  body.innerHTML = renderMarkdown(markdown);
  const node = h('div', { class: 'msg-assistant' },
    h('div', { class: 'assistant-head' },
      h('span', { class: 'ag', text: '⏺' }),
      h('span', { class: 'an', text: 'NEUTRON' })),
    body);
  els.messages.append(node);
  scrollToEnd();
}

function addAgentNote(text) {
  els.messages.append(h('div', { class: 'agent-note' },
    h('span', { class: 'ng', text: '◈' }),
    h('span', { class: 'nt', text: clip(flat(text), 500) })));
  scrollToEnd();
}

function addErrorCard(lines) {
  const card = h('div', { class: 'error-card' });
  card.append(h('div', { class: 'et', text: '✗ Error' }));
  const arr = Array.isArray(lines) ? lines : [lines];
  arr.forEach((line) => card.append(h('div', { class: 'el', text: String(line) })));
  els.messages.append(card);
  scrollToEnd();
}

// --- Streaming assistant bubble ---------------------------------------------
function resetStreamState() {
  if (state.streamRaf) {
    cancelAnimationFrame(state.streamRaf);
    state.streamRaf = null;
  }
  if (state.streamEl) state.streamEl.remove();
  state.streamEl = null;
  state.streamBody = null;
  state.streamBuf = '';
}

function ensureStreamBubble() {
  if (state.streamEl) return;
  updateHero();
  const body = h('div', { class: 'assistant-body streaming-body' });
  const node = h('div', { class: 'msg-assistant streaming' },
    h('div', { class: 'assistant-head' },
      h('span', { class: 'ag', text: '⏺' }),
      h('span', { class: 'an', text: 'NEUTRON' })),
    body);
  els.messages.append(node);
  state.streamEl = node;
  state.streamBody = body;
}

function appendToken(text) {
  const piece = String(text || '');
  if (!piece) return;
  ensureStreamBubble();
  state.streamBuf += piece;
  if (state.phase === 'thinking' || state.phase === 'tools') setPhase('answering', 'Answering');
  if (state.streamRaf) return;
  state.streamRaf = requestAnimationFrame(() => {
    state.streamRaf = null;
    if (state.streamBody) state.streamBody.textContent = state.streamBuf;
    scrollToEnd();
  });
}

function finalizeStream(markdown, role) {
  if (state.streamRaf) {
    cancelAnimationFrame(state.streamRaf);
    state.streamRaf = null;
  }
  const el = state.streamEl;
  const body = state.streamBody;
  const source = (markdown !== undefined && markdown !== null && markdown !== '')
    ? String(markdown)
    : state.streamBuf;
  state.streamEl = null;
  state.streamBody = null;
  state.streamBuf = '';
  if (!el) return false;
  if (role === 'agent_note') {
    el.remove();
    addAgentNote(source);
    return true;
  }
  el.classList.remove('streaming');
  body.classList.remove('streaming-body');
  body.innerHTML = renderMarkdown(source);
  scrollToEnd();
  return true;
}

// --- Tool cards ------------------------------------------------------------
function normalizeToolStatus(status) {
  if (status === 'ok' || status === 'success') return 'ok';
  if (status === 'running') return 'running';
  return 'error';
}

function collapsedLimit(name) {
  return (name === 'send_email' || FS_TOOLS.has(name)) ? TOOL_COLLAPSED_PANEL : TOOL_COLLAPSED;
}

function renderToolCard(card) {
  const head = card.head;
  head.replaceChildren();
  head.append(
    h('span', { class: 'tg', text: '⏺' }),
    h('span', { class: 'tn', text: card.name }),
  );
  const argsText = card.args && Object.keys(card.args).length ? clip(JSON.stringify(card.args), 140) : '';
  if (argsText) head.append(h('span', { class: 'targs', text: `(${argsText})` }));

  const expandable = card.status !== 'running' && card.content.length > collapsedLimit(card.name);
  if (card.status === 'running') {
    head.append(h('span', { class: 'tstate', text: 'running…' }));
  } else if (card.status === 'error') {
    head.append(h('span', { class: 'tstate', text: 'failed' }));
  } else if (expandable) {
    head.append(h('span', { class: 'tstate', text: card.expanded ? '▾ collapse' : '▸ expand' }));
  } else {
    head.append(h('span', { class: 'tstate', text: 'done' }));
  }
  card.el.classList.toggle('expandable', expandable);
  head.classList.toggle('clickable', expandable);
  head.onclick = expandable ? () => {
    card.expanded = !card.expanded;
    card.el.classList.toggle('expanded', card.expanded);
    renderToolCard(card);
  } : null;

  const r = card.result;
  r.replaceChildren();
  r.classList.toggle('waiting', card.status === 'running');
  r.classList.toggle('error', card.status === 'error');
  r.append(h('span', { class: 'trg', text: '⎿' }));
  if (card.status === 'running') {
    r.append(h('span', { class: 'tr-text', text: 'waiting for result…' }));
    return;
  }
  if (card.name === 'browser_screenshot') {
    r.append(h('span', { class: 'tr-text', text: `screenshot captured (${card.content.length.toLocaleString()} chars of JSON)` }));
    return;
  }
  let shown;
  if (card.expanded) {
    shown = clip(card.content, TOOL_EXPANDED);
  } else {
    const limit = collapsedLimit(card.name);
    shown = (card.content.length > limit || card.content.includes('\n'))
      ? clip(flat(card.content), limit)
      : card.content;
  }
  r.append(h('span', { class: 'tr-text', text: shown }));
  if (card.expanded) {
    const remaining = card.content.length - shown.length;
    if (remaining > 0) {
      r.append(h('span', { class: 'tr-text', text: `\n… ${remaining.toLocaleString()} more char(s) not shown` }));
    }
  }
}

function addRecentTool(name, status) {
  state.recentTools.push([name, status]);
  if (state.recentTools.length > 8) state.recentTools.splice(0, state.recentTools.length - 8);
  renderActivity();
}

function updateRecentTool(name, status) {
  for (let i = state.recentTools.length - 1; i >= 0; i--) {
    if (state.recentTools[i][0] === name && state.recentTools[i][1] === 'running') {
      state.recentTools[i][1] = status;
      break;
    }
  }
  renderActivity();
}

function addToolCard(name, args, opts) {
  const options = opts || {};
  const live = options.live !== false;
  const status = normalizeToolStatus(options.status || 'running');
  const card = {
    id: options.id || '',
    name: String(name || 'tool'),
    args: (args && typeof args === 'object') ? args : {},
    status,
    content: String(options.content || ''),
    expanded: false,
  };
  card.head = h('div', { class: 'tool-head' });
  card.result = h('div', { class: 'tool-result' });
  card.el = h('div', { class: 'tool-card ' + status }, card.head, card.result);
  renderToolCard(card);
  els.messages.append(card.el);
  if (live) {
    if (status === 'running') state.pendingCards.push(card);
    addRecentTool(card.name, status);
  }
  scrollToEnd();
  return card;
}

function completeTool(id, name, status, content) {
  let card = null;
  if (id) {
    const idx = state.pendingCards.findIndex((c) => c.id && c.id === id);
    if (idx >= 0) card = state.pendingCards.splice(idx, 1)[0];
  }
  if (!card) {
    const idx = state.pendingCards.findIndex((c) => c.name === name);
    if (idx >= 0) card = state.pendingCards.splice(idx, 1)[0];
  }
  if (!card && state.pendingCards.length) card = state.pendingCards.shift();
  if (!card) {
    card = {
      id: id || '',
      name: String(name || 'tool'),
      args: {},
      status: 'running',
      content: '',
      expanded: false,
      head: h('div', { class: 'tool-head' }),
      result: h('div', { class: 'tool-result' }),
    };
    card.el = h('div', { class: 'tool-card' }, card.head, card.result);
    els.messages.append(card.el);
  }
  card.status = normalizeToolStatus(status || 'success');
  card.content = String(content || '');
  card.expanded = false;
  card.el.classList.remove('running', 'expanded', 'ok', 'error');
  card.el.classList.add(card.status);
  renderToolCard(card);
  updateRecentTool(card.name, card.status);
  scrollToEnd();
}

function failPendingCards(reason) {
  for (const card of state.pendingCards) {
    card.status = 'error';
    card.content = card.content || reason || 'Tool did not finish.';
    card.el.classList.remove('running', 'ok', 'error');
    card.el.classList.add('error');
    renderToolCard(card);
    updateRecentTool(card.name, 'error');
  }
  state.pendingCards = [];
}

function renderEntry(entry) {
  if (!entry || typeof entry !== 'object') return;
  switch (entry.role) {
    case 'user':
      addUserMessage(entry.text || '');
      break;
    case 'assistant':
      addAssistantMessage(entry.text || '');
      break;
    case 'agent_note':
      addAgentNote(entry.text || '');
      break;
    case 'tool':
      addToolCard(entry.name, entry.args || {}, {
        id: entry.id || '',
        status: entry.status === 'running' ? 'error' : entry.status,
        content: entry.content || '',
        live: false,
      });
      break;
    case 'notice':
      addNotice(entry.text || '', entry.tone || 'info');
      break;
    case 'error':
      addErrorCard(entry.lines || []);
      break;
    default:
      break;
  }
}

function renderTranscript(chat) {
  resetStreamState();
  state.pendingCards = [];
  els.messages.replaceChildren();
  const entries = Array.isArray(chat && chat.transcript) ? chat.transcript : [];
  for (const entry of entries) renderEntry(entry);
  resetStreamState();
  updateHero();
  if (entries.length) scrollToEnd();
}

// ---------------------------------------------------------------------------
// Chat management
// ---------------------------------------------------------------------------
function applyChatResult(res, opts) {
  const options = opts || {};
  const changed = res.active_id !== state.activeId;
  if (Array.isArray(res.chats)) state.chats = res.chats;
  state.activeId = res.active_id || state.activeId;
  if (res.chat) {
    state.activeChat = res.chat;
    renderTranscript(res.chat);
  }
  if (changed && options.resetTools !== false) {
    state.recentTools = [];
    renderActivity();
  }
  renderChatList();
  renderTopbar();
}

function applyLocalTitle(chatId, title) {
  if (!title) return;
  for (const c of state.chats) {
    if (c.id === chatId) c.title = title;
  }
  if (state.activeChat && state.activeChat.id === chatId) state.activeChat.title = title;
  renderChatList();
  renderTopbar();
}

function renderChatList() {
  if (!els.chatList) return;
  els.chatList.replaceChildren();
  if (!state.chats.length) {
    els.chatList.append(h('div', { class: 'chat-empty', text: 'No chats yet.' }));
    return;
  }
  for (const chat of state.chats) {
    const active = chat.id === state.activeId;
    const titleSpan = h('span', { class: 'ci-title', text: chat.title || 'New chat' });
    const item = h('div', {
      class: 'chat-item' + (active ? ' active' : ''),
      'data-id': chat.id,
      title: chat.title || 'New chat',
      role: 'button',
      tabindex: '0',
    },
      h('span', { class: 'ci-dot', text: '◈' }),
      titleSpan,
      h('span', { class: 'ci-actions' },
        h('button', {
          type: 'button', class: 'ci-btn ren', title: 'Rename chat', 'aria-label': 'Rename chat', text: '✎',
          onClick: (e) => { e.stopPropagation(); startRenameChat(chat, titleSpan); },
        }),
        h('button', {
          type: 'button', class: 'ci-btn del', title: 'Delete chat', 'aria-label': 'Delete chat', text: '×',
          onClick: (e) => { e.stopPropagation(); requestDeleteChat(chat); },
        })));
    item.addEventListener('click', () => switchChat(chat.id));
    item.addEventListener('keydown', (e) => {
      if (e.target !== item) return;
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        switchChat(chat.id);
      }
    });
    els.chatList.append(item);
  }
}

function startRenameChat(chat, titleSpan) {
  if (state.busy) {
    addNotice('Wait for the current reply to finish before renaming chats.', 'warn');
    return;
  }
  const item = titleSpan.closest('.chat-item');
  if (!item || item.querySelector('.ci-rename-input')) return;
  const input = h('input', {
    type: 'text', class: 'ci-rename-input', maxlength: '80', spellcheck: 'false', 'aria-label': 'Chat title',
  });
  input.value = chat.title || '';
  titleSpan.replaceWith(input);
  const actions = item.querySelector('.ci-actions');
  if (actions) actions.style.display = 'none';
  input.focus();
  input.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const next = input.value.trim();
    if (save && next && next !== chat.title) {
      await renameChat(chat.id, next);
    } else {
      renderChatList();
    }
  };
  input.addEventListener('click', (e) => e.stopPropagation());
  input.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  });
  input.addEventListener('blur', () => finish(true));
}

async function renameChat(id, title) {
  const res = await apiCall('rename_chat', id, title);
  if (!res || !res.ok) {
    addNotice((res && res.error) || 'Could not rename chat.', 'warn');
    renderChatList();
    return;
  }
  if (Array.isArray(res.chats)) state.chats = res.chats;
  if (res.title) applyLocalTitle(id, res.title);
  renderChatList();
  renderTopbar();
}

function openConfirm(opts) {
  return new Promise((resolve) => {
    if (state.confirm) return resolve(false);
    const backdrop = h('div', { class: 'modal-backdrop' });
    const dialog = h('div', { class: 'confirm-dialog', role: 'dialog', 'aria-modal': 'true' });
    const msg = h('div', { class: 'confirm-msg' });
    if (opts.messageNode) msg.append(opts.messageNode);
    else msg.append(String(opts.message || ''));
    const close = (val) => {
      if (state.confirm !== handle) return;
      state.confirm = null;
      backdrop.remove();
      document.removeEventListener('keydown', onKey, true);
      resolve(val);
      focusInput();
    };
    const onKey = (e) => {
      if (state.confirm !== handle) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        close(false);
      } else if (e.key === 'Enter') {
        e.preventDefault();
        e.stopImmediatePropagation();
        close(true);
      }
    };
    const handle = { close };
    dialog.append(
      h('div', { class: 'confirm-title', text: opts.title || 'Are you sure?' }),
      msg,
      h('div', { class: 'confirm-actions' },
        h('button', { type: 'button', class: 'btn ghost', text: opts.cancelLabel || 'Cancel', onClick: () => close(false) }),
        h('button', {
          type: 'button',
          class: 'btn ' + (opts.danger ? 'danger' : 'primary'),
          text: opts.confirmLabel || 'Confirm',
          onClick: () => close(true),
        })));
    backdrop.append(dialog);
    backdrop.addEventListener('mousedown', (e) => { if (e.target === backdrop) close(false); });
    state.confirm = handle;
    els.modalRoot.append(backdrop);
    document.addEventListener('keydown', onKey, true);
    const primary = dialog.querySelector('.btn.danger, .btn.primary');
    if (primary) primary.focus();
  });
}

async function requestDeleteChat(chat) {
  if (state.busy) {
    addNotice('Wait for the current reply to finish before deleting chats.', 'warn');
    return;
  }
  const msg = h('span', {}, 'Delete ', h('b', { text: `"${chat.title || 'New chat'}"` }), '? This removes the chat and its messages from Neutron. This cannot be undone.');
  const ok = await openConfirm({
    title: 'Delete chat?',
    messageNode: msg,
    confirmLabel: 'Delete',
    danger: true,
  });
  if (!ok) return;
  const res = await apiCall('delete_chat', chat.id);
  if (!res || !res.ok) {
    addNotice((res && res.error) || 'Could not delete that chat.', 'warn');
    return;
  }
  resetStreamState();
  resetPalette();
  if (res.active_id !== state.activeId) {
    setInputValue('');
    resetHistoryNav();
  }
  applyChatResult(res);
  focusInput();
}

async function newChat() {
  if (!state.bo) return;
  if (state.busy) {
    addNotice('Wait for the current reply to finish before starting a new chat.', 'warn');
    return;
  }
  const res = await apiCall('new_chat');
  if (!res || !res.ok) {
    addNotice((res && res.error) || 'Could not start a new chat.', 'warn');
    return;
  }
  resetStreamState();
  resetPalette();
  setInputValue('');
  resetHistoryNav();
  state.recentTools = [];
  applyChatResult(res);
  focusInput();
}

async function switchChat(id) {
  if (!state.bo) return;
  if (state.busy) {
    if (id !== state.activeId) addNotice('Wait for the current reply to finish before switching chats.', 'warn');
    return;
  }
  if (id === state.activeId) { focusInput(); return; }
  const res = await apiCall('open_chat', id);
  if (!res || !res.ok) {
    addNotice((res && res.error) || 'Could not open that chat.', 'warn');
    return;
  }
  resetStreamState();
  resetPalette();
  setInputValue('');
  resetHistoryNav();
  state.recentTools = [];
  applyChatResult(res);
  renderActivity();
  focusInput();
}

async function clearTranscript() {
  if (state.busy) return;
  const res = await apiCall('clear_transcript');
  if (!res || !res.ok) {
    addNotice((res && res.error) || 'Could not clear this chat.', 'warn');
    return;
  }
  resetStreamState();
  state.recentTools = [];
  applyChatResult(res);
  renderActivity();
  focusInput();
}

// ---------------------------------------------------------------------------
// Chrome: topbar, status, sidebars, session, activity, keys
// ---------------------------------------------------------------------------
function elapsedSec() {
  return Math.max(0, (performance.now() - state.phaseSince) / 1000);
}

function renderHeroCopy() {
  if (!state.bo || !els.heroTitle) return;
  const name = String(state.bo.username || '').trim();
  els.heroTitle.replaceChildren();
  if (name) {
    els.heroTitle.append('Welcome back, ', h('b', { text: name.toUpperCase() }), '.');
  } else {
    els.heroTitle.textContent = 'Welcome to Neutron.';
  }
  const bits = [];
  if (state.bo.model) bits.push(state.bo.model);
  if (state.bo.provider) bits.push(state.bo.provider);
  bits.push(`${state.bo.tools_total || 0} tools ready`);
  els.heroSub.textContent = bits.join(' · ');
}

function renderTopbar() {
  if (!state.bo) return;
  const summary = state.chats.find((c) => c.id === state.activeId);
  const title = (summary && summary.title) || (state.activeChat && state.activeChat.title) || 'New chat';
  if (els.topTitle) {
    els.topTitle.textContent = title;
    els.topTitle.title = title;
  }
  if (els.topModel) els.topModel.textContent = state.bo.model || '';
  if (els.topProvider) els.topProvider.textContent = state.bo.provider || '';
  if (els.topDot) {
    els.topDot.classList.toggle('busy', state.phase !== 'idle' && state.phase !== 'approval');
    els.topDot.classList.toggle('approval', state.phase === 'approval');
  }
  if (els.topPanel) els.topPanel.title = state.sidebarVisible ? 'Hide session panel (Ctrl+O)' : 'Show session panel (Ctrl+O)';
  if (els.chatToggle) els.chatToggle.title = state.chatSidebarVisible ? 'Hide chat list (Ctrl+B)' : 'Show chat list (Ctrl+B)';
}

function toggleSidebar() {
  if (!state.bo) return;
  state.sidebarPref = !state.sidebarVisible;
  applySidebarVisibility();
}

function applySidebarVisibility() {
  const width = window.innerWidth;
  if (state.sidebarPref === null) {
    state.sidebarVisible = width >= 1120;
  } else {
    state.sidebarVisible = state.sidebarPref && width >= 880;
  }
  if (els.sidebar) els.sidebar.classList.toggle('hidden', !state.sidebarVisible);
  renderTopbar();
}

function toggleChatSidebar() {
  if (!state.bo) return;
  state.chatSidebarPref = !state.chatSidebarVisible;
  applyChatSidebarVisibility();
}

function applyChatSidebarVisibility() {
  if (!els.chatSidebar) return;
  if (state.chatSidebarPref === null) {
    state.chatSidebarVisible = window.innerWidth >= 760;
  } else {
    state.chatSidebarVisible = state.chatSidebarPref && window.innerWidth >= 620;
  }
  els.chatSidebar.classList.toggle('hidden', !state.chatSidebarVisible);
  renderTopbar();
}

function setPhase(phase, label) {
  if (phase !== state.phase) state.phaseSince = performance.now();
  state.phase = phase;
  state.phaseLabel = label || '';
  if (phase === 'idle') state.spinnerIndex = 0;
  renderStatus();
  renderActivity();
  renderTopbar();
}

function renderStatus() {
  const s = els.status;
  if (!s || !state.bo) return;
  s.className = state.phase === 'idle' ? 'idle' : (state.phase === 'approval' ? 'approval' : 'busy');
  s.replaceChildren();
  if (state.phase === 'idle') {
    s.append(
      h('span', { class: 'st-dot', text: '●' }),
      h('span', { class: 'st-label', text: 'Ready' }));
    return;
  }
  if (state.phase === 'approval') {
    s.append(
      h('span', { class: 'st-dot', text: '◆' }),
      h('span', { class: 'st-label', text: state.phaseLabel || 'Waiting for your approval' }),
      h('span', { class: 'st-elapsed', text: `${elapsedSec().toFixed(1)}s` }));
    return;
  }
  const label = state.phaseLabel || { thinking: 'Thinking', answering: 'Answering', tools: 'Running tools' }[state.phase] || 'Working';
  s.append(
    h('span', { class: 'st-spin', text: SPINNER[state.spinnerIndex % SPINNER.length] }),
    h('span', { class: 'st-label', text: label }),
    h('span', { class: 'st-elapsed', text: `${elapsedSec().toFixed(1)}s` }));
}

function sideTitle(text, extra) {
  return h('div', { class: 'side-title' },
    h('span', { text }),
    extra !== undefined && extra !== null && extra !== '' ? h('span', { class: 'st-count', text: String(extra) }) : null);
}

function renderSession() {
  const bo = state.bo;
  if (!bo) return;
  const kv = h('div', { class: 'kv' });
  const row = (k, v, cls) => {
    kv.append(
      h('span', { class: 'k', text: k }),
      h('span', { class: 'v' + (cls ? ' ' + cls : ''), text: String(v) }));
  };
  if (bo.username) row('User', String(bo.username).toUpperCase(), 'user');
  row('Model', bo.model || '—');
  row('Provider', bo.provider || '—', 'accent');
  row('Tools', String(bo.tools_total || 0), 'tools');
  row('Memory', 'Postgres · persistent');
  row('Approval', bo.approvals_on ? 'human-in-the-loop' : 'auto', bo.approvals_on ? 'ok' : 'warn');
  row('Email', bo.email_mode === 'dry_run' ? 'dry run · safe' : 'SMTP live', bo.email_mode === 'dry_run' ? 'ok' : 'warn');
  els.sideSession.replaceChildren(sideTitle('Session'), kv);
  if (els.sideUser) {
    els.sideUser.textContent = bo.username ? String(bo.username).toUpperCase() : '';
  }
}

function renderActivity() {
  if (!els.sideActivity || !state.bo) return;
  let phaseText;
  if (state.phase === 'idle') phaseText = 'Idle — ready for a message';
  else if (state.phase === 'approval') phaseText = `Awaiting approval · ${elapsedSec().toFixed(1)}s`;
  else phaseText = `${state.phaseLabel || 'Working'} · ${elapsedSec().toFixed(1)}s`;
  const wrap = h('div');
  wrap.append(h('div', { class: 'activity-phase', text: phaseText }));
  if (!state.recentTools.length) {
    wrap.append(h('div', { class: 'activity-empty', text: 'No tool calls yet.' }));
  } else {
    const list = h('div', { class: 'activity-list' });
    const shown = state.recentTools.slice(-5).reverse();
    for (const [name, status] of shown) {
      const g = { running: '◐', ok: '✓', error: '✗' }[status] || '·';
      const cls = status === 'ok' || status === 'error' ? ' ' + status : '';
      list.append(h('div', { class: 'activity-item' + cls },
        h('span', { class: 'ai-dot', text: g }),
        h('span', { class: 'ai-name', text: clip(name, 28) })));
    }
    wrap.append(list);
  }
  els.sideActivity.replaceChildren(sideTitle('Activity'), wrap);
}

function renderKeys() {
  const rows = [
    ['/', 'commands'],
    ['Enter', 'send'],
    ['Shift+Enter', 'new line'],
    ['↑ / ↓', 'history'],
    ['Ctrl+N', 'new chat'],
    ['Ctrl+B', 'chat list'],
    ['Ctrl+O', 'session panel'],
    ['Ctrl+Q', 'quit'],
  ];
  const grid = h('div', { class: 'keys-grid' });
  rows.forEach(([k, d]) => grid.append(h('div', { class: 'key-row' },
    h('span', { class: 'key-cap', text: k }),
    h('span', { text: d }))));
  els.sideKeys.replaceChildren(sideTitle('Keys'), grid);
}

// ---------------------------------------------------------------------------
// Composer: input, palette, history
// ---------------------------------------------------------------------------
function focusInput() {
  if (state.exiting || state.busy || state.approval || state.help || state.confirm) return;
  if (!els.input || els.input.disabled) return;
  try { els.input.focus(); } catch (_) { /* ignore */ }
}

function autosize() {
  const ta = els.input;
  ta.style.height = 'auto';
  ta.style.height = Math.min(ta.scrollHeight, 176) + 'px';
}

function applyHistoryValue(value) {
  els.input.value = value;
  autosize();
  els.input.setSelectionRange(value.length, value.length);
  refreshPalette();
  syncComposer();
}

function setInputValue(value) {
  resetHistoryNav();
  applyHistoryValue(value);
}

function resetHistoryNav() {
  state.historyIndex = null;
  state.historyDraft = '';
}

function syncComposer() {
  if (!els.input || !els.composer || !els.sendBtn) return;
  const disabled = !state.bo || state.busy || !!state.approval || state.exiting;
  els.input.disabled = disabled;
  els.composer.classList.toggle('disabled', disabled);
  els.sendBtn.disabled = disabled || !els.input.value.trim();
}

function insertNewline() {
  const ta = els.input;
  const start = ta.selectionStart;
  const end = ta.selectionEnd;
  ta.setRangeText('\n', start, end, 'end');
  ta.dispatchEvent(new Event('input', { bubbles: true }));
}

function historyPrev() {
  if (!state.history.length) return null;
  if (state.historyIndex === null) {
    state.historyDraft = els.input.value;
    state.historyIndex = state.history.length - 1;
  } else if (state.historyIndex > 0) {
    state.historyIndex -= 1;
  }
  return state.history[state.historyIndex];
}

function historyNext() {
  if (state.historyIndex === null) return null;
  if (state.historyIndex < state.history.length - 1) {
    state.historyIndex += 1;
    return state.history[state.historyIndex];
  }
  state.historyIndex = null;
  return state.historyDraft;
}

function resetPalette() {
  state.paletteOpen = false;
  state.paletteItems = [];
  state.paletteIndex = 0;
  if (els.palette) {
    els.palette.classList.add('hidden');
    els.palette.replaceChildren();
  }
}

function refreshPalette() {
  if (!state.bo) return;
  if (state.busy) { resetPalette(); return; }
  const text = els.input.value;
  let matches = [];
  if (text.startsWith('/') && !/\s/.test(text)) {
    const low = text.toLowerCase();
    matches = (state.bo.commands || []).filter((c) => c.cmd.startsWith(low));
  }
  if (!matches.length) { resetPalette(); return; }
  const wasOpen = state.paletteOpen;
  state.paletteItems = matches;
  state.paletteOpen = true;
  if (!wasOpen) state.paletteIndex = 0;
  if (state.paletteIndex >= matches.length) state.paletteIndex = 0;
  renderPalette();
}

function renderPalette() {
  const box = els.palette;
  box.classList.remove('hidden');
  box.replaceChildren();
  state.paletteItems.forEach((item, i) => {
    const row = h('div', { class: 'palette-item' + (i === state.paletteIndex ? ' active' : '') },
      h('span', { class: 'palette-cmd', text: item.cmd }),
      h('span', { class: 'palette-desc', text: item.desc }));
    row.addEventListener('mousedown', (e) => { e.preventDefault(); acceptPalette(i); });
    box.append(row);
  });
}

function acceptPalette(index) {
  if (!state.paletteOpen || !state.paletteItems.length) return;
  const idx = index === undefined ? state.paletteIndex : index;
  const cmd = state.paletteItems[Math.max(0, Math.min(idx, state.paletteItems.length - 1))].cmd;
  resetPalette();
  els.input.value = '';
  autosize();
  syncComposer();
  executeCommand(cmd);
}

// ---------------------------------------------------------------------------
// Commands + submit
// ---------------------------------------------------------------------------
function executeCommand(cmd) {
  cmd = String(cmd || '').trim().toLowerCase();
  if (cmd === '/exit' || cmd === '/quit') {
    quitApp();
  } else if (cmd === '/help' || cmd === '/keys') {
    openHelp();
  } else if (cmd === '/new') {
    newChat();
  } else if (cmd === '/clear') {
    clearTranscript();
  } else if (cmd === '/sidebar') {
    toggleSidebar();
  }
}

function quitApp() {
  state.exiting = true;
  apiCall('quit');
}

async function submitInput() {
  if (state.busy || state.exiting || !state.bo) return;
  const raw = els.input.value;
  const text = raw.trim();
  if (!text) return;
  resetPalette();
  const low = text.toLowerCase();
  if (COMMAND_SET.has(low)) {
    els.input.value = '';
    autosize();
    resetHistoryNav();
    syncComposer();
    executeCommand(low);
    return;
  }
  if (state.history[state.history.length - 1] !== text) {
    state.history.push(text);
    if (state.history.length > 100) state.history.splice(0, state.history.length - 100);
  }
  els.input.value = '';
  autosize();
  resetHistoryNav();
  addUserMessage(text);
  state.busy = true;
  state.pendingCards = [];
  syncComposer();
  setPhase('thinking', 'Thinking');
  const res = await apiCall('send', text);
  if (!res || !res.ok) {
    state.busy = false;
    syncComposer();
    setPhase('idle');
    addNotice((res && res.error) || 'Could not send the message. Try again.', 'warn');
    focusInput();
    return;
  }
  if (res.chat_id && res.title) applyLocalTitle(res.chat_id, res.title);
}

// ---------------------------------------------------------------------------
// Approval dialogs (CLI-parity decisions live in desktop/decisions.py + bridge)
// ---------------------------------------------------------------------------
function menuOptions(p) {
  const action = String(p.action || 'FS_ACTION');
  const scope = p.scope_folder;
  const opts = [{ label: 'Yes, allow once', value: 'y', hint: null }];
  if (p.can_allow_session && scope) {
    opts.push({ label: `Yes, allow ${action} inside ${scope} for this session`, value: 'a', hint: 'resets on exit · never for DELETE' });
  } else if (p.can_allow_session) {
    opts.push({ label: `Yes, allow ${p.tool || action} for this session`, value: 'a', hint: 'resets on exit' });
  }
  if (p.edit_fields && p.edit_fields.length) opts.push({ label: 'Edit target path', value: 'e', hint: null });
  opts.push({ label: 'No, deny', value: 'n', hint: null });
  return opts;
}

function approvalTone(ap) {
  const p = ap.payload || {};
  const action = String(p.action || '');
  if (ap.kind === 'blocked' || ap.kind === 'typed') return 'danger';
  if (ap.kind === 'email') return 'brand';
  if (action === 'DELETE' || action === 'RUN_CODE' || p.risk_tier === 'DESTRUCTIVE') return 'danger';
  return 'warn';
}

function openApproval(payload, kind) {
  if (state.help) closeHelp();
  const ap = {
    payload: payload || {},
    kind: kind || 'email',
    view: { email: 'email_menu', blocked: 'blocked', typed: 'typed', fs: 'menu' }[kind] || 'menu',
    options: [],
    active: 0,
    originalArgs: Object.assign({}, (payload && payload.tool_args) || {}),
    editedArgs: null,
    fields: [],
  };
  state.approval = ap;
  try { els.input.blur(); } catch (_) { /* ignore */ }
  syncComposer();
  ap.backdrop = h('div', { class: 'modal-backdrop' });
  ap.dialog = h('div', { class: 'approval-dialog' });
  ap.backdrop.append(ap.dialog);
  els.modalRoot.append(ap.backdrop);
  renderApproval();
}

function closeApproval(res) {
  const ap = state.approval;
  if (!ap) return;
  ap.backdrop.remove();
  state.approval = null;
  if (res && res.notice) addNotice(res.notice.text, res.notice.tone);
  if (state.phase === 'approval') setPhase('thinking', 'Thinking');
  syncComposer();
  focusInput();
}

async function decide(promise) {
  const res = await promise;
  if (!res || !res.ok) return;
  if (res.edit) { enterEdit(res.payload); return; }
  closeApproval(res);
}

function enterEdit(payload) {
  const ap = state.approval;
  if (!ap) return;
  ap.payload = payload || ap.payload;
  ap.fields = Array.isArray(ap.payload.edit_fields) ? ap.payload.edit_fields.slice() : [];
  ap.view = 'edit';
  renderApproval();
}

async function submitEdit(values) {
  const res = await apiCall('apply_edit', values);
  if (!res || !res.ok) return;
  const ap = state.approval;
  if (!ap) return;
  if (res.edit === false) {
    ap.payload = res.payload;
    ap.editedArgs = res.edited_args;
    ap.view = 'menu';
    renderApproval();
  } else {
    closeApproval(res);
  }
}

async function chooseMenu(value) {
  const ap = state.approval;
  if (!ap) return;
  if (ap.view === 'email_menu') {
    if (value === 'y') { decide(apiCall('decide_email_send')); return; }
    ap.view = 'email_feedback';
    renderApproval();
    return;
  }
  if (value === 'e') {
    const res = await apiCall('decide_fs', 'e');
    if (res && res.ok && res.edit) enterEdit(res.payload);
    return;
  }
  decide(apiCall('decide_fs', value));
}

function headNode(title, chipText, chipTone, subtitle) {
  const iconCls = chipTone === 'danger' ? ' ad-icon danger' : (chipTone === 'brand' ? ' ad-icon email' : ' ad-icon');
  const icon = chipTone === 'danger' ? '✗' : (chipTone === 'brand' ? '✉' : '!');
  const pillCls = chipTone === 'danger' ? 'pill risk-high' : (chipTone === 'brand' ? 'pill email' : 'pill action');
  const titles = h('div', { class: 'ad-titles' });
  titles.append(h('div', { class: 'ad-title' }, title, ' ', h('span', { class: pillCls, text: chipText })));
  if (subtitle) titles.append(h('div', { class: 'ad-sub', text: subtitle }));
  return h('div', { class: 'ad-head' },
    h('span', { class: iconCls, text: icon }),
    titles);
}

function payloadRow(label, value, mono) {
  const row = h('div', { class: 'ad-row' });
  if (label) row.append(h('span', { class: 'ad-key', text: String(label).replace(/:\s*$/, '') }));
  row.append(h('span', { class: 'ad-val' + (mono ? ' mono' : ''), text: String(value) }));
  return row;
}

function payloadNodes(p, tone, skipWarnings) {
  const nodes = [];
  const meta = h('div', { class: 'ad-payload' });
  if (p.type === 'fs_permission') {
    meta.append(payloadRow('Action', String(p.action || 'FS_ACTION'), true));
    const labels = Array.isArray(p.path_labels) ? p.path_labels : [];
    (p.paths || []).forEach((path, i) => {
      const label = labels[i] || 'Path';
      meta.append(payloadRow(label, String(path), true));
    });
  } else {
    const lines = Array.isArray(p.summary) ? p.summary : [];
    lines.forEach((raw) => {
      const line = String(raw);
      if (line.startsWith('  ') || !line.includes(':')) {
        meta.append(payloadRow('', line));
      } else {
        const idx = line.indexOf(':');
        meta.append(payloadRow(line.slice(0, idx), line.slice(idx + 1).trim()));
      }
    });
  }
  if (meta.childNodes.length) nodes.push(meta);

  const preview = String(p.preview || '');
  if (preview.trim()) {
    nodes.push(h('pre', { class: 'ad-preview', text: preview.replace(/\n+$/, '') }));
  }
  const warnings = Array.isArray(p.warnings) ? p.warnings : [];
  if (warnings.length && !skipWarnings) {
    const w = h('div', { class: 'ad-warnings' });
    warnings.forEach((text) => {
      w.append(h('div', { class: 'ad-warning', text: '! ' + String(text) }));
    });
    nodes.push(w);
  }
  return nodes;
}

function emailNodes(ap) {
  const p = ap.payload;
  const nodes = [];
  const meta = h('div', { class: 'ad-payload' });
  meta.append(payloadRow('To', p.to || '—'));
  if (p.cc) meta.append(payloadRow('Cc', p.cc));
  meta.append(payloadRow('Subject', p.subject || '(no subject)'));
  nodes.push(meta);

  const body = String(p.body || '').replace(/\n+$/, '') || '(empty body)';
  nodes.push(h('div', { class: 'ad-preview-label', text: 'Message body' }));
  nodes.push(h('pre', { class: 'ad-preview', text: body }));

  const warnings = [];
  if (state.bo && state.bo.email_mode === 'dry_run') {
    warnings.push({ tone: 'info', text: 'EMAIL_MODE=dry_run — approving simulates the send; no real email is delivered.' });
  }
  (Array.isArray(p.warnings) ? p.warnings : []).forEach((w) => warnings.push({ tone: 'warn', text: String(w) }));
  if (warnings.length) {
    const wrap = h('div', { class: 'ad-warnings' });
    warnings.forEach(({ tone: wTone, text }) => wrap.append(h('div', { class: 'ad-warning', text: (wTone === 'info' ? '◈ ' : '! ') + text })));
    nodes.push(wrap);
  }
  return nodes;
}

function menuNode(ap) {
  const menu = h('div', { class: 'menu-list' });
  ap.options.forEach((opt, i) => {
    const item = h('div', { class: 'menu-item' + (i === ap.active ? ' active' : '') },
      h('span', { class: 'mi-num', text: String(i + 1) }),
      h('span', { class: 'mi-label', text: opt.label }),
      opt.hint ? h('span', { class: 'mi-hint', text: opt.hint }) : null);
    item.addEventListener('click', () => chooseMenu(opt.value));
    item.addEventListener('mouseenter', () => {
      if (ap.active !== i) {
        ap.active = i;
        menu.querySelectorAll('.menu-item').forEach((n, j) => n.classList.toggle('active', j === i));
      }
    });
    menu.append(item);
  });
  return menu;
}

function buttonRow(defs) {
  const row = h('div', { class: 'ad-actions' });
  defs.forEach((d) => {
    row.append(h('button', {
      type: 'button', class: 'btn ' + (d.cls || ''), text: d.label,
      onClick: () => d.onClick(),
    }));
  });
  return row;
}

function renderApproval() {
  const ap = state.approval;
  if (!ap) return;
  const p = ap.payload;
  const tone = approvalTone(ap);
  const d = ap.dialog;
  d.className = 'approval-dialog';
  d.replaceChildren();

  let head, bodyNodes = [], buttons = null, hint = '';

  if (ap.view === 'menu') {
    const action = String(p.action || 'FS_ACTION');
    const parts = [];
    if (p.tool) parts.push('tool: ' + p.tool);
    if (p.risk_tier) parts.push('risk tier ' + p.risk_tier);
    head = headNode('Permission required', action, tone, parts.join('  ·  '));
    ap.options = menuOptions(p);
    ap.active = Math.max(0, Math.min(ap.active, ap.options.length - 1));
    bodyNodes = payloadNodes(p, tone, false);
    bodyNodes.push(menuNode(ap));
    const keys = ['y allow once'];
    if (ap.options.some((o) => o.value === 'a')) keys.push('a for session');
    if (ap.options.some((o) => o.value === 'e')) keys.push('e edit path');
    keys.push('n deny');
    hint = '↑↓ move · Enter select · ' + keys.join(' · ') + ' · Esc cancel';
  } else if (ap.view === 'email_menu') {
    head = headNode('Send this email?', 'EMAIL', 'brand', 'Approval required · drafted by Neutron');
    bodyNodes = emailNodes(ap);
    ap.options = [
      { label: 'Yes, send this email', value: 'y' },
      { label: 'No, reject', value: 'n' },
    ];
    ap.active = Math.max(0, Math.min(ap.active, ap.options.length - 1));
    bodyNodes.push(menuNode(ap));
    hint = '↑↓ move · Enter select · y send · n reject · Esc cancel';
  } else if (ap.view === 'email_feedback') {
    head = headNode('Reject this email', 'REJECT', 'warn', 'Optional feedback tells Neutron what to change.');
    bodyNodes = emailNodes(ap);
    const box = h('input', { type: 'text', class: 'approval-input', placeholder: 'Feedback for Neutron (optional — Enter to skip)', spellcheck: 'false' });
    bodyNodes.push(box);
    buttons = buttonRow([
      { label: 'Back', onClick: () => { ap.view = 'email_menu'; renderApproval(); } },
      { label: 'Reject email', cls: 'danger', onClick: () => decide(apiCall('decide_email_reject', box.value)) },
    ]);
    hint = 'Enter submit · Esc cancel';
  } else if (ap.view === 'typed') {
    const action = String(p.action || 'DESTRUCTIVE');
    const word = String(p.confirm_word || 'YES');
    const parts = [];
    if (p.tool) parts.push('tool: ' + p.tool);
    parts.push('risk tier ' + (p.risk_tier || 'DESTRUCTIVE'));
    head = headNode('Destructive action — confirm', action, 'danger', parts.join('  ·  '));
    bodyNodes = payloadNodes(p, tone, true);
    const warns = (Array.isArray(p.warnings) ? p.warnings : []).map(String);
    warns.push(`Type ${word} (exactly) to approve this DESTRUCTIVE action, anything else denies.`);
    const wrap = h('div', { class: 'ad-warnings' });
    warns.forEach((text) => wrap.append(h('div', { class: 'ad-warning danger', text: '✗ ' + text })));
    bodyNodes.push(wrap);
    const box = h('input', { type: 'text', class: 'approval-input mono', placeholder: `Type ${word} to confirm`, spellcheck: 'false' });
    bodyNodes.push(box);
    buttons = buttonRow([
      { label: 'Deny', onClick: () => decide(apiCall('decide_typed_deny')) },
      { label: `Approve ${action}`, cls: 'danger', onClick: () => decide(apiCall('decide_typed', box.value)) },
    ]);
    hint = `Type ${word} and press Enter · Esc denies`;
  } else if (ap.view === 'blocked') {
    const action = String(p.action || 'BLOCKED');
    head = headNode('Blocked action', action, 'danger', "Neutron's guardrails refuse this action.");
    bodyNodes = payloadNodes(p, tone, true);
    bodyNodes.push(h('div', { class: 'ad-blocked-line' },
      h('span', { text: '✗' }),
      h('strong', { text: `Hard-blocked: ${p.blocked || 'not allowed'}` })));
    hint = 'This action cannot be approved · Enter or Esc to close';
  } else if (ap.view === 'edit') {
    const action = String(p.action || 'EDIT');
    head = headNode('Edit target path', action, tone, 'Update the target, then review the refreshed request.');
    const args = p.tool_args || {};
    bodyNodes = ap.fields.map((field, idx) => {
      const label = field + (ap.fields.length === 1 ? ' · leave empty and submit to abort' : '');
      const input = h('input', { type: 'text', class: 'dlg-input mono', placeholder: field, 'data-edit-field': String(idx), spellcheck: 'false' });
      input.value = String(args[field] || '');
      return h('div', { class: 'dlg-field' }, h('label', { text: label }), input);
    });
    buttons = buttonRow([
      { label: 'Back', onClick: () => { ap.view = 'menu'; renderApproval(); } },
      {
        label: 'Review changes', cls: 'primary',
        onClick: () => {
          const values = {};
          ap.fields.forEach((f, idx) => {
            const input = d.querySelector(`[data-edit-field="${idx}"]`);
            values[f] = input ? input.value : '';
          });
          submitEdit(values);
        },
      },
    ]);
    hint = 'Enter review changes · Esc back';
  }

  d.append(head, h('div', { class: 'ad-body' }, bodyNodes));
  if (buttons) d.append(buttons);
  d.append(h('div', { class: 'ad-hint', text: hint }));

  if (ap.view === 'typed' || ap.view === 'email_feedback') {
    const box = d.querySelector('.approval-input');
    if (box) box.focus();
  } else if (ap.view === 'edit') {
    const first = d.querySelector('.dlg-input');
    if (first) { first.focus(); first.setSelectionRange(first.value.length, first.value.length); }
  }
}

function onApprovalKey(e) {
  const ap = state.approval;
  if (!ap) return false;
  const key = e.key;
  const target = e.target;
  const inInput = !!target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA');

  if (key === 'Escape') {
    e.preventDefault();
    if (ap.view === 'menu') decide(apiCall('decide_fs', 'esc'));
    else if (ap.view === 'email_menu' || ap.view === 'email_feedback') decide(apiCall('decide_email_abort'));
    else if (ap.view === 'typed' || ap.view === 'blocked') decide(apiCall('decide_typed_deny'));
    else if (ap.view === 'edit') { ap.view = 'menu'; renderApproval(); }
    return true;
  }

  if (ap.view === 'menu' || ap.view === 'email_menu') {
    const n = ap.options.length;
    if (key === 'ArrowDown') {
      e.preventDefault();
      ap.active = (ap.active + 1) % n;
      dlgRefreshMenu(ap);
      return true;
    }
    if (key === 'ArrowUp') {
      e.preventDefault();
      ap.active = (ap.active - 1 + n) % n;
      dlgRefreshMenu(ap);
      return true;
    }
    if (key === 'Enter') {
      e.preventDefault();
      if (ap.options[ap.active]) chooseMenu(ap.options[ap.active].value);
      return true;
    }
    if (!inInput && key.length === 1) {
      const k = key.toLowerCase();
      if (ap.view === 'email_menu') {
        if (k === 'y' || k === 'n') { e.preventDefault(); chooseMenu(k); return true; }
        return false;
      }
      if (/^[1-9]$/.test(k)) {
        const idx = Number(k) - 1;
        if (idx < n) { e.preventDefault(); chooseMenu(ap.options[idx].value); return true; }
      } else if (ap.options.some((o) => o.value === k)) {
        e.preventDefault();
        chooseMenu(k);
        return true;
      }
    }
    return false;
  }

  if (ap.view === 'blocked' && key === 'Enter') {
    e.preventDefault();
    decide(apiCall('decide_typed_deny'));
    return true;
  }

  if ((ap.view === 'typed' || ap.view === 'email_feedback') && key === 'Enter' && inInput) {
    e.preventDefault();
    const val = target.value || '';
    if (ap.view === 'typed') decide(apiCall('decide_typed', val));
    else decide(apiCall('decide_email_reject', val));
    return true;
  }

  if (ap.view === 'edit' && key === 'Enter' && inInput) {
    e.preventDefault();
    const values = {};
    ap.fields.forEach((f, idx) => {
      const input = ap.dialog.querySelector(`[data-edit-field="${idx}"]`);
      values[f] = input ? input.value : '';
    });
    submitEdit(values);
    return true;
  }
  return false;
}

function dlgRefreshMenu(ap) {
  const items = ap.dialog.querySelectorAll('.menu-item');
  items.forEach((n, j) => n.classList.toggle('active', j === ap.active));
}

// ---------------------------------------------------------------------------
// Help dialog
// ---------------------------------------------------------------------------
function openHelp() {
  if (state.help) return;
  const backdrop = h('div', { class: 'modal-backdrop' });
  const dialog = h('div', { class: 'help-dialog' });
  dialog.append(h('div', { class: 'help-title', text: 'Neutron help' }));
  dialog.append(h('div', { class: 'help-sub', text: 'The assistant, its tools and your approval prompts — all in one window.' }));
  const content = h('div', { class: 'help-content' });
  const lines = String((state.bo && state.bo.help) || '').replace(/\r\n/g, '\n').split('\n');
  lines.forEach((line) => {
    if (!line.trim()) return;
    if (!line.startsWith(' ')) {
      content.append(h('div', { class: 'help-head', text: line }));
      return;
    }
    const stripped = line.trim();
    const parts = stripped.split(/\s{2,}/);
    if (parts.length >= 2) {
      content.append(h('div', { class: 'help-row' },
        h('span', { class: 'hc', text: parts[0] }),
        h('span', { class: 'hd', text: parts.slice(1).join('  ') })));
    } else {
      content.append(h('div', { class: 'help-text', text: stripped }));
    }
  });
  dialog.append(content);
  dialog.append(h('div', { class: 'help-hint', text: 'Esc / Enter — close' }));
  backdrop.append(dialog);
  backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeHelp(); });
  els.modalRoot.append(backdrop);
  state.help = backdrop;
  syncComposer();
}

function closeHelp() {
  if (!state.help) return;
  state.help.remove();
  state.help = null;
  syncComposer();
  focusInput();
}

// ---------------------------------------------------------------------------
// Event pump
// ---------------------------------------------------------------------------
function handleEvent(ev) {
  if (!ev || typeof ev !== 'object') return;
  switch (ev.type) {
    case 'phase':
      if (ev.phase === 'idle') {
        if (!state.busy) setPhase('idle');
      } else {
        setPhase(ev.phase, ev.label || '');
      }
      break;
    case 'chats': {
      if (Array.isArray(ev.chats)) state.chats = ev.chats;
      if (ev.active_id) state.activeId = ev.active_id;
      const summary = state.chats.find((c) => c.id === state.activeId);
      if (summary && state.activeChat && state.activeChat.id === state.activeId) {
        state.activeChat.title = summary.title;
      }
      renderChatList();
      renderTopbar();
      break;
    }
    case 'token':
      appendToken(ev.text || '');
      break;
    case 'stream_commit': {
      const text = String(ev.text || '');
      const role = ev.role === 'agent_note' ? 'agent_note' : 'assistant';
      if (!finalizeStream(text, role)) {
        if (role === 'agent_note') addAgentNote(text);
        else addAssistantMessage(text);
      }
      break;
    }
    case 'agent_note':
      if (state.streamEl) finalizeStream(state.streamBuf, 'assistant');
      addAgentNote(ev.text || '');
      break;
    case 'tool_start':
      if (state.streamEl) finalizeStream(state.streamBuf, 'assistant');
      addToolCard(ev.name, ev.args || {}, { id: ev.id || '', live: true });
      break;
    case 'tool_result':
      completeTool(ev.id || '', ev.name, ev.status, ev.content);
      break;
    case 'approval':
      openApproval(ev.payload || {}, ev.kind || 'fs');
      setPhase('approval', 'Waiting for your approval');
      break;
    case 'notice':
      addNotice(ev.text || '', ev.tone || 'info');
      break;
    case 'final': {
      const reply = String(ev.reply || '');
      if (state.streamEl) {
        finalizeStream(reply || state.streamBuf, 'assistant');
      } else if (reply) {
        addAssistantMessage(reply);
      }
      failPendingCards('Tool result was not recorded.');
      scrollToEnd();
      break;
    }
    case 'error':
      if (state.streamEl) finalizeStream(state.streamBuf, 'assistant');
      failPendingCards('Tool did not finish.');
      addErrorCard(ev.lines || []);
      break;
    case 'turn_done':
      if (state.streamEl) finalizeStream(state.streamBuf, 'assistant');
      failPendingCards('Tool did not finish.');
      state.busy = false;
      setPhase('idle');
      syncComposer();
      scrollToEnd();
      focusInput();
      break;
    default:
      break;
  }
}

async function pollLoop() {
  while (!state.exiting) {
    const events = await apiCall('poll');
    if (Array.isArray(events) && events.length) {
      for (const ev of events) handleEvent(ev);
      await sleep(12);
    } else {
      await sleep(60);
    }
  }
}

// ---------------------------------------------------------------------------
// Login + boot
// ---------------------------------------------------------------------------
function shakeCard() {
  const card = els.loginCard;
  card.classList.remove('shake');
  void card.offsetWidth;
  card.classList.add('shake');
}

async function handleLogin(e) {
  e.preventDefault();
  if (!els.secret || state.loggingIn) return;
  const secret = els.secret.value;
  if (!secret) {
    els.loginError.textContent = 'Access denied.';
    shakeCard();
    return;
  }
  state.loggingIn = true;
  els.secret.disabled = true;
  els.loginSubmit.disabled = true;
  els.loginError.textContent = '';
  els.loginStatus.classList.add('busy');
  els.loginStatus.textContent = 'Checking the secret word and connecting to the database…';

  const res = await apiCall('login', secret);
  state.loggingIn = false;
  els.loginStatus.classList.remove('busy');
  els.loginStatus.textContent = '';
  els.secret.disabled = false;
  els.loginSubmit.disabled = false;

  if (!res || !res.ok) {
    els.loginError.textContent = (res && res.error) || 'Access denied.';
    els.secret.value = '';
    els.secret.focus();
    shakeCard();
    return;
  }
  initApp(res.bootstrap);
}

function initApp(bo) {
  state.bo = bo;
  state.chats = Array.isArray(bo.chats) ? bo.chats.slice() : [];
  state.activeId = bo.active_id || (state.chats[0] && state.chats[0].id) || '';
  state.activeChat = bo.active_chat || { id: state.activeId, title: 'New chat', transcript: [] };
  state.history = Array.isArray(bo.history) ? bo.history.slice() : [];
  state.busy = false;
  state.exiting = false;
  state.recentTools = [];
  state.pendingCards = [];
  resetHistoryNav();
  resetPalette();
  resetStreamState();

  els.login.classList.add('hidden');
  els.app.classList.remove('hidden');

  if (els.topVersion) els.topVersion.textContent = bo.version ? 'v' + bo.version : '';
  els.input.value = '';
  autosize();

  renderHeroCopy();
  renderKeys();
  renderSession();
  applyChatSidebarVisibility();
  applySidebarVisibility();
  renderChatList();
  renderTranscript(state.activeChat);
  setPhase('idle');
  renderTopbar();
  renderSession();
  renderKeys();
  renderActivity();
  syncComposer();
  focusInput();
  pollLoop();
}

function bindEvents() {
  els.loginForm.addEventListener('submit', handleLogin);

  els.input.addEventListener('input', () => {
    autosize();
    if (state.historyIndex !== null) {
      const cur = state.history[state.historyIndex];
      if (cur === undefined || els.input.value !== cur) state.historyIndex = null;
    }
    refreshPalette();
    syncComposer();
  });

  els.input.addEventListener('keydown', (e) => {
    if (state.approval || state.help || state.confirm || !state.bo) return;
    if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      if (state.paletteOpen) acceptPalette();
      else submitInput();
      return;
    }
    if (e.key === 'Enter' && e.ctrlKey) {
      e.preventDefault();
      insertNewline();
      return;
    }
    if (e.ctrlKey && !e.shiftKey && !e.altKey && (e.key === 'j' || e.key === 'J')) {
      e.preventDefault();
      insertNewline();
      return;
    }
    if (state.paletteOpen) {
      const n = state.paletteItems.length;
      if (e.key === 'ArrowDown') { e.preventDefault(); state.paletteIndex = (state.paletteIndex + 1) % n; renderPalette(); return; }
      if (e.key === 'ArrowUp') { e.preventDefault(); state.paletteIndex = (state.paletteIndex - 1 + n) % n; renderPalette(); return; }
      if (e.key === 'Tab') { e.preventDefault(); acceptPalette(); return; }
      if (e.key === 'Escape') { e.preventDefault(); resetPalette(); return; }
      return;
    }
    const singleLine = !els.input.value.includes('\n');
    const atStart = els.input.selectionStart === 0 && els.input.selectionEnd === 0;
    const atEnd = els.input.selectionStart === els.input.value.length && els.input.selectionEnd === els.input.value.length;
    if (e.key === 'ArrowUp' && (singleLine || atStart)) {
      const v = historyPrev();
      if (v !== null) { e.preventDefault(); applyHistoryValue(v); }
    } else if (e.key === 'ArrowDown' && (singleLine || atEnd)) {
      const v = historyNext();
      if (v !== null) { e.preventDefault(); applyHistoryValue(v); }
    }
  });

  els.sendBtn.addEventListener('click', () => {
    submitInput();
    if (!state.busy) focusInput();
  });

  els.newChatBtn.addEventListener('click', newChat);
  els.chatToggle.addEventListener('click', toggleChatSidebar);
  els.topPanel.addEventListener('click', toggleSidebar);

  window.addEventListener('resize', () => {
    if (!state.bo) return;
    applyChatSidebarVisibility();
    applySidebarVisibility();
  });

  document.addEventListener('keydown', (e) => {
    if (els.app.classList.contains('hidden')) return;
    if (e.defaultPrevented) return;
    if (state.confirm) return;
    if (state.help) {
      if (e.key === 'Escape' || e.key === 'Enter' || e.key === 'q' || e.key === 'Q') {
        e.preventDefault();
        closeHelp();
      }
      return;
    }
    if (state.approval) {
      onApprovalKey(e);
      return;
    }
    const mod = e.ctrlKey || e.metaKey;
    if (mod && !e.shiftKey && !e.altKey) {
      const k = e.key.toLowerCase();
      if (k === 'n') { e.preventDefault(); newChat(); return; }
      if (k === 'b') { e.preventDefault(); toggleChatSidebar(); return; }
      if (k === 'o') { e.preventDefault(); toggleSidebar(); return; }
      if (k === 'q') { e.preventDefault(); quitApp(); return; }
    }
  });

  document.addEventListener('click', (e) => {
    const a = e.target && e.target.closest ? e.target.closest('a') : null;
    if (!a) return;
    const href = a.getAttribute('href') || '';
    if (/^https?:\/\//i.test(href)) {
      e.preventDefault();
      apiCall('open_url', href);
    }
  });

  setInterval(() => {
    if (!state.bo || state.phase === 'idle' || state.exiting) return;
    state.spinnerIndex += 1;
    renderStatus();
    renderActivity();
  }, 110);
}

function init() {
  els = {
    login: document.getElementById('login'),
    loginCard: document.getElementById('login-card'),
    loginForm: document.getElementById('login-form'),
    loginWordmark: document.getElementById('login-wordmark'),
    secret: document.getElementById('secret'),
    loginSubmit: document.getElementById('login-submit'),
    loginError: document.getElementById('login-error'),
    loginStatus: document.getElementById('login-status'),
    loginAtom: document.getElementById('login-atom'),
    app: document.getElementById('app'),
    chatSidebar: document.getElementById('chat-sidebar'),
    chatList: document.getElementById('chat-list'),
    newChatBtn: document.getElementById('new-chat-btn'),
    sideUser: document.getElementById('side-user'),
    chatToggle: document.getElementById('chat-toggle'),
    topVersion: document.getElementById('top-version'),
    topDot: document.getElementById('top-dot'),
    topTitle: document.getElementById('top-title'),
    topModel: document.getElementById('top-model'),
    topProvider: document.getElementById('top-provider'),
    topPanel: document.getElementById('top-panel'),
    hero: document.getElementById('hero'),
    heroAtom: document.getElementById('hero-atom'),
    heroTitle: document.getElementById('hero-title'),
    heroSub: document.getElementById('hero-sub'),
    transcript: document.getElementById('transcript'),
    messages: document.getElementById('messages'),
    palette: document.getElementById('palette'),
    status: document.getElementById('status'),
    composer: document.getElementById('composer'),
    input: document.getElementById('input'),
    sendBtn: document.getElementById('send-btn'),
    sidebar: document.getElementById('sidebar'),
    sideSession: document.getElementById('side-session'),
    sideActivity: document.getElementById('side-activity'),
    sideKeys: document.getElementById('side-keys'),
    modalRoot: document.getElementById('modal-root'),
  };
  els.loginWordmark.textContent = WORDMARK;
  els.secret.value = '';
  bindEvents();

  try {
    state.loginScene = new AtomScene(els.loginAtom, { layout: 'login', yaw: 0.55, pitch: -0.42, spinSpeed: 0.2 });
    state.heroScene = new AtomScene(els.heroAtom, { layout: 'hero', yaw: 0.42, pitch: -0.42, spinSpeed: 0.26 });
  } catch (err) {
    console.warn('3D atom unavailable:', err);
  }

  const enable = () => {
    els.secret.disabled = false;
    els.loginSubmit.disabled = false;
    els.secret.focus();
  };
  if (window.pywebview && window.pywebview.api) {
    enable();
  } else {
    window.addEventListener('pywebviewready', enable, { once: true });
    // Safety net for WebView2 timing.
    let tries = 0;
    const wait = setInterval(() => {
      tries += 1;
      if (window.pywebview && window.pywebview.api) {
        clearInterval(wait);
        enable();
      } else if (tries > 200) {
        clearInterval(wait);
        els.loginStatus.textContent = 'Could not reach the app backend. Restart Neutron.';
      }
    }, 100);
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
