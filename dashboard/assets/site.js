/* Public site behaviour: menus, the hero switch and the live-service indicator. Pages work without it, apart from menus. */
(function () {
'use strict';
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s)), $ = s => document.querySelector(s);
const nav = $('.nav'), burger = $('.burger'), groups = $$('.nav > li > button');
const closeAll = keep => groups.forEach(b => { if (b !== keep) b.setAttribute('aria-expanded', 'false'); });
groups.forEach(b => b.addEventListener('click', () => { const open = b.getAttribute('aria-expanded') === 'true'; closeAll(b); b.setAttribute('aria-expanded', String(!open)); }));
burger.addEventListener('click', () => { const open = nav.classList.toggle('open'); burger.setAttribute('aria-expanded', String(open)); });
document.addEventListener('click', e => { if (!e.target.closest('.nav')) closeAll(); });
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  const open = groups.find(b => b.getAttribute('aria-expanded') === 'true');
  closeAll();
  if (open) open.focus(); else if (nav.classList.contains('open')) { nav.classList.remove('open'); burger.setAttribute('aria-expanded', 'false'); burger.focus(); }
});
nav.addEventListener('focusout', e => { if (e.relatedTarget && !nav.contains(e.relatedTarget)) closeAll(); });

const sw = $('#grid-switch');
if (sw) {
  const say = { on: 'Grid on. The battery charges and every lane is supplied.', cut: 'Grid down. The switch opens, the battery carries the priority lane, and homes take turns if energy runs short.' };
  $$('button', sw).forEach(b => b.addEventListener('click', () => {
    $$('button', sw).forEach(x => x.setAttribute('aria-pressed', String(x === b)));
    $('.hero .scene').classList.toggle('sc-cut', b.dataset.v === 'cut');
    $('#grid-say').textContent = say[b.dataset.v];
  }));
}

const live = $('#live-state');
if (live) fetch(live.dataset.health).then(r => { if (!r.ok) throw 0; return r.json(); })
  .then(() => { live.className = 'live on'; live.textContent = 'The live service is running'; })
  .catch(() => { live.className = 'live off'; live.textContent = 'The live service is not running on this server right now. The rest of the site still works.'; });
})();
