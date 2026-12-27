/* Scan with a phone: photos in, straight clean pages out, saved by the hub as one PDF.
 * Everything heavy happens here in the browser (scan-work.js); the hub only gets finished pages.
 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id), root = $('phone-scan'), MAX = +root.dataset.max, FIND = 400, LONG = 2600;
  const pages = [];                                  // {id, photo, w, h, corners (in photo pixels) or null, turn, out, url, mm, version}
  let nextId = 1, saving = false, saved = false;

  function say(text) { $('ph-msg').textContent = text || ''; $('ph-msg').hidden = !text; if (text) $('ph-msg').scrollIntoView({block: 'nearest'}); }

  // ------------------------------------------------------------- workers ---
  function helper() {
    const waiting = new Map();
    let worker, n = 0;
    function start() {
      worker = new Worker(root.dataset.worker);
      worker.onmessage = e => { const w = waiting.get(e.data.id); waiting.delete(e.data.id); if (w) e.data.error ? w[1](new Error(e.data.error)) : w[0](e.data); };
      worker.onerror = e => { e.preventDefault(); for (const w of waiting.values()) w[1](new Error('worker')); waiting.clear(); worker.terminate(); worker = null; };
    }
    return message => new Promise((yes, no) => { if (!worker) start(); message.id = ++n; waiting.set(n, [yes, no]); worker.postMessage(message, [message.data.buffer]); });
  }
  const finder = helper(), cleaner = helper();       // two, so the live outline doesn't wait for a page being cleaned

  function canvasOf(source, w, h) {
    const c = document.createElement('canvas');
    c.width = Math.max(1, Math.round(w)); c.height = Math.max(1, Math.round(h));
    const x = c.getContext('2d', {willReadFrequently: true});
    x.imageSmoothingQuality = 'high';
    x.drawImage(source, 0, 0, c.width, c.height);
    return c;
  }
  const pixels = c => c.getContext('2d').getImageData(0, 0, c.width, c.height);
  const free = c => { c.width = c.height = 0; };     // iPhones run out of canvas memory otherwise
  const toJpeg = (c, quality) => new Promise((yes, no) => c.toBlob(b => b ? yes(b) : no(new Error('jpeg')), 'image/jpeg', quality));

  async function find(source, w, h) {                // corners in the pixels of the source, or null
    const s = FIND / Math.max(w, h), c = canvasOf(source, w * s, h * s), i = pixels(c);
    free(c);
    const {corners} = await finder({do: 'find', data: i.data, w: i.width, h: i.height});
    return corners && corners.map(p => [p[0] * w / i.width, p[1] * h / i.height]);
  }

  /* The photo as a canvas, turned upright, at most 12 megapixels. */
  async function open(blob) {
    const img = new Image(), url = URL.createObjectURL(blob);
    try {
      img.src = url;
      await img.decode();
      const w = img.naturalWidth, h = img.naturalHeight, s = Math.min(1, Math.sqrt(12e6 / (w * h)), 4096 / Math.max(w, h));
      return canvasOf(img, w * s, h * s);
    } finally { URL.revokeObjectURL(url); img.src = ''; }
  }

  // ------------------------------------------------------------- one page ---
  const whole = p => [[0, 0], [p.w, 0], [p.w, p.h], [0, p.h]];
  const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

  /* Width divided by height of the real sheet: a sheet seen at an angle looks shorter than it is.
     .75: how far a phone's main camera is zoomed in, in long sides of the picture. */
  function shape([a, b, c, d], w, h) {
    const f = .75 * Math.max(w, h), [A, B, C, D] = [a, b, c, d].map(p => [(p[0] - w / 2) / f, (p[1] - h / 2) / f]);
    const dx1 = B[0] - C[0], dx2 = D[0] - C[0], sx = A[0] - B[0] + C[0] - D[0], dy1 = B[1] - C[1], dy2 = D[1] - C[1], sy = A[1] - B[1] + C[1] - D[1];
    const det = dx1 * dy2 - dx2 * dy1, g = (sx * dy2 - dx2 * sy) / det, k = (dx1 * sy - sx * dy1) / det;
    const r = Math.hypot(B[0] - A[0] + g * B[0], B[1] - A[1] + g * B[1], g) / Math.hypot(D[0] - A[0] + k * D[0], D[1] - A[1] + k * D[1], k);
    return r > .05 && r < 20 ? r : (dist(a, b) + dist(c, d)) / (dist(b, c) + dist(d, a));
  }

  const PAPER = {a4: [210, 297], letter: [215.9, 279.4], card: [53.98, 85.6]};
  /* The real shape and the paper it goes on, in millimeters. */
  function measure(corners, w, h, cut, paper) {
    let r = cut ? shape(corners, w, h) : w / h;
    const lying = r > 1, upright = lying ? 1 / r : r, off = name => Math.abs(Math.log(upright / (PAPER[name][0] / PAPER[name][1])));
    let name = paper;
    if (paper === 'auto') name = off('a4') <= off('letter') ? 'a4' : 'letter';
    // Close to the paper's own shape: make it exactly that. Otherwise (a receipt) it keeps its shape.
    const fits = off(name) < (paper === 'auto' ? .05 : .14);
    let mm = PAPER[name].slice();
    if (fits && cut) r = mm[0] / mm[1];
    else {
      r = upright;
      if (paper === 'auto') { const s = Math.min(210 / r, 297); mm = [s * r, s]; }
    }
    return lying ? {ratio: 1 / r, mm: mm.reverse()} : {ratio: r, mm};
  }

  const cleaning = {busy: false, queue: []};
  function render(p) {                               // clean this page again, after what's already waiting
    p.version = (p.version || 0) + 1;
    p.working = true;
    if (!cleaning.queue.includes(p)) cleaning.queue.push(p);
    draw();
    if (!cleaning.busy) run();
  }
  async function run() {
    cleaning.busy = true;
    while (cleaning.queue.length) {
      const p = cleaning.queue.shift(), version = p.version;
      if (!pages.includes(p)) continue;
      try {
        const photo = await open(p.photo);
        if (!p.w) { p.w = photo.width; p.h = photo.height; }
        if (p.corners === undefined) p.corners = await find(photo, p.w, p.h);
        const cut = !!p.corners, base = p.corners || whole(p), corners = [0, 1, 2, 3].map(k => base[(k - p.turn / 90 + 4) % 4]);
        const turned = p.turn % 180, size = turned && !cut ? [p.h, p.w] : [p.w, p.h];
        const {ratio, mm} = measure(corners, size[0], size[1], cut, $('ph-paper').value);
        const [a, b, c, d] = corners, wide = Math.max(dist(a, b), dist(d, c)), high = Math.max(dist(b, c), dist(a, d));
        const long = Math.min(LONG, Math.max(600, Math.max(wide, high) * 1.05)), tw = Math.round(ratio > 1 ? long : long * ratio), th = Math.round(ratio > 1 ? long / ratio : long);
        const i = pixels(photo);
        free(photo);
        const made = await cleaner({do: 'flat', data: i.data, w: i.width, h: i.height, corners, tw: Math.max(8, tw), th: Math.max(8, th), trim: cut ? .004 : 0, look: $('ph-look').value});
        const c2 = document.createElement('canvas');
        c2.width = made.w; c2.height = made.h;
        c2.getContext('2d').putImageData(new ImageData(made.data, made.w, made.h), 0, 0);
        const out = await toJpeg(c2, .82);
        free(c2);
        if (version !== p.version || !pages.includes(p)) continue;       // changed meanwhile: it's in the queue again
        if (p.url) URL.revokeObjectURL(p.url);
        p.out = out; p.mm = mm; p.url = URL.createObjectURL(out); p.working = false;
      } catch (e) {
        if (version !== p.version) continue;
        if (!p.out) {
          const at = pages.indexOf(p);
          if (at >= 0) pages.splice(at, 1);
          say((p.name ? p.name + ' can’t be opened here.' : 'That photo couldn’t be used.') + ' Try a JPG or PNG picture.');
        } else say('Something went wrong with a page. Try again, or take the photo again.');
        p.working = false;
      }
      draw();
    }
    cleaning.busy = false;
  }

  function add(photo, corners) {
    if (pages.length >= MAX) { say('One file can have up to ' + MAX + ' pages. Save these first.'); return false; }
    const p = {id: nextId++, photo, name: photo.name || '', turn: 0, corners};
    pages.push(p);
    render(p);
    return true;
  }
  function addFiles(input) {
    say('');
    for (const f of [...input.files]) if (!add(f)) break;
    input.value = '';
  }

  // ------------------------------------------------------------- the list ---
  const icon = d => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>';
  const TOOLS = [['Move left', '<path d="M15 5l-7 7 7 7"/>', p => move(p, -1)], ['Move right', '<path d="M9 5l7 7-7 7"/>', p => move(p, 1)],
    ['Turn', '<path d="M20 11a8 8 0 1 0-2.3 6.3M20 4v7h-7"/>', p => { p.turn = (p.turn + 90) % 360; render(p); }],
    ['Delete', '<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/>', p => remove(p)]];
  function move(p, by) {
    const at = pages.indexOf(p), to = at + by;
    if (to < 0 || to >= pages.length) return;
    pages.splice(at, 1); pages.splice(to, 0, p);
    draw();
  }
  function remove(p) {
    if (!confirm('Delete this page?')) return;
    pages.splice(pages.indexOf(p), 1);
    if (p.url) URL.revokeObjectURL(p.url);
    draw();
  }
  function card(p) {
    const li = document.createElement('li'), thumb = document.createElement('button'), img = new Image(), wait = document.createElement('span'), note = document.createElement('div'), tools = document.createElement('div');
    li.className = 'ph-page'; thumb.type = 'button'; thumb.className = 'ph-thumb'; note.className = 'ph-note'; tools.className = 'ph-tools';
    img.alt = ''; wait.textContent = 'Working…';
    thumb.append(img, wait);
    thumb.onclick = () => { if (p.w) edit(p); };
    p.tools = TOOLS.map(([name, path, act]) => { const b = document.createElement('button'); b.type = 'button'; b.innerHTML = icon(path); b.title = name; b.onclick = () => { act(p); if (b.isConnected && !b.disabled) b.focus(); }; tools.append(b); return b; });
    li.append(thumb, note, tools);
    Object.assign(p, {li, thumb, img, wait, note});
  }
  function draw() {
    const list = $('ph-pages'), any = pages.length > 0;
    pages.forEach((p, i) => {
      if (!p.li) card(p);
      if (list.children[i] !== p.li) list.insertBefore(p.li, list.children[i] || null);
      if (p.url && p.img.getAttribute('src') !== p.url) p.img.src = p.url;
      p.img.hidden = !p.url; p.wait.hidden = !!p.url;
      p.li.classList.toggle('working', !!p.working);
      p.thumb.setAttribute('aria-label', 'Page ' + (i + 1) + ': set the corners');
      p.tools.forEach((b, k) => b.setAttribute('aria-label', TOOLS[k][0] + ', page ' + (i + 1)));
      p.tools[0].disabled = i === 0; p.tools[1].disabled = i === pages.length - 1;
      const lost = p.corners === null;
      p.note.textContent = lost ? 'Edges not found. Tap to set the corners.' : ''; p.note.hidden = !lost;
      p.li.classList.toggle('check', lost);
    });
    while (list.children.length > pages.length) {
      const extra = [...list.children].find(li => !pages.some(p => p.li === li));
      if (!extra) break;
      extra.remove();
    }
    $('ph-work').hidden = !any; $('ph-start').hidden = any;
    const home = any ? $('ph-add-more') : $('ph-start');
    if ($('ph-add').parentNode !== home) any ? home.append($('ph-add')) : home.insertBefore($('ph-add'), home.lastElementChild);
    const left = pages.filter(p => p.working).length;
    if (!saving) {
      $('ph-save').disabled = left > 0;
      $('ph-save').textContent = left ? 'Working on ' + (left > 1 ? left + ' pages…' : 'the page…') : 'Save PDF (' + pages.length + (pages.length === 1 ? ' page)' : ' pages)');
    }
    $('ph-cam-done').textContent = any ? 'Done (' + pages.length + ')' : 'Close';
  }

  // ------------------------------------------------------------- corners ---
  const E = {p: null, corners: null, photo: null};
  const handles = [...document.querySelectorAll('.ph-corner')];
  function good(q) {                                 // the four corners go around, without crossing
    for (let k = 0; k < 4; k++) {
      const a = q[k], b = q[(k + 1) % 4], c = q[(k + 2) % 4];
      if ((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) < E.p.w * E.p.h * .0008) return false;
    }
    return true;
  }
  async function edit(p) {
    let photo;
    try { photo = await open(p.photo); } catch (e) { say('That photo couldn’t be opened again.'); return; }
    if ($('ph-edit').open || !pages.includes(p)) { free(photo); return; }
    Object.assign(E, {p, corners: (p.corners || whole(p)).map(c => c.slice()), cut: !!p.corners, photo, turn: p.turn});
    const c = $('ph-canvas');
    c.width = photo.width; c.height = photo.height;
    c.getContext('2d').drawImage(photo, 0, 0);
    $('ph-edit-title').textContent = 'Page ' + (pages.indexOf(p) + 1);
    $('ph-edit').showModal();
    fit();
  }
  /* The photo is shown the way the page will be, so "Top left" is where the hand expects it. */
  const quarter = () => E.turn / 90;
  function view([x, y]) { const {w, h} = E.p; return [[x / w, y / h], [1 - y / h, x / w], [1 - x / w, 1 - y / h], [y / h, 1 - x / w]][quarter()]; }
  function back([u, v]) { const {w, h} = E.p; return [[u * w, v * h], [v * w, (1 - u) * h], [(1 - u) * w, (1 - v) * h], [(1 - v) * w, u * h]][quarter()]; }
  function fit() {
    if (!E.p) return;
    const stage = $('ph-edit-stage'), odd = quarter() % 2, w = odd ? E.p.h : E.p.w, h = odd ? E.p.w : E.p.h, room = 22;
    const s = Math.min((stage.clientWidth - 2 * room) / w, (stage.clientHeight - 2 * room) / h), W = w * s, H = h * s, box = $('ph-photo');
    box.style.cssText = `width:${W}px;height:${H}px;left:${(stage.clientWidth - W) / 2}px;top:${(stage.clientHeight - H) / 2}px`;
    const c = $('ph-canvas'), cw = odd ? H : W, ch = odd ? W : H;
    c.style.cssText = `position:absolute;width:${cw}px;height:${ch}px;left:${(W - cw) / 2}px;top:${(H - ch) / 2}px;transform:rotate(${E.turn}deg)`;
    place();
  }
  function place() {
    const at = E.corners.map(view), start = (4 - quarter()) % 4;
    handles.forEach((b, k) => { const p = at[(k + start) % 4]; b.style.left = p[0] * 100 + '%'; b.style.top = p[1] * 100 + '%'; });
    const svg = $('ph-photo').querySelector('svg');
    svg.setAttribute('viewBox', '0 0 1000 1000'); svg.setAttribute('preserveAspectRatio', 'none');
    svg.firstElementChild.setAttribute('points', at.map(p => p[0] * 1000 + ',' + p[1] * 1000).join(' '));
  }
  function setCorner(k, to) {
    const i = (k + 4 - quarter()) % 4, next = E.corners.map(c => c.slice());
    next[i] = [Math.max(0, Math.min(E.p.w, to[0])), Math.max(0, Math.min(E.p.h, to[1]))];
    if (!good(next)) return;
    E.corners = next; E.cut = true;
    place();
    lens(next[i]);
  }
  function lens([x, y]) {                            // what's under the finger, enlarged
    const c = $('ph-lens'), ctx = c.getContext('2d'), span = Math.max(E.p.w, E.p.h) / 14, v = view([x, y]);
    ctx.save();
    ctx.fillStyle = '#000'; ctx.fillRect(0, 0, 256, 256);
    ctx.translate(128, 128); ctx.rotate(E.turn * Math.PI / 180); ctx.scale(256 / span, 256 / span);
    ctx.drawImage($('ph-canvas'), -x, -y);
    ctx.restore();
    ctx.strokeStyle = '#4a90ff'; ctx.lineWidth = 3; ctx.beginPath(); ctx.moveTo(128, 88); ctx.lineTo(128, 168); ctx.moveTo(88, 128); ctx.lineTo(168, 128); ctx.stroke();
    c.style.left = v[0] < .5 ? 'auto' : '10px'; c.style.right = v[0] < .5 ? '10px' : 'auto';
  }
  handles.forEach((b, k) => {
    let grab = null;
    b.addEventListener('touchstart', e => e.preventDefault(), {passive: false});     // or the browser takes a quick drag for a scroll and swallows the next tap
    b.addEventListener('pointerdown', e => {
      const r = b.getBoundingClientRect();
      grab = [e.clientX - r.left - r.width / 2, e.clientY - r.top - r.height / 2];
      b.setPointerCapture(e.pointerId); $('ph-lens').hidden = false; lens(E.corners[(k + 4 - quarter()) % 4]);
    });
    b.addEventListener('pointermove', e => {
      if (!grab) return;
      const r = $('ph-photo').getBoundingClientRect();
      setCorner(k, back([(e.clientX - grab[0] - r.left) / r.width, (e.clientY - grab[1] - r.top) / r.height]));
    });
    for (const done of ['pointerup', 'pointercancel', 'lostpointercapture']) b.addEventListener(done, () => { grab = null; $('ph-lens').hidden = true; });
    b.addEventListener('keydown', e => {
      const by = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[e.key];
      if (!by) return;
      e.preventDefault();
      const r = $('ph-photo').getBoundingClientRect(), step = e.shiftKey ? 10 : 2, v = view(E.corners[(k + 4 - quarter()) % 4]);
      $('ph-lens').hidden = false;
      setCorner(k, back([v[0] + by[0] * step / r.width, v[1] + by[1] * step / r.height]));
    });
    b.addEventListener('blur', () => { $('ph-lens').hidden = true; });
  });
  $('ph-whole').onclick = () => { E.corners = whole(E.p); E.cut = false; place(); };
  $('ph-turn').onclick = () => { E.turn = (E.turn + 90) % 360; fit(); };
  $('ph-find').onclick = async () => {
    const p = E.p, q = await find(E.photo, p.w, p.h).catch(() => null);
    if (E.p !== p) return;
    if (q) { E.corners = q; E.cut = true; place(); $('ph-edit-title').textContent = 'Page ' + (pages.indexOf(p) + 1); }
    else $('ph-edit-title').textContent = 'No edges found';
  };
  $('ph-edit-done').onclick = () => {
    const p = E.p, before = JSON.stringify([p.corners, p.turn]);
    if (E.cut || p.corners) p.corners = E.cut ? E.corners : false;       // false: the whole photo, on purpose
    else if (p.corners === null) p.corners = false;
    p.turn = E.turn;
    $('ph-edit').close();
    JSON.stringify([p.corners, p.turn]) === before ? draw() : render(p);
  };
  $('ph-edit-cancel').onclick = () => $('ph-edit').close();
  $('ph-edit').addEventListener('close', () => { if (E.photo) free(E.photo); free($('ph-canvas')); E.p = E.photo = null; });
  addEventListener('resize', fit);

  // -------------------------------------------------------------- camera ---
  const video = $('ph-video'), cam = {stream: null, corners: null, timer: 0, steady: 0};
  const canLive = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  function plainCamera(why) {                        // the phone's own camera app, one photo at a time
    $('ph-camera').hidden = true; $('ph-camera-plain').hidden = false;
    if (why) say(why);
  }
  if (!canLive) matchMedia('(pointer:coarse)').matches ? plainCamera() : $('ph-camera').hidden = true;

  async function startCamera() {
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({audio: false, video: {facingMode: {ideal: 'environment'}, width: {ideal: 3840}, height: {ideal: 2160}}});
    } catch (e) {
      if (!$('ph-cam').open) return;
      $('ph-cam').close();
      plainCamera(e.name === 'NotAllowedError' ? 'The browser didn’t allow this page to use the camera. You can use the phone’s own camera instead: tap “Take a photo”.'
        : e.name === 'NotFoundError' ? 'No camera was found. You can choose photos instead.' : 'The camera couldn’t be started. Tap “Take a photo” to use the phone’s own camera.');
      return;
    }
    if (!$('ph-cam').open || cam.stream) { stream.getTracks().forEach(t => t.stop()); return; }
    cam.stream = stream;
    const track = stream.getVideoTracks()[0], able = track.getCapabilities ? track.getCapabilities() : {};
    track.onended = () => { if (cam.stream === stream) { stopCamera(); if ($('ph-cam').open && !document.hidden) startCamera(); } };
    $('ph-light').hidden = !able.torch; $('ph-light').setAttribute('aria-pressed', 'false');
    video.srcObject = stream;
    try { await video.play(); } catch (e) { /* closed meanwhile */ }
    if (cam.stream !== stream) return;
    $('ph-shoot').disabled = false;
    watch(stream);
  }
  function stopCamera() {
    clearTimeout(cam.timer);
    if (cam.stream) cam.stream.getTracks().forEach(t => t.stop());
    cam.stream = cam.corners = null; video.srcObject = null;
    $('ph-shoot').disabled = true; outline(null);
  }
  function outline(q) {
    const svg = $('ph-cam-svg');
    if (video.videoWidth) svg.setAttribute('viewBox', `0 0 ${video.videoWidth} ${video.videoHeight}`);
    svg.firstElementChild.setAttribute('points', q ? q.map(p => p.join(',')).join(' ') : '');
  }
  async function watch(stream) {                     // follows the paper, a few times a second
    if (cam.stream !== stream) return;
    const t = performance.now();
    if (video.videoWidth && !cam.shooting) {
      const q = await find(video, video.videoWidth, video.videoHeight).catch(() => null);
      if (cam.stream !== stream) return;
      cam.steady = q ? 0 : cam.steady + 1;
      if (q || cam.steady > 2) { outline(q); $('ph-cam-tip').textContent = q ? 'Hold still and tap the button' : 'Point the camera at the page'; }
    }
    const took = performance.now() - t;
    cam.timer = setTimeout(() => watch(stream), Math.max(120, took));    // at most half the time, to keep the phone cool
  }
  async function shoot() {
    const stream = cam.stream;
    if (!stream || cam.shooting || !video.videoWidth) return;
    if (pages.length >= MAX) { $('ph-cam-tip').textContent = 'That’s ' + MAX + ' pages. Save these first.'; return; }
    cam.shooting = true; $('ph-shoot').disabled = true;
    try {
      let photo = null;
      // A sharp video picture is quickest. If it's small, ask the camera for a real photo.
      if (video.videoWidth * video.videoHeight < 5e6 && window.ImageCapture) {
        $('ph-cam-tip').textContent = 'Hold still…';
        photo = await Promise.race([new ImageCapture(stream.getVideoTracks()[0]).takePhoto().catch(() => null), new Promise(r => setTimeout(r, 3500, null))]);
        if (photo && !photo.size) photo = null;
      }
      if (!photo) { const c = canvasOf(video, video.videoWidth, video.videoHeight); photo = await toJpeg(c, .92); free(c); }
      const stage = $('ph-cam-stage');
      stage.classList.remove('flash'); void stage.offsetWidth; stage.classList.add('flash');
      if (navigator.vibrate) navigator.vibrate(30);
      add(photo);
      $('ph-cam-tip').textContent = 'Page ' + pages.length + ' taken';
    } catch (e) { $('ph-cam-tip').textContent = 'That didn’t work. Try again.'; }
    cam.shooting = false; $('ph-shoot').disabled = !cam.stream;
  }
  $('ph-camera').onclick = () => { say(''); $('ph-cam-tip').textContent = 'Starting the camera…'; draw(); $('ph-cam').showModal(); startCamera(); };
  $('ph-shoot').onclick = shoot;
  $('ph-cam-done').onclick = () => $('ph-cam').close();
  $('ph-cam').addEventListener('close', stopCamera);
  $('ph-light').onclick = async () => {
    const on = $('ph-light').getAttribute('aria-pressed') !== 'true';
    try { await cam.stream.getVideoTracks()[0].applyConstraints({advanced: [{torch: on}]}); $('ph-light').setAttribute('aria-pressed', on); $('ph-light').classList.toggle('main', on); } catch (e) { $('ph-light').hidden = true; }
  };
  document.addEventListener('visibilitychange', () => {
    if (!$('ph-cam').open) return;
    if (document.hidden) stopCamera(); else if (!cam.stream) startCamera();
  });

  // ------------------------------------------------------------- choices ---
  document.querySelectorAll('.ph-pick input').forEach(i => i.addEventListener('change', () => addFiles(i)));
  const remember = (id, key) => {
    try { const v = localStorage.getItem(key); if (v && [...$(id).options].some(o => o.value === v)) $(id).value = v; } catch (e) { /* no storage */ }
    $(id).addEventListener('change', () => { try { localStorage.setItem(key, $(id).value); } catch (e) { /* no storage */ } pages.forEach(render); });
  };
  remember('ph-look', 'psh_scan_look'); $('ph-paper').addEventListener('change', () => pages.forEach(render));
  const lang = $('ph-text');                         // the language of the text; the hub reads it while it saves
  if (lang) {
    const own = [...lang.options].find(o => o.dataset.short && (navigator.languages || [navigator.language]).some(l => (l || '').split('-')[0] === o.dataset.short));
    let before = null;
    try { before = localStorage.getItem('psh_scan_text'); } catch (e) { /* no storage */ }
    lang.value = [...lang.options].some(o => o.value === before) ? before : (own || lang.options[1]).value;
    lang.addEventListener('change', () => { try { localStorage.setItem('psh_scan_text', lang.value); } catch (e) { /* no storage */ } });
  }
  const now = new Date(), two = n => String(n).padStart(2, '0');
  $('ph-name').value = `Scan ${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())} ${two(now.getHours())}.${two(now.getMinutes())}`;
  const keep = () => { $('ph-keep').hidden = $('ph-who').value !== 'private' || !$('ph-keep').textContent.trim(); };
  $('ph-who').onchange = keep; keep();

  // --------------------------------------------------------------- saving ---
  let csrf = root.dataset.csrf;
  function send() {
    return new Promise((yes, no) => {
      const form = new FormData(), r = new XMLHttpRequest();
      form.append('csrf', csrf); form.append('name', $('ph-name').value); form.append('who', $('ph-who').value); form.append('text', lang ? lang.value : '');
      form.append('sizes', JSON.stringify(pages.map(p => p.mm.map(x => Math.round(x * 100) / 100))));
      pages.forEach((p, i) => form.append('page', p.out, i + 1 + '.jpg'));
      r.open('POST', root.dataset.save);
      r.upload.onprogress = e => { if (e.lengthComputable) $('ph-save').textContent = e.loaded < e.total ? 'Sending ' + Math.floor(100 * e.loaded / e.total) + '%' : lang && lang.value ? 'Reading the text…' : 'Making the PDF…'; };
      r.onload = () => { let d = null; try { d = JSON.parse(r.responseText); } catch (e) { /* an error page */ } yes({status: r.status, d}); };
      r.onerror = r.ontimeout = () => no(new Error('network'));
      r.send(form);
    });
  }
  $('ph-save').onclick = async () => {
    if (saving || !pages.length || pages.some(p => p.working)) return;
    const mb = pages.reduce((s, p) => s + p.out.size, 0) / 1048576;
    if (mb > +root.dataset.maxMb) { say(`These pages are ${Math.round(mb)} MB together, over the ${root.dataset.maxMb} MB limit. Save them in two parts.`); return; }
    say(''); saving = true; $('ph-save').disabled = true; $('ph-save').textContent = 'Sending…'; $('ph-work').inert = true;
    let error = 'The hub can’t be reached. Check that the phone is on the same network, then tap Save again. Your pages are still here.';
    try {
      let a = await send();
      if (a.status === 400 && !a.d) {                // the session ended meanwhile: get a new one, the pages stay
        const page = new DOMParser().parseFromString(await (await fetch(location.href, {cache: 'no-store'})).text(), 'text/html'), fresh = page.getElementById('phone-scan');
        if (fresh) { csrf = fresh.dataset.csrf; a = await send(); }
      }
      if (a.d && a.d.ok) { saved = true; location.href = a.d.next; return; }
      error = a.d && a.d.error || (a.status === 413 ? 'These pages are too large together. Save them in two parts.' : 'The hub couldn’t save the scan (error ' + a.status + '). Your pages are still here.');
    } catch (e) { /* no connection */ }
    saving = false; $('ph-work').inert = false; draw(); say(error);
  };
  addEventListener('beforeunload', e => { if (pages.length && !saved) { e.preventDefault(); e.returnValue = ''; } });
  addEventListener('pageshow', e => { if (e.persisted && saved) location.reload(); });      // Back after saving: start a new scan
})();
