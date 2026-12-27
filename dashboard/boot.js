(function () {
const { D, $, $$, esc, state, renderBsel, renderProt, setTab, renderActive } = SG;
renderBsel();
$$('#tabs button').forEach(b => b.onclick = () => setTab(b.dataset.tab));
const g = D.meta || {};
$('#foot').innerHTML = `<div>SetuGrid prototype · Yuva Yodha Energy Tech Hackathon 2026 · Challenge 03. The live feed is synthetic. The Real Outages tab replays measured supply interruptions and weather against a modelled neighbourhood. No hardware has been tested on a real feeder.</div>
  <div class="small"><b>Live feed disclosure:</b> the DT-meter readings and the DISCOM curtailment announcements are produced by a simulator (<code>live/telemetry.py</code>) standing in for the meters and DISCOM feed of the pilot phase. No real hardware or DISCOM system is connected. Everything shown is read from PostgreSQL through the API${g.generated ? ' · static batch results generated ' + esc(g.generated) : ''}. Tags: <span class="tag sim">SIM</span> simulated output · <span class="tag asm">ASM</span> assumption · <span class="tag syn">SYN</span> synthetic input · <span class="tag spec">SPEC</span> design specification.</div>`;
renderProt();
renderActive();
})();
