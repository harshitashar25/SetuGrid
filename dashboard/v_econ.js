(function () {
const { D, $, $$, esc, f0, f1, f2, pc, tag, state, SZ, chart, R, setSize } = SG;
const SIZES = D.sizes_list;
const lakh = x => (x / 1e5).toFixed(2);

function charts() {
  const idx = SIZES.indexOf(state.size), xs = SIZES.map((_, i) => i);
  const bcr = SIZES.map(b => D.sizes[b].bcr_central), cons = SIZES.map(b => D.sizes[b].bcr_conservative);
  const ymax = Math.max(1.2, Math.ceil(Math.max(...bcr) * 5) / 5 + .1);
  const xf = v => Number.isInteger(v) ? SIZES[v] + ' kWh' : '';
  $('#ec-bcr').innerHTML = chart({
    w: 520, h: 230, xmin: -.6, xmax: SIZES.length - .4, ymin: 0, ymax, xticks: xs, xfmt: xf, yticks: [0, .25, .5, .75, 1, 1.25].filter(v => v <= ymax), yfmt: v => v.toFixed(2), ylabel: 'benefit-cost ratio',
    layers: [
      { type: 'bars', x: xs, y: bcr, w: .56, color: '#8aa3bd', opacity: .8 },
      { type: 'bars', x: [idx], y: [bcr[idx]], w: .56, color: '#0b7c77', opacity: .95 },
      { type: 'bars', x: xs, y: cons, w: .26, color: '#16385a', opacity: .75 },
      { type: 'hline', y: 1, color: '#b3261e', dash: '5 4', label: 'break-even = 1.0' },
      ...xs.map(i => ({ type: 'text', x: i, y: bcr[i] + ymax * .035, text: bcr[i].toFixed(2), anchor: 'middle', size: 10.5 }))
    ], aria: 'Benefit-cost ratio by battery size'
  });
  const g = SIZES.map(b => D.sizes[b].cost.rs_per_connection_month_gross), gr = SIZES.map(b => D.sizes[b].cost.rs_per_connection_month_with_grant);
  const ym2 = Math.ceil(Math.max(...g) / 100) * 100;
  $('#ec-cost').innerHTML = chart({
    w: 520, h: 230, xmin: -.6, xmax: SIZES.length - .4, ymin: 0, ymax: ym2, xticks: xs, xfmt: xf, yticks: [0, ym2 / 4, ym2 / 2, ym2 * .75, ym2].map(Math.round), ylabel: 'Rs / connection / month',
    layers: [
      { type: 'bars', x: xs.map(i => i - .19), y: g, w: .34, color: '#8aa3bd', opacity: .85 },
      { type: 'bars', x: xs.map(i => i + .19), y: gr, w: .34, color: '#0b7c77', opacity: .85 },
      ...xs.map(i => ({ type: 'text', x: i - .19, y: g[i] + ym2 * .03, text: f0(g[i]), anchor: 'middle', size: 10 })),
      ...xs.map(i => ({ type: 'text', x: i + .19, y: gr[i] + ym2 * .03, text: f0(gr[i]), anchor: 'middle', size: 10 })),
      { type: 'vline', x: idx, color: '#13202d', width: .8, dash: '2 3' }
    ], aria: 'Cost per connection per month, gross and with grant'
  });
}

R.econ = function () {
  const sz = SZ(), size = state.size, c = sz.cost, fs = sz.funding_stack, m = D.main_matrix, ec = D.assumptions.economics;
  const per = Object.entries(sz.unserved_reduction_per_scenario).map(([k, v]) => `${k} ${pc(-v)}`).join(' · ');
  const rows = SIZES.map(b => { const s = D.sizes[b]; return `<tr class="${b === size ? 'sel' : ''}" data-b="${b}" style="cursor:pointer"><td><b>${b} kWh</b></td><td class="r num">${pc(-s.unserved_reduction_pct)}</td><td class="r num">${f1(s.crit_outage_sg)}</td><td class="r num">${f2(s.hours_above_80_sg)}</td><td class="r num">${f2(s.bcr_central)}</td><td class="r num">${f2(s.bcr_conservative)}</td><td class="r num">${s.marginal_bcr == null ? '–' : f2(s.marginal_bcr)}</td><td class="r num">${lakh(s.cost.capex_rs)}</td><td class="r num">${lakh(s.cost.annual_gross_rs)}</td><td class="r num">${f0(s.cost.rs_per_connection_month_gross)}</td><td class="r num">${f0(s.cost.rs_per_connection_month_with_grant)}</td></tr>`; }).join('');
  $('#v-econ').innerHTML = `
    <h1>Economics · why 30 kWh?</h1>
    <p class="muted" style="margin:0 0 12px">Move the slider: every figure here, and the numbers on the Evening Walkthrough and DISCOM tabs, are re-read from the simulation for that battery size. Benefits come from the pooled battery-size sweep; costs from the cost model. ${tag('SIM')} ${tag('ASM')}</p>
    <div class="card"><div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap">
      <b style="font-size:13px">Shared battery</b>
      <div style="flex:1;min-width:260px"><input id="ec-slider" type="range" min="0" max="${SIZES.length - 1}" step="1" value="${SIZES.indexOf(size)}" aria-label="Battery size">
        <div style="display:flex;justify-content:space-between" class="small muted">${SIZES.map(b => `<span ${b === size ? 'style="color:#0b7c77;font-weight:700"' : ''}>${b}</span>`).join('')}</div></div>
      <div class="kpi"><div class="v">${size}<small>kWh</small></div><div class="l">usable ${f1(size * 0.85)} kWh · inverter ${f0(Math.max(size * .5, 30))} kW ${tag('ASM')}</div></div>
    </div></div>

    <div class="grid g4" style="margin-top:14px">
      <div class="card kpi"><h3>Unserved energy vs B0 ${tag('SIM')}</h3><div class="v">${pc(-sz.unserved_reduction_pct)}</div><div class="ci">90% CI ${pc(-sz.unserved_reduction_ci90[1])} to ${pc(-sz.unserved_reduction_ci90[0])}</div><div class="l">${f1(sz.unserved_b0)} → ${f1(sz.unserved_sg)} kWh/day · ${per}</div></div>
      <div class="card kpi"><h3>Critical-load outage ${tag('SIM')}</h3><div class="v">${f1(sz.crit_outage_sg)}<small>min/day</small></div><div class="ci">90% CI ${f1(sz.crit_outage_sg_ci90[0])} to ${f1(sz.crit_outage_sg_ci90[1])}</div><div class="l">B0 do-nothing: ${f0(sz.crit_outage_b0)} min/day</div></div>
      <div class="card kpi"><h3>Benefit-cost ratio ${tag('SIM')} ${tag('ASM')}</h3><div class="v" style="color:${sz.bcr_central >= 1 ? '#1b7a3d' : '#13202d'}">${f2(sz.bcr_central)}</div><div class="ci">90% CI ${f2(sz.bcr_central_ci90[0])} to ${f2(sz.bcr_central_ci90[1])}</div><div class="l">central VoLL Rs ${D.voll.critical}/${D.voll.essential}/${D.voll.comfort} per kWh · conservative <b>${f2(sz.bcr_conservative)}</b></div></div>
      <div class="card kpi"><h3>Cost per connection ${tag('ASM')}</h3><div class="v">Rs ${f0(c.rs_per_connection_month_gross)}<small>/month gross</small></div><div class="ci"><b style="color:#0b7c77">Rs ${f0(c.rs_per_connection_month_with_grant)}</b> with the 70% battery grant stack</div><div class="l">battery-only 70% grant: Rs ${f0(c.rs_per_connection_month_with_70pct_battery_grant_only)} · ${D.feeder.n_households + D.feeder.n_shops + 5} connections</div></div>
    </div>

    <div class="grid g2" style="margin-top:14px">
      <div class="card"><h3>Benefit-cost ratio by battery size ${tag('SIM')}</h3>
        <div class="legend"><span><i style="background:#8aa3bd"></i>central VoLL</span><span><i style="background:#16385a"></i>conservative VoLL</span><span><i style="background:#0b7c77"></i>selected</span></div>
        <div class="chartwrap" id="ec-bcr"></div>
        <p class="small muted" style="margin:6px 0 0">Each extra kWh after 30 adds less benefit than it costs: marginal ratio ${SIZES.slice(1).map(b => `${b}: ${f2(D.sizes[b].marginal_bcr)}`).join(' · ')}.</p></div>
      <div class="card"><h3>Rs / connection / month ${tag('ASM')}</h3>
        <div class="legend"><span><i style="background:#8aa3bd"></i>gross</span><span><i style="background:#0b7c77"></i>with grant (70% of battery, 50% of hardware)</span></div>
        <div class="chartwrap" id="ec-cost"></div>
        <p class="small muted" style="margin:6px 0 0">Household contribution Rs ${ec.household_fee_month}/month, shops Rs ${ec.shop_fee_month}, critical nodes Rs ${ec.critical_node_fee_month} ${tag('ASM')}.</p></div>
    </div>

    <div class="grid g2" style="margin-top:14px">
      <div class="card"><h3>Funding stack at ${size} kWh · Rs per year ${tag('ASM')}</h3>
        <table><tbody>
          <tr><td>Gross annual cost</td><td class="r num">${f0(fs.gross_annual)}</td></tr>
          <tr><td>Capital grant (70% of battery, 50% of hardware)</td><td class="r num">${f0(fs.capital_grant)}</td></tr>
          <tr><td>DISCOM performance payment (retained sales, ₹${f1(ec.discom_retained_sales_rs_kwh)}/kWh × ${f1(sz.avoided_unserved_kwh_day)} kWh/day avoided ${tag('SIM')})</td><td class="r num">${f0(fs.discom_performance_payment)}</td></tr>
          <tr><td><b>Still to raise</b></td><td class="r num"><b>${f0(fs.still_to_raise)}</b></td></tr>
          <tr><td class="muted">Households ₹${ec.household_fee_month} × 220 × 12</td><td class="r num">${f0(fs.collected.households)}</td></tr>
          <tr><td class="muted">Shops ₹${ec.shop_fee_month} × 25 × 12</td><td class="r num">${f0(fs.collected.shops)}</td></tr>
          <tr><td class="muted">Critical nodes ₹${ec.critical_node_fee_month} × 5 × 12</td><td class="r num">${f0(fs.collected.critical)}</td></tr>
          <tr><td><b>Collected</b> (${f0(fs.collected_pct_of_need)}% of need)</td><td class="r num"><b>${f0(fs.collected_total)}</b></td></tr>
        </tbody></table>
        <p class="xs faint" style="margin:8px 0 0">A proposal to be tested in a pilot willingness-to-pay survey, not a commitment from any party. Annual cost components: battery capital ${f0(c.components_annual_rs.battery_capital)}, electronics capital ${f0(c.components_annual_rs.electronics_capital)}, O&amp;M ${f0(c.components_annual_rs.om)}, insurance ${f0(c.components_annual_rs.insurance)}, platform opex ${f0(c.components_annual_rs.platform_opex)}.</p></div>
      <div class="card"><h3>Two run sets, never merged ${tag('SIM')}</h3>
        <table><thead><tr><th>Run set</th><th>30 kWh</th><th>90 kWh</th></tr></thead><tbody>
          <tr><td><b>Pooled battery-size sweep</b><br><span class="xs muted">4 scenarios equal weight · seeds 5000+ · used above</span></td><td class="num">${pc(-D.sizes['30'].unserved_reduction_pct)}</td><td class="num">${pc(-D.sizes['90'].unserved_reduction_pct)}</td></tr>
          <tr><td><b>Scenario-weighted main matrix</b><br><span class="xs muted">weights .30/.30/.20/.20 · seeds 1000+</span></td><td class="num">${pc(-m.SG_30_vs_B0)}</td><td class="num">${pc(-m.SG_90_vs_B0)}</td></tr>
        </tbody></table>
        <p class="small muted" style="margin:8px 0 0">Unserved energy vs B0. Against the static 70% reserve baseline B2H the 90 kWh case reads ${pc(-m.SG_90_vs_B2H)}: broadly comparable, no advantage over B2H is claimed. Per scenario at 90 kWh vs B0: ${Object.entries(m.per_scenario_SG90_vs_B0).map(([k, v]) => `${k} ${pc(-v)}`).join(' · ')}.</p>
        <p class="small muted" style="margin:6px 0 0">Value of lost load is an assumption: Rs ${D.voll.critical} critical (clinic, pump, streetlights), Rs ${D.voll.essential} essential, Rs ${D.voll.comfort} comfort per kWh ${tag('ASM')}. Not claimed: CO₂ reduction, technical-loss reduction.</p></div>
    </div>

    <div class="sec">All battery sizes</div>
    <div class="card"><div class="scroll" style="max-height:none"><table><thead><tr><th>Size</th><th class="r">Unserved vs B0</th><th class="r">Critical outage min/day</th><th class="r">h/day above 80% DT</th><th class="r">BCR central</th><th class="r">BCR conservative</th><th class="r">Marginal BCR</th><th class="r">Capex ₹ lakh</th><th class="r">Annual ₹ lakh</th><th class="r">₹/conn/mo</th><th class="r">with grant</th></tr></thead><tbody>${rows}</tbody></table></div>
      <p class="xs faint" style="margin:8px 0 0">Click a row to select that battery size. B0 reference: ${f0(D.sizes['30'].crit_outage_b0)} critical-outage min/day, ${f2(D.sizes['30'].hours_above_80_b0)} h/day above 80% DT loading.</p></div>`;
  $('#ec-slider').oninput = e => setSize(SIZES[+e.target.value]);
  $$('#v-econ tr[data-b]').forEach(r => r.onclick = () => setSize(+r.dataset.b));
  charts();
};
})();
