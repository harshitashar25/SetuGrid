/* SetuGrid console - live data layer.
 *
 * 1. login (JWT)  2. REST: /api/results + /api/dts + /api/dts/{id}/bundle (everything comes from PostgreSQL)
 * 3. assemble window.SETUGRID in the shape the views already use  4. load the views
 * 5. one WebSocket per visible DT: each `step` event fills in slot `slot` of that DT's day and re-renders the active tab
 * 6. if the WebSocket is down: REST polling of the same bundles (read-only, last known state), cached copy if the API is gone.
 *
 * DATA ORIGIN: every number is simulated. The DT-meter feed is a simulator standing in for pilot-phase hardware;
 * nothing here is connected to real hardware or to a DISCOM system.
 */
(function () {
'use strict';
const SCRIPTS = ['../assets/lib.js', 'core.js', 'v_ops.js', 'v_walk.js', 'v_discom.js', 'v_house.js', 'v_share.js', 'boot.js'];
const LIVE = window.LIVE = { token: null, user: null, connected: false, ws: {}, ping: {}, polling: null, lastOk: null, apiDown: false, loaded: false };
const $ = s => document.querySelector(s);
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let D = null;

/* ------------------------------------------------------------------ REST */
LIVE.api = async function (path, opts) {
  const r = await fetch(path, Object.assign({ headers: { 'content-type': 'application/json', authorization: 'Bearer ' + LIVE.token } }, opts || {}));
  if (r.status === 401) { logout(); throw new Error('unauthorised'); }
  if (!r.ok) { const e = new Error(path + ' -> HTTP ' + r.status); e.status = r.status; throw e; }
  return r.json();
};
const sharePending = {};
LIVE.fetchShare = async function (id, day, force) {
  if (!D || !day) return null;
  D.shareData = D.shareData || {};
  const cached = D.shareData[id];
  if (cached && cached.target_day === day && !force && Date.now() - (cached.fetched_at || 0) < 15000) return cached;
  if (LIVE.cached) return cached && cached.target_day === day ? cached : null;
  const key = id + ':' + day;
  if (sharePending[key]) return sharePending[key];
  sharePending[key] = LIVE.api(`/api/dts/${id}/entitlements?target_day=${encodeURIComponent(day)}`).then(data => {
    D.shareData[id] = Object.assign(data, { fetched_at: Date.now() });
    save();
    return D.shareData[id];
  }).catch(error => {
    if (cached && cached.target_day === day) return cached;
    throw error;
  }).finally(() => { delete sharePending[key]; });
  return sharePending[key];
};

/* ------------------------------------------------------------------ login */
function showLogin(msg, user) {
  document.body.classList.add('locked');
  let el = $('#login');
  if (!el) { el = document.createElement('div'); el.id = 'login'; document.body.appendChild(el); }
  el.innerHTML = `<form class="card" id="login-form" autocomplete="on">
      <a class="brand" href="../"><img src="../assets/icon.svg" width="40" height="40" alt=""><span><b>SetuGrid</b><small>Console</small></span></a>
      ${msg ? `<p class="login-msg" role="alert">${esc(msg)}</p>` : ''}
      <button type="button" class="btn pri wide" id="login-viewer">Open the public demo</button>
      <p class="small muted">Read-only, no account needed. The neighbourhoods are simulated.</p>
      <h2>Operator sign-in</h2>
      <label>Username<input name="username" id="login-u" class="inp" autocomplete="username" required></label>
      <label>Password<input name="password" id="login-p" type="password" class="inp" autocomplete="current-password" required></label>
      <button class="btn wide" type="submit">Sign in</button>
      <p class="small muted">A DISCOM operator sees every neighbourhood. A community operator sees only their own.</p>
      <p class="small"><a href="../">Back to the website</a></p>
    </form>`;
  if (user) { $('#login-u').value = user; $('#login-p').focus(); }
  $('#login-viewer').onclick = () => doLogin('viewer', 'viewer-demo');
  $('#login-form').onsubmit = e => { e.preventDefault(); doLogin($('#login-u').value.trim(), $('#login-p').value); };
}
async function doLogin(u, p) {
  try {
    const r = await fetch('/api/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ username: u, password: p }) });
    if (r.status === 401) { showLogin(u === 'viewer' ? 'The public demo is turned off on this server.' : 'Wrong username or password.', u === 'viewer' ? '' : u); return; }
    if (r.status === 429) { showLogin('Too many wrong passwords. Wait a few minutes, then try again.', u); return; }
    if (!r.ok) { showLogin('The live service is not running on this server right now. Please try again later.'); return; }
    const j = await r.json();
    sessionStorage.setItem('sg_token', j.token); sessionStorage.setItem('sg_user', JSON.stringify(j.user));
    history.replaceState(null, '', location.pathname + location.hash); location.reload();   // replace() alone would not reload when only the #view differs
  } catch (e) { showLogin('The live service cannot be reached right now. Please try again later.'); }
}
function logout() {
  sessionStorage.removeItem('sg_token'); sessionStorage.removeItem('sg_user');
  location.reload();
}

/* ------------------------------------------------------------------ assemble D */
const ZERO = f => ({ unserved_with_kwh: 0, unserved_without_kwh: 0, unserved_reduction_pct: null, crit_outage_min_with: 0, crit_outage_min_without: 0, peak_dt_loading_with: 0,
  peak_dt_loading_without: 0, hours_above_80_with: 0, hours_above_80_without: 0, min_voltage_pu: null, flex_shifted_kwh: 0, flex_shifted_kwh_per_household: 0, n_steps_optimiser: 0,
  n_steps_fallback: 0, n_guard_overrides: 0, soc_at_1730: null, reserve_at_1730: null, lanes_shed_steps: [0, 0, 0, 0], lane_share: f.lane_share, critical_protected: true, steps_so_far: 0 });
function normalise(e) {
  for (const b of Object.keys(e.sizes)) if (!e.sizes[b].summary) e.sizes[b].summary = ZERO(e.feeder);
  if (!e.gar_remaining) e.gar_remaining = { likely: Array(96).fill(null), p80: Array(96).fill(null), p90: Array(96).fill(null) };
  return e;
}
function assemble(results, dts, bundles) {
  const d = Object.assign({}, results);
  d.dts = {}; d.dt_ids = dts.map(x => x.dt_id);
  bundles.forEach(b => { d.dts[b.id] = normalise(b); });
  return d;
}
async function fetchBundle(id) { return normalise(await LIVE.api(`/api/dts/${id}/bundle`)); }

/* ------------------------------------------------------------------ live updates */
function applyStep(id, ev) {
  const e = D.dts[id], s = ev.slot, rd = ev.reading;
  if (!e.clock || ev.epoch !== e.clock.epoch || ev.day !== e.clock.day) return false;          // new day -> caller refetches
  const up = rd.grid_up ? 1 : 0, W = e.without;
  W.load[s] = rd.load_kw; W.up[s] = up; W.served[s] = up ? rd.load_kw : 0; W.unserved[s] = up ? 0 : rd.load_kw;
  W.grid[s] = up ? rd.load_kw - rd.solar_kw : 0; W.pv[s] = up ? rd.solar_kw : 0;
  if (e.forecast) { e.forecast.load_actual[s] = rd.load_kw; e.forecast.solar_actual[s] = rd.solar_kw; }
  for (const [b, x] of Object.entries(ev.sizes)) {
    const S = e.sizes[b], T = S.trace;
    T.load[s] = rd.load_kw; T.served[s] = x.served_kw; T.unserved[s] = x.unserved_kw; T.soc[s] = x.soc; T.batt[s] = x.batt_kw; T.grid[s] = x.grid_kw;
    T.pv[s] = x.pv_used; T.up[s] = up; T.crit_un[s] = x.crit_un; T.shed[s] = x.shed; T.source[s] = x.source; T.vmin[s] = x.vmin; T.dt_load[s] = x.dt_load; T.reserve[s] = x.reserve;
    S.summary = x.summary;
    if (!S.ledger.length || S.ledger[S.ledger.length - 1].clock !== x.ledger.clock || S.ledger[S.ledger.length - 1].t !== x.ledger.t) S.ledger.push(x.ledger);
  }
  if (ev.gar) { const r = e.gar_remaining; r.likely[s] = ev.gar.likely; r.p80[s] = ev.gar.p80; r.p90[s] = ev.gar.p90; }
  if (rd.live) e.live = rd.live;
  e.clock = Object.assign({}, e.clock, { live: true, slot: s, clock: ev.clock, ts: ev.ts });
  return true;
}
let pending = new Set(), raf = 0;
const gapFetch = {};
// timer, not requestAnimationFrame: rAF is suspended in background tabs, and a live console must keep its state current
function schedule(id) { pending.add(id); if (!raf) raf = setTimeout(flush, 60); }
function flush() {
  raf = 0; const ids = [...pending]; pending.clear();
  if (!window.SG) return;
  const st = SG.state;
  SG.renderProt(); paintBar();
  if (st.tab === 'ops') SG.R.opsTick();
  else if (st.tab === 'walk' && ids.includes(st.home)) SG.R.walkTick();
  else if (st.tab === 'discom' && ids.includes(st.dt)) SG.R.discomTick();
  else if ((st.tab === 'house' || st.tab === 'share') && ids.includes(st.home)) { SG.renderActive(); refreshActiveShare(); }
}
async function onEvent(id, ev) {
  if (ev.type === 'hello') {
    const l = ev.latest, c = D.dts[id].clock;
    if (l && (!c || l.epoch !== c.epoch || l.day !== c.day || l.slot > c.slot)) { D.dts[id] = await fetchBundle(id); schedule(id); }
    return;
  }
  if (ev.type === 'reading') { D.dts[id].tickClock = ev.clock; paintBar(); return; }
  if (ev.type === 'step') {
    if (!applyStep(id, ev)) { D.dts[id] = await fetchBundle(id); if (window.SG) SG.renderActive(); paintBar(); return; }
    schedule(id);
    // Steps published between loading the page and connecting are missing: fetch the day again, at most every 5 s.
    const t = D.dts[id].sizes[Object.keys(D.dts[id].sizes)[0]].trace.soc, now = Date.now();
    if (t.slice(0, ev.slot).some(v => v == null) && now - (gapFetch[id] || 0) > 5000) { gapFetch[id] = now; D.dts[id] = await fetchBundle(id); schedule(id); }
  }
}

/* ------------------------------------------------------------------ websockets + REST fallback */
function connect(id, attempt) {
  clearInterval(LIVE.ping[id]);                             // one keep-alive timer per neighbourhood, however often it reconnects
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${proto}//${location.host}/ws/dts/${id}`, ['bearer', LIVE.token]);
  LIVE.ws[id] = ws; let opened = false;
  ws.onopen = () => { opened = true; attempt = 0; update(); };
  ws.onmessage = m => { try { onEvent(id, JSON.parse(m.data)); } catch (e) { console.error(e); } };
  ws.onclose = ev => {
    clearInterval(LIVE.ping[id]);
    update();
    if (ev.code === 4401) { logout(); return; }
    if (ev.code === 4403) return;
    setTimeout(() => connect(id, (attempt || 0) + 1), Math.min(1000 * 2 ** (attempt || 0), 15000));
  };
  ws.onerror = () => { };
  LIVE.ping[id] = setInterval(() => { if (ws.readyState === 1) ws.send('ping'); }, 25000);
}
function update() {
  const open = Object.values(LIVE.ws).filter(w => w.readyState === 1).length;
  const was = LIVE.connected;
  LIVE.connected = open > 0 && open === Object.keys(LIVE.ws).length;
  if (LIVE.connected) { stopPolling(); if (!was) refreshAll(); } else startPolling();
  paintBar();
  if (window.SG && SG.state.tab === 'walk') SG.R.walkTick && SG.R.walkTick();
  if (window.SG && SG.state.tab === 'discom') SG.R.discomTick && SG.R.discomTick();
}
async function refreshAll() {
  try { for (const id of D.dt_ids) D.dts[id] = await fetchBundle(id); LIVE.lastOk = new Date(); LIVE.apiDown = false; LIVE.cached = null; save(); if (window.SG) { SG.renderProt(); SG.renderActive(); } } catch (e) { LIVE.apiDown = true; }
  paintBar();
}
let shareRefreshAt = 0, shareRefreshBusy = false;
function refreshActiveShare() {
  if (!window.SG || !['house', 'share'].includes(SG.state.tab) || shareRefreshBusy || Date.now() - shareRefreshAt < 15000) return;
  const id = SG.state.home, dt = D.dts[id], day = SG.state.tab === 'share' && SG.state.shareDay ? SG.state.shareDay : dt && dt.day_start && dt.day_start.slice(0, 10);
  if (!day) return;
  shareRefreshBusy = true; shareRefreshAt = Date.now();
  LIVE.fetchShare(id, day, true).then(() => {
    if (SG.state.home === id && ['house', 'share'].includes(SG.state.tab)) SG.renderActive();
  }).catch(() => { }).finally(() => { shareRefreshBusy = false; });
}
function startPolling() {
  if (LIVE.polling) return;
  const poll = async () => {
    try {
      const ids = [...new Set([SG.state.home, SG.state.dt])];
      for (const id of ids) D.dts[id] = await fetchBundle(id);
      LIVE.lastOk = new Date(); LIVE.apiDown = false; LIVE.cached = null; save();
      SG.renderProt(); SG.renderActive();
      refreshActiveShare();
    } catch (e) { LIVE.apiDown = true; }
    paintBar();
  };
  LIVE.polling = setInterval(poll, 5000);
}
function stopPolling() { if (LIVE.polling) { clearInterval(LIVE.polling); LIVE.polling = null; } }
function save() { try { localStorage.setItem('sg_cache_v1', JSON.stringify({ at: Date.now(), D })); } catch (e) { /* quota: ignore */ } }

/* ------------------------------------------------------------------ header status bar */
function paintBar() {
  const el = $('#livebar'); if (!el || !D || el.contains(document.activeElement) && document.activeElement.id === 'spd') return;
  const clocks = D.dt_ids.map(i => `<span class="dtclk"><b>${esc(i)}</b> ${esc((D.dts[i].tickClock) || (D.dts[i].clock && D.dts[i].clock.clock) || '--:--')}</span>`).join('');
  let state, cls;
  if (LIVE.connected) { state = 'Live'; cls = 'on'; }
  else if (LIVE.cached) { state = 'Offline, showing the copy from ' + new Date(LIVE.cached).toLocaleTimeString(); cls = 'off'; }
  else if (LIVE.apiDown) { state = 'Service unreachable, last known state' + (LIVE.lastOk ? ' (' + LIVE.lastOk.toLocaleTimeString() + ')' : ''); cls = 'off'; }
  else { state = 'Reconnecting, refreshing every 5 seconds'; cls = 'mid'; }
  const u = LIVE.user || {};
  const speed = u.role === 'discom_operator' ? `<label class="small">clock <select id="spd" class="btn" style="padding:2px 4px"><option value="0">paused</option><option value="1">1×</option><option value="2">2×</option><option value="5">5×</option><option value="10">10×</option></select></label>` : '';
  el.innerHTML = `<span class="live-pill ${cls}">${state}</span><span class="small">${clocks}</span>${speed}
    <span class="small" style="margin-left:auto" title="${esc(u.role || '')}">${esc(u.name || '')} · <a href="#" id="logout">sign out</a></span>`;
  const lo = $('#logout'); if (lo) lo.onclick = e => { e.preventDefault(); logout(); };
  const sp = $('#spd');
  if (sp) { sp.value = LIVE.speed != null ? String(LIVE.speed) : '1'; sp.onchange = async () => { LIVE.speed = +sp.value; try { await LIVE.api('/api/admin/clock', { method: 'POST', body: JSON.stringify({ speed: +sp.value }) }); } catch (e) { alert('Could not change the clock: ' + e.message); } }; }
}

/* ------------------------------------------------------------------ start */
function loadScripts(i) {
  return new Promise((res, rej) => {
    if (i >= SCRIPTS.length) return res();
    const s = document.createElement('script'); s.src = SCRIPTS[i] + '?v=' + (window.SG_BUILD || '3');
    s.onload = () => loadScripts(i + 1).then(res, rej); s.onerror = () => rej(new Error('cannot load ' + SCRIPTS[i]));
    document.body.appendChild(s);
  });
}
async function start() {
  LIVE.token = sessionStorage.getItem('sg_token');
  if (!LIVE.token) {
    if (new URLSearchParams(location.search).has('demo')) { $('#boot-msg').textContent = 'Opening the public demo…'; await doLogin('viewer', 'viewer-demo'); } else showLogin();
    return;
  }
  try { LIVE.user = JSON.parse(sessionStorage.getItem('sg_user') || '{}'); } catch (e) { LIVE.user = {}; }
  $('#boot-msg').textContent = 'Loading from the database …';
  try {
    const [results, dts] = await Promise.all([LIVE.api('/api/results'), LIVE.api('/api/dts')]);
    const bundles = await Promise.all(dts.map(d => fetchBundle(d.dt_id)));
    D = assemble(results, dts, bundles); LIVE.lastOk = new Date(); save();
  } catch (e) {
    if (e.message === 'unauthorised') return;
    const c = localStorage.getItem('sg_cache_v1');                       // API unreachable: show the last known state read-only
    if (!c) { $('#boot-msg').textContent = 'The API is unreachable and there is no cached state: ' + e.message; return; }
    const j = JSON.parse(c); D = j.D; LIVE.cached = j.at; LIVE.apiDown = true;
  }
  window.SETUGRID = D;
  document.body.classList.remove('locked'); $('#boot').remove();
  await loadScripts(0);
  LIVE.loaded = true;
  paintBar();
  if (!LIVE.cached) { try { LIVE.speed = (await LIVE.api('/api/admin/clock')).speed; paintBar(); } catch (e) { /* ignore */ } D.dt_ids.forEach(id => connect(id, 0)); }
  else startPolling();
}
window.addEventListener('DOMContentLoaded', start);
})();
