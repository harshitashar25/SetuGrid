(function () {
const { D, $, esc, f0, f1, f2, tag, state, R } = SG;
const ARCHETYPE = {
  high_need: 'High need', essential_need: 'Essential need', standard_need: 'Standard need', flexible_need: 'Flexible need'
};
let renderId = 0;
const DAY_STATE = { in_progress: 'Day in progress: estimated so far', ready: 'Completed: ready to settle', settled: 'Settled' };
const NO_SHORTFALL = 'λ = ₹0: no shortfall, so shared energy has no scarcity value.';
const NO_TARGET = 'Unpriced: no following day was open to route energy into, so there is no rate.';
const NO_PRICE = 'Unpriced: the fallback controller ran, so there is no rate.';

const currentDay = id => {
  const start = D.dts[id] && D.dts[id].day_start;
  return start ? start.slice(0, 10) : '';
};
const money = value => value == null || !Number.isFinite(Number(value)) ? '—' : '₹' + f2(Number(value));

function renderHouseholds(rows) {
  return rows.map(h => `<tr>
    <td class="num">${esc(h.household_id)}</td><td>${esc(ARCHETYPE[h.archetype] || h.archetype)}</td>
    <td class="num">${f2(h.essential_floor_kwh)} / ${f2(h.essential_entitlement_kwh)}</td>
    <td class="num">${f2(h.comfort_entitlement_kwh)} / ${f2(h.comfort_used_kwh)}</td>
    <td class="num">${f2(h.released_comfort_kwh)} / ${f2(h.routed_comfort_kwh)}</td>
    <td class="num">${money(h.credit_balance_rs)}</td><td>${h.evidence_tier || '—'}</td>
    <td>${h.holdout ? '<span class="tag asm">HOLDOUT</span>' : '—'} ${h.hardship ? '<span class="tag asm">HARDSHIP</span>' : ''}
      ${h.anomaly_flags.length ? '<span class="tag tgt">ANOMALY</span>' : ''}</td></tr>`).join('');
}

function render(data, id, day, seq, from) {
  if (seq !== renderId || state.tab !== 'share') return;
  const validRates = (data.shadow_price_intervals || []).filter(x => x.status === 'valid' && x.rs_per_kwh != null && Number.isFinite(Number(x.rs_per_kwh)));
  const hybridReport = data.allocation && data.allocation.hybrid_nash_shapley;
  const hybrid = hybridReport && hybridReport.allocations && hybridReport.allocations.allocations || {};
  const vnmReport = data.allocation && data.allocation.virtual_net_metering;
  const vnm = vnmReport && vnmReport.allocations && vnmReport.allocations.allocations_rs || {};
  const archetypes = [...new Set([...Object.keys(hybrid), ...Object.keys(vnm)])].sort();
  const cohorts = {};
  for (const h of data.households || []) {
    const c = cohorts[h.archetype] || (cohorts[h.archetype] = { count: 0, essential: 0, comfort: 0, released: 0, routed: 0, credits: 0 });
    c.count++;
    c.essential += Number(h.essential_entitlement_kwh || 0);
    c.comfort += Number(h.comfort_entitlement_kwh || 0);
    c.released += Number(h.released_comfort_kwh || 0);
    c.routed += Number(h.routed_comfort_kwh || 0);
    c.credits += Number(h.credit_balance_rs || 0);
  }
  const cohortRows = Object.entries(cohorts).sort(([a], [b]) => a.localeCompare(b)).map(([name, c]) => `<tr>
    <td>${esc(ARCHETYPE[name] || name)}</td><td class="num">${f0(c.count)}</td><td class="num">${f1(c.essential)} / ${f1(c.comfort)} kWh</td>
    <td class="num">${f1(c.released)} / ${f1(c.routed)} kWh</td><td class="num">${money(c.credits)}</td>
    <td class="num">${money(hybrid[name] && hybrid[name].total_rs)}</td><td class="num">${money(vnm[name])}</td></tr>`).join('');
  const release = data.release;
  const settlement = data.settlement;
  const canSettle = ['community_operator', 'discom_operator'].includes(LIVE.user && LIVE.user.role);
  const settlementMessage = state.shareMessage ? `<p class="small" role="status">${esc(state.shareMessage)}</p>` : '';
  const allocationMessage = archetypes.length ? '' : '<p class="small muted">No persisted value allocation for this date yet; allocation appears after a completed simulated settlement.</p>';
  const recentRates = (data.shadow_price_intervals || []).slice(-12).reverse().map(p => `<tr><td class="num">${esc(new Date(p.ts).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' }))}</td>
    <td class="num">${p.status === 'valid' ? money(p.rs_per_kwh) + '/kWh' : 'Unpriced'}</td><td>${esc(p.status)}</td></tr>`).join('');
  const last = (data.shadow_price_intervals || []).slice(-1)[0];
  const rateNote = !last ? 'No rate recorded for this day yet.' : last.status !== 'valid' ? NO_PRICE : Number(last.rs_per_kwh) === 0 ? NO_SHORTFALL : 'Set by the most important need left unmet.';
  const dayState = data.day_status || (settlement ? 'settled' : 'in_progress');
  const button = canSettle && release && dayState === 'ready' && !data.example
    ? `<button type="button" class="btn pri" id="share-settle">Settle this day's credits</button>`
    : '';
  const settlementText = settlement
    ? `Credits recorded: ${money(settlement.credits_total_rs)}. Budget left: ${money(settlement.budget_remaining_rs)}. ${settlement.rate_status === 'unpriced' ? (release && !release.target_day ? NO_TARGET : NO_PRICE) : Number(settlement.applied_rate_rs_per_kwh) === 0 ? NO_SHORTFALL : `Rate applied: ${money(settlement.applied_rate_rs_per_kwh)}/kWh.`}`
    : dayState === 'ready' ? 'The day the energy was routed into has ended, so it can be settled.' : 'Figures are estimates until the day the energy is routed into has ended.';
  const exampleNote = data.example
    ? `<div class="card" role="note" style="margin-bottom:14px"><b><span class="tag asm">SIMULATED EXAMPLE DAY</span></b> <span class="small">From neighbourhood ${esc(data.dt_id || from || id)}. A made-up day with an evening cut, settled when the system was set up so you can see how sharing works. It is not counted in live totals.</span> <button type="button" class="btn" id="share-current" style="margin-left:8px">Show the current day</button></div>`
    : data.example_day ? `<p class="small" style="margin:0 0 10px"><button type="button" class="btn" id="share-example">See the simulated example day</button></p>` : '';

  $('#v-share').innerHTML = `
    <h1>Sharing</h1>
    <p class="muted" style="margin:0 0 12px">How allowances, unused energy and credits are shared between made-up households. No real payments. ${tag('SIM')} ${tag('ASM')}</p>
    ${exampleNote}
    <div class="ctrl" style="justify-content:space-between;margin:10px 0 14px">
      <label class="small">Day <input type="date" class="inp" id="share-day" value="${esc(day)}"></label>
      <span class="small muted">${f0(data.households.length)} made-up households</span>
    </div>
    <div class="grid g4">
      <div class="card"><h3>Energy to share ${tag('ASM')}</h3><div class="num" style="font-size:23px">${f1(data.budget.available_kwh)} kWh</div><div class="small muted">Allocated ${f1(data.budget.essential_allocated_kwh + data.budget.comfort_allocated_kwh)} · unused ${f1(data.budget.unallocated_kwh)} kWh</div></div>
      <div class="card"><h3>Released comfort ${tag('SIM')}</h3><div class="num" style="font-size:23px">${f1(release ? release.released_kwh : 0)} kWh</div><div class="small muted">Routed ${f1(release ? release.routed_kwh : data.routing.routed_released_kwh)} · ${release ? "next day's gap" : "this day's gap"} ${f1(release ? release.eligible_gap_kwh : data.routing.eligible_forecast_gap_kwh)} kWh</div></div>
      <div class="card"><h3>Last sharing rate ${tag('SIM')}</h3><div class="num" style="font-size:23px">${last && last.status === 'valid' ? money(last.rs_per_kwh) + '/kWh' : 'Unpriced'}</div><div class="small muted">${rateNote} ${validRates.length} priced intervals this day.</div></div>
      <div class="card"><h3>Credit balances ${tag('SIM')}</h3><div class="num" style="font-size:23px">${money(data.households.reduce((n, h) => n + Number(h.credit_balance_rs || 0), 0))}</div><div class="small muted">${settlement ? `All settled days so far. This day: ${money(settlement.credits_total_rs)} for ${f1(settlement.accepted_kwh)} kWh` : 'All settled days so far. This day is not settled.'}</div></div>
    </div>
    <div class="grid g2" style="margin-top:14px">
      <div class="card"><h3>Budget, release and safeguards</h3>
        <p class="small">Every household gets its essential allowance first. Comfort use is shared from what is left. Released comfort is a bookkeeping entry and never adds to the physical supply. ${tag('ASM')}</p>
        <div class="grid g3">
          <div><b>${f0(data.safeguards.hardship_households)}</b><div class="xs muted">hardship flagged</div></div>
          <div><b>${f0(data.safeguards.holdout_households)}</b><div class="xs muted">seeded holdouts</div></div>
          <div><b>${f0(data.safeguards.anomaly_households)}</b><div class="xs muted">anomaly flagged</div></div>
        </div>
        <p class="small muted" style="margin:10px 0 0">Essential use below its floor across multiple days is treated as a hardship signal, not misconduct. Holdout, cap, value, and beta settings are versioned assumptions.</p>
      </div>
      <div class="card"><h3>Settlement</h3>
        <p style="margin:0 0 6px"><span class="pill ${dayState === 'settled' ? 'ok' : dayState === 'ready' ? 'warn' : 'mute'}">${DAY_STATE[dayState]}</span></p>
        <p class="small">${settlementText}</p>${settlementMessage}${button}
        ${button ? '<p class="xs muted" style="margin-bottom:0">Settling credits the shared energy using the lowest evidence level. It cannot change meter readings, exceed the payout limit or make a real payment.</p>' : ''}
      </div>
    </div>
    <div class="grid g2" style="margin-top:14px">
      <div class="card"><h3>Shares by type of household</h3>
        ${allocationMessage}
        <div style="overflow:auto"><table><thead><tr><th>Archetype</th><th>Households</th><th>Essential / comfort</th><th>Released / routed</th><th>Credits</th><th>Hybrid share</th><th>VNM share</th></tr></thead><tbody>${cohortRows || '<tr><td colspan="7" class="muted">No cohort records</td></tr>'}</tbody></table></div>
        <p class="xs muted">Hybrid pool ${money(hybridReport && hybridReport.input_value_rs)} · distributed ${money(hybridReport && hybridReport.distributed_value_rs)} · unallocated ${money(hybridReport && hybridReport.unallocated_value_rs)}. VNM pool ${money(vnmReport && vnmReport.input_value_rs)} · unallocated ${money(vnmReport && vnmReport.unallocated_value_rs)}; pro-rata by synthetic entitlement kWh.</p>
      </div>
      <div class="card"><h3>Recent sharing rates</h3>
        <div style="overflow:auto;max-height:300px"><table><thead><tr><th>Time</th><th>Rate</th><th>Status</th></tr></thead><tbody>${recentRates || '<tr><td colspan="3" class="muted">No optimizer prices persisted for this day</td></tr>'}</tbody></table></div>
        <p class="xs muted">The rate (λ) is what one more kWh would have saved in that interval: the assumed value of the most important need left unmet, and ₹0 when nothing was unmet. Steps run by the fallback rules have no rate.</p>
      </div>
    </div>
    <div class="card" style="margin-top:14px"><h3>All household records</h3>
      <label class="small">Filter <input id="share-search" class="inp" placeholder="household ID or archetype"></label>
      <div style="overflow:auto;max-height:560px;margin-top:8px"><table id="share-households"><thead><tr><th>Pseudonymous ID</th><th>Archetype</th><th>Essential floor / allowance</th><th>Comfort allowance / used</th><th>Released / routed kWh</th><th>Credit balance</th><th>Evidence</th><th>Safeguards</th></tr></thead><tbody>${renderHouseholds(data.households)}</tbody></table></div>
      <p class="xs muted">Synthetic disaggregation is apportioned to reconcile with aggregate simulator tiers; it is not household measurement. ${tag('SYN')}</p>
    </div>`;

  $('#share-day').onchange = event => { state.shareDay = event.target.value; state.shareMessage = ''; R.share(); };
  const show = next => { state.shareDay = next; state.shareMessage = ''; R.share(); };
  if ($('#share-example')) $('#share-example').onclick = () => show(data.example_day);
  if ($('#share-current')) $('#share-current').onclick = () => show(currentDay(id));
  $('#share-search').oninput = event => {
    const needle = event.target.value.toLowerCase();
    $('#share-households tbody').innerHTML = renderHouseholds(data.households.filter(h =>
      `${h.household_id} ${h.archetype}`.toLowerCase().includes(needle)
    ));
  };
  const settleButton = $('#share-settle');
  if (settleButton) settleButton.onclick = async () => {
    settleButton.disabled = true;
    try {
      await LIVE.api(`/api/dts/${id}/share/settle`, {
        method: 'POST',
        body: JSON.stringify({ settlement_period: day, idempotency_key: `setushare-${id}-${day}`, evidence: [] })
      });
      state.shareMessage = 'Settlement journal updated; refreshing persisted balances and allocation.';
      await LIVE.fetchShare(id, day, true);
      R.share();
    } catch (error) {
      state.shareMessage = `Settlement not completed: ${error.message}`;
      R.share();
    }
  };
}

// The made-up settled day, from this neighbourhood or (the live-weather site has none) from a neighbour. It never changes, so it
// is looked up once. Resolves to null if there is none.
const examples = {};
function findExample(id) {
  return examples[id] || (examples[id] = (async () => {
    for (const from of [id, ...D.dt_ids.filter(other => other !== id)]) {
      try {
        const { target_day: day } = await LIVE.api(`/api/dts/${from}/share/example`);
        return { from, day, data: await LIVE.api(`/api/dts/${from}/entitlements?target_day=${day}`) };
      } catch (ignored) { /* no example for this neighbourhood */ }
    }
    delete examples[id];
    return null;
  })());
}
async function openExample(id, seq) {
  const found = await findExample(id);
  if (found && seq === renderId) render(found.data, id, found.day, seq, found.from);
  return !!found;
}

let loading = null, shown = null;
R.share = function () {
  const id = state.home, day = state.shareDay || currentDay(id), key = `${id}:${day}:${state.shareDay || ''}`;
  if (loading === key) return;                              // live events redraw often: let the load in progress finish
  const seq = ++renderId;
  loading = key;
  if (shown !== key || !$('#share-day')) $('#v-share').innerHTML = `<h1>Sharing</h1><div class="card"><p class="muted">Loading sharing records for ${esc(id)} · ${esc(day || 'date unavailable')} …</p></div>`;
  shown = key;
  const done = () => { if (seq === renderId) loading = null; };
  if (!day) return done();
  LIVE.fetchShare(id, day, false).then(async data => {
    if (!data) throw new Error('No cached sharing response is available offline.');
    // nothing has earned credits yet: open the example first, unless the reader picked a day
    const nothingYet = !state.shareDay && !data.settlement && data.households.every(h => !Number(h.credit_balance_rs));
    if (nothingYet && await openExample(id, seq)) return;
    render(data, id, day, seq);
  }).catch(async error => {
    if (seq !== renderId) return;
    if (error.status === 404 && !state.shareDay && await openExample(id, seq)) return;
    $('#v-share').innerHTML = `<h1>Sharing</h1><div class="card"><p class="muted">${error.status === 404 ? "Sharing records for this simulated day are not ready yet. They are created with each day-ahead forecast; on a fresh start, wait a few minutes for the next simulated day." : esc(error.message)}</p><p class="small">You can also choose another day. ${tag('SIM')}</p><label class="small">Target day <input type="date" class="inp" id="share-day" value="${esc(day)}"></label></div>`;
    $('#share-day').onchange = event => { state.shareDay = event.target.value; R.share(); };
  }).finally(done);
};
})();
