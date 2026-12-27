/* Keeps the Home and Print pages up to date without a reload: what is printing, printer status and ink.
 * The hub sends finished pieces of the page, so there is one description of them (_status.html).
 */
(function () {
  'use strict';
  const url = document.currentScript.dataset.url, places = [...document.querySelectorAll('[data-part]')];
  let timer = 0, looking = false, failed = 0;

  function put(place, html) {
    const t = document.createElement('template');
    t.innerHTML = html;
    if (t.innerHTML.trim() === place.innerHTML.trim() || place.querySelector('button.busy')) return;      // unchanged, or a button is working
    const old = document.activeElement, form = place.contains(old) && old.closest('form');
    place.replaceChildren(t.content);
    if (form) { const same = [...place.querySelectorAll('form')].find(f => f.action === form.action); if (same) same.querySelector('button').focus({preventScroll: true}); }
  }
  async function look() {
    if (looking) return;
    looking = true; clearTimeout(timer);
    let active = false;
    try {
      const r = await fetch(url, {cache: 'no-store'});
      if (!r.ok) throw new Error(r.status);
      const now = await r.json();
      for (const place of places) if (now.parts[place.dataset.part] !== undefined) put(place, now.parts[place.dataset.part]);
      const printers = document.getElementById('printer');
      if (printers) for (const o of printers.options) if (now.labels[o.value]) {
        if (o.textContent !== now.labels[o.value]) o.textContent = now.labels[o.value];
        o.dataset.state = now.states[o.value];
      }
      document.dispatchEvent(new Event('printers'));               // print.js says so when the chosen one is off
      active = now.active; failed = 0;
    } catch (e) { failed++; }                        // no connection: keep what is shown, and try again
    looking = false;
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(look, active || failed === 1 ? 3000 : 10000);
  }
  document.addEventListener('visibilitychange', () => { if (document.hidden) clearTimeout(timer); else look(); });
  addEventListener('pageshow', e => { if (e.persisted) look(); });

  // Cancel and Test page: without leaving the page, so a chosen file stays chosen.
  document.addEventListener('submit', async e => {
    const form = e.target.closest('form[data-quiet]');
    if (!form) return;
    e.preventDefault();
    if (form.dataset.ask && !confirm(form.dataset.ask)) return;
    const free = window.hubBusy(form.querySelector('button'), 'Sending…');
    let problem = 'The hub can’t be reached. Try again in a moment.';
    try {
      const r = await fetch(form.action, {method: 'POST', body: new FormData(form), headers: {'X-Live': '1'}});
      if (r.status === 400) problem = 'This page was open too long. Reload it and try again.';
      else { const a = await r.json(); problem = a.ok ? '' : a.message; }
    } catch (x) { /* no connection, or an error page */ }
    free();
    if (problem) alert(problem);
    look();
  });

  // Copy. Browsers only offer the clipboard on https, so on plain http it goes the old way.
  document.addEventListener('click', async e => {
    const button = e.target.closest('[data-copy]');
    if (!button) return;
    let done = false;
    try { await navigator.clipboard.writeText(button.dataset.copy); done = true; } catch (x) {
      const field = document.createElement('textarea');
      field.value = button.dataset.copy; field.style.cssText = 'position:fixed;opacity:0'; field.setAttribute('readonly', '');
      document.body.append(field); field.select();
      try { done = document.execCommand('copy'); } catch (y) { /* not allowed */ }
      field.remove(); button.focus({preventScroll: true});
    }
    button.textContent = done ? 'Copied' : 'Select it and copy';
    setTimeout(() => { button.textContent = 'Copy'; }, 2500);
  });
  timer = setTimeout(look, 3000);
})();
