/* Outage simulator page. Decisions come from island.js, which is tested against the Python controller. */
(async function () {
'use strict';
const { $, esc, f0, f1, f2, chart } = window.SGLib, S = window.SGIsland;
let D;
try { const r = await fetch(new URL('simulator.json', $('script[src*="simulator.js"]').src)); if (!r.ok) throw 0; D = await r.json(); }
catch (e) { $('#verdict').textContent = 'The site data could not be loaded. Reload the page to try again.'; return; }
const V = D.voll, el = id => $('#s-' + id), clock = s => { s = ((s % 96) + 96) % 96; return String(s >> 2).padStart(2, '0') + ':' + String(s % 4 * 15).padStart(2, '0'); };
const span = n => { const h = n >> 2, m = n % 4 * 15; return [h && h + (h === 1 ? ' hour' : ' hours'), m && m + ' min'].filter(Boolean).join(' ') || '0 min'; };
const NAMES = { setugrid: 'SetuGrid', rules: 'Simple rules', safe: 'Safe defaults (critical services only)', none: 'No battery' };
el('site').innerHTML = Object.entries(D.sites).map(([k, s]) => `<option value="${k}">${esc(s.name)}</option>`).join('');
let rows = [], timer = null;

const opts = c => { const s = D.sites[el('site').value]; return { day: s.day, cuts: s.cuts, critFrac: D.crit_frac, share: D.lane_share, voll: V, start: +el('start').value, length: +el('len').value, kwh: +el('kwh').value, soc: +el('soc').value / 100, solar: el('solar').checked, weight: +el('weight').value, controller: c }; };
function totals(r) {
  const t = { crit: 0, ess: 0, comf: 0, served: 0, load: 0, min: 0, lost: 0 };
  for (const x of r) {
    const c = x.need.crit - x.crit, e = x.need.ess - x.ess, m = x.need.comf + x.need.flex - x.comf, f = D.crit_frac[x.slot];
    t.crit += c / 4; t.ess += e / 4; t.comf += m / 4; t.load += x.load / 4; t.served += (x.crit + x.ess + x.comf) / 4; t.min += x.critMin;
    t.lost += (c * (f * V.critical + (1 - f) * V.essential) + e * V.essential + m * V.comfort) / 4;
  }
  return t;
}
function why(x, i) {
  const c = el('fault').value, on = x.lanes.reduce((a, b) => a + b, 0), odds = Math.round(100 * x.on1h);
  if (c === 'none') return 'There is no working battery, so everything is off until the grid returns.';
  if (x.critMin) return 'The battery has reached its safe minimum. It stops here to avoid damage, and even critical services lose power.';
  if (c === 'safe') return 'The controller is lost, so the switchgear falls back to its fixed setting: critical services only.';
  if (c === 'rules') return on ? 'Simple rules share the stored energy over an assumed remaining time, whatever this place\'s history says.' : 'Simple rules see too little energy for any ordinary lane.';
  const past = `Going by past cuts here, there is a ${odds}% chance power is still off an hour from now.`;
  if (on === 4) return past + ' There is enough stored energy to keep every lane on.';
  if (on) return past + ` It holds back ${f1(x.kept)} kWh for critical services and shares the rest. The lane that has waited longest goes next.`;
  return past + ` All that is left, ${f1(x.soc)} kWh, is kept for critical services.`;
}
function step() {
  const i = +el('step').value, x = rows[i];
  $('#now-h').textContent = `${clock(x.slot)}, ${span(i)} into the cut`;
  $('#lanes').innerHTML = `<li class="${x.critMin ? 'off bad' : 'on crit'}"><b>Priority lane</b><span>${x.critMin ? 'Off' : 'On'}</span></li>` + x.lanes.map((v, l) => `<li class="${v ? 'on' : 'off'}"><b>Lane ${l + 1}</b><span>${v ? 'On' : 'Off'}</span></li>`).join('');
  $('#why').textContent = why(x, i); draw(i);
}
function draw(i) {
  const n = rows.length, start = +el('start').value, every = [1, 2, 4, 8, 16].find(k => n / k <= 8) || 16, xt = [];
  for (let k = 0; k <= n; k += every) xt.push(k);
  const X = [...rows.map((_, k) => k), n], hold = f => { const y = rows.map(f); return [...y, y[n - 1]]; }, stair = (b, color) => ({ type: 'bars', x: rows.map((_, k) => k + .5), y: b, w: 1, color, opacity: 1 });
  const top = Math.ceil(Math.max(...rows.map(r => r.load)) / 20) * 20, ax = { w: 760, h: 230, xmin: 0, xmax: n, ymin: 0, xticks: xt, xfmt: v => clock(start + v) }, cur = { type: 'vline', x: i + .5, dash: '4 3' };
  const all = rows.map(r => r.crit + r.ess + r.comf), two = rows.map(r => r.crit + r.ess), one = rows.map(r => r.crit);
  $('#c-power').innerHTML = chart(Object.assign({}, ax, { ymax: top, yticks: [0, top / 2, top], ylabel: 'kW', aria: 'Power needed and power supplied during the cut', layers: [stair(all, '#d08a00'), stair(two, '#0b7c77'), stair(one, '#16385a'), { type: 'line', x: X, y: hold(r => r.load), color: '#b3261e', step: true }, cur] }));
  const k = +el('kwh').value, b = S.battery(k), s0 = Math.max(k * +el('soc').value / 100, b.min), dead = el('fault').value === 'none';
  $('#c-soc').innerHTML = dead ? '<p class="muted">No battery in use.</p>' : chart(Object.assign({}, ax, { h: 190, ymax: k, yticks: [0, k / 2, k], ylabel: 'kWh', aria: 'Energy stored in the battery during the cut', layers: [{ type: 'line', x: X, y: [s0, ...rows.map(r => r.soc)], color: '#0b7c77', width: 2.6 }, { type: 'hline', y: b.min, color: '#b3261e', dash: '5 4', label: 'safe minimum' }, cur] }));
}
function verdict(t) {
  const L = rows.length, off = rows.findIndex(r => r.critMin), c = el('fault').value;
  if (c === 'none') return 'With no working battery, the clinic, pump and streetlights are off for the whole cut.';
  if (off < 0) return `Critical services stay on for the whole ${span(L)}.`;
  return off === 0 ? 'The battery starts too low to carry even critical services through.' : `Critical services stay on for the first ${span(off)}, then the battery runs out.`;
}
function sizing() {
  const z = D.sizing[el('site').value], sel = +el('kwh').value, lakh = v => (v < 0 ? '−' : '') + '₹' + f1(Math.abs(v) / 1e5);
  $('#sizing').innerHTML = `<table><thead><tr><th>Battery</th><th class="r">Critical minutes lost a day</th><th class="r">Yearly benefit, lakh</th><th class="r">Yearly cost, lakh</th><th class="r">Benefit ÷ cost</th></tr></thead><tbody>${z.options.map(o => `<tr class="${o.battery_kwh === sel ? 'sel' : ''}"><td><b>${o.battery_kwh} kWh</b></td><td class="r num">${f1(o.crit_outage_min)}</td><td class="r num">${lakh(o.annual_benefit_rs)}</td><td class="r num">${lakh(o.annual_cost_rs)}</td><td class="r num">${f2(o.bcr)}</td></tr>`).join('')}</tbody></table>`;
  $('#sizing-note').textContent = (z.best_kwh ? `At ${z.name}, ${z.best_kwh} kWh gives the largest benefit after costs.` : `At ${z.name}, no size we tested pays back.`) + ' Costs are planning assumptions, not quotes. Benefits use the assumed value of lost supply.';
}
function update() {
  stop(); const s = D.sites[el('site').value], n = s.cuts.reduce((a, c) => a + c[1], 0), L = +el('len').value, longer = s.cuts.reduce((a, c) => a + (c[0] > L ? c[1] : 0), 0);
  $('#o-start').textContent = clock(+el('start').value); $('#o-len').textContent = span(L); $('#o-soc').textContent = el('soc').value + '%';
  $('#s-site-note').textContent = `${f0(n)} cuts recorded here in 2017-18. ${longer ? f0(longer) + (longer === 1 ? ' was' : ' were') + ' longer than yours.' : 'None was longer than yours, so the controller has never seen this.'}`;
  rows = S.run(opts(el('fault').value)); const t = totals(rows), none = totals(S.run(opts('none')));
  $('#verdict').textContent = verdict(t);
  $('#kpis').innerHTML = `<div><b>${f0(t.min)} min</b><span>without power for critical services, against ${f0(none.min)} with no battery</span></div><div><b>${f0(100 * t.served / t.load)}%</b><span>of the energy people needed was supplied (${f1(t.served)} of ${f1(t.load)} kWh)</span></div><div><b>₹${f0(none.lost - t.lost)}</b><span>of lost supply avoided in this one cut</span></div>`;
  $('#compare').innerHTML = `<table><thead><tr><th>Controller</th><th class="r">Critical minutes lost</th><th class="r">Essentials not supplied, kWh</th><th class="r">Comfort not supplied, kWh</th><th class="r">Value of lost supply</th></tr></thead><tbody>${Object.keys(NAMES).map(c => { const q = totals(S.run(opts(c))); return `<tr class="${c === el('fault').value ? 'sel' : ''}"><td>${NAMES[c]}</td><td class="r num">${f0(q.min)}</td><td class="r num">${f1(q.ess)}</td><td class="r num">${f1(q.comf)}</td><td class="r num">₹${f0(q.lost)}</td></tr>`; }).join('')}</tbody></table>`;
  el('step').max = rows.length - 1; if (+el('step').value > rows.length - 1) el('step').value = 0;
  sizing(); step();
}
function stop() { clearInterval(timer); timer = null; $('#play').textContent = 'Play the cut'; }
$('#play').addEventListener('click', () => {
  if (timer) return stop();
  if (+el('step').value >= rows.length - 1) el('step').value = 0;
  $('#play').textContent = 'Pause'; step();
  timer = setInterval(() => { if (+el('step').value >= rows.length - 1) return stop(); el('step').value = +el('step').value + 1; step(); }, 600);
});
el('step').addEventListener('input', () => { stop(); step(); });
$('#sim-form').addEventListener('input', update);
$('#sim-form').addEventListener('submit', event => event.preventDefault());
update();
})();
