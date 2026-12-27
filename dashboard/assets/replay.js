/* Site explorer, system comparison and the replayed day. Data: assets/results.json, built from out/replay.json. */
(async function () {
'use strict';
const { $, $$, esc, f0, f1, f2, hh, chart, HX, XT24, hrFmt } = window.SGLib;
const tag = k => `<span class="tag ${k.toLowerCase()}">${{ REAL: 'MEASURED', SIM: 'SIMULATED' }[k]}</span>`;
const base = document.currentScript ? document.currentScript.src : $('script[src*="replay.js"]').src;
let P;
try {
  const r = await fetch(new URL('results.json', base)); if (!r.ok) throw new Error('HTTP ' + r.status);
  P = (await r.json()).replay;
} catch (e) {
  ['#site-table', '#ladder', '#day'].forEach(s => { if ($(s)) $(s).innerHTML = '<p class="note" style="padding:16px">The result data could not be loaded. Reload the page to try again.</p>'; });
  return;
}
const ratio = v => v < 1 && v >= .995 ? 'just under 1' : f2(v);
const PILL = { Deploy: 'ok', Pilot: 'warn', Monitor: 'mute' }, RANK = { Deploy: 0, Pilot: 1, Monitor: 2 };

if ($('#site-table')) {
  const sites = Object.entries(P.sites).sort((a, b) => RANK[a[1].recommendation.tier] - RANK[b[1].recommendation.tier] || b[1].bcr.SG_value_wear.central - a[1].bcr.SG_value_wear.central);
  let sel = sites[0][0];
  $('#site-table').innerHTML = `<table><thead><tr><th>Site</th><th class="r">Cuts a day</th><th class="r">Minutes off a day</th><th class="r">Lost in solar hours</th><th class="r">Unserved energy, kWh a day</th><th class="r">Critical minutes a day</th><th class="r">Benefit ÷ cost<br>central / cautious</th><th>Advice</th></tr></thead><tbody>` + sites.map(([k, s]) => {
    const q = s.supply, b = s.configs.B0, n = s.configs.SG_value_wear;
    return `<tr class="pick" data-k="${k}"><td><button type="button" class="site-btn">${esc(s.name)}</button><br><span class="small muted">${esc(s.state)}</span></td><td class="r num">${f1(q.interruptions_per_day)}</td><td class="r num">${f0(q.outage_min_per_day)}</td><td class="r num">${f0(q.share_outage_09_16_pct)}%</td><td class="r num">${f0(b.unserved_kwh)} → <b>${f0(n.unserved_kwh)}</b></td><td class="r num">${f0(b.crit_outage_min)} → <b>${f1(n.crit_outage_min)}</b></td><td class="r num" style="white-space:nowrap">${ratio(s.bcr.SG_value_wear.central)} / ${f2(s.bcr.SG_value_wear.conservative)}</td><td><span class="pill ${PILL[s.recommendation.tier]}">${s.recommendation.tier}</span></td></tr>`;
  }).join('') + '</tbody></table>';
  const show = k => {
    sel = k;
    $$('#site-table tr[data-k]').forEach(r => { r.classList.toggle('sel', r.dataset.k === k); r.querySelector('button').setAttribute('aria-pressed', String(r.dataset.k === k)); });
    const s = P.sites[k], q = s.supply, u = s.sustainability, m = q.outage_min_by_hour, ymax = Math.max(1, Math.ceil(Math.max(...m)));
    $('#site-detail').innerHTML = `<div class="two even" style="gap:44px"><div><h3>When ${esc(s.name)} lost supply ${tag('REAL')}</h3><div class="chartwrap">${chart({
      w: 520, h: 230, xmin: 0, xmax: 24, ymin: 0, ymax, xticks: XT24, xfmt: hrFmt, yticks: [0, ymax / 2, ymax], ylabel: 'minutes per day', aria: 'Outage minutes by hour of day at ' + s.name,
      layers: [{ type: 'rect', x0: 9, x1: 16, color: '#d08a00', opacity: .13, label: 'solar hours' }, { type: 'bars', x: m.map((_, i) => i + .5), y: m, w: .8, color: '#0f2f4a', opacity: .9 }]
    })}</div></div><div><h3>Recommended action <span class="pill ${PILL[s.recommendation.tier]}">${s.recommendation.tier}</span></h3><ol style="margin:0 0 16px">${s.recommendation.actions.map(a => `<li style="margin-bottom:6px">${esc(a)}</li>`).join('')}</ol>
      <p class="small muted">Typical cut ${f0(q.median_interruption_min)} minutes, longest ${f1(q.longest_interruption_h)} hours. Voltage was too low for ${f1(q.low_voltage_evening_pct)}% of supplied evening time. Readings cover ${f1(q.data_coverage_pct)}% of the year.</p>
      <p class="small muted">In the replay, ${f0(u.solar_kept_kwh_yr)} kWh of solar a year stayed in use during cuts, and the battery ran ${f0(u.battery_cycles_yr)} full cycles a year. ${tag('SIM')}</p></div></div>`;
  };
  $$('#site-table tr[data-k]').forEach(r => r.addEventListener('click', () => show(r.dataset.k)));
  show(sel);
}

if ($('#ladder')) {
  const M = P.pooled.configs, rows = [['B0', 'No battery'], ['B1_rules', 'Battery, simple rules'], ['B2_det', 'Battery, planned from a single forecast'], ['B2H_static', 'Battery, planned, fixed 70% reserve'], ['SG_before', 'SetuGrid without solar in cuts'], ['B1_cautious', 'Simple rules with solar in cuts'], ['SG_value_wear', 'SetuGrid with solar in cuts']].filter(r => M[r[0]]);
  const top = M.B0.unserved_kwh;
  $('#ladder').innerHTML = rows.map(([k, n]) => `<div class="bar${k === 'SG_value_wear' ? ' on' : ''}"><div><span>${n}</span><span class="num">${f1(M[k].unserved_kwh)} kWh</span></div><i style="width:${100 * M[k].unserved_kwh / top}%"></i></div>`).join('') +
    `<p class="note">Average unserved energy a day over six sites. Shorter is better. Solar in cuts is capped at 9.4 kW. ${tag('SIM')}</p>`;
}

if ($('#day')) {
  const x = P.example_day, site = P.sites[x.site], n = 96, ymax = Math.ceil(Math.max(...x.load) / 20) * 20, kwh = P.meta.battery_kwh, cuts = [];
  for (let i = 0; i < n; i++) if (!x.up[i]) { let j = i; while (j < n && !x.up[j]) j++; cuts.push([i, j]); i = j; }
  $('#day-title').textContent = `${site.name}, ${new Date(x.date + 'T00:00:00Z').toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' })}. Drag the slider to see what the system does as the supply comes and goes.`;
  $('#day').innerHTML = `<div class="legend"><span><i class="fill" style="background:#b3261e;opacity:.25"></i>grid off (measured)</span><span><i style="background:#8190a0"></i>demand</span><span><i class="fill" style="background:#0b7c77"></i>served during cuts</span><span><i style="background:#d08a00"></i>solar available</span></div>
    <div class="chartwrap" id="day-c"></div><label class="sr" for="day-s">Time of day</label><input id="day-s" style="margin-left:3.8%;width:95.7%" type="range" min="0" max="95" value="${cuts.length ? cuts[0][0] + 1 : 48}">
    <div class="two" style="gap:32px;margin-top:14px"><div><b class="num" style="font-size:2.2rem;line-height:1.1" id="day-t"></b><p id="day-g" style="font-weight:600;margin-top:6px"></p></div><p id="day-say" class="lead" aria-live="polite"></p></div>
    <p class="note">This is the test day with the most daytime cuts at this site, not a typical one. Cuts are measured and weather is a satellite-based estimate; demand, solar panels and battery are simulated. Here up to 30 kW of solar stays on, more than the 9.4 kW used in our main results.</p>`;
  const draw = i => {
    $('#day-c').innerHTML = chart({ w: 1040, h: 300, xmin: 0, xmax: 24, ymin: 0, ymax, xticks: XT24, xfmt: hrFmt, yticks: [0, ymax / 2, ymax], ylabel: 'kW', aria: 'Demand, solar and energy served over the day', layers: [
      ...cuts.map(([a, b]) => ({ type: 'rect', x0: a / 4, x1: b / 4, color: '#b3261e', opacity: .1 })), { type: 'line', x: HX, y: x.load, color: '#8190a0', width: 1.6, dash: '4 3' },
      { type: 'area', x: HX, y0: x.served.map(() => 0), y1: x.served.map((v, k) => x.up[k] ? null : v), color: '#0b7c77', opacity: .55 }, { type: 'line', x: HX, y: x.pv_available, color: '#d08a00', width: 2 }, { type: 'vline', x: i / 4 + .125, color: '#0d2233', width: 2 }] });
    const up = x.up[i], b = x.batt[i], pv = x.pv[i], share = 100 * x.served[i] / x.load[i];
    $('#day-t').textContent = hh(i); $('#day-g').textContent = up ? 'Grid on' : 'Grid off'; $('#day-g').style.color = up ? '#14612f' : '#b3261e';
    const batt = b > .3 ? `The battery supplies ${f0(b)} kW` : b < -.3 ? `The battery charges at ${f0(-b)} kW` : 'The battery is resting', soc = ` and holds ${f0(x.soc[i])} of ${kwh} kWh.`;
    $('#day-say').textContent = (up ? `All ${f0(x.load[i])} kW of demand is met. ` : share < 1 ? 'The stored energy has run out, so nothing is supplied until the grid returns. A small battery cannot cover a cut this long. ' : `${f0(share)}% of demand is met${share > 99 ? '' : ', critical services first'}. ${pv > .3 ? `Solar that would normally shut down provides ${f0(pv)} kW. ` : ''}`) + batt + soc;
  };
  $('#day-s').addEventListener('input', e => draw(+e.target.value)); draw(+$('#day-s').value);
}
})();
