/* SetuGrid operator console - core. Reads window.SETUGRID, which live.js assembles from the REST API (PostgreSQL) and then
   keeps current from the WebSocket. DATA ORIGIN: every value is simulated; the DT-meter feed is a simulator, not hardware. */
(function () {
'use strict';
const D = window.SETUGRID;
const { $, $$, esc, f0, f1, f2, pc, sgn, hh, tag, chart, HX, XT24, hrFmt } = window.SGLib;
const shield = cls => `<svg class="shield ${cls || ''}" width="15" height="15" aria-hidden="true"><use href="#i-shield"/></svg>`;
const lock = () => `<svg class="shield" width="15" height="15" aria-hidden="true"><use href="#i-lock"/></svg>`;

const HOME = (D.dt_ids && D.dt_ids[0]) || 'RN-1';          // the DT shown on non-DISCOM tabs (first DT this role may see)
const state = { tab: 'ops', size: D.sizes_list[0], dt: HOME, home: HOME, step: 0, slot: 80, follow: true, conf: 0.9, lang: 'hi', ledgerAll: false, playing: null, showActual: true, wish: 'pooled', shareDay: null, shareHousehold: null };
const SZ = () => D.sizes[String(state.size)];
const DTX = id => D.dts[id || state.dt];
const SD = id => DTX(id).sizes[String(state.size)];

function gauge(value, max, covered, label, sub) {
  const R = 78, cx = 100, cy = 100;
  const pt = f => { const a = Math.PI * (1 - f); return [cx + R * Math.cos(a), cy - R * Math.sin(a)]; };
  const arc = (a, b, col, w) => { const [x0, y0] = pt(a), [x1, y1] = pt(b); return `<path d="M${x0} ${y0} A${R} ${R} 0 0 1 ${x1} ${y1}" fill="none" stroke="${col}" stroke-width="${w}"/>`; };
  const fv = Math.min(value / max, 0.999), fc = Math.min(Math.min(value, covered) / max, 0.999);
  let s = `<svg viewBox="0 0 200 128" role="img" aria-label="${esc(label)}">` + arc(0, 0.999, '#e6ebf0', 16);
  if (fc > 0.002) s += arc(0, fc, '#0b7c77', 16);
  if (fv > fc + 0.002) s += arc(fc, fv, '#b3261e', 16);
  s += `<text x="100" y="92" text-anchor="middle" font-size="30" font-weight="650" fill="#13202d">${f0(value)}</text><text x="100" y="108" text-anchor="middle" font-size="11" fill="#586878">${esc(sub)}</text>`;
  s += `<text x="${cx - R}" y="122" text-anchor="middle" font-size="9.5" fill="#8593a1">0</text><text x="${cx + R}" y="122" text-anchor="middle" font-size="9.5" fill="#8593a1">${f0(max)} kWh</text></svg>`;
  return s;
}

/* ------------------------------------------------------------------ header: battery selector + protection strip */
const R = {};
function renderBsel() {
  const seg = $('#bseg');
  seg.innerHTML = D.sizes_list.map(b => `<button type="button" data-b="${b}" aria-pressed="${b === state.size}">${b} kWh</button>`).join('');
  $$('button', seg).forEach(b => b.onclick = () => setSize(+b.dataset.b));
}
const VIEWS = { operations: 'ops', day: 'walk', transformer: 'discom', household: 'house', sharing: 'share' };
function protContext() { return state.home; }
function renderProt() {
  const id = protContext(), S = SD(id), sm = S.summary, ok = sm.critical_protected;
  const clk = DTX(id).clock || {};
  const nd = n => {
    const cls = ok ? 'ok' : 'bad';
    return `<span class="node ${cls}" title="${esc(n.name)}: on the priority lane (islanded by the transfer switch, never shed)">${shield()} ${esc(n.name)}</span>`;
  };
  const chip = $('.syn-chip'), some = D.dt_ids.some(i => D.dts[i].live);
  if (chip) chip.textContent = document.body.dataset.view === 'ops' ? (some ? 'Live weather at LIVE-1, rest simulated' : 'Simulated feed') : DTX(id).live ? 'Live weather, modelled demand' : 'Simulated feed';
  $('#prot').innerHTML = `<span class="lbl">Priority lane · ${esc(id)}</span>${D.feeder.critical_nodes.map(nd).join('')}
    <span class="stat">${ok ? `<b>Protected</b> so far ${DTX(id).live ? 'today' : 'in the simulated day'} (${esc(clk.clock || '--:--')}): 0 min critical outage at ${state.size} kWh` : `<b style="color:#ff8a80">${f0(sm.crit_outage_min_with)} min critical outage</b> so far today at ${state.size} kWh (B0: ${f0(sm.crit_outage_min_without)} min)`} ${tag('SIM')}</span>`;
}
function setSize(b) { state.size = b; renderBsel(); renderProt(); renderActive(); }
function setTab(t) {
  state.tab = t;
  $$('#views a').forEach(a => { if (a.dataset.tab === t) { a.setAttribute('aria-current', 'page'); const bar = a.closest('#views'); bar.scrollLeft = a.offsetLeft - bar.offsetLeft - 12; } else a.removeAttribute('aria-current'); });
  document.body.dataset.view = t;                            // Operations covers every neighbourhood: its selector is hidden there
  $$('.view').forEach(v => v.classList.toggle('on', v.id === 'v-' + t));
  if (t !== 'walk' && state.playing) { clearInterval(state.playing); state.playing = null; }
  renderProt(); renderActive();
}
/* One neighbourhood choice for every view. quiet = the caller is about to change view, which renders anyway. */
function setDt(id, quiet) {
  state.home = state.dt = id; state.follow = true; state.shareDay = null; state.shareHousehold = null; state.shareMessage = '';
  $('#dt-pick').value = id;
  if (!quiet) { renderProt(); renderActive(); }
}
function renderActive() { (R[state.tab] || (() => { }))(); }

const nowSlot = id => { const c = DTX(id).clock; return c && c.slot != null ? c.slot : 95; };
window.SG = { nowSlot, D, $, $$, esc, f0, f1, f2, pc, sgn, hh, tag, shield, lock, state, SZ, DTX, SD, chart, gauge, HX, XT24, hrFmt, R, renderBsel, renderProt, setSize, setTab, setDt, VIEWS, renderActive };
})();
