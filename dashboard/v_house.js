(function () {
const { D, $, $$, esc, f0, f1, f2, pc, hh, tag, state, SD, DTX, R } = SG;
let reply = null;
const h12 = s => { let h = Math.floor(s / 4) % 24; h = h % 12 || 12; return String(h); };

R.house = function () {
  const dt = DTX(SG.state.home), S = SD(SG.state.home), sm = S.summary, F = dt.forecast, cur = F.curtailment, size = state.size;
  const rate = D.assumptions.setushare;
  const w0 = cur.announced ? cur.start_slot : 76, w1 = cur.announced ? cur.start_slot + cur.dur_slots : 84;
  const shift = sm.flex_shifted_kwh_per_household, earn = shift * rate.rs_per_kwh_shifted;
  const earnTxt = earn < 0.05 ? '0.1' : earn.toFixed(earn < 10 ? 1 : 0);
  const hi = `आज रात ${h12(w0)}-${h12(w1)} बजे बिजली आपूर्ति सीमित हो सकती है।<br>क्लिनिक, पंप और स्ट्रीटलाइट सुरक्षित हैं।<br>कृपया iron/geyser और पंप/चार्जर जैसे ज़्यादा लोड टालें।<br>बदले में ₹${earnTxt} कमाएँ।`;
  const en = `“Tonight ${h12(w0)}–${h12(w1)} PM supply may be limited. Clinic, pump and streetlights are protected. Please delay heavy loads such as iron, geyser, pump and charger. Earn ₹${earnTxt}.”`;
  const lang = state.lang;
  const mins = sm.lanes_shed_steps.map(v => v * 15), mx = Math.max(...mins, 1);
  $('#v-house').innerHTML = `
    <h1>Household view · no app, no meter, no new hardware</h1>
    <p class="muted" style="margin:0 0 12px">A household receives a short WhatsApp / SMS message in its own language. The numbers inside it come from the simulated evening below. ${tag('SIM')}</p>
    <div class="hhgrid">
      <div>
        <div class="ribbon"><b>Illustrative wireframe</b> · not a tested user interface · untested with users</div>
        <div class="phone"><div class="screen">
          <div class="wa-h"><div class="av">S</div><div>SetuGrid<small>online · business account</small></div></div>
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
        <div class="card"><h3>Where the numbers in the message come from</h3>
          <table><tbody>
            <tr><td>Window named in the message</td><td class="num">${hh(w0)} – ${hh(w1)}</td><td>${cur.announced ? 'DISCOM curtailment announced day-ahead' : 'evening risk window'} ${tag('SIM')}</td></tr>
            <tr><td>Flexible load shifted out of the evening</td><td class="num">${f1(sm.flex_shifted_kwh)} kWh</td><td>${f0(D.feeder.n_households)} households → ${f2(shift)} kWh each ${tag('SIM')}</td></tr>
            <tr><td>Incentive rate for shifted energy</td><td class="num">₹${f1(rate.rs_per_kwh_shifted)}/kWh</td><td>SetuShare credit, above an essential-use floor ${tag('ASM')}</td></tr>
            <tr><td><b>Credit shown in the message</b></td><td class="num"><b>₹${earnTxt}</b></td><td>= ${f2(shift)} kWh × ₹${f1(rate.rs_per_kwh_shifted)}; the deck’s example shows ₹3 ${tag('ASM')}</td></tr>
            <tr><td>Critical lane status tonight</td><td class="num">${sm.critical_protected ? 'Protected' : f0(sm.crit_outage_min_with) + ' min unserved'}</td><td>${size} kWh battery ${tag('SIM')}</td></tr>
          </tbody></table>
          <p class="xs faint" style="margin:8px 0 0">The wording, language and layout are a design wireframe. Nothing about comprehension, trust or response rate has been tested.</p></div>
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
  $$('#hh-lang button').forEach(b => b.onclick = () => { state.lang = b.dataset.l; R.house(); });
};
})();
