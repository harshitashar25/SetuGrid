(function () {
const { D, $, $$, esc, state, renderBsel, setTab, setDt, VIEWS } = SG;
renderBsel();
const pick = $('#dt-pick');
pick.innerHTML = D.dt_ids.map(id => `<option value="${esc(id)}">${esc(id)} · ${esc(D.dts[id].scenario_name || '')}</option>`).join('');
pick.value = state.home;
pick.disabled = D.dt_ids.length < 2;
pick.onchange = () => setDt(pick.value);
const g = D.meta || {};
$('#foot').innerHTML = `<p><b>Everything here runs on simulated neighbourhoods.</b> A simulator stands in for the meters, the field equipment and the DISCOM's notices. No real household, meter or payment is involved.${g.generated ? ' Reference results generated ' + esc(String(g.generated).slice(0, 10)) + '.' : ''}</p>
  <p><span class="tag sim">SIM</span> simulated result &nbsp; <span class="tag asm">ASM</span> assumption &nbsp; <span class="tag syn">SYN</span> made-up input &nbsp; <span class="tag spec">SPEC</span> designed, not built</p>`;
const route = () => setTab(VIEWS[location.hash.slice(1)] || 'ops');      // one address per view: back, forward and bookmarks work
window.addEventListener('hashchange', route);
route();
})();
