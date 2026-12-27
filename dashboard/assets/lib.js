/* SetuGrid shared helpers: number formats, evidence tags and the inline SVG chart. Used by the public pages and the console. */
(function () {
'use strict';
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const f0 = x => (x == null || isNaN(x)) ? '–' : Math.round(x).toLocaleString('en-IN');
const f1 = x => (x == null || isNaN(x)) ? '–' : (Math.round(x * 10) / 10).toLocaleString('en-IN', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const f2 = x => (x == null || isNaN(x)) ? '–' : x.toFixed(2);
const pc = x => (x == null || isNaN(x)) ? '–' : (x < 0 ? '−' : '') + Math.abs(x).toFixed(0) + '%';
const sgn = x => (x >= 0 ? '+' : '−') + Math.abs(x).toFixed(0) + '%';
const hh = s => { const h = Math.floor(s / 4), m = (s % 4) * 15; return String(h).padStart(2, '0') + ':' + String(m).padStart(2, '0'); };
const TAGS = {
  SIM: ['sim', 'Simulation output from the SetuGrid simulator (synthetic data)'],
  ASM: ['asm', 'Assumption: an input we chose, not a result'],
  TGT: ['tgt', 'Target: a goal, not measured'],
  SYN: ['syn', 'Synthetic input data'],
  REAL: ['real', 'Measured data: Prayas ESMI supply voltage, or NASA POWER weather'],
  SPEC: ['spec', 'Specified in the design, not built or tested here']
};
const tag = k => `<span class="tag ${TAGS[k][0]}" title="${esc(TAGS[k][1])}">${k}</span>`;
/* ------------------------------------------------------------------ charts (inline SVG) */
function chart(o) {
  const W = o.w || 760, H = o.h || 250, p = Object.assign({ l: 46, r: 12, t: 12, b: 26 }, o.pad || {});
  const iw = W - p.l - p.r, ih = H - p.t - p.b;
  const X = v => p.l + (v - o.xmin) / (o.xmax - o.xmin) * iw;
  const Y = v => p.t + ih - (v - o.ymin) / (o.ymax - o.ymin) * ih;
  let s = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.aria || 'chart')}">`;
  for (const t of (o.yticks || [])) s += `<line x1="${p.l}" x2="${W - p.r}" y1="${Y(t)}" y2="${Y(t)}" stroke="#e6ebf0"/><text x="${p.l - 6}" y="${Y(t) + 3.5}" text-anchor="end" font-size="10.5" fill="#6b7a89">${o.yfmt ? o.yfmt(t) : t}</text>`;
  for (const t of (o.xticks || [])) s += `<line x1="${X(t)}" x2="${X(t)}" y1="${p.t}" y2="${H - p.b}" stroke="#f0f3f6"/><text x="${X(t)}" y="${H - p.b + 14}" text-anchor="${X(t) > W - 20 ? 'end' : 'middle'}" font-size="10.5" fill="#6b7a89">${o.xfmt ? o.xfmt(t) : t}</text>`;
  s += `<line x1="${p.l}" x2="${W - p.r}" y1="${H - p.b}" y2="${H - p.b}" stroke="#a9b5c1"/>`;
  if (o.ylabel) s += `<text transform="translate(12 ${p.t + ih / 2}) rotate(-90)" text-anchor="middle" font-size="10.5" fill="#6b7a89">${esc(o.ylabel)}</text>`;
  for (const L of o.layers) {
    if (!L) continue;
    if (L.type === 'rect') {
      s += `<rect x="${X(L.x0)}" y="${p.t}" width="${X(L.x1) - X(L.x0)}" height="${ih}" fill="${L.color}" opacity="${L.opacity ?? .15}"/>`;
      if (L.label) s += `<text x="${X(L.x0) + 4}" y="${p.t + 11 + (L.ly || 0)}" font-size="10" fill="${L.lcolor || '#6b5a1d'}">${esc(L.label)}</text>`;
    } else if (L.type === 'area') {
      const ok = i => L.y0[i] != null && L.y1[i] != null && !isNaN(L.y0[i]) && !isNaN(L.y1[i]);
      let i = 0; const n = L.x.length;
      while (i < n) {
        if (!ok(i)) { i++; continue; }
        let j = i; while (j < n && ok(j)) j++;                    // contiguous run [i, j)
        let d = '';
        for (let k = i; k < j; k++) d += (k > i ? 'L' : 'M') + X(L.x[k]).toFixed(1) + ' ' + Y(L.y1[k]).toFixed(1);
        for (let k = j - 1; k >= i; k--) d += 'L' + X(L.x[k]).toFixed(1) + ' ' + Y(L.y0[k]).toFixed(1);
        s += `<path d="${d}Z" fill="${L.color}" opacity="${L.opacity ?? .3}"/>`;
        i = j;
      }
    } else if (L.type === 'line') {
      let d = '', pen = false, prevY = null;                     // null / NaN = "not happened yet": break the line
      for (let i = 0; i < L.x.length; i++) {
        const yv = L.y[i];
        if (yv == null || isNaN(yv)) { pen = false; continue; }
        if (L.step && pen) d += 'L' + X(L.x[i]).toFixed(1) + ' ' + Y(prevY).toFixed(1);
        d += (pen ? 'L' : 'M') + X(L.x[i]).toFixed(1) + ' ' + Y(yv).toFixed(1);
        pen = true; prevY = yv;
      }
      if (d) s += `<path d="${d}" fill="none" stroke="${L.color}" stroke-width="${L.width || 1.8}" ${L.dash ? `stroke-dasharray="${L.dash}"` : ''} stroke-linejoin="round"/>`;
    } else if (L.type === 'bars') {
      const bw = L.w * iw / (o.xmax - o.xmin);
      for (let i = 0; i < L.x.length; i++) {
        const y0 = Y(0), y1 = Y(L.y[i]);
        s += `<rect x="${X(L.x[i]) - bw / 2}" y="${Math.min(y0, y1)}" width="${bw}" height="${Math.abs(y0 - y1)}" fill="${L.color}" opacity="${L.opacity ?? .6}"/>`;
      }
    } else if (L.type === 'vline') {
      s += `<line x1="${X(L.x)}" x2="${X(L.x)}" y1="${p.t}" y2="${H - p.b}" stroke="${L.color || '#13202d'}" stroke-width="${L.width || 1.4}" ${L.dash ? `stroke-dasharray="${L.dash}"` : ''}/>`;
      if (L.label) s += `<text x="${X(L.x) + 4}" y="${p.t + 22}" font-size="10.5" fill="${L.color || '#13202d'}">${esc(L.label)}</text>`;
    } else if (L.type === 'hline') {
      s += `<line x1="${p.l}" x2="${W - p.r}" y1="${Y(L.y)}" y2="${Y(L.y)}" stroke="${L.color}" stroke-width="1.2" ${L.dash ? `stroke-dasharray="${L.dash}"` : ''}/>`;
      if (L.label) s += `<text x="${W - p.r - 3}" y="${Y(L.y) - 4}" text-anchor="end" font-size="10" fill="${L.color}">${esc(L.label)}</text>`;
    } else if (L.type === 'text') {
      s += `<text x="${X(L.x)}" y="${Y(L.y)}" font-size="${L.size || 11}" fill="${L.color || '#13202d'}" text-anchor="${L.anchor || 'start'}" font-weight="${L.weight || 400}">${esc(L.text)}</text>`;
    }
  }
  return s + '</svg>';
}
const HX = Array.from({ length: 96 }, (_, i) => i / 4);
const XT24 = [0, 3, 6, 9, 12, 15, 18, 21, 24];
const hrFmt = v => String(v).padStart(2, '0') + ':00';

window.SGLib = { $, $$, esc, f0, f1, f2, pc, sgn, hh, tag, chart, HX, XT24, hrFmt };
})();
