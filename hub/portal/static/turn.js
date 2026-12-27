/* Both sides on a printer that can't turn the paper: what to do with the paper, on the Print page.
 * The hub keeps the job, so this shows it again after leaving the page, and says when the paper is ready.
 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id), cfg = JSON.parse($('turn-config').textContent), box = $('turn'), go = $('turn-go'), again = $('turn-again'), pause = $('turn-pause');
  const order = $('turn-order'), over = $('turn-over'), name = document.title, key = t => 'print-backs:' + t.printer;
  const sheets = n => n + (n === 1 ? ' sheet' : ' sheets');
  let list = cfg.turns, picked = null, shown = null, timer = 0, working = false;

  function show() {
    const t = list.find(x => x.id === picked) || list[0];
    clearTimeout(timer);
    box.hidden = !t;
    if (!t) { shown = null; document.title = name; return; }
    picked = t.id;
    if (shown !== t.id) {                            // how this printer stacks paper, remembered here
      let saved = '';
      try { saved = localStorage.getItem(key(t)) || ''; } catch (e) { /* storage switched off */ }
      order.checked = saved.includes('order'); over.checked = saved.includes('over');
      $('turn-wrong').open = order.checked || over.checked;
      shown = t.id;
    }
    const lost = t.state === 'canceled', active = t.state === 'printing' || t.state === 'waiting', side = t.backs ? 'fronts' : 'backs', part = t.parts > 1 ? 'Part ' + (t.backs ? t.part : t.part - 1) + ' of ' + t.parts + ': ' : '';
    const title = lost ? `the ${side} of “${t.file}” were canceled.`
      : t.state === 'printing' ? `printing the ${side} of “${t.file}”…`
      : t.state === 'waiting' ? `the ${side} of “${t.file}” are waiting for the printer.`
      : t.backs ? `the fronts of “${t.file}” are done. Turn the paper over.` : `the backs of “${t.file}” are done. Now part ${t.part}.`;
    const text = part + (part ? title : title[0].toUpperCase() + title.slice(1));
    if ($('turn-title').textContent !== text) $('turn-title').textContent = text;      // read aloud only when it changes
    document.title = t.state === 'sent' ? (t.backs ? 'Turn the paper over' : 'Load paper') + ' · ' + name : name;
    $('turn-backs').hidden = !t.backs || lost; $('turn-more').hidden = t.backs || lost;
    $('turn-count').textContent = t.sheets > 2 ? 'all ' + sheets(t.sheets) : t.sheets > 1 ? 'both sheets' : 'the sheet'; $('turn-load').textContent = sheets(t.sheets);
    $('turn-exact').textContent = sheets(t.sheets); $('turn-early').hidden = !active;
    pause.hidden = !t.sent;
    again.hidden = !lost; again.textContent = 'Print the ' + side + ' again';
    if (!working) {
      go.textContent = t.backs ? 'Print the backs' : 'Print the next fronts';
      go.className = active || lost ? 'secondary' : ''; again.className = lost ? '' : 'secondary';
    }
    const others = $('turn-others'), rest = list.filter(x => x !== t);
    others.hidden = !rest.length;
    others.replaceChildren('Also not finished: ', ...rest.map(x => { const b = document.createElement('button'); b.type = 'button'; b.className = 'sm secondary'; b.textContent = x.file; b.onclick = () => { picked = x.id; error(''); show(); }; return b; }));
    if (list.some(x => x.state === 'printing' || x.state === 'waiting') && !document.hidden) timer = setTimeout(look, 3000);
  }
  function error(text) { $('turn-error').textContent = text || ''; $('turn-error').hidden = !text; }
  async function look() {
    if (working) return;
    try {
      const r = await fetch(cfg.url, {cache: 'no-store'});
      if (r.ok && !working) list = (await r.json()).turns;
    } catch (e) { /* no connection: try again */ }
    show();
  }
  async function act(action, button, words) {
    const t = list.find(x => x.id === picked);
    if (!t || working) return;
    working = true; clearTimeout(timer); error('');
    const free = window.hubBusy(button, words), all = [go, again, pause, $('turn-stop')], data = new FormData();
    all.forEach(b => { b.disabled = true; });
    data.set('csrf', cfg.csrf); data.set('step', t.step);
    if (order.checked) data.set('order', '1');
    if (over.checked) data.set('over', '1');
    let r = null, status = 0;
    try {
      const a = await fetch(cfg.url + '/' + t.id + '/' + action, {method: 'POST', body: data});
      status = a.status;
      r = await a.json();
    } catch (e) { /* no connection, or an error page */ }
    working = false; free(); all.forEach(b => { b.disabled = false; });
    if (r && r.done) { location.replace(location.pathname); return; }
    if (r) { list = r.turns; error(r.error); }
    else error(status === 400 ? 'This page was open too long. Reload it: the job is still here.' : 'The hub can’t be reached. Try again in a moment: the job is still here.');
    show();
  }
  const current = () => list.find(x => x.id === picked);
  go.onclick = () => {
    const t = current();
    if (t.state === 'canceled' && !confirm(`The ${t.backs ? 'fronts' : 'backs'} were canceled. Go on anyway?`)) return;
    if ((t.state === 'printing' || t.state === 'waiting') && !confirm(t.backs
      ? `The fronts are still printing. If more than ${sheets(t.sheets)} ${t.sheets === 1 ? 'is' : 'are'} in the printer, the backs come out on blank paper.\n\nPrint the backs already?`
      : 'The backs are still printing. Go on already?')) return;
    if (t.backs) try { localStorage.setItem(key(t), (order.checked ? 'order ' : '') + (over.checked ? 'over' : '')); } catch (e) { /* storage switched off */ }
    act('next', go, 'Sending…');
  };
  again.onclick = () => act('again', again, 'Sending…');
  $('turn-stop').onclick = () => { if (confirm('Delete the rest? What isn’t printed yet is deleted from the hub.')) act('stop', $('turn-stop'), 'Deleting…'); };
  pause.onclick = () => window.stopPrinting(current().sent, pause);
  window.showTurns = turns => { if (!working) { list = turns; show(); } };        // a job was stopped, or goes on
  document.addEventListener('visibilitychange', () => { if (!document.hidden) look(); });
  addEventListener('pageshow', e => { if (e.persisted) look(); });       // back from another page
  show();
})();
