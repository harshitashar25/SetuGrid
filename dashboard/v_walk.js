(function () {
const { D, $, $$, esc, f0, f1, f2, pc, sgn, hh, tag, shield, state, SD, DTX, chart, gauge, HX, XT24, hrFmt, R } = SG;
const STEP_SLOT = [null, 52, 70, 80, 95];          // slot each story step is anchored to when the user jumps to it
const STEPS = [
  { t: '12:00, day before', title: 'Forecast flags low solar and trip risk', tg: ['SIM'] },
  { t: 'Morning to afternoon', title: 'Battery charges from midday solar', tg: ['SIM', 'SPEC'] },
  { t: 'Before 17:30', title: 'Reserve is sized to Gap-at-Risk and held', tg: ['SIM'] },
  { t: 'When the feeder is curtailed or trips', title: 'Critical lanes islanded; comfort lanes shed in rotation', tg: ['SIM'] },
  { t: 'End of the evening', title: 'Results reported to the DISCOM', tg: ['SIM'] }
];
const id = () => state.home;

function ctx() {
  const dt = DTX(id()), S = SD(id());
  return { dt, S, T: S.trace, W: dt.without, F: dt.forecast, sm: S.summary, now: SG.nowSlot(id()) };
}

/* Which story steps the simulated clock has reached. Step 4 (curtailment) is reached once the feeder has actually been down. */
function reached(c) {
  const out = c.W.up.some(v => v === 0);
  return [true, c.now >= 52, c.now >= 70, out, c.now >= 94];
}
function liveStep(c) { const r = reached(c); let k = 0; r.forEach((v, i) => { if (v) k = i; }); return k; }

function stepText(i, c) {
  const { F, T, sm, dt, now } = c, size = state.size, usable = size * 0.85;
  if (!F) return 'No day-ahead forecast has been issued for this day yet.';
  const g = F.gar_window_gross_kwh;
  if (i === 0) return `Gap-at-Risk for 17:30–23:30: <b>${f0(g.likely)}</b> kWh likely · <b>${f0(g.p80)}</b> at 80% · <b>${f0(g.p90)}</b> at 90% ${tag('SIM')}. Chance of any shortfall ${f0(F.prob_any_gap * 100)}% from ${F.n_samples} simulated evenings. DISCOM curtailment ${F.curtailment.announced ? `announced day-ahead for ${hh(F.curtailment.start_slot)}–${hh(F.curtailment.start_slot + F.curtailment.dur_slots)} (simulated signal)` : 'not announced'}.`;
  if (i === 1) return now < 52 ? `Not reached yet (simulated time ${hh(now)}). At 13:00 the battery state of charge is recorded here.` :
    `Battery state of charge at 13:00: <b>${f1(T.soc[52])} kWh</b> of ${size} kWh. Pump and charger cohorts get a WhatsApp nudge to run 11:00–14:00 ${tag('SPEC')}. Flexible load moved out of the evening so far: ${f1(sm.flex_shifted_kwh)} kWh ${tag('SIM')}.`;
  if (i === 2) {
    if (now < 70) return `Not reached yet (simulated time ${hh(now)}). Reserve target now: ${f1(T.reserve[now])} kWh above the minimum SoC.`;
    const eff = usable * 0.95, crit = dt.crit_evening_kw || 8;
    return `At 17:30 the battery holds <b>${f1(sm.soc_at_1730)} kWh</b>; reserve target ${f1(sm.reserve_at_1730)} kWh above the minimum SoC. ${g.p90 > usable ? `GaR at 90% (${f0(g.p90)} kWh) exceeds what ${size} kWh can hold, so the battery is fully reserved. No peak shaving this evening.` : `GaR at 90% (${f0(g.p90)} kWh) fits inside the battery; the rest of the usable capacity stays available for peak relief.`}
      <br><span class="small muted">Energy check: ${f1(usable)} kWh usable × 0.95 ≈ ${f1(eff)} kWh ≈ ${f1(eff / crit)} h of the ${f1(crit)} kW evening critical load ${tag('SIM')}. Longest simulated trip: 2 h ${tag('ASM')}.</span>`;
  }
  if (i === 3) return !reached(c)[3] ? `No curtailment or trip yet today${F.curtailment.announced ? ` (announced for ${hh(F.curtailment.start_slot)}–${hh(F.curtailment.start_slot + F.curtailment.dur_slots)})` : ''}. When the feeder goes down the transfer switch islands the priority lane and comfort lanes are shed in rotation.` :
    `The transfer switch islands the priority lane (clinic, pump house, streetlights, anganwadi, RO plant). Comfort loads are curtailed first, then whole LV lanes in rotation, so it is never always the same lane. Lane-shed steps so far today (L1…L4): <b>${sm.lanes_shed_steps.join(' · ')}</b> ${tag('SIM')}. Critical load unserved: <b>${f0(sm.crit_outage_min_with)} min</b>.`;
  if (i === 4) return `Unserved energy so far <b>${f0(sm.unserved_without_kwh)} → ${f0(sm.unserved_with_kwh)} kWh</b> (${pc(-sm.unserved_reduction_pct)}) at ${size} kWh ${tag('SIM')}. The M&V ledger holds <b>${dt.sizes[String(size)].ledger.length}</b> planned-vs-executed entries today; the DISCOM view reads the same log.`;
}

function laneStrip(c, W = 760, left = 46, right = 12) {
  const T = c.T, iw = W - left - right, cw = iw / 96, rh = 15;
  const names = ['Priority', 'LV-1', 'LV-2', 'LV-3', 'LV-4'];
  let s = `<svg viewBox="0 0 ${W} ${names.length * (rh + 3) + 16}" role="img" aria-label="Lane status over the day"><defs><pattern id="hatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="5" height="5" fill="#eef1f4"/><line x1="0" y1="0" x2="0" y2="5" stroke="#8793a0" stroke-width="2"/></pattern></defs>`;
  names.forEach((n, r) => {
    const y = r * (rh + 3);
    s += `<text x="${left - 6}" y="${y + rh - 4}" text-anchor="end" font-size="10" fill="#586878">${n}</text>`;
    for (let i = 0; i < 96; i++) {
      let col;
      if (T.shed[i] == null) col = '#f1f4f7';                       // slot has not happened yet
      else {
        const down = T.up[i] === 0;
        if (r === 0) col = T.crit_un[i] > 0.01 ? '#b3261e' : down ? '#0b7c77' : '#a9d6b8';
        else { const shed = T.shed[i][r - 1] > 0.5; col = shed ? 'url(#hatch)' : down ? '#0b7c77' : '#b9cde2'; }
      }
      s += `<rect x="${left + i * cw}" y="${y}" width="${cw + .3}" height="${rh}" fill="${col}"/>`;
    }
  });
  if (state.slot != null) s += `<line x1="${left + (state.slot + .5) * cw}" x2="${left + (state.slot + .5) * cw}" y1="-2" y2="${names.length * (rh + 3)}" stroke="#13202d" stroke-width="1.4"/>`;
  return s + '</svg>';
}

function yMax(c) {
  const F = c.F, vals = [...c.T.load, ...c.W.load].filter(v => v != null);
  const fq = F ? Math.max(...F.load.q90) : 0;                       // forecast-based so the axis does not jump as the day fills in
  return Math.max(40, Math.ceil(Math.max(fq, ...vals, 1) * 1.08 / 20) * 20);
}
function loadChart(c, which, ymax) {
  const { W, T } = c;
  const withS = which === 'with';
  const load = withS ? T.load : W.load, served = withS ? T.served : W.served;
  const up = W.up;
  let s0 = -1, s1 = -1;
  for (let i = 0; i < 96; i++) if (up[i] === 0) { if (s0 < 0) s0 = i; s1 = i + 1; }
  const F = c.F, cur = F && F.curtailment && F.curtailment.announced ? F.curtailment : null;
  const layers = [
    { type: 'rect', x0: 17.5, x1: 23.5, color: '#8190a0', opacity: .1, label: 'evening window', lcolor: '#6b7a89' },
    s0 >= 0 ? { type: 'rect', x0: s0 / 4, x1: s1 / 4, color: '#c58a00', opacity: .16, label: 'feeder curtailed', lcolor: '#8a5a00' } :
      (cur ? { type: 'rect', x0: cur.start_slot / 4, x1: (cur.start_slot + cur.dur_slots) / 4, color: '#c58a00', opacity: .07, label: 'curtailment announced', lcolor: '#8a5a00' } : null),
    // supply above load is shifted pump/charger demand catching up, not unserved energy
    { type: 'area', x: HX, y0: served.map((v, i) => v == null || load[i] == null ? null : Math.min(v, load[i])), y1: load, color: '#b3261e', opacity: .5 },
    withS ? { type: 'area', x: HX, y0: HX.map(() => 0), y1: T.pv.map((v, i) => T.up[i] === 0 && v > .05 ? v : null), color: '#c58a00', opacity: .75 } : null,
    { type: 'line', x: HX, y: load, color: '#13202d', width: 1.6, step: true },
    { type: 'line', x: HX, y: served, color: withS ? '#0b7c77' : '#8190a0', width: 2.2, step: true },
    state.slot != null ? { type: 'vline', x: state.slot / 4 + .125, color: '#13202d', width: 1.2, dash: '3 3' } : null
  ];
  return chart({ w: 760, h: 200, xmin: 0, xmax: 24, ymin: 0, ymax, xticks: XT24, xfmt: hrFmt, yticks: [0, ymax / 4, ymax / 2, ymax * .75, ymax].map(v => Math.round(v)), ylabel: 'kW', layers, aria: withS ? 'Load vs supply with SetuGrid' : 'Load vs supply without SetuGrid', pad: { b: 22 } });
}
function socChart(c) {
  const { T } = c, size = state.size, emin = 0.1 * size, emax = 0.95 * size;
  const layers = [
    { type: 'area', x: HX, y0: HX.map(() => 0), y1: T.soc, color: '#0b7c77', opacity: .3 },
    { type: 'line', x: HX, y: T.soc, color: '#0b7c77', width: 1.8 },
    { type: 'line', x: HX, y: T.reserve.map(r => r == null ? null : emin + r), color: '#c58a00', width: 1.3, dash: '4 3', step: true },
    { type: 'hline', y: emax, color: '#8190a0', dash: '2 3', label: 'max SoC 95%' },
    { type: 'hline', y: emin, color: '#8190a0', dash: '2 3', label: 'min SoC 10%' },
    state.slot != null ? { type: 'vline', x: state.slot / 4 + .125, color: '#13202d', width: 1.2, dash: '3 3' } : null
  ];
  return chart({ w: 760, h: 120, xmin: 0, xmax: 24, ymin: 0, ymax: size, xticks: XT24, xfmt: hrFmt, yticks: [0, Math.round(size / 2), size], ylabel: 'kWh', layers, aria: 'Battery state of charge and reserve target', pad: { t: 6, b: 20 } });
}

function readout(c) {
  const i = state.slot == null ? c.now : state.slot, T = c.T;
  if (T.soc[i] == null) return `<div>Time<b>${hh(i)}</b></div><div style="grid-column:span 3">This slot has not happened yet in the simulated day (clock: ${hh(c.now)}).</div>`;
  const down = T.up[i] === 0, b = T.batt[i];
  const shed = T.shed[i].reduce((a, x) => a + x, 0);
  return `<div>Time<b>${hh(i)}</b></div><div>Load / supply<b>${f0(T.load[i])} / ${f0(T.served[i])} kW</b></div>
    <div>Battery<b>${b > 0.05 ? 'discharging ' + f1(b) : b < -0.05 ? 'charging ' + f1(-b) : 'idle'} kW</b></div><div>State of charge<b>${f1(T.soc[i])} kWh</b></div>
    <div>Grid<b>${down ? 'curtailed / out' : 'available'}${down && T.pv[i] > 0.05 ? ` · solar kept on ${f1(T.pv[i])} kW` : ''}</b></div><div>DT import<b>${f0(T.grid[i])} kW</b></div>
    <div>Lanes shed<b>${shed} of 4</b></div><div>Controller<b>${esc(T.source[i])}${T.crit_un[i] > 0.01 ? ' · CRITICAL UNSERVED' : ''}</b></div>`;
}

/* ---- the parts that change every tick ---- */
function gaugeHtml(c) {
  const { F, now } = c, size = state.size, rem = DTX(id()).gar_remaining;
  if (!F) return '<p class="muted small">Waiting for the first day-ahead forecast.</p>';
  const gk = state.conf >= 0.9 ? 'p90' : 'p80', g = F.gar_window_gross_kwh[gk], net = F.gar_window_net_of_battery_kwh[String(size)];
  const avail = net.battery_available_kwh, gmax = Math.max(120, Math.ceil(F.gar_window_gross_kwh.p90 * 1.3 / 20) * 20);
  let live = '';
  for (let i = Math.min(now, 95); i >= 0; i--) if (rem && rem[gk === 'p90' ? 'p90' : 'p80'][i] != null) { live = `<div class="small" style="margin-top:4px"><b>Remaining Gap-at-Risk now</b> (${hh(i)}, ${Math.round(state.conf * 100)}%): <b class="num">${f0(rem[gk][i])}</b> kWh left in the 17:30–23:30 window ${tag('SIM')}</div>`; break; }
  return gauge(g, gmax, avail, 'Gap-at-Risk gauge', `kWh short at ${Math.round(state.conf * 100)}% confidence`) +
    `<div class="small" style="display:flex;justify-content:center;gap:14px;margin-top:2px"><span><i style="display:inline-block;width:10px;height:10px;background:#0b7c77;border-radius:2px"></i> covered by ${size} kWh battery (${f0(avail)} kWh)</span><span><i style="display:inline-block;width:10px;height:10px;background:#b3261e;border-radius:2px"></i> residual: ${f0(net[gk])} kWh</span></div>
     <div class="small muted" style="margin-top:6px">day-ahead: likely <b class="num">${f0(F.gar_window_gross_kwh.likely)}</b> · 80% <b class="num">${f0(F.gar_window_gross_kwh.p80)}</b> · 90% <b class="num">${f0(F.gar_window_gross_kwh.p90)}</b> kWh (gross, before battery)</div>${live}`;
}
function kpiHtml(c) {
  const { sm } = c, size = state.size;
  return `<div class="grid g2" style="gap:10px">
      <div class="kpi"><div class="v" style="color:#586878">${f0(sm.unserved_without_kwh)}<small>kWh</small></div><div class="l">unserved without SetuGrid, so far today</div></div>
      <div class="kpi"><div class="v" style="color:#0b7c77">${f0(sm.unserved_with_kwh)}<small>kWh</small></div><div class="l">unserved with SetuGrid (${size} kWh)</div></div>
      <div class="kpi"><div class="v">${sm.unserved_without_kwh > 0 ? pc(-sm.unserved_reduction_pct) : '–'}</div><div class="l">change in unserved energy</div></div>
      <div class="kpi"><div class="v">${f0(sm.crit_outage_min_without)} → ${f0(sm.crit_outage_min_with)}<small>min</small></div><div class="l">critical-load outage so far</div></div>
    </div>
    <p class="xs faint" style="margin:8px 0 0">The running day, not an average: scenario-weighted averages are on the Economics tab.</p>`;
}
function clockChip(c) {
  const k = c.dt.clock || {};
  return `<span class="live-pill ${LIVE_OK() ? 'on' : 'off'}">${LIVE_OK() ? '● LIVE' : '○ OFFLINE'}</span> simulated time <b class="num">${esc(k.clock || '--:--')}</b> · day ${k.day != null ? k.day + 1 : '–'} of the run`;
}
const LIVE_OK = () => !!(window.LIVE && window.LIVE.connected);

function paintSteps(c) {
  const r = reached(c), live = liveStep(c);
  $$('#wk-steps li').forEach((li, k) => {
    li.classList.toggle('on', k === state.step);
    li.classList.toggle('pend', !r[k]);
    li.classList.toggle('now', state.follow && k === live);
    li.querySelector('p').innerHTML = stepText(k, c);
    const t = li.querySelector('.t span.tm'); if (t) t.textContent = !r[k] ? 'pending' : (k === live ? 'now' : 'done');
  });
}
function drawLive() {
  const c = ctx(), ymax = yMax(c);
  $('#wk-c1').innerHTML = loadChart(c, 'without', ymax);
  $('#wk-c2').innerHTML = loadChart(c, 'with', ymax);
  $('#wk-soc').innerHTML = socChart(c);
  $('#wk-lane').innerHTML = laneStrip(c);
  $('#wk-read').innerHTML = readout(c);
  $('#wk-slotlbl').textContent = state.slot == null ? '—' : hh(state.slot);
  const sl = $('#wk-slider'); if (sl && state.slot != null) sl.value = state.slot;
}
function tick() {                                     // called by live.js on every new step (and by the user's controls)
  const c = ctx();
  if (state.follow) { state.slot = c.now; state.step = liveStep(c); }
  $('#wk-gauge').innerHTML = gaugeHtml(c);
  $('#wk-kpi').innerHTML = kpiHtml(c);
  $('#wk-t1').textContent = `· unserved ${f0(c.sm.unserved_without_kwh)} kWh`;
  $('#wk-t2').textContent = `· unserved ${f0(c.sm.unserved_with_kwh)} kWh`;
  $('#wk-clock').innerHTML = clockChip(c);
  $('#wk-follow').classList.toggle('pri', state.follow);
  $('#wk-follow').textContent = state.follow ? '● Following live' : '↻ Back to live';
  paintSteps(c); drawLive();
}
function setStep(i) {
  const c = ctx();
  state.follow = false; state.step = i; state.slot = STEP_SLOT[i] == null ? 48 : Math.min(STEP_SLOT[i], c.now);
  tick();
}

R.walkTick = tick;
R.walk = function () {
  const c = ctx(), { dt } = c, size = state.size;
  if (state.follow) { state.slot = c.now; state.step = liveStep(c); }
  $('#v-walk').innerHTML = `
    <h1>Live evening, step by step</h1>
    <p class="muted" style="margin:0 0 4px">Feeder ${esc(dt.id)} (${esc(dt.scenario_name)}) on a <b>simulated</b> clock, with and without SetuGrid. Everything below advances as new readings arrive; the DT-meter feed is a simulator standing in for pilot-phase hardware. Battery size follows the selector above. ${tag('SIM')} ${tag('SYN')}</p>
    <p class="small" id="wk-clock" style="margin:0 0 12px"></p>
    <div class="grid g-main">
      <div>
        <div class="grid g2">
          <div class="card gauge"><h3>Gap-at-Risk · 17:30–23:30 ${tag('SIM')}<span class="sp"></span>
            <span class="seg" style="border-color:#c4ced8" id="wk-conf"><button type="button" data-c="0.8" aria-pressed="${state.conf < .9}" style="color:#13202d">80%</button><button type="button" data-c="0.9" aria-pressed="${state.conf >= .9}" style="color:#13202d">90%</button></span></h3>
            <div id="wk-gauge"></div></div>
          <div class="card"><h3>The same day, with and without ${tag('SIM')}</h3><div id="wk-kpi"></div></div>
        </div>
        <div class="card" style="margin-top:14px">
          <h3>Load vs supply <span class="sp"></span><span class="faint" style="text-transform:none;letter-spacing:0">scrub the day ↓ <b id="wk-slotlbl" class="num"></b></span></h3>
          <div class="legend"><span><i style="background:#13202d"></i>total load</span><span><i style="background:#8190a0"></i>supply without</span><span><i style="background:#0b7c77"></i>supply with SetuGrid</span><span><i class="fill" style="background:#b3261e"></i>unserved energy</span><span><i class="fill" style="background:#c58a00"></i>feeder curtailed</span><span><i class="fill" style="background:#c58a00;opacity:1"></i>solar kept on during a cut</span></div>
          <div class="small" style="font-weight:600;margin:2px 0 0">Without SetuGrid <span class="faint" style="font-weight:400" id="wk-t1"></span></div>
          <div class="chartwrap" id="wk-c1"></div>
          <div class="small" style="font-weight:600;margin:6px 0 0">With SetuGrid · ${size} kWh <span class="faint" style="font-weight:400" id="wk-t2"></span></div>
          <div class="chartwrap" id="wk-c2"></div>
          <div class="small" style="font-weight:600;margin:6px 0 0">Battery · state of charge <span class="faint" style="font-weight:400">· amber dashes: reserve target</span></div>
          <div class="chartwrap" id="wk-soc"></div>
          <div class="small" style="font-weight:600;margin:6px 0 2px">Lane status <span class="faint" style="font-weight:400">· green/blue: on grid · teal: islanded on battery · hatched: shed · red: critical unserved · pale: not yet</span></div>
          <div class="chartwrap" id="wk-lane"></div>
          <input id="wk-slider" type="range" min="0" max="95" step="1" value="${state.slot == null ? 48 : state.slot}" aria-label="Time of day" style="margin-top:8px">
          <div class="readout" id="wk-read"></div>
        </div>
      </div>
      <aside>
        <div class="card"><h3>Evening timeline ${tag('SIM')}</h3>
          <ol class="steps" id="wk-steps">${STEPS.map((s, i) => `<li data-i="${i}" tabindex="0"><div class="t"><span>${i + 1}</span> ${esc(s.t)} ${s.tg.map(tag).join(' ')} <span class="tm" style="margin-left:auto"></span></div><span class="h">${esc(s.title)}</span><p></p></li>`).join('')}</ol>
          <div class="ctrl"><button class="btn" id="wk-prev">◀ Back</button><button class="btn pri" id="wk-follow">● Following live</button><button class="btn" id="wk-next">Next ▶</button></div>
          <p class="xs faint" style="margin:6px 0 0">Steps 1 to 5 mirror the PRD walkthrough. They light up as the simulated clock reaches them. The nudge message in step 2 is a design item (SPEC); everything else is read from the live simulation.</p>
        </div>
      </aside>
    </div>`;
  $$('#wk-steps li').forEach(li => { li.onclick = () => setStep(+li.dataset.i); li.onkeydown = e => { if (e.key === 'Enter') li.click(); }; });
  $('#wk-prev').onclick = () => setStep(Math.max(0, state.step - 1));
  $('#wk-next').onclick = () => setStep(Math.min(4, state.step + 1));
  $('#wk-follow').onclick = () => { state.follow = true; tick(); };
  $('#wk-slider').oninput = e => { state.follow = false; state.slot = +e.target.value; tick(); };
  $$('#wk-conf button').forEach(b => b.onclick = () => { state.conf = +b.dataset.c; R.walk(); });
  tick();
};
})();
