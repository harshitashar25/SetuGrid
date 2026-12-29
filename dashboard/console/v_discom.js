(function () {
const { D, $, $$, esc, f0, f1, f2, pc, hh, tag, shield, state, SD, DTX, chart, HX, XT24, hrFmt, R } = SG;

function ledgerRows(S) {
  const rows = S.ledger.map(r => {
    const pl = r.pl ? r.pl.map((v, i) => v ? i + 1 : 0).filter(Boolean) : [];
    const el = r.el.map((v, i) => v ? i + 1 : 0).filter(Boolean);
    const dev = (r.pb != null && Math.abs(r.pb - r.eb) > 0.5) || pl.join() !== el.join();
    const flags = [].concat(r.ipv > 0.05 ? [`solar kept on ${f1(r.ipv)} kW`] : [], r.fb ? [r.fb] : [], r.ov || []);
    return { r, pl, el, dev, flags, event: r.up === 0 || r.src !== 'optimiser' || flags.length > 0 || dev };
  });
  return rows;
}

function drawChart() {
  const id = state.dt, dt = DTX(id), F = dt.forecast, f = dt.feeder;
  if (!F) { $('#dc-chart').innerHTML = '<p class="muted small">No day-ahead forecast issued yet for this day.</p>'; return; }
  const gm = Math.max(...F.load.q90, ...F.gar_hourly.q90, f.dt_rating_kw) * 1.08;
  const ymax = Math.ceil(gm / 20) * 20;
  const cur = F.curtailment;
  const hc = Array.from({ length: 24 }, (_, i) => i + .5);
  const layers = [
    { type: 'rect', x0: 17.5, x1: 23.5, color: '#8190a0', opacity: .09, label: 'evening window 17:30–23:30', lcolor: '#6b7a89' },
    cur.announced ? { type: 'rect', x0: cur.start_slot / 4, x1: (cur.start_slot + cur.dur_slots) / 4, color: '#c58a00', opacity: .2, ly: 24, label: 'planned cut', lcolor: '#8a5a00' } : null,
    { type: 'area', x: HX, y0: F.load.q10, y1: F.load.q90, color: '#16385a', opacity: .16 },
    { type: 'area', x: HX, y0: F.solar.q10, y1: F.solar.q90, color: '#c58a00', opacity: .22 },
    { type: 'bars', x: hc, y: F.gar_hourly.q90, w: .84, color: '#b3261e', opacity: .28 },
    { type: 'bars', x: hc, y: F.gar_hourly.q80, w: .54, color: '#b3261e', opacity: .65 },
    { type: 'line', x: HX, y: F.load.q50, color: '#16385a', width: 2 },
    { type: 'line', x: HX, y: F.solar.q50, color: '#c58a00', width: 2 },
    state.showActual ? { type: 'line', x: HX, y: F.load_actual, color: '#16385a', width: 1.2, dash: '2 3' } : null,
    state.showActual ? { type: 'line', x: HX, y: F.solar_actual, color: '#c58a00', width: 1.2, dash: '2 3' } : null,
    SG.nowSlot(id) < 95 ? { type: 'vline', x: SG.nowSlot(id) / 4 + .125, color: '#13202d', width: 1.2, dash: '3 3' } : null,
    { type: 'hline', y: f.dt_limit_kw, color: '#c58a00', dash: '5 4', label: `DT 90% = ${f0(f.dt_limit_kw)} kW` },
    { type: 'hline', y: f.dt_rating_kw, color: '#b3261e', dash: '5 4', label: `DT 100% = ${f0(f.dt_rating_kw)} kW` }
  ];
  $('#dc-chart').innerHTML = chart({ w: 860, h: 290, xmin: 0, xmax: 24, ymin: 0, ymax, xticks: XT24, xfmt: hrFmt, yticks: [0, ymax / 4, ymax / 2, ymax * .75, ymax].map(Math.round), ylabel: 'kW  ·  kWh per hour', layers, aria: '24 hour load, solar and Gap-at-Risk forecast', pad: { l: 50 } });
  const wrap = $('#dc-chart');
  wrap.onmousemove = e => {
    const svg = wrap.querySelector('svg'), r = svg.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width * 860, h = (x - 50) / (860 - 62) * 24;
    if (h < 0 || h >= 24) return;
    const i = Math.min(95, Math.floor(h * 4)), hr = Math.floor(h);
    $('#dc-hover').innerHTML = `<b>${hh(i)}</b> · load ${f0(F.load.q50[i])} kW (q10–q90: ${f0(F.load.q10[i])}–${f0(F.load.q90[i])}) · solar ${f0(F.solar.q50[i])} kW (${f0(F.solar.q10[i])}–${f0(F.solar.q90[i])}) · Gap-at-Risk in the hour ${String(hr).padStart(2, '0')}:00: 80% ${f1(F.gar_hourly.q80[hr])} · 90% ${f1(F.gar_hourly.q90[hr])} kWh`;
  };
}

function ledgerTable() {
  const S = SD(state.dt), all = ledgerRows(S), rows = state.ledgerAll ? all : all.filter(x => x.event);
  const lanes = a => a.length ? 'L' + a.join(',L') : '—';
  $('#dc-ledger').innerHTML = `<table><thead><tr><th>Time</th><th>Grid</th><th>Source</th><th class="r">Planned batt kW</th><th class="r">Executed batt kW</th><th>Lanes shed (planned → executed)</th><th>Flags</th><th class="r">SoC kWh</th><th class="r">DT import kW</th><th class="r">V min p.u.</th><th>Hash</th></tr></thead><tbody>` +
    rows.map(({ r, pl, el, dev, flags }) => `<tr${dev ? ' class="hl"' : ''}><td class="num">${r.clock}</td><td>${r.up ? 'up' : '<b style="color:#8a5a00">out</b>'}</td><td>${esc(r.src)}</td><td class="r num">${r.pb == null ? '—' : f1(r.pb)}</td><td class="r num">${f1(r.eb)}</td><td>${r.pl ? lanes(pl) : '—'} → ${lanes(el)}</td><td class="small">${flags.length ? esc(flags.join('; ')) : ''}</td><td class="r num">${f1(r.soc)}</td><td class="r num">${f0(r.dt)}</td><td class="r num">${(r.v == null ? '–' : r.v.toFixed(3))}</td><td class="small" style="font-family:var(--mono)">${esc(r.h)}</td></tr>`).join('') +
    `</tbody></table>`;
  $('#dc-lcount').textContent = `${rows.length} of ${all.length} ledger entries so far today`;
}

function kpisHtml() {
  const id = state.dt, dt = DTX(id), S = SD(id), F = dt.forecast, sm = S.summary, size = state.size;
  if (!F) return '<div class="card"><p class="muted">Waiting for the first day-ahead forecast for this DT.</p></div>';
  const net = F.gar_window_net_of_battery_kwh[String(size)], g = F.gar_window_gross_kwh;
  const cur = F.curtailment;
  const scale = 110, pw = (sm.peak_dt_loading_with || 0) * 100, po = (sm.peak_dt_loading_without || 0) * 100;
  const pos = v => Math.min(v, scale) / scale * 100;
  const ok = sm.critical_protected;
  const rem = dt.gar_remaining; let live = '';
  const now = SG.nowSlot(id);
  for (let i = Math.min(now, 95); i >= 0; i--) if (rem && rem.p90[i] != null) { live = `<div class="ci"><b>remaining now</b> (${hh(i)}): 90% ${f0(rem.p90[i])} kWh</div>`; break; }
  return `<div class="grid g4">
      <div class="card kpi"><h3>Gap-at-Risk · 17:30–23:30 ${tag('SIM')}</h3><div class="v">${f0(g.p90)}<small>kWh @ 90%</small></div>
        <div class="l">likely ${f0(g.likely)} · 80% ${f0(g.p80)} kWh · gross, before battery</div><div class="ci">after ${size} kWh battery: 80% ${f0(net.p80)} · 90% ${f0(net.p90)} kWh residual</div>${live}</div>
      <div class="card kpi"><h3>Curtailment signal ${tag('SIM')}</h3>
        <div style="margin:3px 0 6px"><span class="pill ${cur.announced ? 'warn' : 'mute'}" style="font-size:13px">${cur.announced ? 'Yes · announced day-ahead' : 'None announced'}</span></div>
        <div class="v" style="font-size:20px">${cur.announced ? `${hh(cur.start_slot)} – ${hh(cur.start_slot + cur.dur_slots)}` : 'no signal'}</div>
        <div class="l">${cur.announced ? 'Neighbourhood pre-positions battery and flexible loads. (Simulated signal: a real feed needs a DISCOM agreement.)' : 'Unannounced trips remain possible; GaR includes them.'}</div></div>
      <div class="card kpi dtgauge"><h3>DT loading · peak so far ${tag('SIM')}</h3>
        <div class="v">${f0(pw)}<small>% with SetuGrid</small></div>
        <div class="bar" style="background:linear-gradient(90deg,#d9f0e0 0 ${pos(80)}%,#fbf0d3 ${pos(80)}% ${pos(90)}%,#f8dcda ${pos(90)}% 100%)"><span class="mk alt" style="left:${pos(po)}%" title="without SetuGrid ${f0(po)}%"></span><span class="mk" style="left:${pos(pw)}%" title="with SetuGrid ${f0(pw)}%"></span><span style="position:absolute;left:${pos(100)}%;top:-3px;height:22px;border-left:2px dashed #b3261e"></span></div>
        <div class="ticks"><span style="left:0">0</span><span style="left:${pos(80)}%">80%</span><span style="left:${pos(100)}%;color:#b3261e">100%</span></div>
        <div class="ci">grey marker: without SetuGrid ${f0(po)}% · ${f1(sm.hours_above_80_without)} → ${f1(sm.hours_above_80_with)} h above 80%</div></div>
      <div class="card kpi"><h3>Critical-lane protection ${tag('SIM')}</h3>
        <div style="margin:3px 0 6px"><span class="pill ${ok ? 'ok' : 'bad'}" style="font-size:13px">${ok ? 'Protected' : f0(sm.crit_outage_min_with) + ' min unserved'}</span></div>
        <div class="small" style="font-weight:600">${D.feeder.critical_nodes.map(n => `${shield('')} ${esc(n.name)}`).join('<br>')}</div>
        <div class="l">${size} kWh reserve · B0 would lose ${f0(sm.crit_outage_min_without)} min so far</div></div>
    </div>`;
}
function healthHtml() {
  const h = SD(state.dt).health, head = `<h3>Battery health &amp; emissions ${tag('SIM')}</h3>`;
  if (!h) return `<div class="card">${head}<p class="small muted" style="margin:0">No battery history yet. Figures appear after the first simulated step.</p></div>`;
  const two = (o, f) => { const a = f(o.low), b = f(o.high); return a === b ? a : `${a} to ${b}`; };
  const co2 = h.co2_kg, signed = v => (v > 0.05 ? '+' : v < -0.05 ? '−' : '') + f1(Math.abs(v));
  const row = (n, v, bold) => `<tr><td>${bold ? '<b>' + n + '</b>' : n}</td><td class="r num">${bold ? '<b>' : ''}${signed(v)}${bold ? '</b>' : ''}</td></tr>`;
  return `<div class="card">${head}
    <div class="grid g4">
      <div><div class="l">equivalent cycles so far</div><div class="v" style="font-size:20px">${f1(h.cycles)}</div><div class="ci">${f0(h.cycles_per_year)} a year at this rate, over ${f1(h.days)} day${h.days >= 1.05 ? 's' : ''}</div></div>
      <div><div class="l">state of health, estimated from cycles</div><div class="v" style="font-size:20px">${two(h.soh, v => f1(100 * v))}%</div><div class="ci">not measured; ignores age and heat</div></div>
      <div><div class="l">projected life at this rate</div><div class="v" style="font-size:20px">${two(h.life_y, v => f1(v))} years</div><div class="ci">assumed LFP cycle ratings, capped at 10 years</div></div>
      <div><div class="l">net CO₂ avoided, kg (− means added)</div>${co2 ? `<table class="small"><tbody>${row('Solar used in cuts, vs diesel', co2.cuts_solar)}${row('Grid charge used in cuts, vs diesel', co2.cuts_grid)}${row('Solar hours to evening (assumed factors)', co2.shift)}${row('Other battery losses', co2.other)}${row('Net', co2.net, 1)}</tbody></table>` : '<div class="ci">not recorded for this history</div>'}</div>
    </div>
    <p class="small muted" style="margin:6px 0 0">Covers every day on record up to when this page was loaded.</p></div>`;
}
function clockHtml() {
  const dt = DTX(state.dt), k = dt.clock || {}, on = !!(window.LIVE && window.LIVE.connected);
  return `<span class="live-pill ${on ? 'on' : 'off'}">${on ? 'Live' : 'Offline'}</span> ${SG.D.dts[state.dt].live ? 'real' : 'simulated'} time <b class="num">${esc(k.clock || '--:--')}</b> ${SG.D.dts[state.dt].live ? ' · live weather, recorded cuts, modelled demand (not hardware)' : ` · day ${k.day != null ? k.day + 1 : '–'} of the run · feed: <b>simulator</b> (not hardware)`}`;
}
function tick() {
  if (!$('#dc-kpis')) return;
  $('#dc-kpis').innerHTML = kpisHtml();
  $('#dc-health').innerHTML = healthHtml();
  $('#dc-clock').innerHTML = clockHtml();
  drawChart();
  const sc = $('#dc-ledger'), top = sc ? sc.scrollTop : 0;
  ledgerTable(); if (sc) sc.scrollTop = top;
}
R.discomTick = tick;
R.discom = function () {
  const id = state.dt, dt = DTX(id), F = dt.forecast;
  $('#v-discom').innerHTML = `
    <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:10px">
      <div><h1 style="margin:0">Transformer</h1><div class="muted small" id="dc-clock"></div></div>
    </div>
    <p class="small muted" style="margin:0 0 12px">Scenario: ${esc(dt.scenario_name)}. Battery ${state.size} kWh. ${tag('SIM')} ${tag('SYN')} Each neighbourhood runs on its own clock.</p>
    <div id="dc-kpis"></div>
    <div id="dc-health" style="margin-top:14px"></div>

    <div class="card" style="margin-top:14px">
      <h3>24 h forecast · load, solar and Gap-at-Risk ${tag('SIM')} <span class="sp"></span><label class="small" style="text-transform:none;letter-spacing:0;font-weight:400"><input type="checkbox" id="dc-act" ${state.showActual ? 'checked' : ''}> show what actually happened (dotted)</label></h3>
      <div class="legend"><span><i style="background:#16385a"></i>load q50 · band q10–q90</span><span><i style="background:#c58a00"></i>solar q50 · band q10–q90</span><span><i class="fill" style="background:#b3261e"></i>Gap-at-Risk per hour, 80% (dark) and 90% (light)</span></div>
      <div class="chartwrap" id="dc-chart"></div>
      <div class="small muted" id="dc-hover" style="min-height:18px;margin-top:4px">Hover the chart for hourly values. Forecast issued at 12:00 the day before. Model: LightGBM quantile + Tobit suppressed-demand + online CQR + correlated copula bootstrap${F && F.forecast_trust && F.forecast_trust.load && F.forecast_trust.load.rolling_14d_coverage != null ? ` · Forecast trust: load ${f0(F.forecast_trust.load.rolling_14d_coverage * 100)}% (${esc(F.forecast_trust.load.status)})` : ''}; tested on synthetic data only.</div>
    </div>

    <div class="card" style="margin-top:14px">
      <h3>Planned vs executed actions · M&amp;V ledger ${tag('SIM')} <span class="sp"></span>
        <label class="small" style="text-transform:none;letter-spacing:0;font-weight:400"><input type="checkbox" id="dc-all" ${state.ledgerAll ? 'checked' : ''}> show all steps so far</label> <button class="btn" id="dc-verify" style="margin-left:8px;padding:3px 8px">Verify hash chain</button> <span id="dc-vres" class="small"></span></h3>
      <p class="small muted" style="margin:0 0 6px">Append-only, hash-chained log stored in PostgreSQL: each entry stores the hash of the one before it; updates and deletes are blocked by the database. Battery kW: + discharge, − charge. Highlighted rows: executed differs from planned. <b id="dc-lcount"></b>.</p>
      <div class="scroll" id="dc-ledger" style="max-height:360px"></div>
    </div>
    <p class="small faint" style="margin-top:10px">DISCOM stays sole authority over the grid. SetuGrid recommends and reports; it never controls DISCOM equipment.</p>`;
  $('#dc-act').onchange = e => { state.showActual = e.target.checked; drawChart(); };
  $('#dc-all').onchange = e => { state.ledgerAll = e.target.checked; ledgerTable(); };
  $('#dc-verify').onclick = async () => {
    $('#dc-vres').textContent = 'checking…';
    try {
      const r = await window.LIVE.api(`/api/dts/${state.dt}/ledger/verify?size=${state.size}`);
      $('#dc-vres').innerHTML = r.ok ? `<b style="color:#1b7a3d">✓ chain intact</b> · ${r.rows} rows recomputed from stored payloads` : `<b style="color:#b3261e">✗ broken at seq ${r.first_bad_seq}</b>`;
    } catch (e) { $('#dc-vres').textContent = 'verification needs the API (offline)'; }
  };
  tick();
};
})();
