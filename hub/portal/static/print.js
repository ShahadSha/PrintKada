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
  const empty = box.querySelector('.filebox-empty'), rows = $('file-list'), more = $('file-more');
  const panel = $('upload'), bar = panel.querySelector('.upload-bar'), title = $('upload-title'), detail = $('upload-detail');
  const cancel = $('upload-cancel'), error = $('upload-error');
  const lost = $('settings-lost'), preview = $('preview'), grid = $('preview-pages'), note = $('preview-note'), view = $('sheet-view');
  const PICTURES = ['.jpg', '.jpeg', '.png', '.gif', '.bmp'];      // the browser shows these itself; the hub converts the rest

  let printer = null;            // what the chosen printer offers; null for one without a driver
  let ready = false;             // printer settings have arrived
  let parts = [];                // the files, in order: {file, doc, kept: id if the hub has it, bad: why it can't be printed, plain: no preview}
  let doc = null;                // all of them as one document: {count, size(n), draw(n, pixels), picture(n), part(n), number(n)}
  let kept = null;               // id of the whole document, while the hub has it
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
     Returns the printed sides: {w, h, edges, turned, pages: [{n, turn, x, y, w, h, clip}], marks: lines to cut along}. x and y count from the
     top left corner of the sheet the way it is read; turned: the sheet lies sideways in the printer. */
  const MM = 72 / 25.4;
  /* Saving ink, by the same rules as _thrifty() in sheets.py: "b" draws colored text in black, "p" leaves out pictures. */
  let inkLook = '', inText = false, patched = false, keptPictures = false;
  const lookNow = () => printer ? (fields.black.checked ? 'b' : '') + (fields.bare.checked ? 'p' : '') : '';
  function dark(style) {                             // colored and not light: light text is probably on a dark background
    const c = /^#(..)(..)(..)$/.exec(style);
    if (!c) return false;
    const [r, g, b] = c.slice(1).map(x => parseInt(x, 16) / 255);
    return Math.max(r, g, b) - Math.min(r, g, b) > .08 && .299 * r + .587 * g + .114 * b < .6;
  }
  function patch() {                                 // PDF.js has no setting for the color of text, so step in while it draws letters
    if (patched) return;
    patched = true;
    const all = CanvasRenderingContext2D.prototype;
    for (const [name, style] of [['fillText', 'fillStyle'], ['fill', 'fillStyle'], ['strokeText', 'strokeStyle'], ['stroke', 'strokeStyle']]) {
      const real = all[name];
      all[name] = function (...args) {
        const was = inText && this[style];
        if (!was || !dark(was)) return real.apply(this, args);
        this[style] = '#000'; real.apply(this, args); this[style] = was;
      };
    }
  }
  function dot(args) {                               // one dot stretched into a line or a box isn't a picture
    const [a, w, h] = args || [];
    return typeof a === 'string' ? w * h === 1 : !!a && a.width * a.height === 1;
  }
  /* What to skip and what to change while a page is drawn. */
  async function drawing(page, look) {
    const ops = pdfjs.OPS, only = {};
    let skip = null;
    if (look.includes('p')) {
      const all = await page.getOperatorList({intent: 'print'}), modes = [];
      let mode = 0, words = false;
      for (let i = 0; i < all.fnArray.length && !words; i++) {
        const f = all.fnArray[i];
        if (f === ops.save) modes.push(mode); else if (f === ops.restore) mode = modes.length ? modes.pop() : mode;
        else if (f === ops.setTextRenderingMode) mode = all.argsArray[i][0];
        else if (f === ops.showText) words = (mode & 3) !== 3;
      }
      if (words) skip = new Set([ops.paintImageXObject, ops.paintInlineImageXObject, ops.paintInlineImageXObjectGroup, ops.paintImageXObjectRepeat,
        ops.paintImageMaskXObject, ops.paintImageMaskXObjectGroup, ops.paintImageMaskXObjectRepeat]);
      else keptPictures = true;                      // a scan or a photo: without its picture the page would be empty
    }
    if (look.includes('b')) patch();
    if (skip || look.includes('b')) only.operationsFilter = (i, all) => {
      const f = all.fnArray[i];
      if (skip && skip.has(f) && !dot(all.argsArray[i])) return false;
      if (look.includes('b') && f === ops.showText !== inText) { inText = !inText; if (inText) Promise.resolve().then(() => { inText = false; }); }
      return true;
    };
    return only;
  }
  function makePlan(pages, size, set) {
    const face = turned => {
      const [l, t, r, b] = set.edges;
      const f = turned ? {w: set.h, h: set.w, edges: [b, l, t, r]} : {w: set.w, h: set.h, edges: [l, t, r, b]};
      Object.assign(f, {turned, pages: [], marks: [], room: [...f.edges], open: {x: 0, y: 0, w: f.w, h: f.h}});
      if (set.holes) {                                                 // always the same edge of the paper, so on the back it's the other side
        const upright = (f.w <= f.h) === (set.edge === 'long'), back = set.both && sides.length % 2 === 1;
        const at = (upright ? 0 : 1) + ((set.rtl && set.each > 1) !== back ? 2 : 0);
        f.room[at] = Math.max(f.room[at], set.holes);
        if (upright) f.open.w -= set.holes; else f.open.h -= set.holes;
        if (at === 0) f.open.x = set.holes;
        if (at === 1) f.open.y = set.holes;
      }
      return f;
    };
    const inside = f => ({x: f.room[0], y: f.room[1], w: f.w - f.room[0] - f.room[2], h: f.h - f.room[1] - f.room[3]});
    const wide = set.w > set.h, sides = [];

    function place(f, n, cell, scale, mayTurn) {
      let [w, h] = size(n), turn = 0, clip = cell;
      if (mayTurn && w !== h && (w > h) !== (cell.w > cell.h)) { turn = 3; [w, h] = [h, w]; }
      const fit = Math.min(cell.w / w, cell.h / h);
      let s = fit;
      if (scale !== 'fit') {
        const real = doc && doc.picture(n) ? fit : 1;                     // a picture has no size of its own: 100% fits the paper
        if (scale === 'shrink') s = Math.min(real, fit);
        else {
          cell = f.open;
          clip = scale === 'fill' ? cell : {x: 0, y: 0, w: f.w, h: f.h};
          s = scale === 'fill' ? Math.max(cell.w / w, cell.h / h) : scale === 'custom' ? real * set.percent / 100 : real;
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
    } else if (set.poster) {
      // One page over several sheets. Neighbors share a strip, so they can be cut and glued.
      pages.forEach(n => {
        const [w, h] = size(n), lying = w > h, side = Math.sqrt(set.poster), strip = 10 * MM;
        const cols = set.poster === 2 ? (lying ? 2 : 1) : side, rows = set.poster === 2 ? 3 - cols : side;
        const turned = (set.poster === 2 ? !lying : lying) !== wide, a = inside(face(turned));
        const W = cols * a.w - (cols - 1) * strip, H = rows * a.h - (rows - 1) * strip, s = Math.min(W / w, H / h);
        for (let row = 0; row < rows; row++) for (let col = 0; col < cols; col++) {
          const f = face(turned), x = a.x + (W - w * s) / 2 - col * (a.w - strip), y = a.y + (H - h * s) / 2 - row * (a.h - strip);
          f.pages.push({n, turn: 0, x, y, w: w * s, h: h * s, clip: a});
          if (set.cut && col) f.marks.push([a.x + 2 * MM, a.y, a.x + 2 * MM, a.y + a.h]);
          if (set.cut && row) f.marks.push([a.x, a.y + 2 * MM, a.x + a.w, a.y + 2 * MM]);
          f.name = (pages.length > 1 ? 'Page ' + n + ', row ' : 'Row ') + (row + 1) + ', column ' + (col + 1);
          f.fine = Math.max(cols, rows);
          sides.push(f);
        }
      });
    } else if (set.photo) {
      // Exact sizes, as many as fit, cut to shape from the middle.
      const [pw, ph] = set.photo, gap = 2 * MM, fits = (room, one) => Math.max(0, Math.floor((room + gap) / (one + gap) + 1e-6));
      let best = null;
      for (const turned of [false, true]) {
        const a = inside(face(turned)), cols = fits(a.w, pw), rows = fits(a.h, ph);
        if (cols * rows > (best ? best.per : 0)) best = {turned, cols, rows, per: cols * rows};
      }
      if (!best) return sides;
      const all = [].concat(...pages.map(n => Array(set.many || best.per).fill(n)));
      for (let i = 0; i < all.length; i += best.per) {
        const f = face(best.turned), a = inside(f), w0 = best.cols * (pw + gap) - gap, h0 = best.rows * (ph + gap) - gap;
        all.slice(i, i + best.per).forEach((n, k) => {
          const x = a.x + (a.w - w0) / 2 + k % best.cols * (pw + gap), y = a.y + (a.h - h0) / 2 + Math.floor(k / best.cols) * (ph + gap);
          let [w, h] = size(n), turn = 0;
          if (w > h && !set.face) { turn = 3; [w, h] = [h, w]; }       // lay it down; faces stay upright
          const s = Math.max(pw / w, ph / h);
          f.pages.push({n, turn, w: w * s, h: h * s, x: x + (pw - w * s) / 2, y: y + (ph - h * s) / 2, clip: {x, y, w: pw, h: ph}});
          if (set.cut) f.marks.push([x, y, x + pw, y], [x, y + ph, x + pw, y + ph], [x, y, x, y + ph], [x + pw, y, x + pw, y + ph]);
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

  const number = name => { const f = fields[name]; return Math.max(+f.min, Math.min(+f.max, parseInt(f.value, 10) || +f.defaultValue)); };
  const amount = name => fields[name].value === 'custom' ? number(name + '_n') : +fields[name].value;      // from the list, or typed
  function settings() {
    const paper = printer.papers.find(p => p.id === fields.paper.value) || printer.papers[0], layout = fields.layout.value;
    const booklet = layout === 'booklet', both = booklet || (+layout > 0 && fields.sides.value !== 'one-sided'), byHand = both && !printer.duplex;
    return {
      paper, w: paper.w, h: paper.h, edges: printer.borderless && fields.borderless.checked ? [0, 0, 0, 0] : paper.edges,
      each: +layout || 0, booklet, bundle: amount('bundle'), space: +fields.space.value * MM, mini: layout === 'mini',
      poster: layout === 'poster' ? +fields.poster.value : 0, cut: fields.cut.checked,
      photo: layout === 'photos' ? fields.photo.value.split('x').map(x => x * MM) : null, many: +fields.many.value,
      face: fields.photo.selectedOptions[0].hasAttribute('data-face'), holes: +layout ? +fields.holes.value * MM : 0,
      both, edge: booklet || fields.sides.value === 'two-sided-short-edge' ? 'short' : 'long', byHand, batch: byHand ? amount('batch') : 0,
      scale: fields.scale.value, percent: number('percent'), orient: fields.orient.value,
      down: fields.order.value === 'down', rtl: fields.rtl.checked, lines: fields.lines.checked, light: +fields.light.value, black: fields.black.checked, bare: fields.bare.checked, reverse: fields.reverse.checked,
      copies: Math.max(1, Math.min(99, parseInt(fields.copies.value, 10) || 1)),
    };
  }
  /* Both sides by hand: the sheets, [front, back], in portions the tray can hold. */
  function portions(set) {
    let sheets = [];
    for (let i = 0; i < sides.length; i += 2) sheets.push([sides[i], sides[i + 1]]);
    if (!set.batch || sheets.length * set.copies <= set.batch) return {copies: set.copies, runs: [sheets]};
    const again = Array(set.copies).fill(0), runs = [];
    sheets = fields.copies_order.value === 'pages' ? [].concat(...sheets.map(s => again.map(() => s))) : [].concat(...again.map(() => sheets));
    while (sheets.length) runs.push(sheets.splice(0, set.batch));
    return {copies: 1, runs};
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
      async draw(n, pixels, look = '') {
        const page = await pdf.getPage(n), only = look ? await drawing(page, look) : {}, viewport = page.getViewport({scale: pixels / Math.max(...sizes[n])});
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(viewport.width)); canvas.height = Math.max(1, Math.round(viewport.height));
        await page.render({canvas, viewport, intent: 'print', background: '#fff', ...only}).promise;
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
      count: 1, isPicture: true, size: () => [w, h], close: () => URL.revokeObjectURL(url),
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
    const from = doc, look = inkLook;
    return queue = queue.then(async () => {
      if (doc !== from || look !== inkLook || getDrawn(n, pixels) || !wanted()) return;
      const told = keptPictures, c = await from.draw(n, pixels, look);
      if (keptPictures && !told) setTimeout(update);                   // say so under the preview
      if (doc !== from || look !== inkLook) return;
      drawn.set(n + ':' + pixels, c); pixelsUsed += c.width * c.height;
      for (const [key, old] of drawn) {
        if (pixelsUsed < 4e7 || old === c) break;
        drawn.delete(key); pixelsUsed -= old.width * old.height;
      }
    }).catch(e => { console.warn('Page ' + n + ' could not be drawn', e); });
  }

  // ----------------------------------------------------------- preview ---
  const fine = (side, pixels) => Math.min(3000, pixels * (side.fine || 1));               // a poster shows only part of its page
  function sketch(canvas, side, pixels, lines) {     // put drawn pages on a sheet; true when none is missing
    const s = pixels / Math.max(side.w, side.h), c = canvas.getContext('2d');
    canvas.width = Math.round(side.w * s); canvas.height = Math.round(side.h * s);
    c.fillStyle = '#fff'; c.fillRect(0, 0, canvas.width, canvas.height);
    let complete = true;
    const light = printer ? +fields.light.value / 100 : 0;
    for (const p of side.pages) {
      const page = getDrawn(p.n, fine(side, pixels)), sideways = p.turn % 2;
      c.save();
      c.scale(s, s);
      c.beginPath(); c.rect(p.clip.x, p.clip.y, p.clip.w, p.clip.h); c.clip();
      c.translate(p.x + p.w / 2, p.y + p.h / 2); c.rotate(p.turn * Math.PI / 2);
      const w = sideways ? p.h : p.w, h = sideways ? p.w : p.h;
      if (page) {
        c.drawImage(page, -w / 2, -h / 2, w, h);
        if (light) { c.fillStyle = 'rgba(255,255,255,' + light + ')'; c.fillRect(-w / 2, -h / 2, w, h); }
      } else { complete = false; c.fillStyle = '#eee'; c.fillRect(-w / 2, -h / 2, w, h); }
      c.restore();
      if (lines) { c.strokeStyle = '#999'; c.lineWidth = Math.max(1, s / 2); c.strokeRect(p.x * s, p.y * s, p.w * s, p.h * s); }
    }
    if (side.marks) for (const [x, y, x2, y2] of side.marks) {
      c.strokeStyle = '#737373'; c.lineWidth = Math.max(1, s / 2); c.setLineDash([4 * s, 3 * s]);
      c.beginPath(); c.moveTo(x * s, y * s); c.lineTo(x2 * s, y2 * s); c.stroke(); c.setLineDash([]);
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
      const pixels = fine(tile.side, tile.pixels);
      if (!getDrawn(p.n, pixels)) await draw(p.n, pixels, () => current() && tile.visible);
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
    if (ready) brief();
    if (!parts.length) { button.disabled = false; return; }              // the browser asks for a file then
    if (!ready) {
      button.disabled = true;
      if (doc && !lost.hidden) $('preview-title').textContent = 'The preview needs the printer’s settings';
      return;
    }
    if (!doc) { button.disabled = !!blocked(); return; }
    if (inkLook !== lookNow()) { inkLook = lookNow(); keptPictures = false; drawn.clear(); pixelsUsed = 0; }
    const set = printer && settings(), pages = list(), several = set && (set.each !== 1 || set.both);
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
        tile.side = set && set.each === 1 ? makePlan([i + 1], doc.size, {...set, both: false})[0]
          : {w, h, edges: [0, 0, 0, 0], pages: [{n: i + 1, turn: 0, x: 0, y: 0, w, h, clip: {x: 0, y: 0, w, h}}]};
        tile.check.checked = chosen.has(i + 1);
        const part = doc.part(i + 1);
        tile.name.textContent = 'Page ' + (i + 1) + (part.blank && part.blank.get(doc.number(i + 1)) ? ' (blank)' : '');
        tile.el.title = parts.length > 1 ? part.file.name : '';
      } else {
        tile.side = sides[i];
        tile.el.title = '';
        tile.name.textContent = tile.side.name || 'Sheet ' + (set.both ? Math.floor(i / 2) + 1 + (i % 2 ? ' back' : ' front') : i + 1);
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
      const sheets = Math.ceil(sides.length / (set.both ? 2 : 1)) * set.copies, say = more => { about += (about ? ' ' : '') + more; };
      text += ' on ' + plural(sheets, 'sheet') + ' of ' + set.paper.name + (set.copies > 1 ? ' (' + set.copies + ' copies)' : '');
      if (!pages.length) about = fields.pages.validationMessage || 'No page is chosen. ' + (finger ? 'Tap' : 'Click') + ' the pages you want to print.';
      else if (fields.pages.validationMessage) about = fields.pages.validationMessage;
      else if (!sides.length) {
        text = some;
        about = 'This photo size doesn’t fit on ' + set.paper.name + '. Choose larger paper' +
          (printer.borderless && !fields.borderless.checked ? ', or “No white border” under More options.' : '.');
      } else if (set.byHand && sides.length > 1) {
        const runs = portions(set).runs.length;
        about = 'This printer prints one side at a time. The hub prints the fronts, then tells you how to put the paper back for the backs.';
        if (runs > 1) say('It does that in ' + runs + ' parts, so the paper fits in the tray.');
        else if (sheets > 30 && !set.batch) say('If your tray doesn’t hold ' + sheets + ' sheets, choose “Sheets at a time”.');
      }
      if (pages.length && set.booklet && !set.bundle && sides.length > 24) say(sides.length / 2 + ' sheets folded together get thick. Bundles of 4 fold better.');
      if (pages.length && set.booklet && set.bundle > 10 && sides.length > 20) say('Bundles of more than 10 sheets are hard to fold flat on normal paper.');
      if (set.mini && sides.length > 1) about = 'A mini book holds 8 pages, so this makes ' + sides.length + ' of them, one per sheet.';
      if (set.bare && sides.length && (keptPictures || pages.some(doc.picture))) say('Pages without text, like photos and scans, keep their pictures.');
      if (set.light && sides.length && !grid.classList.contains('gray')) say('Lighter black text can use some color ink too. Black & white saves the most.');
      if (set.poster && sides.length) {
        const {w, h} = sides[0].pages[0];
        about = 'The finished poster is ' + Math.round(w / MM / 10) + ' × ' + Math.round(h / MM / 10) + ' cm.' +
          (set.cut ? ' Cut along the dashed lines, then glue each sheet over the edge of the one before it.' : '');
      }
    } else about = 'This printer has no driver on the hub, so it gets the file unchanged: page choice and layout don’t apply.' +
      (parts.length > 1 ? ' Each file is printed separately.' : '');
    if (scanning) about = scanning;
    $('preview-title').textContent = text;
    note.textContent = about; note.hidden = !about;
    button.disabled = !!blocked() || (!!set && (!sides.length || !!fields.pages.validationMessage));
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
    new Set(tile.side.pages.map(p => p.n)).forEach(n => draw(n, fine(tile.side, pixels), () => view.open && at === number).then(show));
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
  /* Settings this browser remembers for each printer: the last ones used, and presets people saved. */
  const CHOICES = ['color', 'paper', 'layout', 'bundle', 'space', 'poster', 'photo', 'many', 'sides', 'batch', 'scale', 'percent', 'orient', 'order',
                   'holes', 'type', 'quality', 'tray', 'copies_order', 'bundle_n', 'batch_n', 'light'],
    TICKS = ['borderless', 'cut', 'lines', 'reverse', 'rtl', 'skip', 'black', 'bare'];
  const NUMBERS = ['percent', 'bundle_n', 'batch_n'], preset = $('preset'), usual = {};
  for (const n of CHOICES) usual[n] = NUMBERS.includes(n) ? fields[n].defaultValue : (fields[n].options[0] || {}).value;
  for (const n of TICKS) usual[n] = fields[n].defaultChecked;
  const stored = {
    get(key, otherwise) { try { return JSON.parse(localStorage.getItem(key)) || otherwise; } catch (e) { return otherwise; } },
    set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); return true; } catch (e) { return false; } },
  };
  const own = () => stored.get('print-presets:' + fields.printer.value, {}), last = () => stored.get('print-last:' + fields.printer.value, null);
  const FAST = [/draft/i, /econom|fast|toner.?sav/i];
  function normal() {                                // what this printer's driver starts with
    const all = {...usual, paper: printer.paper};
    for (const n of ['type', 'tray', 'quality']) all[n] = printer[n] ? printer[n].default : '';
    return all;
  }
  function find(name, ...words) {                    // the driver's own name for something, best match first
    for (const word of words) {
      const c = printer[name] && printer[name].choices.find(c => word.test(c.name) || word.test(c.id));
      if (c) return c.id;
    }
    return null;
  }
  function presets(selected) {
    preset.textContent = '';
    const add = (value, name, to) => { const o = new Option(name, value); (to || preset).append(o); return o; };
    add('', 'Changed').hidden = true;
    if (last()) add('last', 'Last used');
    add('normal', 'Printer defaults');
    const quick = find('quality', ...FAST);
    if (quick || printer.color) add('draft', (quick ? 'Draft' : '') + (quick && printer.color ? ', black & white' : printer.color ? 'Black & white' : ''));
    add('ink', 'Save ink' + (printer.color ? ', black & white' : ''));
    if (printer.color && find('quality', /photo/i, /best|high/i)) add('photo', 'Photo');
    const mine = Object.keys(own());
    if (mine.length) {
      const group = document.createElement('optgroup');
      group.label = 'My presets';
      mine.sort().forEach(name => add('own:' + name, name, group));
      preset.append(group);
    }
    preset.value = selected;
    $('preset-delete').hidden = !selected.startsWith('own:');
  }
  function apply(values) {
    const start = normal();
    for (const n of CHOICES) {
      const select = fields[n], can = v => NUMBERS.includes(n) || [...select.options].some(o => o.value === v && !o.disabled);
      if (select.disabled) continue;
      select.value = values[n] !== undefined && can(values[n]) ? values[n] : start[n];
    }
    for (const n of TICKS) fields[n].checked = values[n] !== undefined ? !!values[n] : start[n];
    mode = several() ? 'sheets' : 'pages';
  }
  function applyPreset(name) {
    apply(name === 'last' ? last() || {} : name.startsWith('own:') ? own()[name.slice(4)] || {}
      : name === 'draft' ? {quality: find('quality', ...FAST) || undefined, color: printer.color ? 'monochrome' : ''}
      : name === 'ink' ? {light: '25', black: true, color: printer.color ? 'monochrome' : ''}
      : name === 'photo' ? {quality: find('quality', /photo/i, /best|high/i), type: find('type', /photo paper/i, /photo/i, /gloss/i) || undefined, color: 'color'} : {});
    presets(name);
    touched = false;
  }
  function current() {
    const all = {};
    for (const n of CHOICES) if (!fields[n].disabled) all[n] = fields[n].value;
    for (const n of TICKS) all[n] = fields[n].checked;
    return all;
  }
  let touched = false;                               // changed by hand, so another printer doesn't bring its own settings
  const several = () => fields.layout.value !== '1' || fields.sides.value !== 'one-sided';
  preset.addEventListener('change', () => { applyPreset(preset.value); controls(); blanks(true); update(); });
  $('preset-save').addEventListener('click', () => {
    const name = (prompt('Name for these settings:', preset.value.startsWith('own:') ? preset.value.slice(4) : '') || '').trim().slice(0, 40);
    if (!name) return;
    if (!stored.set('print-presets:' + fields.printer.value, {...own(), [name]: current()})) return fail('This browser doesn’t let the page save anything.');
    presets('own:' + name); touched = false;
  });
  $('preset-delete').addEventListener('click', () => {
    const all = own(), name = preset.value.slice(4);
    if (!confirm('Delete the preset “' + name + '”?')) return;
    delete all[name];
    stored.set('print-presets:' + fields.printer.value, all);
    presets(''); touched = true;
  });
  function rememberLast() {
    stored.set('print-printer', fields.printer.value);
    if (printer) stored.set('print-last:' + fields.printer.value, current());
  }

  $('settings-again').addEventListener('click', loadPrinter);
  async function loadPrinter() {
    const name = fields.printer.value;
    reachable();
    ready = false; button.disabled = true;
    lost.hidden = true;
    let answer = null;
    for (let i = 0; !answer && i < 3; i++) {
      if (i) await new Promise(next => setTimeout(next, i * 700));
      if (name !== fields.printer.value) return;                        // changed again meanwhile
      try { const r = await fetch(cfg.settings + encodeURIComponent(name)); if (r.ok) answer = await r.json(); } catch (e) { console.warn(e); }
    }
    if (name !== fields.printer.value) return;
    if (!answer) { lost.hidden = false; update(); return; }                       // without them the file would go out unchanged
    printer = answer.settings; ready = true;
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
      if (touched) presets(''); else applyPreset(last() ? 'last' : 'normal');
    }
    controls(); blanks(true); update();
  }
  /* Phones: the settings folded into one line. CSS decides from which width on that applies. */
  const setLine = $('set-line'), column = form.querySelector('.print-set');
  const SHOWN = ['color', 'paper', 'sides', 'layout', 'quality', 'light'];
  function brief() {
    const said = name => fields[name].selectedOptions[0].textContent, copies = +fields.copies.value || 1;
    const all = [fields.printer.selectedOptions[0].dataset.name, copies + (copies === 1 ? ' copy' : ' copies'),
      fields.color.value ? said('color') : !printer ? '' : printer.color && !printer.gray ? 'Color' : 'Black & white'];
    if (printer) {
      const start = normal(), changed = n => !fields[n].disabled && !fields[n].closest('[hidden]') && String(fields[n].type === 'checkbox' ? fields[n].checked : fields[n].value) !== String(start[n]);
      all.push(changed('quality') ? said('quality') : '', changed('light') ? said('light') : '', said('paper'), fields.layout.value !== '1' ? said('layout').split(',')[0] : '',
        fields.sides.closest('[hidden]') ? '' : fields.sides.value === 'one-sided' ? 'One side' : 'Both sides', fields.pages.value.trim() ? 'Pages ' + fields.pages.value.trim() : '');
      const others = [...CHOICES, ...TICKS].filter(n => !SHOWN.includes(n) && !n.endsWith('_n') && changed(n)).length;
      if (others) all.push('+ ' + others + ' more');
    }
    $('set-text').textContent = all.filter(Boolean).join(' · ');
  }
  function reachable() {                             // a printer that is off keeps the job waiting; better to know before pressing Print
    const o = fields.printer.selectedOptions[0], state = o && o.dataset.state, says = $('printer-note');
    const text = state === 'offline' || state === 'waiting' ? o.dataset.name + ' is offline. Your job will wait until it’s on.'
      : state === 'stopped' ? o.dataset.name + ' is paused. Your job will wait until an administrator resumes it.' : '';
    if (says.textContent !== text) says.textContent = text;
    says.hidden = !text;
  }
  document.addEventListener('printers', reachable);
  function fold(on) {
    column.classList.toggle('short', on);
    setLine.setAttribute('aria-expanded', !on); $('set-open').textContent = on ? 'Change' : 'Hide';
  }
  setLine.addEventListener('click', () => fold(!column.classList.contains('short')));
  form.addEventListener('invalid', e => { fold(false); const d = e.target.closest('details'); if (d) d.open = true; }, true);                      // or the browser can't show which field is wrong
  function controls() {                              // only show what makes sense together
    const layout = fields.layout.value, one = layout === '1', pages = +layout > 0, sheet = layout === 'poster' || layout === 'photos';
    const show = (name, on) => { fields[name].closest('[data-row]').hidden = !on; };
    show('percent', one && fields.scale.value === 'custom');
    show('scale', one); show('orient', pages); show('sides', pages); show('holes', pages); show('lines', pages);
    show('order', pages && !one); show('rtl', !one && !sheet);
    show('bundle', layout === 'booklet'); show('space', layout === 'booklet'); show('bundle_n', layout === 'booklet' && fields.bundle.value === 'custom');
    show('poster', layout === 'poster'); show('photo', layout === 'photos'); show('many', layout === 'photos'); show('cut', sheet);
    show('batch', !!printer && !printer.duplex && (layout === 'booklet' || (pages && fields.sides.value !== 'one-sided')));
    show('batch_n', !fields.batch.closest('[data-row]').hidden && fields.batch.value === 'custom');
    // A wrong number that isn't shown would stop the form without saying why.
    for (const n of NUMBERS) if (fields[n].closest('[hidden]') && !fields[n].validity.valid) fields[n].value = fields[n].defaultValue;
    fields.copies_order.closest('[data-row]').hidden = !(+fields.copies.value > 1);
    $('fold-help').hidden = layout !== 'mini' && !justPrinted;
  }
  fields.printer.addEventListener('change', loadPrinter);
  form.addEventListener('change', e => {
    const name = e.target.name;
    if (!name || name === 'printer' || name === 'file' || name === 'pages') return;
    // Show the sheets as soon as the layout is about sheets.
    if (name === 'layout' || name === 'sides') mode = several() ? 'sheets' : 'pages';
    if (printer && (CHOICES.includes(name) || TICKS.includes(name))) { touched = true; presets(''); }
    if (name === 'skip') blanks(true);
    controls(); update();
  });
  for (const name of ['copies', ...NUMBERS]) fields[name].addEventListener('input', () => { if (name !== 'copies' && printer) { touched = true; presets(''); } controls(); update(); });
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
  $('preview-view').addEventListener('click', e => { if (e.target.dataset.view) { mode = e.target.dataset.view; grid.scrollTop = grid.scrollLeft = 0; update(); } });

  // ---------------------------------------------------------- the file ---
  function discard(ids) {                            // the hub can delete these now
    ids = ids.filter(id => id && !id.startsWith('recent:'));
    if (!ids.length) return;
    const data = new FormData();
    data.append('csrf', fields.csrf.value); ids.forEach(id => data.append('upload', id));
    fetch(cfg.discard, {method: 'POST', body: data, keepalive: true}).catch(() => {});
  }
  function forget() {                                // the joined document; the hub keeps single files it converted
    if (kept && !parts.some(p => p.kept === kept)) discard([kept]);
    kept = null;
  }
  function tooBig() {
    const size = parts.reduce((sum, p) => sum + p.file.size, 0);
    return size <= cfg.maxMb * 1048576 ? '' : parts.length > 1 ? 'These files are ' + mb(size) + ' together. The limit is ' + cfg.maxMb + ' MB, so print them in smaller groups.'
      : mb(size) + ' is over the ' + cfg.maxMb + ' MB limit. Pick a smaller file, or ask the admin to raise the limit.';
  }
  /* False when it can be printed, true when not (yet), or a text that says why not. */
  function blocked() {
    const odd = parts.find(p => p.plain), big = tooBig();
    if (big || parts.some(p => p.bad)) return big || true;
    if (odd && parts.length > 1 && printer) return '“' + odd.file.name + '” can’t be shown here, so it can’t be combined with other files. Remove it and print it on its own.';
    return !!scanning || parts.some(p => !p.doc && !p.plain);
  }
  function showFiles() {
    rows.textContent = '';
    parts.forEach((p, i) => {
      const row = $('file-row').content.firstElementChild.cloneNode(true), get = name => row.querySelector(name), hint = get('.size-hint');
      get('strong').textContent = get('strong').title = p.file.name;
      get('.filebox-type').textContent = (ext(p.file.name).slice(1) || '?').slice(0, 4).toUpperCase();
      hint.textContent = p.bad || mb(p.file.size) + (p.doc && p.doc.count > 1 ? ' · ' + p.doc.count + ' pages' : '');
      hint.classList.toggle('too-big', !!p.bad); hint.classList.toggle('muted', !p.bad);
      const move = (name, by) => {
        const b = get(name);
        b.hidden = parts.length < 2; b.disabled = !parts[i + by];
        b.addEventListener('click', () => arrange(() => { parts.splice(i, 1); parts.splice(i + by, 0, p); }));
      };
      move('.file-up', -1); move('.file-down', 1);
      get('.file-remove').addEventListener('click', () => { arrange(() => { parts.splice(i, 1); }); discard([p.kept]); if (p.doc) p.doc.close(); fail(''); readFiles(); input.focus(); });
      rows.append(row);
    });
    showRecent();
    empty.hidden = !!parts.length; more.hidden = !parts.length || parts.length >= cfg.maxFiles;
    input.required = !parts.length;
    box.classList.toggle('has', !!parts.length); box.classList.toggle('bad', parts.some(p => p.bad));
  }
  /* Change the list of files, and keep each file's chosen pages. */
  function arrange(change) {
    if (doc) for (let n = 1; n <= doc.count; n++) { const p = doc.part(n); if (chosen.has(n)) p.picked.add(doc.number(n)); else p.picked.delete(doc.number(n)); }
    const before = !!doc, all = [null];
    change();
    forget();
    drawn.clear(); pixelsUsed = 0; lastPick = 0; keptPictures = false;
    for (const p of parts) if (p.doc) for (let n = 1; n <= p.doc.count; n++) all.push([p, n]);
    doc = all.length < 2 ? null : {
      count: all.length - 1, part: n => all[n][0], number: n => all[n][1], size: n => all[n][0].doc.size(all[n][1]),
      draw: (n, pixels, look) => all[n][0].doc.draw(all[n][1], pixels, look), picture: n => !!all[n][0].doc.isPicture,
    };
    if (view.open) view.close();
    showFiles();
    preview.hidden = !doc;
    if (!doc) { tiles.forEach(t => { seen.unobserve(t.el); t.el.remove(); }); tiles = []; chosen = new Set(); if (before) fields.pages.value = ''; fields.pages.setCustomValidity(''); }
    else {
      if (before || !fields.pages.value) {
        chosen = new Set();
        for (let n = 1; n <= doc.count; n++) if (doc.part(n).picked.has(doc.number(n))) chosen.add(n);
        writePages();
      } else if (!readPages() || !chosen.size) { fields.pages.value = ''; readPages(); }      // typed before choosing the file
      fields.pages.setCustomValidity('');
    }
    const why = blocked();
    if (why && why !== true) fail(why);
    update();
  }

  /* Blank pages: look for them once they should be left out. */
  let scanning = '';
  async function blanks(again) {
    const on = printer && fields.skip.checked;
    if (again) for (const p of parts) if (p.dropped) {
      if (!on && doc) for (let n = 1; n <= doc.count; n++) if (doc.part(n) === p && p.dropped.has(doc.number(n))) chosen.add(n);
      p.dropped = on ? p.dropped : null;
    }
    if (!on || !doc) { if (again && doc) writePages(); return; }
    if (scanning) return;
    let done = 0;
    for (let p; (p = fields.skip.checked && parts.find(p => p.doc && !p.dropped)); ) {
      p.blank = p.blank || new Map();
      for (let n = 1; n <= p.doc.count && fields.skip.checked && parts.includes(p); n++) {
        if (p.blank.has(n)) continue;
        if (done++ % 10 === 0) { scanning = 'Looking for blank pages… ' + n + ' of ' + p.doc.count; update(); }
        let empty = !p.doc.isPicture;
        if (empty) try {
          const c = await p.doc.draw(n, 400), dots = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
          for (let i = 0; empty && i < dots.length; i += 4) empty = dots[i] > 249 && dots[i + 1] > 249 && dots[i + 2] > 249;
        } catch (e) { empty = false; }
        p.blank.set(n, empty);
      }
      if (!fields.skip.checked) break;
      p.dropped = new Set();
      if (doc) for (let n = 1; n <= doc.count; n++) if (doc.part(n) === p && p.blank.get(doc.number(n)) && chosen.delete(n)) p.dropped.add(doc.number(n));
    }
    scanning = '';
    if (doc) { writePages(); update(); }
  }

  let reading = false;
  async function readFiles() {                       // one after the other
    if (reading || tooBig()) return;
    reading = true;
    for (let p; (p = parts.find(p => !p.doc && !p.bad && !p.plain)); ) {
      const kind = ext(p.file.name);
      button.disabled = true;
      if (!doc) {
        preview.hidden = false; grid.classList.add('busy');
        $('preview-title').textContent = 'Reading the pages…'; note.hidden = true; $('preview-view').hidden = $('preview-pick').hidden = true;
      }
      let found = null, canceled = false;
      try {
        found = await (p.recent ? openRecent(p.recent) : kind === '.pdf' ? openPdf(p.file) : PICTURES.includes(kind) ? openPicture(p.file) : convert(p).then(openPdf));
      } catch (e) {
        console.warn('No preview', e);
        if (e.canceled) canceled = true;
        else if (p.recent && !e.told) p.bad = 'This file isn’t on the hub any more. Choose it from your device again.';
        else if (e.told || e.name === 'PasswordException') p.bad = e.told || 'This PDF is locked with a password, so the hub can’t print it. Save a copy without the password first.';
        else { p.plain = true; if (!e.shown) fail('This file can’t be shown here. You can still print it.'); }    // with what the print system can do itself
        if (p.bad) fail(p.bad);
      }
      grid.classList.remove('busy');
      if (!parts.includes(p)) { if (found) found.close(); if (!parts.length) preview.hidden = true; continue; }
      const first = !doc;
      arrange(() => {
        if (canceled) parts.splice(parts.indexOf(p), 1);
        if (found) { p.doc = found; p.picked = new Set(Array.from({length: found.count}, (x, i) => i + 1)); }
      });
      if (p.plain && !+fields.layout.value) { fields.layout.value = '1'; controls(); }
      if (doc && first) preview.scrollIntoView({block: 'nearest'});
      await blanks(false);
    }
    reading = false;
  }
  // ------------------------------------------------------- print again ---
  /* Files printed before. They are on the hub already, so nothing is uploaded: "recent:<id>" stands for one. */
  let recents = cfg.recent, allRecents = false;
  const recentBox = $('recent'), FEW = 3;
  const recentFile = r => cfg.recentUrl + '/' + r.id + '/file';
  async function openRecent(r) {
    if (r.pdf) return openPdf(recentFile(r));
    const answer = await fetch(recentFile(r));
    if (!answer.ok) throw new Error(answer.status);
    return openPicture(await answer.blob());
  }
  function when(at) {
    const d = new Date(at * 1000), days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
    const time = d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    return days < 1 ? 'Today ' + time : days === 1 ? 'Yesterday ' + time : d.toLocaleDateString([], {day: 'numeric', month: 'short'});
  }
  function showRecent() {
    recentBox.hidden = !recents.length || !!parts.length;
    const sorted = [...recents.filter(r => r.pinned), ...recents.filter(r => !r.pinned)];
    const few = Math.max(FEW, Math.min(6, recents.filter(r => r.pinned).length + 1)), shown = allRecents ? sorted : sorted.slice(0, few);
    $('recent-list').replaceChildren(...shown.map(r => {
      const row = $('recent-row').content.firstElementChild.cloneNode(true), get = name => row.querySelector(name), pin = get('.recent-pin');
      get('strong').textContent = get('strong').title = r.name;
      get('.filebox-type').textContent = (ext(r.name).slice(1) || '?').slice(0, 4).toUpperCase();
      get('.recent-name .small').textContent = when(r.at) + ' · ' + mb(r.size) + (r.again.pages ? ' · pages ' + r.again.pages : '');
      get('.recent-use').setAttribute('aria-label', 'Print again: ' + r.name);
      get('.recent-use').addEventListener('click', () => again(r));
      pin.setAttribute('aria-pressed', r.pinned); pin.setAttribute('aria-label', 'Pin ' + r.name);
      if (r.pinned) pin.title = 'Unpin';
      pin.addEventListener('click', () => change(r.id, r.pinned ? 'unpin' : 'pin', '.recent-pin'));
      get('.recent-drop').setAttribute('aria-label', 'Delete ' + r.name);
      get('.recent-drop').addEventListener('click', () => { if (confirm('Delete “' + r.name + '” from the hub?')) change(r.id, 'drop'); });
      row.dataset.id = r.id;
      return row;
    }));
    $('recent-more').hidden = sorted.length <= few;
    $('recent-more').textContent = allRecents ? 'Show less' : 'Show all ' + sorted.length;
  }
  async function change(id, action, focus) {
    const data = new FormData();
    data.append('csrf', fields.csrf.value);
    let r = null;
    try { const a = await fetch(cfg.recentUrl + '/' + id + '/' + action, {method: 'POST', body: data}); r = await a.json(); } catch (e) { /* no connection, or an error page */ }
    if (!r) return fail('The hub can’t be reached, or this page was open too long. Reload it and try again.');
    fail(r.error || '');
    recents = r.recent; showRecent();
    const row = focus && recentBox.querySelector('[data-id="' + id + '"] ' + focus);
    if (row) row.focus({preventScroll: true});
  }
  /* Load a file the way it was printed last time, so only Print is left to press. */
  async function again(r) {
    if (parts.length || busy()) return;
    const file = {name: r.name, size: r.size}, p = {file, recent: r, kept: 'recent:' + r.id, picked: new Set(), bad: ''};
    fail('');
    arrange(() => parts.push(p));
    if ([...fields.printer.options].some(o => o.value === r.again.printer) && fields.printer.value !== r.again.printer) {
      fields.printer.value = r.again.printer;
      await loadPrinter();
    }
    for (let i = 0; !ready && lost.hidden && i < 100; i++) await new Promise(next => setTimeout(next, 100));
    if (!parts.includes(p)) return;                  // removed again meanwhile
    if (ready && printer && fields.printer.value === r.again.printer) {
      apply(r.again.values); presets(''); touched = true; controls();
      fields.pages.value = r.again.pages;
    }
    await readFiles();
    button.focus({preventScroll: true});
  }
  $('recent-more').addEventListener('click', () => { allRecents = !allRecents; showRecent(); });
  $('recent-clear').addEventListener('click', () => { if (confirm('Delete all ' + recents.length + ' files from the hub, pinned ones too?')) change('all', 'drop'); });
  addEventListener('pageshow', e => {                // back from another page: the list may be old
    if (e.persisted) fetch(cfg.recentUrl, {cache: 'no-store'}).then(a => a.json()).then(r => { recents = r.recent; showRecent(); }).catch(() => {});
  });

  function convert(p) {                              // the hub makes a PDF of files the browser can't show
    return new Promise((done, failed) => send(cfg.open, {work: 'Converting “' + p.file.name + '” for the preview…',
      cancel: () => failed({canceled: true}), failed: () => failed({shown: true})}, {}, (r, stop) => { stop(''); done(r.pdf); }, p));
  }
  function addFiles(files) {
    files = [...files];
    const room = cfg.maxFiles - parts.length;
    fail(files.length > room ? 'Up to ' + cfg.maxFiles + ' files fit in one print. The rest was left out.' : '');
    arrange(() => files.slice(0, room).forEach(file => parts.push({file, picked: new Set(),
      bad: cfg.accepted.includes(ext(file.name)) ? '' : 'This type of file can’t be printed. Choose another, or save it as PDF first.'})));
    readFiles();
  }
  input.addEventListener('change', () => {
    const files = [...input.files];
    input.value = ''; input.setCustomValidity('');   // the page keeps the list itself, so the next choice adds to it
    addFiles(files);
  });

  // Drop anywhere on the page: missing the box would otherwise open the file in the browser.
  let depth = 0;
  const files = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  const busy = () => !panel.hidden;
  window.addEventListener('dragenter', e => { if (files(e)) { depth++; box.classList.toggle('over', !busy()); } });
  window.addEventListener('dragleave', e => { if (files(e) && --depth <= 0) { depth = 0; box.classList.remove('over'); } });
  window.addEventListener('dragover', e => { if (files(e)) e.preventDefault(); });
  window.addEventListener('drop', e => {
    if (!files(e)) return;
    e.preventDefault(); depth = 0; box.classList.remove('over');
    if (!busy() && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });

  // ----------------------------------------------------------- sending ---
  /* Sends the form with extra values and shows the progress. A file the hub still has isn't sent again. */
  function send(url, words, extra, done, only) {     // only: one file to convert, instead of the whole list
    const xhr = new XMLHttpRequest(), started = Date.now(), data = new FormData(form), list = only ? [only] : parts;
    const whole = !only && kept, fresh = whole ? [] : list.filter(p => only || !p.kept), again = !fresh.length;
    const f = {name: fresh.length === 1 ? fresh[0].file.name : fresh.length + ' files', size: fresh.reduce((sum, p) => sum + p.file.size, 0)};
    data.delete('file');
    if (whole) data.append('upload', kept);
    else data.append('parts', JSON.stringify(list.map(p => (!only && p.kept) || null)));
    fresh.forEach(p => data.append('file', p.file));
    for (const name in extra) data.set(name, extra[name]);
    if (!only) data.set('again', JSON.stringify({pages: fields.pages.value.replace(/ /g, ''), values: printer ? current() : {}}));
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
      if (r && r.expired) { kept = null; parts.forEach(p => { p.kept = p.recent ? p.kept : null; }); send(url, words, extra, done, only); return; }                 // kept too long ago: upload it again
      if (r && r.upload !== undefined) { if (only) only.kept = r.upload || null; else kept = r.upload || null; }
      if (r && r.ok) { done(r, stop); return; }
      if (words.failed) words.failed();
      stop(r && r.error ? r.error : xhr.status === 400 ? 'This page was open too long. Reload it and try again.'
                                  : 'Something went wrong on the hub (error ' + xhr.status + '). Try again.');
    };
    xhr.onerror = () => { stop('The upload was interrupted. Check your connection, then try again or choose the file again.');
                          if (words.failed) words.failed(); };
    xhr.onabort = () => { stop(''); if (words.cancel) words.cancel(); };
    cancel.onclick = () => xhr.abort();
    xhr.open('POST', url);
    xhr.setRequestHeader('X-Upload', '1');
    xhr.send(data);
  }

  const round = x => Math.round(x * 1000) / 1000;
  function planText(part, set, over) {
    return JSON.stringify({lines: set.lines, light: set.light, black: set.black, bare: set.bare, sides: part.map(s => ({turned: s.turned, over: !!over, pages: s.pages.map(p =>
      [p.n, p.turn, round(p.x), round(p.y), round(p.w), round(p.h), round(p.clip.x), round(p.clip.y), round(p.clip.w), round(p.clip.h)]),
      marks: s.marks.map(m => m.map(round))}))});
  }
  function sent(r) {
    kept = null; title.textContent = 'Sent'; rememberLast();
    try { if (fields.layout.value === 'mini') sessionStorage.setItem('print-mini', '1'); } catch (e) { /* storage switched off */ }
    location.replace(r.next);
  }

  form.addEventListener('submit', e => {
    if (!parts.length) return;
    e.preventDefault();
    if (button.disabled || busy()) return;
    if (!doc || !printer) { send(form.action, {work: 'Sending to the printer…'}, {}, sent); return; }
    const set = settings(), words = {work: 'Preparing the pages and sending them to the printer…'};
    if (set.byHand && sides.length > 1) { const p = portions(set); byHand(p.runs, p.copies, set, words); }
    else send(form.action, words, {plan: planText(sides, set), sides: set.both ? 'two-sided-' + set.edge + '-edge' : 'one-sided'}, sent);
  });

  /* Both sides on a printer that can't turn the paper. The hub gets all of it at once, prints the fronts and
     keeps the backs, so this page can be closed meanwhile. turn.js shows what to do next. */
  function byHand(runs, copies, set, words) {
    const plan = part => JSON.parse(planText(part, set));
    send(form.action, words, {turn: JSON.stringify({edge: set.edge, runs: runs.map(run => [plan(run.map(s => s[0])), plan(run.map(s => s[1]))])}),
      sides: 'one-sided', copies}, sent);
  }
  window.addEventListener('pagehide', () => {
    if (!panel.hidden) return;                       // the hub may still be printing from them; it cleans up by itself later
    discard([...new Set([kept, ...parts.map(p => p.kept)])]); kept = null; parts.forEach(p => { p.kept = p.recent ? p.kept : null; });
  });

  // ------------------------------------------------------------- start ---
  setLine.hidden = false; fold(true); showRecent();
  if ($('keep-line')) $('keep-line').hidden = false;
  box.classList.add('on');
  if (finger) { box.querySelector('.can-drop').hidden = true; $('preview-verb').textContent = 'Tap'; }   // phones: nothing to drop
  try { justPrinted = !!sessionStorage.getItem('print-mini'); sessionStorage.removeItem('print-mini'); } catch (e) { /* storage switched off */ }
  const before = stored.get('print-printer', '');
  if ([...fields.printer.options].some(o => o.value === before)) fields.printer.value = before;
  loadPrinter();
  if (input.files.length) input.dispatchEvent(new Event('change'));      // kept by the browser after going back
})();
