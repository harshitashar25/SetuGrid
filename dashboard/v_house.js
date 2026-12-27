(function () {
const { D, $, $$, esc, f0, f1, f2, pc, hh, tag, state, SD, DTX, R } = SG;
let reply = null;
const h12 = s => { let h = Math.floor(s / 4) % 24; h = h % 12 || 12; return String(h); };

R.house = function () {
  const dt = DTX(SG.state.home), S = SD(SG.state.home), sm = S.summary, F = dt.forecast, size = state.size;
  if (!F) { $('#v-house').innerHTML = '<h1>Household view · simulated SetuShare record</h1><div class="card"><p class="muted">Waiting for the first day-ahead forecast for this simulated day.</p></div>'; return; }
  const cur = F.curtailment;
  const day = dt.day_start && dt.day_start.slice(0, 10), share = D.shareData && D.shareData[SG.state.home];
  if (!share || share.target_day !== day) {
    $('#v-house').innerHTML = `<h1>Household view · simulated SetuShare record</h1><div class="card"><p class="muted">Loading persisted synthetic entitlements and credit balance…</p></div>`;
    if (day) LIVE.fetchShare(SG.state.home, day, false).then(() => { if (state.tab === 'house') R.house(); }).catch(error => {
      $('#v-house').innerHTML = `<h1>Household view · simulated SetuShare record</h1><div class="card"><p class="muted">${error.status === 404 ? "Sharing records for this simulated day are not ready yet. They are created with each day-ahead forecast; on a fresh start, wait a few minutes for the next simulated day." : esc(error.message)}</p></div>`;
    });
    return;
  }
  const household = share.households.find(h => h.household_id === state.shareHousehold) || share.households[0];
  if (!household) { $('#v-house').innerHTML = '<div class="card">No synthetic household records are available for this day.</div>'; return; }
  state.shareHousehold = household.household_id;
  const priced = share.shadow_price_intervals.filter(x => x.status === 'valid' && x.rs_per_kwh != null && Number.isFinite(Number(x.rs_per_kwh)));
  const currentRate = priced.length ? Number(priced[priced.length - 1].rs_per_kwh) : null;
  const balance = Number(household.credit_balance_rs || 0);
  const w0 = cur.announced ? cur.start_slot : 76, w1 = cur.announced ? cur.start_slot + cur.dur_slots : 84;
  const shift = sm.flex_shifted_kwh_per_household, balanceTxt = balance.toFixed(2);
  const rateMessageHi = currentRate == null ? 'इस समय कोई वैध simulated दर उपलब्ध नहीं है।' : `आज की simulated दर ₹${currentRate.toFixed(2)}/kWh है।`;
  const rateMessageEn = currentRate == null ? 'No valid simulated rate is available now.' : `The current simulated rate is ₹${currentRate.toFixed(2)}/kWh.`;
  const hi = `आज रात ${h12(w0)}-${h12(w1)} बजे बिजली आपूर्ति सीमित हो सकती है।<br>क्लिनिक, पंप और स्ट्रीटलाइट सुरक्षित हैं।<br>${rateMessageHi}<br>आपका दर्ज simulated credit balance ₹${balanceTxt} है।`;
  const en = `“Tonight ${h12(w0)}–${h12(w1)} PM supply may be limited. Clinic, pump and streetlights are protected. ${rateMessageEn} Persisted simulated credit balance: ₹${balanceTxt}.”`;
  const lang = state.lang;
  const mins = sm.lanes_shed_steps.map(v => v * 15), mx = Math.max(...mins, 1);
  $('#v-house').innerHTML = `
    <h1>Household view · no app, no meter, no new hardware</h1>
    <p class="muted" style="margin:0 0 12px">A household receives a short WhatsApp / SMS message in its own language. The numbers inside it come from the simulated evening below. ${tag('SIM')}</p>
    <div class="hhgrid">
      <div>
        <div class="ribbon"><b>Illustrative wireframe</b> · not a tested user interface · untested with users</div>
        <div class="phone"><div class="screen">
          <div class="wa-h"><div class="av">S</div><div>SetuGrid<small>illustrative · synthetic profile</small></div></div>
          <div class="wa-body">
            <div class="bub">${lang !== 'en' ? hi : ''}${lang === 'both' ? '<span class="en">' + en + '</span>' : ''}${lang === 'en' ? en : ''}<span class="tm">18:30</span>
              <div class="qr"><button type="button" id="hh-ok">OK</button><button type="button" id="hh-stop">STOP</button></div></div>
            ${reply === 'ok' ? `<div class="bub me">OK<span class="tm">18:31 ✓✓</span></div><div class="bub">${lang === 'en' ? 'Thank you. Your response is recorded (illustrative).' : 'धन्यवाद! आपका उत्तर दर्ज हो गया (उदाहरण)।'}<span class="tm">18:31</span></div>` : ''}
            ${reply === 'stop' ? `<div class="bub me">STOP<span class="tm">18:31 ✓✓</span></div><div class="bub">${lang === 'en' ? 'You will not receive further nudges (illustrative).' : 'ठीक है, अब आपको ऐसे संदेश नहीं भेजे जाएँगे (उदाहरण)।'}<span class="tm">18:31</span></div>` : ''}
          </div>
        </div></div>
        <div class="ctrl" style="justify-content:center;margin-top:12px"><span class="seg" style="border-color:#c4ced8" id="hh-lang">
          ${[['hi', 'हिन्दी'], ['both', 'Hindi + English'], ['en', 'English']].map(([k, l]) => `<button type="button" data-l="${k}" aria-pressed="${lang === k}" style="color:#13202d">${l}</button>`).join('')}</span></div>
      </div>
      <div>
        <div class="card"><h3>API-backed synthetic household record</h3>
          <label class="small">Pseudonymous household <select id="hh-select" class="inp">${share.households.map(h => `<option value="${esc(h.household_id)}" ${h.household_id === household.household_id ? 'selected' : ''}>${esc(h.household_id)} · ${esc(h.archetype)}</option>`).join('')}</select></label>
          <table><tbody>
            <tr><td>Target day and pseudonymous profile</td><td class="num">${esc(day)}</td><td>${esc(household.household_id)} · ${esc(household.archetype)} ${tag('SYN')}</td></tr>
            <tr><td>Essential floor / entitlement</td><td class="num">${f2(household.essential_floor_kwh)} / ${f2(household.essential_entitlement_kwh)} kWh</td><td>Persisted day-ahead allocation ${tag('SIM')}</td></tr>
            <tr><td>Comfort entitlement / synthetic use</td><td class="num">${f2(household.comfort_entitlement_kwh)} / ${f2(household.comfort_used_kwh)} kWh</td><td>Released ${f2(household.released_comfort_kwh)} · routed ${f2(household.routed_comfort_kwh)} kWh ${tag('SIM')}</td></tr>
            <tr><td>Current valid dynamic λ(t)</td><td class="num">${currentRate == null ? 'Unpriced' : `₹${f2(currentRate)}/kWh`}</td><td>${priced.length} valid authoritative intervals ${tag('SIM')}</td></tr>
            <tr><td><b>Persisted simulated credit balance</b></td><td class="num"><b>₹${balanceTxt}</b></td><td>Not a payment; journal balance ${tag('SIM')}</td></tr>
            <tr><td>Evidence / safeguards</td><td class="num">${household.evidence_tier || 'Not settled'}</td><td>${household.holdout ? 'Holdout' : 'Not holdout'} · ${household.hardship ? 'Hardship flagged' : 'No hardship flag'} · ${household.anomaly_flags.length ? 'Anomaly flagged' : 'No anomaly'} ${tag('ASM')}</td></tr>
            <tr><td>Flexible load shifted in feeder simulation</td><td class="num">${f1(sm.flex_shifted_kwh)} kWh</td><td>${f0(D.feeder.n_households)} synthetic households · ${f2(shift)} kWh/household ${tag('SIM')}</td></tr>
            <tr><td>Critical lane status tonight</td><td class="num">${sm.critical_protected ? 'Protected' : f0(sm.crit_outage_min_with) + ' min unserved'}</td><td>${size} kWh battery ${tag('SIM')}</td></tr>
          </tbody></table>
          <p class="xs faint" style="margin:8px 0 0">These API-backed values are synthetic estimates, not household metering or payments. The wording, language and layout remain an untested design wireframe.</p></div>
        <div class="card" style="margin-top:14px"><h3>Fair rotation behind the message ${tag('SIM')}</h3>
          <p class="small muted" style="margin:0 0 8px">Minutes each LV lane was shed over the simulated day at ${size} kWh. The optimiser carries a fairness term and the executor rotates lanes, so no lane is always the one that waits.</p>
          ${mins.map((m, i) => `<div style="display:flex;align-items:center;gap:8px;margin:4px 0"><span class="small" style="width:44px">LV-${i + 1}</span><div style="flex:1;background:#eef1f4;height:14px;border-radius:3px;overflow:hidden"><div style="width:${m / mx * 100}%;height:100%;background:#16385a"></div></div><span class="num small" style="width:60px;text-align:right">${f0(m)} min</span></div>`).join('')}
          <p class="xs faint" style="margin:8px 0 0">${mins.every(m => m === 0) ? 'No lane needed shedding at this battery size.' : 'Increase the battery size above to see shedding fall.'}</p></div>
        <div class="card" style="margin-top:14px"><h3>What the household is not asked to do</h3>
          <ul class="small" style="margin:0;padding-left:18px"><li>Install an app or a meter. The platform starts from the DT meter alone ${tag('SPEC')}.</li><li>Cut essential use. Credits count only above an essential-use floor ${tag('ASM')}.</li><li>Accept the nudge: replying STOP removes the household from nudges.</li></ul></div>
      </div>
    </div>`;
  $('#hh-ok').onclick = () => { reply = 'ok'; R.house(); };
  $('#hh-stop').onclick = () => { reply = 'stop'; R.house(); };
  $('#hh-select').onchange = event => { state.shareHousehold = event.target.value; R.house(); };
  $$('#hh-lang button').forEach(b => b.onclick = () => { state.lang = b.dataset.l; R.house(); });
};
})();
