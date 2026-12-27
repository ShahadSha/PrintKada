/* Stopping a job that is printing, and going on later from the page where it stopped, on the Print page.
 * The hub knows what is on every sheet and in which order they come out. Only the person at the printer knows
 * which of them are good, so this asks, and shows the page it goes on with.
 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id), cfg = JSON.parse($('sent-config').textContent), box = $('sent');
  const last = $('sent-last'), copy = $('sent-copy'), go = $('sent-go'), stop = $('sent-stop'), drop = $('sent-drop'), canvas = $('sent-picture');
  const sheets = n => n + (n === 1 ? ' sheet' : ' sheets');
  let list = cfg.sent, picked = null, shown = null, timer = 0, working = false, pdfjs = null, pdf = null, drawing = 0;

  const current = () => list.find(x => x.id === picked) || list[0];
  function show() {
    const j = current();
    clearTimeout(timer);
    box.hidden = !j && $('sent-error').hidden;       // a message stays, also when nothing is printing any more
    ['sent-title', 'sent-running', 'sent-rest', 'sent-others', 'sent-actions'].forEach(i => { $(i).hidden = !j; });
    if (!j) { shown = picked = null; return; }
    const stopped = j.state === 'stopped', what = (j.side ? 'the ' + j.side + ' of ' : '') + `“${j.file}”`;
    picked = j.id;
    if (shown !== j.id + j.state) {
      shown = j.id + j.state; last.value = '';
      if (pdf) { pdf.destroy().catch(() => {}); pdf = null; }
      if (stopped) ask(j);
    }
    const text = stopped ? what[0].toUpperCase() + what.slice(1) + (j.side ? ' are stopped.' : ' is stopped.')
      : j.state === 'printing' ? `Printing ${what} on ${j.printer}…` : `${what[0].toUpperCase() + what.slice(1)} ${j.side ? 'are' : 'is'} waiting for ${j.printer}.`;
    if ($('sent-title').textContent !== text) $('sent-title').textContent = text;
    $('sent-running').hidden = stopped; $('sent-rest').hidden = !stopped;
    stop.hidden = stopped; go.hidden = drop.hidden = !stopped;
    if (stopped) left();
    const others = $('sent-others'), rest = list.filter(x => x !== j);
    others.hidden = !rest.length;
    others.replaceChildren('Also: ', ...rest.map(x => { const b = document.createElement('button'); b.type = 'button'; b.className = 'sm secondary'; b.textContent = x.file + (x.side ? ' (' + x.side + ')' : '') + (x.state === 'stopped' ? ', stopped' : ''); b.onclick = () => { picked = x.id; error(''); show(); }; return b; }));
    if (list.some(x => x.state !== 'stopped') && !document.hidden) timer = setTimeout(look, 3000);
  }

  const copies = j => [...new Set(j.sheets.map(s => s[0]))];
  function ask(j) {
    const many = copies(j), first = j.sheets[0][2].filter(n => n), numbers = j.sheets.flatMap(s => s[2]).filter(n => n);
    $('sent-ask').textContent = j.byNumber ? 'What is the last page that came out well?' : 'How many sheets came out well?';
    last.max = j.byNumber ? Math.max(...numbers) : j.sheets.length;
    $('sent-copies').hidden = !j.byNumber || many.length < 2;
    copy.replaceChildren(...many.map(c => new Option('copy ' + c, c)));
    $('sent-backwards').hidden = !(j.byNumber && first.length && numbers.length > 1 && first[0] > numbers[numbers.length - 1]);
    $('sent-front').hidden = j.side !== 'backs';
  }
  /* How many sheets are good, or null if that can't be told from what was typed. */
  function good(j) {
    const text = last.value.trim(), n = Number(text);
    if (!/^\d+$/.test(text)) return null;
    if (!j.byNumber) return n <= j.sheets.length ? n : null;
    const c = $('sent-copies').hidden ? j.sheets[0][0] : Number(copy.value);
    if (!n) return j.sheets.findIndex(s => s[0] === c);
    const at = j.sheets.findIndex(s => s[0] === c && s[2].includes(n));
    return at < 0 ? null : at + 1;
  }
  function runs(numbers) {                           // 9 10 11 12 → pages 9 to 12
    const parts = [];
    for (const n of numbers) {
      const p = parts[parts.length - 1];
      if (p && (n === p.b + p.step || (p.a === p.b && Math.abs(n - p.b) === 1))) { p.step = n - p.b; p.b = n; } else parts.push({a: n, b: n, step: 0});
    }
    const text = parts.slice(0, 4).map(p => p.a === p.b ? String(p.a) : p.a + (Math.abs(p.a - p.b) === 1 ? ' and ' : ' to ') + p.b).join(', ');
    return (numbers.length === 1 ? 'page ' : 'pages ') + text + (parts.length > 4 ? ' and more' : '');
  }
  function left() {
    const j = current(), n = good(j), rest = n === null ? [] : j.sheets.slice(n), says = $('sent-left'), many = copies(j).length > 1;
    let text = '';
    if (n === null) text = !last.value.trim() ? 'Type 0 if nothing came out well.' : j.byNumber ? 'That page isn’t in this job.' : 'This job has ' + sheets(j.sheets.length) + '.';
    else if (!rest.length) text = 'Everything came out. Nothing is left to print.';
    else {
      const sides = rest.map(s => s[2].filter(x => x)), order = sides.flatMap(s => (s.length > 1 && sides.length > 1 && sides[1].length && sides[1][0] < s[0] ? s.slice().reverse() : s));
      const start = rest[0][2].find(x => x);
      text = 'Still to print: ' + (j.byNumber && order.length && !many ? runs(order) + ' (' + sheets(rest.length) + ').'
        : sheets(rest.length) + (j.byNumber && start ? ', starting with page ' + start + ' of copy ' + rest[0][0] : '') + '.');
    }
    if (says.textContent !== text) says.textContent = text;
    if (!working) { go.disabled = !rest.length; drop.textContent = n !== null && !rest.length ? 'Done' : 'Delete the rest'; }
    picture(rest.length ? rest[0][1] : 0, j);
  }
  async function picture(page, j) {
    const turn = ++drawing;
    $('sent-next').hidden = !page;
    if (!page) return;
    try {
      if (!pdfjs) {
        pdfjs = await import(cfg.pdfjs + 'build/pdf.min.mjs');
        pdfjs.GlobalWorkerOptions.workerSrc = cfg.pdfjs + 'build/pdf.worker.min.mjs';
      }
      if (turn !== drawing) return;
      if (!pdf) pdf = pdfjs.getDocument({url: cfg.url + '/' + j.id + '.pdf', disableAutoFetch: true, disableStream: true, cMapUrl: cfg.pdfjs + 'cmaps/', cMapPacked: true,
        standardFontDataUrl: cfg.pdfjs + 'standard_fonts/', wasmUrl: cfg.pdfjs + 'wasm/', iccUrl: cfg.pdfjs + 'iccs/', isEvalSupported: false});
      const p = await (await pdf.promise).getPage(page), size = p.getViewport({scale: 1}), view = p.getViewport({scale: 150 / size.width * Math.min(2, devicePixelRatio || 1)});
      if (turn !== drawing) return;
      const paper = document.createElement('canvas');
      paper.width = view.width; paper.height = view.height;
      await p.render({canvas: paper, canvasContext: paper.getContext('2d'), viewport: view}).promise;
      if (turn !== drawing) return;
      canvas.width = paper.width; canvas.height = paper.height;
      canvas.getContext('2d').drawImage(paper, 0, 0);
    } catch (e) {                                    // an old browser: the numbers are enough
      console.warn(e);
      if (turn === drawing) $('sent-next').hidden = true;
    }
  }

  function error(text) { $('sent-error').textContent = text || ''; $('sent-error').hidden = !text; }
  function take(r) { list = r.sent; if (window.showTurns) window.showTurns(r.turns); }
  async function look() {
    if (working) return;
    try {
      const r = await fetch(cfg.url, {cache: 'no-store'});
      if (r.ok && !working) take(await r.json());
    } catch (e) { /* no connection: try again */ }
    show();
  }
  async function act(id, action, button, words, values) {
    if (working) return;
    working = true; clearTimeout(timer); error('');
    const free = window.hubBusy(button, words), all = [stop, go, drop], data = new FormData();
    all.forEach(b => { b.disabled = true; });
    data.set('csrf', cfg.csrf);
    for (const name in values) data.set(name, values[name]);
    let r = null, status = 0;
    try {
      const a = await fetch(cfg.url + '/' + id + '/' + action, {method: 'POST', body: data});
      status = a.status;
      r = await a.json();
    } catch (e) { /* no connection, or an error page */ }
    working = false; free(); all.forEach(b => { b.disabled = false; });
    if (r) { take(r); error(r.error); }
    else error(status === 400 ? 'This page was open too long. Reload it and try again.' : 'The hub can’t be reached. Try again in a moment.');
    show();
    if (r && !r.error && action === 'stop') { picked = id; show(); box.scrollIntoView({block: 'nearest'}); last.focus({preventScroll: true}); }
  }
  // The card for both sides has a button for this too.
  window.stopPrinting = (id, button) => act(id, 'stop', button, 'Stopping…');
  stop.onclick = () => act(picked, 'stop', stop, 'Stopping…');
  go.onclick = () => { const n = good(current()); if (n !== null) act(picked, 'rest', go, 'Sending…', {good: n}); };
  drop.onclick = () => { if (drop.textContent === 'Done' || confirm('Delete the rest? What isn’t printed yet is deleted from the hub.')) act(picked, 'drop', drop, 'Deleting…'); };
  last.oninput = copy.onchange = left;
  last.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); if (!go.disabled) go.click(); } };
  document.addEventListener('visibilitychange', () => { if (!document.hidden) look(); });
  addEventListener('pageshow', e => { if (e.persisted) look(); });       // back from another page
  show();
})();
