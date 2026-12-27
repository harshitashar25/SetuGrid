(function () {
const { D, $, esc, f0, f1, f2, pc, sgn, tag, shield, state, SZ, R } = SG;

function loopSvg() {
  const ms = D.phase3.lp.mean_solve_ms;
  const boxes = [
    ['1 Sense', 'DT meter, every 15 min', 'load · voltage · status'],
    ['2 Forecast & Risk', 'solar + load q10/50/80/90', 'Gap-at-Risk @ 80 / 90%'],
    ['3 Decide', `18 h linear programme`, `~${f1(ms)} ms per solve`],
    ['4 Check', 'LinDistFlow volt & DT', 'fallback ladder if violated'],
    ['5 Act', 'battery · flexible loads', 'lane switchgear · nudges'],
    ['6 Report', 'append-only M&V ledger', 'planned vs executed']
  ];
  const w = 148, gap = 14, x0 = 14, y = 34, h = 84;
  let s = `<svg viewBox="0 0 1000 216" role="img" aria-label="Sense, Forecast and Risk, Decide, Check, Act, Report control loop">`;
  boxes.forEach((b, i) => {
    const x = x0 + i * (w + gap);
    const hi = i === 3;
    s += `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="6" fill="${hi ? '#eef8f7' : '#f7f9fb'}" stroke="${hi ? '#0b7c77' : '#a9b5c1'}" stroke-width="${hi ? 1.6 : 1}"/>
      <text x="${x + 10}" y="${y + 22}" font-size="13.5" font-weight="650" fill="#13202d">${esc(b[0])}</text>
      <text x="${x + 10}" y="${y + 44}" font-size="11" fill="#34495c">${esc(b[1])}</text>
      <text x="${x + 10}" y="${y + 60}" font-size="11" fill="#586878">${esc(b[2])}</text>`;
    if (i < 5) s += `<path d="M${x + w + 3} ${y + h / 2} h${gap - 8}" stroke="#586878" stroke-width="1.6" marker-end="url(#ah)"/>`;
  });
  s += `<defs><marker id="ah" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 L8 4 L0 8Z" fill="#586878"/></marker></defs>`;
  const xr = x0 + 5 * (w + gap) + w / 2, xl = x0 + w / 2;
  s += `<path d="M${xr} ${y + h + 3} v22 H${xl} v-22" fill="none" stroke="#586878" stroke-width="1.4" stroke-dasharray="4 3" marker-end="url(#ah)"/>
    <text x="500" y="${y + h + 38}" text-anchor="middle" font-size="11" fill="#586878">repeats every 15 minutes · re-plans from the latest meter reading</text>`;
  // guard bar + DISCOM authority note
  const gx = x0 + 3 * (w + gap), gw = 3 * w + 2 * gap;
  s += `<rect x="${gx}" y="166" width="${gw}" height="40" rx="4" fill="#fdf1ee" stroke="#b8523c" stroke-dasharray="4 3"/>
    <text x="${gx + gw / 2}" y="183" text-anchor="middle" font-size="11.5" fill="#7c2e1d" font-weight="600">Battery protection overrides the optimiser:</text>
    <text x="${gx + gw / 2}" y="198" text-anchor="middle" font-size="11.5" fill="#7c2e1d" font-weight="600">a final, non-negotiable check</text>`;
  s += `<rect x="${x0}" y="166" width="${gw}" height="40" rx="4" fill="#f2f4f7" stroke="#c4ced8"/>
    <text x="${x0 + 10}" y="183" font-size="11.5" fill="#34495c">DISCOM stays sole authority over the grid.</text>
    <text x="${x0 + 10}" y="198" font-size="11.5" fill="#34495c">SetuGrid recommends and reports; it never controls DISCOM equipment.</text>`;
  return s + '</svg>';
}

R.overview = function () {
  const f = D.feeder, p1 = D.phase1, sz = SZ(), m = D.main_matrix;
  const el = $('#v-overview');
  const tiles = [
    ['Distribution transformer', `${f0(f.dt_kva)} kVA`, `${f1(f.dt_rating_kw)} kW at 0.9 pf · overloaded above 90% = ${f1(f.dt_limit_kw)} kW`, 'ASM'],
    ['Households', f0(f.n_households), 'no inverter, battery or smart meter', 'SYN'],
    ['Shops', f0(f.n_shops), 'comfort tier, shed first', 'SYN'],
    ['Rooftop solar', `${f0(f.pv_kwp)} kWp`, 'in a cut: up to 9.4 kW keeps running in the live feed (30 kWh battery); off in the batch results', 'SYN'],
    ['Critical nodes', f0(f.critical_nodes.length), f.critical_nodes.map(n => n.name).join(' · '), 'SYN'],
    ['LV lanes', f0(f.n_lanes), 'used to rotate comfort-load shedding fairly', 'SYN']
  ];
  const tg = D.targets.map(t => {
    const cls = /^reproduced/.test(t.status) ? 'ok' : (t.status === 'ballpark' || t.status === 'claim revised') ? 'warn' : t.status === 'assumption' ? 'mute' : 'bad';
    return `<tr><td>${esc(t.what)}</td><td class="num">${esc(t.target)}</td><td class="num">${esc(t.achieved)}</td><td><span class="pill ${cls}">${esc(t.status)}</span></td><td class="small muted">${esc(t.note || '')}</td></tr>`;
  }).join('');
  const lim = D.limitations;
  const ul = a => `<ul style="margin:6px 0 0;padding-left:18px">${a.map(x => `<li style="margin-bottom:5px">${esc(x)}</li>`).join('')}</ul>`;
  el.innerHTML = `
    <h1>Keeping the clinic, the pump and the streetlights on when the grid goes off</h1>
    <p class="lead">SetuGrid forecasts the neighbourhood’s evening electricity gap, turns that uncertainty into one number, <b>Gap-at-Risk</b>, and coordinates a shared battery, flexible loads and critical-load protection to keep essential services running. <span class="faint small">Challenge 03: Grid Reliability · Renewable Intermittency</span></p>

    <div class="sec">How it works · the 15-minute control loop</div>
    <div class="card"><div class="chartwrap">${loopSvg()}</div>
      <div class="ladder" style="margin-top:6px">
        <div class="rung top"><b>Fallback ladder · rung 1</b>LP optimiser (normal operation)</div>
        <div class="rung"><b>Rung 2</b>Rule-based time-of-day schedule</div>
        <div class="rung"><b>Rung 3</b>Hard-coded safe defaults: priority lane islanded, battery held safe</div>
        <div class="rung" style="border-color:#e0b3a6;background:#fdf6f4"><b>Always</b>Battery protection is applied after whichever rung ran</div>
      </div></div>

    <div class="sec">Architecture · data, electricity and money</div>
    <div class="card scroll" style="max-height:none"><img src="architecture.svg" alt="Architecture diagram: data, electricity and money flows between the DISCOM, controller, neighbourhood and local operator" style="display:block;width:100%;min-width:760px;height:auto"></div>

    <div class="sec">Test feeder RN-1 ${tag('SYN')}</div>
    <div class="grid g6">${tiles.map(t => `<div class="card kpi"><div class="l" style="margin:0 0 4px">${t[0]} ${tag(t[3])}</div><div class="v">${t[1]}</div><div class="l">${esc(t[2])}</div></div>`).join('')}</div>
    <div class="grid g4" style="margin-top:14px">
      <div class="card kpi"><div class="v">${f0(p1.mean_load_kw)}<small>kW avg demand</small></div><div class="l">median evening peak ${f0(p1.evening_peak_median_kw)} kW ${tag('SIM')}</div></div>
      <div class="card kpi"><div class="v">${f0(p1.solar_kwh_day_clear_median)}<small>kWh/day clear</small></div><div class="l">monsoon mean ${f0(p1.solar_kwh_day_monsoon_mean)} kWh/day ${tag('SIM')}</div></div>
      <div class="card kpi"><div class="v">${f0(p1['n_poor_solar_days(kc<0.45)'])}<small>poor-solar days / year</small></div><div class="l">${f0(p1['n_clear_days(kc>0.75)'])} clear days · 365 days × 96 slots ${tag('SYN')}</div></div>
      <div class="card kpi"><div class="v">${f1(p1.hh_kwh_month)}<small>kWh/household/month</small></div><div class="l">deck cites ~130–135; this generator is lower ${tag('ASM')}</div></div>
    </div>

    <div class="sec">Flexibility ladder · software first, hardware only where it pays</div>
    <div class="grid g4">
      <div class="card"><h3>Tier 0 ${tag('ASM')}</h3><b>WhatsApp / SMS / IVR nudges</b><p class="small muted" style="margin:4px 0 0">Local language, no hardware at home. Household contribution Rs ${f0(D.assumptions.economics.household_fee_month)}/month.</p></div>
      <div class="card"><h3>Tier 1</h3><b>Smart plugs on pumps &amp; chargers</b><p class="small muted" style="margin:4px 0 0">Remote control of flexible loads. ${f0(D.assumptions.flexible_load_controllable_fraction * 100)}% of flexible load treated as controllable ${tag('ASM')}.</p></div>
      <div class="card"><h3>Tier 2</h3><b>Shared LFP battery</b><p class="small muted" style="margin:4px 0 0">Bridges outages and the evening gap. Now showing <b>${state.size} kWh</b> (usable ${f1(state.size * 0.85)} kWh).</p></div>
      <div class="card"><h3>Tier 3</h3><b>Priority-lane switchgear (ATS)</b><p class="small muted" style="margin:4px 0 0">Islands the clinic, pump house, streetlights (and anganwadi, RO plant) and keeps them on the battery.</p></div>
    </div>

    <div class="sec">Headline results at ${state.size} kWh · all simulated, paired against B0 “do nothing”</div>
    <div class="grid g4">
      <div class="card kpi"><h3>Unserved energy ${tag('SIM')}</h3><div class="v">${pc(-sz.unserved_reduction_pct)}</div><div class="ci">90% CI ${pc(-sz.unserved_reduction_ci90[1])} to ${pc(-sz.unserved_reduction_ci90[0])} · pooled sweep, vs B0</div></div>
      <div class="card kpi"><h3>Critical-load outage ${tag('SIM')}</h3><div class="v">${f0(sz.crit_outage_b0)} → ${f1(sz.crit_outage_sg)}<small>min/day</small></div><div class="ci">B0 → SetuGrid</div></div>
      <div class="card kpi"><h3>Benefit-cost ratio ${tag('SIM')} ${tag('ASM')}</h3><div class="v">${f2(sz.bcr_central)}</div><div class="ci">central value of lost load; conservative ${f2(sz.bcr_conservative)}</div></div>
      <div class="card kpi"><h3>Cost per connection ${tag('ASM')}</h3><div class="v">Rs ${f0(sz.cost.rs_per_connection_month_gross)}<small>/month gross</small></div><div class="ci">Rs ${f0(sz.cost.rs_per_connection_month_with_grant)} with the capital grant${D.replay && D.replay.cost && state.size === D.replay.meta.battery_kwh ? ` · with solar islanding equipment Rs ${f0(D.replay.cost.SG_cautious.rs_per_connection_month_gross)} and Rs ${f0(D.replay.cost.SG_cautious.rs_per_connection_month_with_grant)}` : ''}</div></div>
    </div>
    <p class="small muted" style="margin:8px 0 0">Main matrix (separate run set, scenario-weighted): 30 kWh ${pc(-m.SG_30_vs_B0)} · 90 kWh ${pc(-m.SG_90_vs_B0)} vs B0. Against the B2H static 70% reserve baseline SetuGrid is broadly comparable (90 kWh: ${pc(-m.SG_90_vs_B2H)} unserved energy, so no advantage over B2H is claimed). The sweep and the main matrix use different seeds, so the same configuration reads slightly differently in each.</p>

    <div class="sec">What this reproduces from the brief, and what it does not</div>
    <div class="card"><div class="scroll" style="max-height:none"><table><thead><tr><th>Item</th><th>Target</th><th>Achieved here</th><th>Status</th><th>Note</th></tr></thead><tbody>${tg}</tbody></table></div></div>

    <div class="sec">Honest limits</div>
    <div class="grid g3">
      <div class="card"><h3>What the simulation shows</h3>${ul(lim.proves)}</div>
      <div class="card"><h3>What it does not prove</h3>${ul(lim.does_not_prove)}</div>
      <div class="card"><h3>Not claimed</h3>${ul(lim.not_claimed)}</div>
    </div>`;
};
})();
