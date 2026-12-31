/* One power cut, step by step: a line-for-line port of setugrid/island.py and the control rules it calls (setugrid/control.py).
   tests/test_island_sim.py runs both on the same cuts and fails if they disagree. */
(function (root) {
'use strict';
const DT = .25, N = 96, SLOTS = [...Array(16).keys()], sum = a => a.reduce((x, y) => x + y, 0), clip = (x, a, b) => Math.min(Math.max(x, a), b);

function survival(cuts, elapsed, horizon = 72, prior = 3) {          // cuts: [[length in slots, how many], ...]
  const el = Math.max(elapsed, 1), atLeast = t => sum(cuts.map(([d, n]) => d >= t ? n : 0)), risk = atLeast(el) + prior;
  return Array.from({ length: horizon }, (_, h) => (atLeast(el + h) + prior * el / (el + h)) / risk);
}
function battery(kwh) {
  return { min: .1 * kwh, max: .95 * kwh, eta: .975, p: Math.max(.5 * kwh, 30), pvCap: kwh * 1.5 / 4.8 };
}
const order = h => [0, 1, 2, 3].sort((a, b) => h[a] - h[b] || a - b);

function valueAction(b, share, soc, now, ahead, pv, pvAhead, surv, hist, v, w) {
  const vc = v.priority * w, keep = need => sum(need.map((x, i) => Math.max(x - pvAhead[i], 0))) * DT;
  const keepEss = keep(ahead.map((a, i) => surv[i] * vc >= v.essential ? a.crit : 0));
  const keepComf = keep(ahead.map((a, i) => (surv[i] * vc >= v.comfort ? a.crit : 0) + (surv[i] * v.essential >= v.comfort ? a.ess : 0)));
  const e = Math.max(soc - b.min, 0) * b.eta + (pv - now.crit) * DT, p = b.p + pv - now.crit;
  let room = Math.max(Math.min(p, (e - keepEss) / DT), 0);
  const sets = SLOTS.map(i => [0, 1, 2, 3].map(l => i >> l & 1)), dot = (x, y) => sum(x.map((q, l) => q * y[l])), kw = sets.map(x => dot(share, x) * now.ess);
  const best = Math.max(...kw.filter(k => k <= room + 1e-9));
  let on = null, key = null;
  sets.forEach((x, i) => {
    if (kw[i] > room + 1e-9 || kw[i] < best - .08 * now.ess - 1e-9) return;
    const k = [dot(x, hist), dot(x, share)];
    if (!key || k[0] > key[0] || (k[0] === key[0] && k[1] > key[1])) { on = x; key = k; }
  });
  const ess = dot(share, on) * now.ess, comf = dot(share, on) * now.comf;
  room = Math.max(Math.min(p, (e - keepComf) / DT) - ess, 0);
  return { shed: on.map(x => 1 - x), cur: on.map(x => x * (1 - Math.min(room / Math.max(comf, 1e-9), 1))), flex: Math.max(now.flex - Math.max(room - comf, 0), 0), kept: keepEss };
}
function rulesAction(b, share, soc, now, pv, hist, left) {
  const a = { shed: [0, 0, 0, 0], cur: [0, 0, 0, 0], flex: 0 }, e = Math.max(soc - b.min, 0) * b.eta;
  const budget = Math.min(b.p, now.crit + Math.max(e - now.crit, 0) / Math.max(left, .25)) + pv - now.crit;
  if (budget >= now.ess + now.comf + now.flex) return a;
  a.flex = now.flex;
  if (budget >= now.ess + now.comf) return a;
  if (budget >= now.ess) { a.cur.fill(1 - (budget - now.ess) / Math.max(now.comf, 1e-9)); return a; }
  a.cur.fill(1); let served = now.ess;
  for (const l of order(hist)) { if (served <= budget) break; a.shed[l] = 1; a.cur[l] = 0; served -= share[l] * now.ess; }
  return a;
}
function dispatch(b, share, soc, now, a, hist, pv) {
  let shed = a.shed.slice(), cur = a.cur.slice(), flex = a.flex;
  const e = Math.max(soc - b.min, 0) * b.eta, av = Math.min(b.p, e / DT) + pv;
  const cap = Math.max(Math.min(av, Math.max(e - now.crit * .5, 0) / DT + pv), now.crit);
  const demand = () => now.crit + Math.max(now.flex - flex, 0) + sum(share.map((s, l) => s * (now.ess * (1 - shed[l]) + now.comf * clip(1 - shed[l] - cur[l], 0, 1))));
  if (demand() > cap + 1e-9) flex = now.flex;
  if (demand() > cap + 1e-9) cur = shed.map(x => x < 1 ? 1 - x : 0);
  if (demand() > cap + 1e-9) for (const l of order(hist)) { if (demand() <= cap + 1e-9) break; shed[l] = 1; cur[l] = 0; }
  const d = demand();
  return { shed, cur, flex, crit: d > av + 1e-9 ? Math.max(av - (d - now.crit), 0) : now.crit };
}
/* o: { day, cuts, critFrac, share, voll, start, length, kwh, soc (fraction), controller: setugrid|rules|safe|none, solar, weight } */
function run(o) {
  const b = battery(o.kwh), rows = [], at = i => { const s = i % N, d = o.day; return { crit: d.crit[s], ess: d.ess[s], comf: d.comf[s], flex: d.flex[s], pv: d.pv[s] }; };
  let soc = Math.max(o.kwh * o.soc, b.min), hist = [0, 0, 0, 0];
  for (let i = 0; i < o.length; i++) {
    const g = o.start + i, s = g % N, now = at(g), surv = survival(o.cuts, i + 1), load = now.crit + now.ess + now.comf + now.flex;
    if (o.controller === 'none') { rows.push({ slot: s, load, need: now, crit: 0, ess: 0, comf: 0, soc: 0, pv: 0, lanes: [0, 0, 0, 0], critMin: 15, on1h: surv[4], kept: 0 }); continue; }
    const cap = o.solar ? Math.min(b.p, b.pvCap) : 0, pv = Math.min(now.pv, cap) * (i === 0 ? 2 / 3 : 1);
    let a;
    if (o.controller === 'setugrid') {
      const f = o.critFrac[s], v = { priority: f * o.voll.critical + (1 - f) * o.voll.essential, essential: o.voll.essential, comfort: o.voll.comfort };
      const ahead = Array.from({ length: 71 }, (_, h) => at(g + h + 1));
      a = valueAction(b, o.share, soc, now, ahead, pv, ahead.map(x => Math.min(x.pv, cap)), surv.slice(1), hist, v, o.weight || 1);
    } else if (o.controller === 'rules') a = rulesAction(b, o.share, soc, now, pv, hist, Math.max(3, 5 - i) * DT);
    else a = { shed: [1, 1, 1, 1], cur: [0, 0, 0, 0], flex: 1e9 };
    const r = dispatch(b, o.share, soc, now, a, hist, pv);
    const ess = sum(o.share.map((x, l) => x * now.ess * (1 - r.shed[l]))), comf = sum(o.share.map((x, l) => x * now.comf * clip(1 - r.shed[l] - r.cur[l], 0, 1))) + Math.max(now.flex - Math.min(r.flex, now.flex), 0);
    let p = r.crit + ess + comf - pv;
    if (p < 0) p = -Math.min(-p, b.p, Math.max(b.max - soc, 0) / (b.eta * DT));
    soc = clip(soc - (p > 0 ? p * DT / b.eta : p * b.eta * DT), b.min, b.max);
    hist = hist.map((h, l) => h + ((now.ess + now.comf) * r.shed[l] + now.comf * r.cur[l]) * DT);
    rows.push({ slot: s, load, need: now, crit: r.crit, ess, comf, soc, pv: r.crit + ess + comf - p, lanes: r.shed.map(x => x < .5 ? 1 : 0), critMin: now.crit - r.crit > 1e-6 ? 15 : 0, on1h: surv[4], kept: a.kept || 0 });
  }
  return rows;
}
const api = { run, survival, battery };
if (typeof module !== 'undefined') module.exports = api; else root.SGIsland = api;
})(this);
