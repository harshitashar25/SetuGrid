/* Operations: the state of every neighbourhood this account can see, right now, and what changed recently. */
(function () {
const { D, $, $$, esc, f0, f1, hh, tag, state, chart, HX, XT24, hrFmt, nowSlot, setDt, R } = SG;
const at = (id, now) => D.dts[id].sizes[String(state.size)].trace;

function dayChart(id) {
  const T = at(id), load = T.load, cuts = [], ymax = Math.ceil(Math.max(40, ...load.filter(v => v != null)) / 20) * 20;
  for (let i = 0; i < 96; i++) if (T.up[i] === 0) { let j = i; while (j < 96 && T.up[j] === 0) j++; cuts.push({ type: 'rect', x0: i / 4, x1: j / 4, color: '#b3261e', opacity: .14 }); i = j; }
  return chart({ w: 420, h: 150, xmin: 0, xmax: 24, ymin: 0, ymax, xticks: [0, 6, 12, 18, 24], xfmt: hrFmt, yticks: [0, ymax], ylabel: 'kW', pad: { b: 20, t: 8 }, aria: `${id}: power needed and served today`, layers: [...cuts,
    { type: 'line', x: HX, y: load, color: '#8190a0', width: 1.4, dash: '4 3', step: true }, { type: 'line', x: HX, y: T.served, color: '#0b7c77', width: 2, step: true }] });
}
function site(id) {
  const e = D.dts[id], S = e.sizes[String(state.size)], T = S.trace, sm = S.summary, n = nowSlot(id), has = T.soc[n] != null, up = T.up[n] !== 0;
  const shed = has ? T.shed[n].reduce((a, x) => a + x, 0) : 0, F = e.forecast, g = F && F.gar_window_gross_kwh, soc = has ? 100 * T.soc[n] / state.size : null;
  const pill = !has ? '<span class="pill mute">Waiting for data</span>' : up ? '<span class="pill ok">Grid on</span>' : '<span class="pill bad">Grid off, running on battery</span>';
  return `<article class="card site"><header><div><h2>${esc(id)}</h2><span class="small muted">${esc(e.scenario_name || '')} · ${esc((e.clock && e.clock.clock) || '--:--')}</span></div>${pill}</header>${weather(e.live)}
    <dl><div><dt>Power needed</dt><dd>${has ? f0(T.load[n]) + ' kW' : '–'}</dd></div><div><dt>Battery</dt><dd>${has ? f0(soc) + '%' : '–'}</dd></div><div><dt>Lanes waiting</dt><dd>${has ? shed + ' of 4' : '–'}</dd></div></dl>
    <div class="soc" role="img" aria-label="Battery charge ${has ? f0(soc) : 0}%"><i style="width:${has ? soc : 0}%"></i></div>
    <div class="chartwrap">${dayChart(id)}</div>
    <p class="small ${sm.critical_protected ? '' : 'alert'}">${sm.critical_protected ? 'Critical services have had no cut today.' : `Critical services lost ${f0(sm.crit_outage_min_with)} minutes today.`} ${g ? `Evening risk: up to ${f0(g.p90)} kWh short (90% confidence).` : 'No forecast for today yet.'}</p>
    <div class="acts"><a class="btn pri" href="#day" data-dt="${esc(id)}">Replay the day</a><a class="btn" href="#transformer" data-dt="${esc(id)}">Transformer details</a></div></article>`;
}
function weather(w) {
  if (!w) return '';
  const day = new Date(w.cuts_from + 'T00:00:00Z').toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }), at = new Date(w.fetched_at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' });
  return `<p class="live-wx"><b>${f1(w.temp_c)} °C, ${w.sun_w_m2 < 1 ? 'no sun' : 'sunshine ' + f0(w.sun_w_m2) + ' W/m²'}</b> at Saharsa. ${w.status === 'live' ? `Live weather estimate, fetched ${at}` : `Weather service unreachable, using the forecast fetched ${at}`} (<a href="https://open-meteo.com" target="_blank" rel="noopener">Open-Meteo</a>). Updates every 15 minutes. Cuts are those recorded here on ${day}. Demand is modelled.</p>`;
}
function events() {
  const out = [];
  for (const id of D.dt_ids) {
    const T = at(id), n = nowSlot(id), sum = i => T.shed[i] ? T.shed[i].reduce((a, x) => a + x, 0) : 0;
    for (let i = 1; i <= n; i++) {
      if (T.soc[i] == null || T.soc[i - 1] == null) continue;
      const add = (text, kind) => out.push({ id, i, ago: n - i, text, kind });
      if (T.up[i] === 0 && T.up[i - 1] === 1) add('Grid failed. Priority lane moved to the battery.', 'bad');
      if (T.up[i] === 1 && T.up[i - 1] === 0) add('Grid returned.', 'ok');
      if (T.up[i] === 0 && T.pv[i] > .05 && !(T.up[i - 1] === 0 && T.pv[i - 1] > .05)) add(`Solar kept on at ${f1(T.pv[i])} kW during the cut.`, 'sun');
      if (sum(i) > sum(i - 1)) add(`${sum(i)} of 4 ordinary lanes waiting their turn.`, 'warn');
      if (T.source[i] !== 'optimiser' && T.source[i] !== T.source[i - 1]) add(`Controller stepped down to ${esc(T.source[i])}.`, 'warn');
    }
  }
  return out.sort((a, b) => a.ago - b.ago).slice(0, 12);
}
function paint() {
  const ids = D.dt_ids, sum = k => ids.reduce((a, id) => a + (D.dts[id].sizes[String(state.size)].summary[k] || 0), 0);
  const w0 = sum('unserved_without_kwh'), w1 = sum('unserved_with_kwh'), c0 = sum('crit_outage_min_without'), c1 = sum('crit_outage_min_with');
  $('#ops-kpi').innerHTML = `<div class="card kpi"><div class="v">${ids.filter(id => at(id).up[nowSlot(id)] === 0).length} <small>of ${ids.length}</small></div><div class="l">neighbourhoods without grid supply now</div></div>
    <div class="card kpi"><div class="v">${f0(w1)} <small>kWh</small></div><div class="l">unserved today, against ${f0(w0)} kWh without SetuGrid</div></div>
    <div class="card kpi"><div class="v">${f0(c1)} <small>min</small></div><div class="l">critical services without power today, against ${f0(c0)} min without SetuGrid</div></div>`;
  $('#ops-sites').innerHTML = ids.map(site).join('');
  $$('#ops-sites a[data-dt]').forEach(a => a.addEventListener('click', () => setDt(a.dataset.dt, true)));
  const ev = events();
  $('#ops-ev').innerHTML = ev.length ? `<table><thead><tr><th>Time</th><th>Neighbourhood</th><th>What happened</th></tr></thead><tbody>${ev.map(e => `<tr><td class="num">${hh(e.i)}</td><td>${esc(e.id)}</td><td><i class="dot ${e.kind}"></i>${e.text}</td></tr>`).join('')}</tbody></table>` : '<p class="muted">Nothing unusual yet today. Cuts, lane changes and fallbacks appear here as they happen.</p>';
}
R.opsTick = paint;
R.ops = function () {
  $('#v-ops').innerHTML = `<h1>Operations</h1><p class="lead">Every neighbourhood on this account, updated with each reading. ${D.dt_ids.some(id => D.dts[id].live) ? 'LIVE-1 runs on the real clock with live weather. The others are made-up scenarios on a fast clock.' : ''} ${tag('SIM')}</p>
    <div class="grid g3" id="ops-kpi"></div><div class="sites" id="ops-sites"></div>
    <div class="card" style="margin-top:18px"><h2>Recent events</h2><div id="ops-ev" style="overflow:auto"></div></div>
    <p class="small muted" style="margin-top:12px">In the charts, dashed grey is power needed, teal is power served and red bands are cuts.</p>`;
  paint();
};
})();
