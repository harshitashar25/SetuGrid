/* Real Outages tab: measured supply interruptions + real weather replayed through the controller (setugrid/replay.py). */
(function () {
const { D, $, $$, esc, f0, f1, f2, tag, chart, HX, XT24, hrFmt, R } = SG;
const P = D.replay;
const pct = c => Math.abs(c.pct) < .5 ? 'about 0%' : `${c.pct > 0 ? '+' : '−'}${Math.abs(c.pct).toFixed(0)}%`;
const ci = c => `90% CI ${c.ci90.map(x => (x > 0 ? '+' : '−') + Math.abs(x).toFixed(0)).join(' to ')}%`;
const PILL = { Deploy: 'ok', Pilot: 'warn', Monitor: 'mute' }, RANK = { Deploy: 0, Pilot: 1, Monitor: 2 };
// PostgreSQL JSONB does not keep key order, so the display order is set here.
const ORDER = ['B0', 'B1_rules', 'B2H_static', 'SG_before', 'SG_cautious', 'B1_rules_solar', 'SG_solar', 'SG_new'];
let sel = null;

function siteList() {
  return Object.entries(P.sites).sort((a, b) => RANK[a[1].recommendation.tier] - RANK[b[1].recommendation.tier] || b[1].bcr.SG_cautious.central - a[1].bcr.SG_cautious.central);
}
function detail() {
  const s = P.sites[sel], q = s.supply, hc = Array.from({ length: 24 }, (_, i) => i + .5), m = q.outage_min_by_hour;
  const ymax = Math.max(1, Math.ceil(Math.max(...m)));
  $('#re-detail').innerHTML = `<h3>${esc(s.name)}, ${esc(s.state)} · recommended action <span class="pill ${PILL[s.recommendation.tier]}">${s.recommendation.tier}</span></h3>
    <div class="grid g2"><div><b class="small">When the supply failed, minutes per day by hour ${tag('REAL')}</b><div class="chartwrap">${chart({
      w: 520, h: 210, xmin: 0, xmax: 24, ymin: 0, ymax, xticks: XT24, xfmt: hrFmt, yticks: [0, ymax / 2, ymax], ylabel: 'min per day', aria: 'Outage minutes by hour of day',
      layers: [{ type: 'rect', x0: 9, x1: 16, color: '#c58a00', opacity: .13, label: 'solar hours' }, { type: 'bars', x: hc, y: m, w: .8, color: '#16385a', opacity: .85 }]
    })}</div></div>
    <div><ol style="margin:4px 0 10px;padding-left:20px">${s.recommendation.actions.map(a => `<li style="margin-bottom:5px">${esc(a)}</li>`).join('')}</ol>
      <p class="small muted" style="margin:0">Median cut ${f0(q.median_interruption_min)} min, longest ${f1(q.longest_interruption_h)} h. Under 207 V for ${f1(q.low_voltage_evening_pct)}% of supplied evening minutes. Data present for ${f1(q.data_coverage_pct)}% of the year.<br>
      Rule ${tag('ASM')}: Deploy if benefit-cost ratio is at least 1 on the conservative value of lost load; Pilot if only on the central value; otherwise Monitor.</p></div></div>`;
}
function table() {
  $('#re-table').innerHTML = `<table><thead><tr><th>Site</th><th class="r">Cuts / day ${tag('REAL')}</th><th class="r">Min / day off ${tag('REAL')}</th><th class="r">In solar hours ${tag('REAL')}</th><th class="r">Low volts, evening ${tag('REAL')}</th><th class="r">Unserved kWh / day ${tag('SIM')}</th><th class="r">Critical min / day ${tag('SIM')}</th><th class="r">Benefit-cost: central / conservative ${tag('ASM')}</th><th>Action</th></tr></thead><tbody>` +
    siteList().map(([k, s]) => { const q = s.supply, b = s.configs.B0, n = s.configs.SG_cautious; return `<tr data-k="${k}" tabindex="0" style="cursor:pointer" class="${k === sel ? 'sel' : ''}"><td><b>${esc(s.name)}</b><br><span class="small muted">${esc(s.state)}</span></td><td class="r num">${f1(q.interruptions_per_day)}</td><td class="r num">${f0(q.outage_min_per_day)}</td><td class="r num">${f0(q.share_outage_09_16_pct)}%</td><td class="r num">${f0(q.low_voltage_evening_pct)}%</td><td class="r num">${f0(b.unserved_kwh)} → <b>${f0(n.unserved_kwh)}</b></td><td class="r num">${f0(b.crit_outage_min)} → <b>${f1(n.crit_outage_min)}</b></td><td class="r num">${f2(s.bcr.SG_cautious.central)} / ${f2(s.bcr.SG_cautious.conservative)}</td><td><span class="pill ${PILL[s.recommendation.tier]}">${s.recommendation.tier}</span></td></tr>`; }).join('') + '</tbody></table>';
  $$('#re-table tr[data-k]').forEach(tr => { const go = () => { sel = tr.dataset.k; table(); detail(); }; tr.onclick = go; tr.onkeydown = e => { if (e.key === 'Enter') go(); }; });
}
function dayChart() {
  const x = P.example_day, ymax = Math.ceil(Math.max(...x.load) / 20) * 20, out = [];
  for (let i = 0; i < 96; i++) if (!x.up[i]) { let j = i; while (j < 96 && !x.up[j]) j++; out.push({ type: 'rect', x0: i / 4, x1: j / 4, color: '#b3261e', opacity: .1 }); i = j; }
  $('#re-day').innerHTML = chart({ w: 860, h: 250, xmin: 0, xmax: 24, ymin: 0, ymax, xticks: XT24, xfmt: hrFmt, yticks: [0, ymax / 2, ymax], ylabel: 'kW', aria: 'One real outage day replayed', layers: [...out,
    { type: 'line', x: HX, y: x.load, color: '#8190a0', width: 1.4, dash: '4 3' }, { type: 'area', x: HX, y0: x.served.map(() => 0), y1: x.served.map((v, i) => x.up[i] ? null : v), color: '#0b7c77', opacity: .55 },
    { type: 'line', x: HX, y: x.pv_available, color: '#c58a00', width: 2 }] });
}
R.real = function () {
  if (!P) { $('#v-real').innerHTML = '<div class="card">No replay results loaded. Run <code>python -m setugrid.replay</code>, then <code>python -m live.migrate_static</code>.</div>'; return; }
  sel = sel || siteList()[0][0];
  const c = P.pooled.comparisons, m = P.pooled.configs, L = P.meta.labels, names = ORDER.filter(n => L[n]);
  const top = Math.max(...names.map(n => m[n].unserved_kwh)), g = P.risk_calibration, ac = D.ac_validation;
  $('#v-real').innerHTML = `
    <h1>Real outages · six Indian sites, ${P.meta.n_site_days} test days</h1>
    <p class="lead">Much of the lost supply happens while the sun is up, when rooftop solar is normally forced off. A shared battery helps; letting it keep that solar running behind an open transfer switch helps further. Headline figures cap island solar at 9.4 kW, in line with a battery maker's guideline.</p>
    <p class="small muted" style="margin:0 0 12px">${tag('REAL')} ${esc(P.meta.real)} ${tag('SIM')} ${esc(P.meta.modelled)}</p>
    <div class="grid g4">
      <div class="card kpi"><h3>Unserved energy ${tag('SIM')}</h3><div class="v">${pct(c.SG_cautious_vs_B0.unserved_kwh)}</div><div class="ci">${ci(c.SG_cautious_vs_B0.unserved_kwh)}</div><div class="l">against doing nothing, ${P.meta.battery_kwh} kWh battery</div></div>
      <div class="card kpi"><h3>Critical-load outage ${tag('SIM')}</h3><div class="v">${f0(m.B0.crit_outage_min)} → ${f0(m.SG_cautious.crit_outage_min)}<small>min/day</small></div><div class="ci">${ci(c.SG_cautious_vs_B0.crit_outage_min)}</div><div class="l">six-site average</div></div>
      <div class="card kpi"><h3>Against our earlier version ${tag('SIM')}</h3><div class="v">${pct(c.SG_cautious_vs_SG_before.unserved_kwh)}</div><div class="ci">${ci(c.SG_cautious_vs_SG_before.unserved_kwh)}</div><div class="l">same battery, almost all from solar islanding · ${f1(m.SG_cautious.pv_island_kwh)} kWh/day of solar used in outages</div></div>
      <div class="card kpi"><h3>Network losses ${tag('SIM')}</h3><div class="v">${pct(c.SG_new_vs_SG_solar.loss_kwh)}</div><div class="ci">${f1(m.SG_solar.loss_kwh)} → ${f1(m.SG_new.loss_kwh)} kWh/day</div><div class="l">from a 15 kvar capacitor at the transformer</div></div>
    </div>
    <div class="card" style="margin-top:14px"><h3>Which transformer first? Click a site</h3><div class="scroll" id="re-table" style="max-height:none"></div></div>
    <div class="card" id="re-detail" style="margin-top:14px"></div>
    <div class="card" style="margin-top:14px"><h3>One real outage day, replayed · ${esc(P.sites[P.example_day.site].name)}, ${esc(P.example_day.date)}</h3>
      <div class="legend"><span><i class="fill" style="background:#b3261e"></i>grid off ${tag('REAL')}</span><span><i style="background:#c58a00"></i>solar available (real weather, modelled panels)</span><span><i style="background:#8190a0"></i>demand (modelled)</span><span><i class="fill" style="background:#0b7c77"></i>served during the outage</span></div>
      <div class="chartwrap" id="re-day"></div><p class="small muted" style="margin:4px 0 0">Chosen to illustrate: ${esc(P.example_day.chosen)}. Not a typical day. Drawn with island solar up to 30 kW, the upper-bound case.</p></div>
    <div class="grid g2" style="margin-top:14px">
      <div class="card"><h3>What each part adds · unserved kWh per day ${tag('SIM')}</h3>${names.map(n => `<div style="margin:7px 0"><div class="small" style="display:flex;justify-content:space-between"><span>${esc(L[n])}</span><b class="num">${f1(m[n].unserved_kwh)}</b></div><div style="height:9px;background:#e6ebf0;border-radius:2px"><div style="height:9px;border-radius:2px;width:${100 * m[n].unserved_kwh / top}%;background:${n === 'SG_cautious' ? '#0b7c77' : '#8aa3bd'}"></div></div></div>`).join('')}</div>
      <div class="card"><h3>What we do not claim</h3><ul style="margin:0;padding-left:18px">
        <li>The optimiser is not the main source of the gain. Against simple rules with the same solar islanding it changes unserved energy by ${pct(c.SG_new_vs_B1_rules_solar.unserved_kwh)} and the value of lost load by ${pct(c.SG_new_vs_B1_rules_solar.value_lost_rs)} (${ci(c.SG_new_vs_B1_rules_solar.value_lost_rs)}). It protects critical loads better but leaves ${Math.abs(c.SG_new_vs_B1_rules_solar.tier_ess_kwh.pct).toFixed(0)}% more essential load unserved. Both compared at the 30 kW cap.</li>
        <li>If the vendor allowed 30 kW of island solar, the change against doing nothing would be ${pct(c.SG_new_vs_B0.unserved_kwh)}. Treat that as an upper bound.</li>
        <li>Solar islanding needs DISCOM consent and protection engineering. It has not been tested on hardware, and its extra protection equipment and the capacitor are not in the benefit-cost figures.</li>
        <li>Our 90% risk level covered ${f0(100 * g.p90.coverage)}% of ${g.n_site_days} real days; a simple 60-day history covered ${f0(100 * g.p90.naive_coverage)}% and had the lower forecast error (pinball loss ${f1(g.p90.naive_pinball)} against ${f1(g.p90.pinball)}). The risk model does not beat history.</li>
        <li>Losses are for a short, balanced model feeder${ac ? `, checked against a full AC solver (voltage error at most ${ac.max_abs_vmin_error_pu.toFixed(3)} p.u.)` : ''}. Real low-voltage losses are usually higher.</li>
        ${P.meta.caveats.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>
    </div>`;
  table(); detail(); dayChart();
};
})();
