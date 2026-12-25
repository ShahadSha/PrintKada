/* The Print page: file chooser, preview, choosing pages, layout, and sending the job.
 *
 * Pages are drawn here in the browser (PDF.js), so the hub has nothing to do until Print is
 * pressed. makePlan() decides where every page goes. The preview shows that plan, and the hub
 * builds the sheets from the same plan (sheets.py), so the paper matches the preview.
 * Without this script the form still prints the plain way.
 */
(function () {
  'use strict';
  const form = document.getElementById('print-form');
  if (!form || !window.DataTransfer || !window.IntersectionObserver) return;
  const $ = id => document.getElementById(id), fields = form.elements;
  const cfg = JSON.parse($('print-config').textContent);
  const input = $('file'), box = $('filebox'), area = form.querySelector('.print-fields'), button = form.querySelector('.primary-action');
  const empty = box.querySelector('.filebox-empty'), card = box.querySelector('.filebox-file'), hint = box.querySelector('.size-hint');
  const panel = $('upload'), bar = panel.querySelector('.upload-bar'), title = $('upload-title'), detail = $('upload-detail');
  const cancel = $('upload-cancel'), error = $('upload-error');
  const preview = $('preview'), grid = $('preview-pages'), note = $('preview-note'), view = $('sheet-view');
  const PICTURES = ['.jpg', '.jpeg', '.png', '.gif', '.bmp'];      // the browser shows these itself; the hub converts the rest

  let printer = null;            // what the chosen printer offers; null for one without a driver
  let ready = false;             // printer settings have arrived
  let doc = null;                // the open document: {count, size(n), draw(n, pixels)}
  let plain = false;             // the browser can't show this file: print it without a plan
  let opening = 0;               // counts opened files, to ignore answers for an earlier one
  let kept = null;               // id of the file the hub still has
  let chosen = new Set();        // page numbers to print
  let mode = 'pages';            // or 'sheets'
  let tiles = [], sides = [];
  let justPrinted = false;       // a mini book: how to fold it is still needed on the next page

  const ext = name => (/\.[^.]+$/.exec(name) || [''])[0].toLowerCase();
  const mb = b => b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB';
  const finger = window.matchMedia('(pointer: coarse)').matches;
  const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');
  function fail(text) { error.textContent = text; error.hidden = !text; if (text) error.scrollIntoView({block: 'nearest'}); }

  // ------------------------------------------------------------ layout ---
  /* pages: page numbers in order. size(n): [width, height] of a page in points.
     Returns the printed sides: {w, h, edges, turned, pages: [{n, turn, x, y, w, h, clip}]}. x and y count from the
     top left corner of the sheet the way it is read; turned: the sheet lies sideways in the printer. */
  function makePlan(pages, size, set) {
    const face = turned => {
      const [l, t, r, b] = set.edges;
      return turned ? {w: set.h, h: set.w, edges: [b, l, t, r], turned, pages: []} : {w: set.w, h: set.h, edges: [l, t, r, b], turned, pages: []};
    };
    const inside = f => ({x: f.edges[0], y: f.edges[1], w: f.w - f.edges[0] - f.edges[2], h: f.h - f.edges[1] - f.edges[3]});
    const wide = set.w > set.h, sides = [];

    function place(f, n, cell, scale, mayTurn) {
      let [w, h] = size(n), turn = 0, clip = cell;
      if (mayTurn && w !== h && (w > h) !== (cell.w > cell.h)) { turn = 3; [w, h] = [h, w]; }
      const fit = Math.min(cell.w / w, cell.h / h);
      let s = fit;
      if (scale !== 'fit') {
        const real = doc && doc.picture ? fit : 1;                     // a picture has no size of its own: 100% fits the paper
        if (scale === 'shrink') s = Math.min(real, fit);
        else {
          clip = cell = {x: 0, y: 0, w: f.w, h: f.h};
          s = scale === 'fill' ? Math.max(f.w / w, f.h / h) : scale === 'custom' ? real * set.percent / 100 : real;
        }
      }
      f.pages.push({n, turn, w: w * s, h: h * s, x: cell.x + (cell.w - w * s) / 2, y: cell.y + (cell.h - h * s) / 2, clip});
    }

    if (set.booklet) {
      const each = (set.bundle || Math.ceil(pages.length / 4)) * 4;
      for (let i = 0; i < pages.length; i += each) {
        const part = pages.slice(i, i + each);
        while (part.length % 4) part.push(0);                          // blank pages at the end
        for (let k = 0; k < part.length / 2; k++) {
          const f = face(!wide), a = inside(f), middle = f.w / 2, side = Math.max(f.edges[0], f.edges[2]), room = middle - side - set.space;
          const pair = [part[k], part[part.length - 1 - k]];           // fronts: first page on the right
          if ((k % 2 === 0) !== set.rtl) pair.reverse();
          pair.forEach((n, right) => {
            if (n) place(f, n, {x: right ? middle + set.space : side, y: a.y, w: room, h: a.h}, 'fit', false);
          });
          sides.push(f);
        }
      }
    } else if (set.mini) {
      /* One side of one sheet, folded into a book of 8. The upper row stands on its head:  7 6 5 4
         Every page has the same room, so the folds stay in the middle of the gaps.         8 1 2 3 */
      const where = [5, 6, 7, 3, 2, 1, 0, 4];                          // place of page 1, 2, …, counted from the upper left
      for (let i = 0; i < pages.length; i += 8) {
        const f = face(!wide), [l, t, r, b] = f.edges, cw = f.w / 4, ch = f.h / 2, gx = Math.max(l, r), gy = Math.max(t, b);
        pages.slice(i, i + 8).forEach((n, k) => {
          const row = where[k] >> 2, col = set.rtl ? 3 - where[k] % 4 : where[k] % 4;
          place(f, n, {x: col * cw + gx, y: row * ch + gy, w: cw - 2 * gx, h: ch - 2 * gy}, 'fit', false);
          if (!row) f.pages[f.pages.length - 1].turn = 2;
        });
        sides.push(f);
      }
    } else if (set.each === 1) {
      pages.forEach(n => {
        const [w, h] = size(n);
        const lying = set.orient === 'auto' ? (w === h ? wide : w > h) : set.orient === 'landscape';
        const f = face(lying !== wide);
        place(f, n, inside(f), set.scale, false);
        sides.push(f);
      });
    } else {
      const [w, h] = pages.length ? size(pages[0]) : [1, 1];
      let best = null;
      for (const turned of [false, true]) {
        const f = face(turned), a = inside(f);
        if (set.orient !== 'auto' && (f.w > f.h) !== (set.orient === 'landscape')) continue;
        for (let cols = 1; cols <= set.each; cols++) {
          if (set.each % cols) continue;
          const rows = set.each / cols, s = Math.min(a.w / cols / w, a.h / rows / h);
          if (!best || s > best.s * 1.001) best = {s, turned, cols, rows};
        }
      }
      for (let i = 0; i < pages.length; i += set.each) {
        const f = face(best.turned), a = inside(f), cw = a.w / best.cols, ch = a.h / best.rows, gap = 4;
        pages.slice(i, i + set.each).forEach((n, k) => {
          let col = set.down ? Math.floor(k / best.rows) : k % best.cols;
          const row = set.down ? k % best.rows : Math.floor(k / best.cols);
          if (set.rtl) col = best.cols - 1 - col;
          place(f, n, {x: a.x + col * cw + gap, y: a.y + row * ch + gap, w: cw - 2 * gap, h: ch - 2 * gap}, 'fit', set.orient === 'auto');
        });
        sides.push(f);
      }
    }
    if (set.both && sides.length % 2 && (set.byHand || set.copies > 1)) sides.push(face(sides[sides.length - 1].turned));
    if (!set.reverse) return sides;
    const sheets = [];
    for (let i = 0; i < sides.length; i += set.both ? 2 : 1) sheets.unshift(sides.slice(i, i + (set.both ? 2 : 1)));
    return [].concat(...sheets);
  }

  function settings() {
    const paper = printer.papers.find(p => p.id === fields.paper.value) || printer.papers[0];
    const booklet = fields.layout.value === 'booklet', mini = fields.layout.value === 'mini';
    const both = booklet || (!mini && fields.sides.value !== 'one-sided');
    return {
      paper, w: paper.w, h: paper.h, edges: printer.borderless && fields.borderless.checked ? [0, 0, 0, 0] : paper.edges,
      booklet, mini, each: booklet ? 2 : mini ? 8 : +fields.layout.value, bundle: +fields.bundle.value, space: +fields.space.value * 72 / 25.4, both,
      edge: booklet || fields.sides.value === 'two-sided-short-edge' ? 'short' : 'long', byHand: both && !printer.duplex,
      scale: fields.scale.value, percent: Math.max(10, Math.min(400, +fields.percent.value || 100)), orient: fields.orient.value,
      down: fields.order.value === 'down', rtl: fields.rtl.checked, lines: fields.lines.checked, reverse: fields.reverse.checked,
      copies: Math.max(1, Math.min(99, parseInt(fields.copies.value, 10) || 1)),
    };
  }
  const list = () => [...chosen].sort((a, b) => a - b);

  // --------------------------------------------------------- documents ---
  let pdfjs = null;
  async function openPdf(source) {
    if (!pdfjs) {
      pdfjs = await import(cfg.pdfjs + 'build/pdf.min.mjs');
      pdfjs.GlobalWorkerOptions.workerSrc = cfg.pdfjs + 'build/pdf.worker.min.mjs';
    }
    const options = {cMapUrl: cfg.pdfjs + 'cmaps/', cMapPacked: true, standardFontDataUrl: cfg.pdfjs + 'standard_fonts/',
                     wasmUrl: cfg.pdfjs + 'wasm/', iccUrl: cfg.pdfjs + 'iccs/', isEvalSupported: false};
    if (source instanceof File) {                    // read only the parts that are needed: large files on phones
      const range = new pdfjs.PDFDataRangeTransport(source.size, null);
      range.requestDataRange = (from, to) => source.slice(from, to).arrayBuffer().then(b => range.onDataRange(from, new Uint8Array(b)));
      Object.assign(options, {range, disableAutoFetch: true, disableStream: true});
    } else options.url = source;
    const loading = pdfjs.getDocument(options), pdf = await loading.promise, sizes = [null];
    const all = await pdf.getPermissions(), allowed = all && new Set(all);                      // null: everything is allowed
    if (allowed && !allowed.has(pdfjs.PermissionFlag.PRINT) && !allowed.has(pdfjs.PermissionFlag.PRINT_HIGH_QUALITY)) {
      loading.destroy();
      throw Object.assign(new Error(), {told: 'The maker of this PDF switched off printing.'});
    }
    for (let n = 1; n <= pdf.numPages; n += 50) {
      const some = [];
      for (let k = n; k < n + 50 && k <= pdf.numPages; k++) some.push(pdf.getPage(k));
      for (const page of await Promise.all(some)) { const v = page.getViewport({scale: 1}); sizes.push([v.width, v.height]); }
    }
    return {
      count: pdf.numPages, size: n => sizes[n], close: () => loading.destroy(),
      async draw(n, pixels) {
        const page = await pdf.getPage(n), viewport = page.getViewport({scale: pixels / Math.max(...sizes[n])});
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(viewport.width)); canvas.height = Math.max(1, Math.round(viewport.height));
        await page.render({canvas, viewport, intent: 'print', background: '#fff'}).promise;
        page.cleanup();
        return canvas;
      },
    };
  }
  async function openPicture(file) {
    const url = URL.createObjectURL(file), img = new Image();
    img.src = url;
    try { await img.decode(); } catch (e) { URL.revokeObjectURL(url); throw e; }
    const w = img.naturalWidth, h = img.naturalHeight;
    return {
      count: 1, picture: true, size: () => [w, h], close: () => URL.revokeObjectURL(url),
      async draw(n, pixels) {
        const s = Math.min(1, pixels / Math.max(w, h)), canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(w * s)); canvas.height = Math.max(1, Math.round(h * s));
        const c = canvas.getContext('2d');
        c.fillStyle = '#fff'; c.fillRect(0, 0, canvas.width, canvas.height);
        c.imageSmoothingQuality = 'high'; c.drawImage(img, 0, 0, canvas.width, canvas.height);
        return canvas;
      },
    };
  }

  // Drawn pages, oldest first. Changing the layout only moves them around.
  const drawn = new Map();
  let pixelsUsed = 0, queue = Promise.resolve();
  function getDrawn(n, pixels) {
    const key = n + ':' + pixels, c = drawn.get(key);
    if (c) { drawn.delete(key); drawn.set(key, c); }
    return c;
  }
  function draw(n, pixels, wanted) {                 // one after the other; pages scrolled away in the meantime are skipped
    const from = doc;
    return queue = queue.then(async () => {
      if (doc !== from || getDrawn(n, pixels) || !wanted()) return;
      const c = await from.draw(n, pixels);
      if (doc !== from) return;
      drawn.set(n + ':' + pixels, c); pixelsUsed += c.width * c.height;
      for (const [key, old] of drawn) {
        if (pixelsUsed < 4e7 || old === c) break;
        drawn.delete(key); pixelsUsed -= old.width * old.height;
      }
    }).catch(e => { console.warn('Page ' + n + ' could not be drawn', e); });
  }

  // ----------------------------------------------------------- preview ---
  function sketch(canvas, side, pixels, lines) {     // put drawn pages on a sheet; true when none is missing
    const s = pixels / Math.max(side.w, side.h), c = canvas.getContext('2d');
    canvas.width = Math.round(side.w * s); canvas.height = Math.round(side.h * s);
    c.fillStyle = '#fff'; c.fillRect(0, 0, canvas.width, canvas.height);
    let complete = true;
    for (const p of side.pages) {
      const page = getDrawn(p.n, pixels), sideways = p.turn % 2;
      c.save();
      c.scale(s, s);
      c.beginPath(); c.rect(p.clip.x, p.clip.y, p.clip.w, p.clip.h); c.clip();
      c.translate(p.x + p.w / 2, p.y + p.h / 2); c.rotate(p.turn * Math.PI / 2);
      const w = sideways ? p.h : p.w, h = sideways ? p.w : p.h;
      if (page) c.drawImage(page, -w / 2, -h / 2, w, h);
      else { complete = false; c.fillStyle = '#eee'; c.fillRect(-w / 2, -h / 2, w, h); }
      c.restore();
      if (lines) { c.strokeStyle = '#999'; c.lineWidth = Math.max(1, s / 2); c.strokeRect(p.x * s, p.y * s, p.w * s, p.h * s); }
    }
    const [l, t, r, b] = side.edges.map(e => e * s), w = canvas.width, h = canvas.height;     // the printer can't reach the edges
    c.fillStyle = '#fff';
    c.fillRect(0, 0, l, h); c.fillRect(0, 0, w, t); c.fillRect(w - r, 0, r, h); c.fillRect(0, h - b, w, b);
    return complete;
  }
  async function paint(tile) {
    const turn = ++tile.turn, current = () => tile.turn === turn && tile.el.isConnected;
    tile.stale = false;
    if (sketch(tile.canvas, tile.side, tile.pixels, tile.lines)) return;
    for (const p of tile.side.pages) {
      if (!getDrawn(p.n, tile.pixels)) await draw(p.n, tile.pixels, () => current() && tile.visible);
      if (!current()) return;
      if (!tile.visible) { tile.stale = true; return; }                // painted when it's scrolled back into view
      sketch(tile.canvas, tile.side, tile.pixels, tile.lines);
    }
  }
  const seen = new IntersectionObserver(all => all.forEach(one => {
    const tile = one.target.tile;
    tile.visible = one.isIntersecting;
    if (tile.visible && tile.stale) paint(tile);
  }), {rootMargin: '150px'});

  function newTile(i) {
    const el = document.createElement('div');
    el.className = 'sheet';
    el.innerHTML = '<label><input type="checkbox"><canvas></canvas></label><div class="sheet-foot"><span></span>' +
      '<button type="button" class="sheet-zoom" title="Enlarge"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" ' +
      'stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21M10.5 7.5v6M7.5 10.5h6"/></svg></button></div>';
    const tile = {el, canvas: el.querySelector('canvas'), check: el.querySelector('input'), name: el.querySelector('span'), turn: 0, stale: true};
    el.tile = tile;
    el.querySelector('.sheet-zoom').addEventListener('click', () => zoom(i));
    el.querySelector('label').addEventListener('click', e => {
      shift = e.shiftKey;
      if (e.target === tile.check) return;           // its change event follows
      e.preventDefault();                            // Firefox ignores Shift+click on a label, so don't leave it to the browser
      if (tile.check.hidden) { zoom(i); return; }
      tile.check.checked = !tile.check.checked; tile.check.focus({preventScroll: true});
      pick(i + 1, tile.check.checked);
    });
    tile.check.addEventListener('change', () => pick(i + 1, tile.check.checked));
    seen.observe(el);
    return tile;
  }

  let shift = false, lastPick = 0;
  function pick(n, on) {
    const from = shift && lastPick ? lastPick : n;                      // Shift: everything since the last click
    for (let k = Math.min(from, n); k <= Math.max(from, n); k++) if (on) chosen.add(k); else chosen.delete(k);
    lastPick = n; shift = false;
    writePages(); update();
  }
  function writePages() {
    const parts = [];
    let all = list();
    if (all.length === doc.count) all = [];
    for (let i = 0; i < all.length; i++) {
      const first = all[i];
      while (all[i + 1] === all[i] + 1) i++;
      parts.push(first === all[i] ? first : first + '-' + all[i]);
    }
    fields.pages.value = parts.join(',');
    fields.pages.setCustomValidity('');
  }
  function readPages() {                             // typed in the Pages field; false when it isn't a page range
    const text = fields.pages.value.replace(/\s/g, ''), found = new Set();
    if (!text) for (let n = 1; n <= doc.count; n++) found.add(n);
    else if (!/^\d+(-\d+)?(,\d+(-\d+)?)*,?$/.test(text)) return false;
    else for (const part of text.split(',')) {
      const [a, b] = part.split('-').map(Number);
      for (let n = Math.max(1, a); n <= Math.min(doc.count, b || a); n++) found.add(n);
    }
    chosen = found;
    return true;
  }

  /* Show everything again after a change. */
  function update() {
    if (!doc) { button.disabled = !input.files.length ? false : !plain; return; }
    if (!ready) return;
    const set = printer && settings(), pages = list(), several = set && (set.each > 1 || set.both);
    sides = set && pages.length ? makePlan(pages, doc.size, set) : [];
    $('preview-view').hidden = !several;
    if (!several) mode = 'pages';
    const count = mode === 'pages' ? doc.count : sides.length;
    const tall = count === 1 ? Math.max(300, Math.min(520, innerHeight - 370)) : count <= 4 ? 270 : 190, pixels = Math.round(tall * Math.min(2, window.devicePixelRatio || 1));
    grid.style.setProperty('--tile', tall * 0.74 + 'px');
    grid.classList.toggle('gray', !!printer && (fields.color.value === 'monochrome' || !printer.color || (!fields.color.value && printer.gray)));
    view.classList.toggle('gray', grid.classList.contains('gray'));
    grid.classList.toggle('many', count > 1);
    while (tiles.length > count) { const t = tiles.pop(); seen.unobserve(t.el); t.el.remove(); }
    while (tiles.length < count) { const t = newTile(tiles.length); tiles.push(t); grid.append(t.el); }
    tiles.forEach((tile, i) => {
      if (mode === 'pages') {
        const [w, h] = doc.size(i + 1);
        tile.side = set && !set.booklet && set.each === 1 ? makePlan([i + 1], doc.size, {...set, both: false})[0]
          : {w, h, edges: [0, 0, 0, 0], pages: [{n: i + 1, turn: 0, x: 0, y: 0, w, h, clip: {x: 0, y: 0, w, h}}]};
        tile.check.checked = chosen.has(i + 1);
        tile.name.textContent = 'Page ' + (i + 1);
      } else {
        tile.side = sides[i];
        tile.name.textContent = 'Sheet ' + (set.both ? Math.floor(i / 2) + 1 + (i % 2 ? ' back' : ' front') : i + 1);
      }
      tile.lines = !!set && set.lines && (mode === 'sheets' || set.each === 1);
      tile.pixels = pixels;
      tile.el.classList.toggle('off', mode === 'pages' && !tile.check.checked);
      tile.check.hidden = tile.check.disabled = mode !== 'pages' || doc.count === 1 || !printer;
      tile.el.classList.toggle('look', tile.check.hidden);
      tile.check.setAttribute('aria-label', 'Print page ' + (i + 1));
      tile.canvas.style.aspectRatio = tile.side.w + ' / ' + tile.side.h;
      tile.canvas.style.width = tall * Math.min(1, tile.side.w / tile.side.h) + 'px';
      tile.stale = true;
      if (tile.visible) paint(tile);
    });
    summary(set, pages);
  }

  function summary(set, pages) {
    const names = {pages: 'Pages', sheets: 'Sheets'};
    for (const b of $('preview-view').children) { b.classList.toggle('on', b.dataset.view === mode); b.setAttribute('aria-pressed', b.dataset.view === mode); }
    $('preview-pick').hidden = mode !== 'pages' || doc.count === 1 || !printer;
    const some = pages.length === doc.count ? plural(doc.count, 'page') : pages.length + ' of ' + plural(doc.count, 'page');
    let text = some, about = '';
    if (set) {
      const sheets = Math.ceil(sides.length / (set.both ? 2 : 1)) * set.copies;
      text += ' on ' + plural(sheets, 'sheet') + ' of ' + set.paper.name + (set.copies > 1 ? ' (' + set.copies + ' copies)' : '');
      if (!pages.length) about = fields.pages.validationMessage || 'No page is chosen. ' + (finger ? 'Tap' : 'Click') + ' the pages you want to print.';
      else if (fields.pages.validationMessage) about = fields.pages.validationMessage;
      else if (set.byHand && sides.length > 1) about = 'This printer prints one side at a time. The hub prints the fronts, then tells you how to put the paper back for the backs.';
      if (pages.length && set.booklet && !set.bundle && sides.length > 24)
        about += (about ? ' ' : '') + sides.length / 2 + ' sheets folded together get thick. Bundles of 4 fold better.';
      if (set.mini && sides.length > 1) about = 'A mini book holds 8 pages, so this makes ' + sides.length + ' of them, one per sheet.';
    } else about = 'This printer has no driver on the hub, so it gets the file unchanged: page choice and layout don’t apply.';
    $('preview-title').textContent = text;
    note.textContent = about; note.hidden = !about;
    button.disabled = !!set && (!pages.length || !!fields.pages.validationMessage);
    document.getElementById('preview-view').setAttribute('aria-label', names[mode]);
  }

  let at = 0;
  function zoom(i) {
    at = Math.max(0, Math.min(tiles.length - 1, i));
    const tile = tiles[at], canvas = view.querySelector('canvas'), number = at;
    view.querySelector('strong').textContent = tile.name.textContent + (tiles.length > 1 ? ' (' + (at + 1) + ' of ' + tiles.length + ')' : '');
    $('sheet-prev').disabled = at === 0;
    $('sheet-next').disabled = at === tiles.length - 1;
    if (!view.open) view.showModal();
    const pixels = Math.round(Math.min(1800, Math.max(innerHeight, innerWidth * 0.8) * Math.min(2, window.devicePixelRatio || 1)));
    canvas.style.aspectRatio = tile.side.w + ' / ' + tile.side.h;
    canvas.style.width = 'min(100%, calc((96vh - 90px) * ' + tile.side.w / tile.side.h + '))';
    const show = () => { if (view.open && at === number) return sketch(canvas, tile.side, pixels, tile.lines); };
    if (show()) return;
    tile.side.pages.forEach(p => draw(p.n, pixels, () => view.open && at === number).then(show));
  }
  $('sheet-prev').addEventListener('click', () => zoom(at - 1));
  $('sheet-next').addEventListener('click', () => zoom(at + 1));
  $('sheet-close').addEventListener('click', () => view.close());
  view.addEventListener('click', e => { if (e.target === view) view.close(); });
  let swipe = null;                                  // swipe to the next page, unless it's pinched larger
  view.addEventListener('touchstart', e => {
    const zoomed = window.visualViewport && window.visualViewport.scale > 1.05;
    swipe = e.touches.length === 1 && !zoomed ? [e.touches[0].clientX, e.touches[0].clientY] : null;
  }, {passive: true});
  view.addEventListener('touchend', e => {
    if (!swipe || !e.changedTouches.length) return;
    const x = e.changedTouches[0].clientX - swipe[0], y = e.changedTouches[0].clientY - swipe[1];
    swipe = null;
    if (Math.abs(x) > 50 && Math.abs(x) > 2 * Math.abs(y)) zoom(at + (x < 0 ? 1 : -1));
  }, {passive: true});
  view.addEventListener('keydown', e => { if (e.key === 'ArrowLeft') zoom(at - 1); else if (e.key === 'ArrowRight') zoom(at + 1); });

  // ------------------------------------------------- printer and settings ---
  function fill(select, choices, value) {
    const old = select.value;
    select.textContent = '';
    choices.forEach(c => (c.group || select).append(new Option(c.name, c.id)));
    select.value = choices.some(c => c.id === old) ? old : value;
  }
  async function loadPrinter(first) {
    const name = fields.printer.value;
    ready = false; button.disabled = true;
    let answer = null;
    try { answer = await (await fetch(cfg.settings + encodeURIComponent(name))).json(); } catch (e) { console.warn(e); }
    if (name !== fields.printer.value) return;                          // changed again meanwhile
    printer = answer && answer.settings; ready = true;
    form.querySelectorAll('[data-js]').forEach(el => { el.hidden = !printer; if (el.tagName === 'OPTION') el.disabled = !printer; });
    form.querySelectorAll('[data-layout]').forEach(el => { el.hidden = !printer; });
    if (printer) {
      const old = fields.paper.value, common = printer.papers.filter(p => p.common || p.id === printer.paper), others = printer.papers.filter(p => !common.includes(p));
      fill(fields.paper, common, printer.paper);
      if (others.length) {
        const group = document.createElement('optgroup');
        group.label = 'Other sizes';
        others.forEach(p => group.append(new Option(p.name, p.id)));
        fields.paper.append(group);
        if (others.some(p => p.id === old)) fields.paper.value = old;
      }
      for (const name of ['type', 'tray', 'quality']) {
        const offer = printer[name], row = fields[name].closest('div');
        row.hidden = !offer;
        if (offer) fill(fields[name], offer.choices.map(c => ({...c, name: c.name + (c.id === offer.default ? ' (default)' : '')})), offer.default);
        fields[name].disabled = !offer;
      }
      fields.borderless.closest('label').hidden = !printer.borderless;
      const names = {'one-sided': 'One side', 'two-sided-long-edge': 'Both sides, flip on long edge', 'two-sided-short-edge': 'Both sides, flip on short edge'};
      for (const o of fields.sides.options) o.textContent = names[o.value] + (printer.duplex || o.value === 'one-sided' ? '' : ' (by hand)');
      for (const o of fields.color.options) if (o.value === 'color') o.disabled = !printer.color;
      if (!printer.color && fields.color.value === 'color') fields.color.value = '';
    }
    controls();
    if (first && !doc) button.disabled = false; else update();
  }
  function controls() {                              // only show what makes sense together
    const layout = fields.layout.value, one = layout === '1', folded = layout === 'booklet' || layout === 'mini';
    const show = (name, on) => { fields[name].closest('[data-row]').hidden = !on; };
    show('percent', one && fields.scale.value === 'custom');
    show('scale', one); show('orient', !folded); show('sides', !folded);
    show('order', !one && !folded); show('bundle', layout === 'booklet'); show('space', layout === 'booklet'); show('rtl', !one); show('lines', layout !== 'booklet');
    fields.copies_order.closest('[data-row]').hidden = !(+fields.copies.value > 1);
    $('fold-help').hidden = layout !== 'mini' && !justPrinted;
  }
  fields.printer.addEventListener('change', () => loadPrinter(false));
  form.addEventListener('change', e => {
    const name = e.target.name;
    if (!name || name === 'printer' || name === 'file' || name === 'pages') return;
    // Show the sheets as soon as the layout is about sheets.
    if (name === 'layout' || name === 'sides') mode = fields.layout.value !== '1' || fields.sides.value !== 'one-sided' ? 'sheets' : 'pages';
    controls(); update();
  });
  for (const name of ['copies', 'percent']) fields[name].addEventListener('input', () => { controls(); update(); });
  fields.pages.addEventListener('input', () => {
    if (!doc) return;
    const ok = readPages();
    fields.pages.setCustomValidity(ok ? (chosen.size ? '' : 'The document has ' + plural(doc.count, 'page') + '.') : 'Pages should look like 1-3,5,8-10.');
    update();
  });
  $('preview-pick').addEventListener('click', e => {
    const what = e.target.dataset.pick;
    if (!what) return;
    chosen = new Set();
    for (let n = 1; n <= doc.count; n++) if (what === 'all' || (what === 'odd' && n % 2) || (what === 'even' && n % 2 === 0)) chosen.add(n);
    lastPick = 0; writePages(); update();
  });
  $('preview-view').addEventListener('click', e => { if (e.target.dataset.view) { mode = e.target.dataset.view; grid.scrollTop = 0; update(); } });

  // ---------------------------------------------------------- the file ---
  function forget() {                                // the hub can delete the file now
    if (!kept) return;
    const data = new FormData();
    data.append('csrf', fields.csrf.value); data.append('upload', kept);
    kept = null;
    fetch(cfg.discard, {method: 'POST', body: data, keepalive: true}).catch(() => {});
  }
  function close() {
    if (doc) doc.close();
    doc = null; plain = false; opening++; lastPick = 0; mode = fields.layout.value !== '1' || fields.sides.value !== 'one-sided' ? 'sheets' : 'pages';
    drawn.clear(); pixelsUsed = 0; tiles.forEach(t => { seen.unobserve(t.el); t.el.remove(); }); tiles = [];
    chosen = new Set();
    if (view.open) view.close();
    preview.hidden = true; $('turn').hidden = true;
  }
  async function opened(promise, mine) {
    preview.hidden = false; grid.classList.add('busy');
    $('preview-title').textContent = 'Reading the pages…'; note.hidden = true; $('preview-view').hidden = $('preview-pick').hidden = true;
    let found = null;
    try {
      found = await promise;
      if (mine !== opening) { found.close(); return; }
      doc = found;
      if (!readPages() || !chosen.size) { fields.pages.value = ''; readPages(); }
      fields.pages.setCustomValidity('');
    } catch (e) {
      if (mine !== opening) return;
      console.warn('No preview', e);
      preview.hidden = true;
      if (e.told || e.name === 'PasswordException') {
        button.disabled = true;
        return fail(e.told || 'This PDF is locked with a password, so the hub can’t print it. Save a copy without the password first.');
      }
      plain = true;                                  // print it anyway, with what the print system can do itself
      if (!+fields.layout.value) { fields.layout.value = '1'; controls(); }
      fail('This file can’t be shown here. You can still print it.');
    } finally { grid.classList.remove('busy'); }
    update();
    if (doc) preview.scrollIntoView({block: 'nearest'});
  }
  function openFile() {
    const f = input.files[0], mine = opening;
    button.disabled = true;
    if (ext(f.name) === '.pdf') opened(openPdf(f), mine);
    else if (PICTURES.includes(ext(f.name))) opened(openPicture(f), mine);
    else send(cfg.open, {work: 'Converting for the preview…', cancel: () => { input.value = ''; input.dispatchEvent(new Event('change')); }},
      {}, (r, stop) => { stop(''); opened(openPdf(r.pdf), mine); });
  }
  input.addEventListener('change', () => {
    const f = input.files[0], bad = f && !cfg.accepted.includes(ext(f.name));
    fail(''); forget(); close();
    button.disabled = false;
    empty.hidden = !!f; card.hidden = !f;
    box.classList.toggle('has', !!f);
    if (f) {
      card.querySelector('strong').textContent = card.querySelector('strong').title = f.name;
      card.querySelector('.filebox-type').textContent = (ext(f.name).slice(1) || '?').slice(0, 4).toUpperCase();
    }
    if (bad) {
      input.setCustomValidity('This type of file can’t be printed');
      hint.className = 'size-hint small too-big';
      hint.textContent = 'This type of file can’t be printed. Choose another, or save it as PDF first.';
    }
    const wrong = !!f && !input.validity.valid;
    box.classList.toggle('bad', wrong);
    if (wrong) button.disabled = true; else if (f) openFile();
  });
  $('file-remove').addEventListener('click', () => { input.value = ''; input.dispatchEvent(new Event('change')); input.focus(); });

  // Drop anywhere on the page: missing the box would otherwise open the file in the browser.
  let depth = 0;
  const files = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  const busy = () => !panel.hidden || !$('turn').hidden;
  window.addEventListener('dragenter', e => { if (files(e)) { depth++; box.classList.toggle('over', !busy()); } });
  window.addEventListener('dragleave', e => { if (files(e) && --depth <= 0) { depth = 0; box.classList.remove('over'); } });
  window.addEventListener('dragover', e => { if (files(e)) e.preventDefault(); });
  window.addEventListener('drop', e => {
    if (!files(e)) return;
    e.preventDefault(); depth = 0; box.classList.remove('over');
    if (busy() || !e.dataTransfer.files.length) return;
    const one = new DataTransfer();
    one.items.add(e.dataTransfer.files[0]);
    input.files = one.files; input.dispatchEvent(new Event('change'));
    if (e.dataTransfer.files.length > 1) fail('One file at a time: only “' + input.files[0].name + '” was added.');
  });

  // ----------------------------------------------------------- sending ---
  /* Sends the form with extra values and shows the progress. A file the hub still has isn't sent again. */
  function send(url, words, extra, done) {
    const f = input.files[0], xhr = new XMLHttpRequest(), started = Date.now(), data = new FormData(form), again = !!kept;
    if (kept) { data.delete('file'); data.append('upload', kept); }
    for (const name in extra) data.set(name, extra[name]);
    fail('');
    function progress(sent) {
      const p = Math.min(100, Math.floor(sent / f.size * 100)) || 0, secs = (Date.now() - started) / 1000;
      const left = sent > 0 && secs > 2 ? Math.round((f.size - sent) / (sent / secs)) : 0;
      bar.firstElementChild.style.width = p + '%';
      bar.setAttribute('aria-valuenow', p);
      detail.textContent = p + '% · ' + mb(Math.min(sent, f.size)) + ' of ' + mb(f.size) +
        (left > 2 ? ' · about ' + (left < 90 ? left + ' s' : Math.round(left / 60) + ' min') + ' left' : '');
    }
    function working() {
      panel.classList.add('working'); bar.removeAttribute('aria-valuenow'); bar.firstElementChild.style.width = '';
      title.textContent = words.work; detail.textContent = again ? '' : 'Uploaded ' + mb(f.size) + '.';
      cancel.hidden = !words.cancel;                 // everything has arrived, so printing can't be canceled from here any more
    }
    function stop(text) {
      panel.hidden = true; panel.classList.remove('working'); area.inert = false;
      fail(text);
    }
    area.inert = true; panel.hidden = false; panel.classList.remove('working'); cancel.hidden = false;
    if (again) working();
    else {
      title.textContent = 'Uploading ' + f.name;
      progress(0);
      xhr.upload.onprogress = e => { if (e.lengthComputable) progress(e.loaded / e.total * f.size); };
      xhr.upload.onload = working;
    }
    panel.scrollIntoView({block: 'nearest'});
    xhr.onload = () => {
      let r = null;
      try { r = JSON.parse(xhr.responseText); } catch (e) { /* an error page */ }
      if (r && r.expired) { kept = null; send(url, words, extra, done); return; }                 // kept too long ago: upload it again
      if (r && r.upload !== undefined) kept = r.upload || null;
      if (r && r.ok) { done(r, stop); return; }
      if (words.failed) words.failed();
      stop(r && r.error ? r.error : xhr.status === 400 ? 'This page was open too long. Reload it and try again.'
                                  : 'Something went wrong on the hub (error ' + xhr.status + '). Try again.');
      if (words.cancel) { plain = true; update(); }
    };
    xhr.onerror = () => { stop('The upload was interrupted. Check your connection, then try again or choose the file again.');
                          if (words.failed) words.failed(); if (words.cancel) { plain = true; update(); } };
    xhr.onabort = () => { stop(''); if (words.cancel) words.cancel(); };
    cancel.onclick = () => xhr.abort();
    xhr.open('POST', url);
    xhr.setRequestHeader('X-Upload', '1');
    xhr.send(data);
  }

  const round = x => Math.round(x * 1000) / 1000;
  function planText(part, set, over) {
    return JSON.stringify({lines: set.lines, sides: part.map(s => ({turned: s.turned, over: !!over, pages: s.pages.map(p =>
      [p.n, p.turn, round(p.x), round(p.y), round(p.w), round(p.h), round(p.clip.x), round(p.clip.y), round(p.clip.w), round(p.clip.h)])}))});
  }
  function sent(r) {
    kept = null; title.textContent = 'Sent'; turning = false;
    try { if (fields.layout.value === 'mini') sessionStorage.setItem('print-mini', '1'); } catch (e) { /* storage switched off */ }
    location.replace(r.next);
  }

  form.addEventListener('submit', e => {
    if (!input.files.length) return;
    e.preventDefault();
    if (button.disabled || busy()) return;
    if (!doc || !printer) { send(form.action, {work: 'Sending to the printer…'}, {}, sent); return; }
    const set = settings(), words = {work: 'Preparing the pages and sending them to the printer…'};
    if (set.byHand && sides.length > 1) {
      const fronts = sides.filter((s, i) => i % 2 === 0), backs = sides.filter((s, i) => i % 2);
      send(form.action, words, {plan: planText(fronts, set), sides: 'one-sided', keep: '1'}, (r, stop) => { stop(''); turnOver(backs, set); });
    } else send(form.action, words, {plan: planText(sides, set), sides: set.both ? 'two-sided-' + set.edge + '-edge' : 'one-sided'}, sent);
  });

  // Both sides on a printer that can't turn the paper: the fronts are printed, now the backs.
  let turning = false;
  function turnOver(backs, set) {
    const box = $('turn'), order = $('turn-order'), over = $('turn-over'), key = 'print-backs:' + fields.printer.value;
    let saved = '';
    try { saved = localStorage.getItem(key) || ''; } catch (e) { /* storage switched off */ }
    order.checked = saved.includes('order'); over.checked = saved.includes('over');
    $('turn-count').textContent = plural(backs.length * set.copies, 'sheet');
    turning = true; area.inert = true; box.hidden = false; box.scrollIntoView({block: 'nearest'}); $('turn-go').focus({preventScroll: true});
    $('turn-go').onclick = () => {
      try { localStorage.setItem(key, (order.checked ? 'order ' : '') + (over.checked ? 'over' : '')); } catch (e) { /* storage switched off */ }
      box.hidden = true;
      const again = () => { box.hidden = false; setTimeout(() => { area.inert = true; }, 0); };
      // Turned like the page of a book, the paper is the right way up for the long edge; for the short edge the backs go upside down.
      send(form.action, {work: 'Sending the back sides to the printer…', failed: again},
        {plan: planText(order.checked ? [...backs].reverse() : backs, set, (set.edge === 'short') !== over.checked), sides: 'one-sided'}, sent);
    };
    $('turn-stop').onclick = () => { turning = false; box.hidden = true; area.inert = false; forget(); };
  }
  window.addEventListener('beforeunload', e => { if (turning) e.preventDefault(); });
  window.addEventListener('pagehide', forget);

  // ------------------------------------------------------------- start ---
  box.classList.add('on');
  if (finger) { box.querySelector('.can-drop').hidden = true; $('preview-verb').textContent = 'Tap'; }   // phones: nothing to drop
  try { justPrinted = !!sessionStorage.getItem('print-mini'); sessionStorage.removeItem('print-mini'); } catch (e) { /* storage switched off */ }
  loadPrinter(true);
  if (input.files.length) input.dispatchEvent(new Event('change'));      // kept by the browser after going back
})();
