/* Costs page: payback by site and protection price (out/replay.json), and the battery-size sweep (results.json, synthetic scenarios). */
(async function () {
'use strict';
const { $, $$, esc, f0, f1, f2, chart } = window.SGLib;
let d;
try { const r = await fetch(new URL('results.json', $('script[src*="costs.js"]').src)); if (!r.ok) throw 0; d = await r.json(); }
catch (e) { $('#kit-chart').innerHTML = '<p>The result data could not be loaded. Reload the page to try again.</p>'; return; }
const P = d.replay, S = d.econ.sizes, SIZES = Object.keys(S).map(Number).sort((a, b) => a - b), ec = d.econ.assumptions.economics;
const ratio = v => v < 1 && v >= .995 ? 'just under 1' : f2(v);
const lakh = x => (x / 1e5).toFixed(1), less = x => f0(x) + '%';

const prices = Object.keys(Object.values(P.sites)[0].bcr_central_by_kit_price_rs).sort((a, b) => a - b);
// payback at the battery life this much cycling allows (out/stress.json); the bar uses the lower cycle rating
const at = (s, c, p) => d.life[Object.keys(P.sites).find(k => P.sites[k] === s)][c].bcr_by_kit_price_rs[p];
const sites = Object.values(P.sites).sort((a, b) => at(b, 'low', prices[0]) - at(a, 'low', prices[0])), top = Math.max(1, Math.ceil(Math.max(...sites.map(s => at(s, 'high', prices[0])))));
function kit(p) {
  $$('#kit button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.p === p)));
  $('#kit-chart').innerHTML = sites.map(s => { const v = at(s, 'low', p), hi = at(s, 'high', p); return `<div class="bar${v >= 1 ? ' on' : ''}"><div><span>${esc(s.name)}</span><span class="num">${ratio(v)} to ${ratio(hi)}</span></div><div style="position:relative"><i style="width:${100 * v / top}%"></i><span style="position:absolute;left:${100 / top}%;top:-4px;height:20px;border-left:2px solid #b3261e"></span></div></div>`; }).join('') + '<p class="small muted" style="margin:0">The red line marks break-even.</p>';
}
$('#kit').innerHTML = prices.map(p => `<button type="button" data-p="${p}">${p === '0' ? 'Free' : '₹' + p / 1e5 + ' lakh'}</button>`).join('');
$$('#kit button').forEach(b => b.addEventListener('click', () => kit(b.dataset.p)));
kit(String(P.cost.assumptions.islanding_kit_rs));

const xs = SIZES.map((_, i) => i), xf = v => SIZES[v] + ' kWh', axes = { w: 520, h: 250, xmin: -.6, xmax: SIZES.length - .4, ymin: 0, xticks: xs, xfmt: xf };
function size(i) {
  const b = SIZES[i], s = S[b], c = s.cost, f = s.funding_stack;
  $('#size-now').textContent = b + ' kWh'; $('#fund-size').textContent = b + ' kWh';
  $('#size-kpi').innerHTML = `<div><b>${less(s.unserved_reduction_pct)}</b><span>less unserved energy than with no battery</span></div><div><b>${f2(s.bcr_central)}</b><span>benefit for each rupee of cost (cautious values: ${f2(s.bcr_conservative)})</span></div><div><b>₹${f0(c.rs_per_connection_month_with_grant)}</b><span>per connection each month with the grant (₹${f0(c.rs_per_connection_month_gross)} before it)</span></div>`;
  const bc = SIZES.map(k => S[k].bcr_central), bo = SIZES.map(k => S[k].bcr_conservative), y1 = 1.75;
  $('#c-bcr').innerHTML = chart(Object.assign({}, axes, { ymax: y1, yticks: [0, .5, 1, 1.5], yfmt: v => v.toFixed(1), ylabel: 'benefit ÷ cost', aria: 'Benefit against cost by battery size', layers: [
    { type: 'bars', x: xs, y: bc, w: .6, color: '#8aa3bd', opacity: .85 }, { type: 'bars', x: [i], y: [bc[i]], w: .6, color: '#0b7c77', opacity: 1 }, { type: 'bars', x: xs, y: bo, w: .28, color: '#16385a', opacity: .85 }, { type: 'hline', y: 1, color: '#b3261e', dash: '5 4' },
    ...xs.map(k => ({ type: 'text', x: k, y: bc[k] + .05, text: f2(bc[k]), anchor: 'middle', size: 12 }))] }));
  const g = SIZES.map(k => S[k].cost.rs_per_connection_month_gross), h = SIZES.map(k => S[k].cost.rs_per_connection_month_with_grant), y2 = Math.ceil(Math.max(...g) / 100) * 100;
  $('#c-cost').innerHTML = chart(Object.assign({}, axes, { ymax: y2 * 1.08, yticks: [0, y2 / 2, y2], ylabel: '₹ a month', aria: 'Monthly cost per connection by battery size', layers: [
    { type: 'bars', x: xs.map(k => k - .19), y: g, w: .35, color: '#8aa3bd', opacity: .85 }, { type: 'bars', x: xs.map(k => k + .19), y: h, w: .35, color: '#0b7c77', opacity: .9 },
    ...xs.flatMap(k => [{ type: 'text', x: k - .19, y: g[k] + y2 * .02, text: f0(g[k]), anchor: 'middle', size: 11 }, { type: 'text', x: k + .19, y: h[k] + y2 * .02, text: f0(h[k]), anchor: 'middle', size: 11 }])] }));
  const row = (n, v, b2) => `<tr><td>${b2 ? '<b>' + n + '</b>' : n}</td><td class="r num">${b2 ? '<b>' : ''}₹${f0(v)}${b2 ? '</b>' : ''}</td></tr>`;
  $('#fund').innerHTML = `<table><tbody>${row('Yearly cost', f.gross_annual, 1)}${row(`Capital grant (${ec.grant_battery * 100}% of battery, ${ec.grant_hardware * 100}% of other hardware)`, f.capital_grant)}${row(`DISCOM payment (₹${ec.discom_retained_sales_rs_kwh} for each kWh of sales kept)`, f.discom_performance_payment)}${row('Still to raise', f.still_to_raise, 1)}${row(`Homes, ₹${ec.household_fee_month} a month`, f.collected.households)}${row(`Shops, ₹${ec.shop_fee_month} a month`, f.collected.shops)}${row(`Critical services, ₹${ec.critical_node_fee_month} a month`, f.collected.critical)}</tbody></table><p class="note">Fees at these levels would cover ${f0(f.collected_pct_of_need)}% of what is left to raise.</p>`;
  $('#size-table').innerHTML = `<table><thead><tr><th>Size</th><th class="r">Less unserved energy</th><th class="r">Critical minutes a day</th><th class="r">Hours a day above 80% loading</th><th class="r">Benefit ÷ cost</th><th class="r">Cautious</th><th class="r">For the extra kWh only</th><th class="r">Equipment, ₹ lakh</th><th class="r">Yearly, ₹ lakh</th></tr></thead><tbody>${SIZES.map(k => { const q = S[k]; return `<tr class="${k === b ? 'sel' : ''}"><td><b>${k} kWh</b></td><td class="r num">${less(q.unserved_reduction_pct)}</td><td class="r num">${f1(q.crit_outage_sg)}</td><td class="r num">${f2(q.hours_above_80_sg)}</td><td class="r num">${f2(q.bcr_central)}</td><td class="r num">${f2(q.bcr_conservative)}</td><td class="r num">${q.marginal_bcr == null ? '–' : f2(q.marginal_bcr)}</td><td class="r num">${lakh(q.cost.capex_rs)}</td><td class="r num">${lakh(q.cost.annual_gross_rs)}</td></tr>`; }).join('')}</tbody></table>`;
}
$('#size-ticks').innerHTML = SIZES.map(b => `<span>${b} kWh</span>`).join('');
$('#size').max = SIZES.length - 1;
$('#size').addEventListener('input', e => size(+e.target.value)); size(0);
})();
