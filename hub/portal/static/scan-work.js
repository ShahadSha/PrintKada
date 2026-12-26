/* The heavy part of scanning with a phone, run as a worker so the page stays quick:
 * finding the sheet of paper in a photo, straightening it, and cleaning it up.
 *   {id, do:'find', data, w, h}                       -> {corners: [[x, y] × 4, clockwise from the top left] or null}
 *   {id, do:'flat', data, w, h, corners, tw, th, trim, look} -> {data, w, h}
 */
'use strict';

// --------------------------------------------------- finding the paper ---
function blur(src, w, h) {                           // 1 4 6 4 1, both ways
  const tmp = new Float32Array(w * h), out = new Float32Array(w * h);
  const at = (v, max) => v < 0 ? 0 : v > max ? max : v;
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const r = y * w;
    tmp[r + x] = (src[r + at(x - 2, w - 1)] + src[r + at(x + 2, w - 1)] + 4 * (src[r + at(x - 1, w - 1)] + src[r + at(x + 1, w - 1)]) + 6 * src[r + x]) / 16;
  }
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++)
    out[y * w + x] = (tmp[at(y - 2, h - 1) * w + x] + tmp[at(y + 2, h - 1) * w + x] + 4 * (tmp[at(y - 1, h - 1) * w + x] + tmp[at(y + 1, h - 1) * w + x]) + 6 * tmp[y * w + x]) / 16;
  return out;
}

const turnBetween = (a, b) => { const d = Math.abs(a - b) % Math.PI; return d > Math.PI / 2 ? Math.PI - d : d; };

function cross(a, b) {                               // where two lines (angle of the normal, distance) meet
  const det = Math.cos(a.t) * Math.sin(b.t) - Math.sin(a.t) * Math.cos(b.t);
  if (Math.abs(det) < 1e-6) return null;
  return [(a.r * Math.sin(b.t) - b.r * Math.sin(a.t)) / det, (b.r * Math.cos(a.t) - a.r * Math.cos(b.t)) / det];
}

function findPaper(rgba, w, h) {
  const n = w * h, light = new Float32Array(n), tint = new Float32Array(n);
  for (let i = 0, p = 0; i < n; i++, p += 4) { light[i] = rgba[p] * .3 + rgba[p + 1] * .59 + rgba[p + 2] * .11; tint[i] = (rgba[p] - rgba[p + 2]) * .7; }
  const planes = [blur(light, w, h), blur(tint, w, h)], gray = planes[0];
  // How strongly and in which direction the picture changes at every point.
  const force = new Float32Array(n), way = new Float32Array(n);
  for (let y = 1; y < h - 1; y++) for (let x = 1; x < w - 1; x++) {
    const i = y * w + x;
    for (const p of planes) {
      const gx = p[i - w + 1] + 2 * p[i + 1] + p[i + w + 1] - p[i - w - 1] - 2 * p[i - 1] - p[i + w - 1];
      const gy = p[i + w - 1] + 2 * p[i + w] + p[i + w + 1] - p[i - w - 1] - 2 * p[i - w] - p[i - w + 1];
      const f = Math.hypot(gx, gy);
      if (f > force[i]) { force[i] = f; way[i] = Math.atan2(gy, gx); }
    }
  }
  const edge = new Float32Array(n), some = [];       // only the crest of each edge
  for (let y = 2; y < h - 2; y++) for (let x = 2; x < w - 2; x++) {
    const i = y * w + x, f = force[i];
    if (f < 14) continue;
    const dx = Math.round(Math.cos(way[i])), dy = Math.round(Math.sin(way[i]));
    if (f >= force[i + dy * w + dx] && f > force[i - dy * w - dx]) { edge[i] = f; some.push(f); }
  }
  if (some.length < 60) return null;
  some.sort((a, b) => a - b);
  const low = Math.max(14, some[Math.floor(some.length * .35)] * .8), cap = some[Math.floor(some.length * .9)];
  // Straight lines: every edge point votes for the lines it could be part of.
  const T = 180, diag = Math.ceil(Math.hypot(w, h)), R = 2 * diag + 1, votes = new Float32Array(T * R), cos = [], sin = [];
  for (let t = 0; t < T; t++) { cos.push(Math.cos(t * Math.PI / T)); sin.push(Math.sin(t * Math.PI / T)); }
  for (let y = 2; y < h - 2; y++) for (let x = 2; x < w - 2; x++) {
    const f = edge[y * w + x];
    if (f < low) continue;
    const mid = Math.round(way[y * w + x] * T / Math.PI), weight = Math.sqrt(Math.min(f, cap));
    for (let k = -5; k <= 5; k++) { const t = ((mid + k) % T + T) % T; votes[t * R + Math.round(x * cos[t] + y * sin[t]) + diag] += weight * (1 - Math.abs(k) / 8); }
  }
  const lines = [], used = votes.slice();
  for (let t = 0; t < T; t++) for (let r = 1; r < R - 1; r++) used[t * R + r] = votes[t * R + r] + .6 * (votes[t * R + r - 1] + votes[t * R + r + 1]);
  let first = 0;
  while (lines.length < 34) {
    let best = 0, at = 0;
    for (let i = 0; i < used.length; i++) if (used[i] > best) { best = used[i]; at = i; }
    if (!best || best < first * .07) break;
    first = first || best;
    const t = Math.floor(at / R), r = at % R;
    lines.push({t: t * Math.PI / T, r: r - diag});
    for (let dt = -5; dt <= 5; dt++) {               // the same line again, slightly turned
      const tt = t + dt, wrapped = tt < 0 || tt >= T, t2 = (tt + T) % T, r2 = wrapped ? R - 1 - r : r;
      for (let k = Math.max(0, r2 - 7); k <= Math.min(R - 1, r2 + 7); k++) used[t2 * R + k] = 0;
    }
  }
  // Every four lines that could be the sides of a sheet; keep the best one.
  const pairs = [], small = Math.min(w, h), cx = w / 2, cy = h / 2;
  for (let i = 0; i < lines.length; i++) for (let j = i + 1; j < lines.length; j++) {
    const a = lines[i], b = lines[j];
    if (turnBetween(a.t, b.t) > .62) continue;
    const flip = Math.cos(a.t - b.t) < 0 ? -1 : 1, da = a.r - cx * Math.cos(a.t) - cy * Math.sin(a.t), db = flip * (b.r - cx * Math.cos(b.t) - cy * Math.sin(b.t));
    if (Math.abs(da - db) > small * .22) pairs.push([a, b]);
  }
  function side(p, q, mid) {                         // how much of this side is really there, and how the paper differs from the table
    const len = Math.hypot(q[0] - p[0], q[1] - p[1]), steps = Math.max(12, Math.min(48, Math.round(len / 6)));
    let nx = -(q[1] - p[1]) / len, ny = (q[0] - p[0]) / len;
    if ((mid[0] - p[0]) * nx + (mid[1] - p[1]) * ny < 0) { nx = -nx; ny = -ny; }        // towards the inside
    const normal = Math.atan2(ny, nx);
    let hit = 0, seen = 0, step = 0, compared = 0;
    for (let s = 1; s < steps; s++) {
      const x = p[0] + (q[0] - p[0]) * s / steps, y = p[1] + (q[1] - p[1]) * s / steps;
      if (x < 3 || y < 3 || x > w - 4 || y > h - 4) continue;
      seen++;
      for (let k = -2; k <= 2; k++) {
        const i = Math.round(y + ny * k) * w + Math.round(x + nx * k);
        if (edge[i] >= low * .7 && turnBetween(way[i], normal) < .35) { hit++; break; }
      }
      const xi = Math.round(x + nx * 6), yi = Math.round(y + ny * 6), xo = Math.round(x - nx * 6), yo = Math.round(y - ny * 6);
      if (xi >= 0 && yi >= 0 && xi < w && yi < h && xo >= 0 && yo >= 0 && xo < w && yo < h) { step += gray[yi * w + xi] - gray[yo * w + xo]; compared++; }
    }
    return {len, there: seen ? hit / seen : 0, inView: seen / (steps - 1), step: compared ? step / compared : 0};
  }
  let best = null, top = .8;
  for (let i = 0; i < pairs.length; i++) for (let j = i + 1; j < pairs.length; j++) {
    const [a, b] = pairs[i], [c, d] = pairs[j];
    if (turnBetween(a.t, c.t) < .9) continue;
    let q = [cross(a, c), cross(a, d), cross(b, d), cross(b, c)];
    if (q.some(p => !p || p[0] < -w * .06 || p[1] < -h * .06 || p[0] > w * 1.06 || p[1] > h * 1.06)) continue;
    let area = 0, bent = false;
    for (let k = 0; k < 4; k++) {
      const p = q[k], r = q[(k + 1) % 4], s = q[(k + 3) % 4];
      area += p[0] * r[1] - r[0] * p[1];
      const u = [r[0] - p[0], r[1] - p[1]], v = [s[0] - p[0], s[1] - p[1]], c = (u[0] * v[0] + u[1] * v[1]) / (Math.hypot(...u) * Math.hypot(...v) || 1);
      if (Math.abs(c) > .64) bent = true;
    }
    area = Math.abs(area) / 2 / n;
    if (bent || area < .1) continue;
    const mid = [(q[0][0] + q[1][0] + q[2][0] + q[3][0]) / 4, (q[0][1] + q[1][1] + q[2][1] + q[3][1]) / 4];
    const sides = [0, 1, 2, 3].map(k => side(q[k], q[(k + 1) % 4], mid)), round = sides.reduce((s, x) => s + x.len, 0);
    const least = Math.min(...sides.map(s => s.there));
    if (least < .3 || sides.some(s => s.inView < .5)) continue;
    const there = sides.reduce((s, x) => s + x.there * x.len, 0) / round;
    // Paper is mostly lighter than the table, but a dark heading or a photo can reach its edge.
    const step = sides.reduce((s, x) => s + Math.min(1, x.step > 0 ? x.step / 40 : -x.step / 55), 0) / 4;
    const score = there * .6 + least * .35 + step * .22 + Math.sqrt(area) * .6;
    if (score > top) { top = score; best = q; }
  }
  if (!best) return null;
  // A colored heading that reaches the edge looks like table. If both neighboring sides clearly go on
  // past the side we have, up to another edge, the sheet goes on too.
  for (let round = 0; round < 2; round++) {
    const mid = [0, 1].map(k => best.reduce((s, p) => s + p[k], 0) / 4);
    let more = null, most = .74;
    for (let k = 0; k < 4; k++) {
      const p = best[k], q = best[(k + 1) % 4], o = best[(k + 3) % 4], r = best[(k + 2) % 4], through = (a, b) => { const t = Math.atan2(b[0] - a[0], a[1] - b[1]); return {t, r: a[0] * Math.cos(t) + a[1] * Math.sin(t)}; };
      const own = through(p, q), left = through(o, p), right = through(r, q);
      for (const l of lines) {
        if (turnBetween(l.t, own.t) > .16) continue;
        const P = cross(l, left), Q = cross(l, right);
        if (!P || !Q || [P, Q].some(c => c[0] < 0 || c[1] < 0 || c[0] > w || c[1] > h)) continue;
        const on = (a, b, c) => ((c[0] - b[0]) * (b[0] - a[0]) + (c[1] - b[1]) * (b[1] - a[1])) / Math.hypot(b[0] - a[0], b[1] - a[1]), dl = on(o, p, P), dr = on(r, q, Q);
        if (Math.min(dl, dr) < 9 || dl > Math.hypot(p[0] - o[0], p[1] - o[1]) * .6) continue;
        const sure = Math.min(side(P, Q, mid).there, side(p, P, mid).there, side(q, Q, mid).there);
        if (sure > most) { most = sure; more = best.slice(); more[k] = P; more[(k + 1) % 4] = Q; }
      }
    }
    if (!more) break;
    best = more;
  }
  // Lines through the edge points themselves, more exact than the vote.
  const mid = [0, 1].map(k => best.reduce((s, p) => s + p[k], 0) / 4);
  const exact = best.map((p, k) => {
    const q = best[(k + 1) % 4], len = Math.hypot(q[0] - p[0], q[1] - p[1]), nx = -(q[1] - p[1]) / len, ny = (q[0] - p[0]) / len, normal = Math.atan2(ny, nx), pts = [];
    for (let s = 4; s < len - 4; s++) {
      const x = p[0] + (q[0] - p[0]) * s / len, y = p[1] + (q[1] - p[1]) * s / len;
      let f = 0, at = 0;
      for (let k = -4; k <= 4; k++) {
        const X = Math.round(x + nx * k), Y = Math.round(y + ny * k);
        if (X < 2 || Y < 2 || X > w - 3 || Y > h - 3) continue;
        const i = Y * w + X;
        if (edge[i] > f && edge[i] >= low * .7 && turnBetween(way[i], normal) < .3) { f = edge[i]; at = i; }
      }
      if (!f) continue;
      const X = at % w, Y = (at - X) / w, dx = Math.round(Math.cos(way[at])), dy = Math.round(Math.sin(way[at]));
      const before = force[at - dy * w - dx], after = force[at + dy * w + dx], bend = before - 2 * f + after, off = bend < 0 ? Math.max(-.5, Math.min(.5, .5 * (before - after) / bend)) : 0;
      pts.push([X + dx * off, Y + dy * off]);
    }
    const old = {t: normal, r: p[0] * Math.cos(normal) + p[1] * Math.sin(normal)};
    if (pts.length < 12) return old;
    let line = old, keep = pts;
    for (let round = 0; round < 3; round++) {
      const mx = keep.reduce((s, p) => s + p[0], 0) / keep.length, my = keep.reduce((s, p) => s + p[1], 0) / keep.length;
      let xx = 0, yy = 0, xy = 0;
      for (const [x, y] of keep) { xx += (x - mx) ** 2; yy += (y - my) ** 2; xy += (x - mx) * (y - my); }
      const t = Math.atan2(2 * xy, xx - yy) / 2 + Math.PI / 2;
      line = {t, r: mx * Math.cos(t) + my * Math.sin(t)};
      const near = pts.filter(([x, y]) => Math.abs(x * Math.cos(t) + y * Math.sin(t) - line.r) < 1.6 - round * .3);
      if (near.length < 12) break;
      keep = near;
    }
    return turnBetween(line.t, old.t) < .1 ? line : old;
  });
  const corners = exact.map((l, k) => cross(exact[(k + 3) % 4], l));
  const good = corners.every((c, k) => c && Math.hypot(c[0] - best[k][0], c[1] - best[k][1]) < 12) ? corners : best;
  good.sort((p, q) => Math.atan2(p[1] - mid[1], p[0] - mid[0]) - Math.atan2(q[1] - mid[1], q[0] - mid[0]));   // clockwise
  let start = 0;
  good.forEach((p, k) => { if (p[0] + p[1] < good[start][0] + good[start][1]) start = k; });
  return [0, 1, 2, 3].map(k => good[(start + k) % 4]).map(([x, y]) => [Math.max(0, Math.min(w, x + .5)), Math.max(0, Math.min(h, y + .5))]);
}

// -------------------------------------------------------- straightening ---
function flatten(src, w, h, [a, b, c, d], tw, th, trim = 0) {  // corners -> a rectangle of tw × th, `trim` = part cut off all around
  const dx1 = b[0] - c[0], dx2 = d[0] - c[0], sx = a[0] - b[0] + c[0] - d[0], dy1 = b[1] - c[1], dy2 = d[1] - c[1], sy = a[1] - b[1] + c[1] - d[1];
  const det = dx1 * dy2 - dx2 * dy1, g = (sx * dy2 - dx2 * sy) / det, k = (dx1 * sy - sx * dy1) / det;
  const m = [b[0] - a[0] + g * b[0], d[0] - a[0] + k * d[0], a[0], b[1] - a[1] + g * b[1], d[1] - a[1] + k * d[1], a[1]];
  const out = new Uint8ClampedArray(tw * th * 4);
  for (let y = 0, o = 0; y < th; y++) {
    const v = trim + (1 - 2 * trim) * (y + .5) / th;
    for (let x = 0; x < tw; x++, o += 4) {
      const u = trim + (1 - 2 * trim) * (x + .5) / tw, z = g * u + k * v + 1;
      const px = Math.max(0, Math.min(w - 1.001, (m[0] * u + m[1] * v + m[2]) / z - .5)), py = Math.max(0, Math.min(h - 1.001, (m[3] * u + m[4] * v + m[5]) / z - .5));
      const ix = px | 0, iy = py | 0, fx = px - ix, fy = py - iy, i = (iy * w + ix) * 4, j = i + w * 4;
      const A = (1 - fx) * (1 - fy), B = fx * (1 - fy), C = (1 - fx) * fy, D = fx * fy;
      out[o] = src[i] * A + src[i + 4] * B + src[j] * C + src[j + 4] * D;
      out[o + 1] = src[i + 1] * A + src[i + 5] * B + src[j + 1] * C + src[j + 5] * D;
      out[o + 2] = src[i + 2] * A + src[i + 6] * B + src[j + 2] * C + src[j + 6] * D;
      out[o + 3] = 255;
    }
  }
  return out;
}

// ---------------------------------------------------------- cleaning up ---
/* Divides by how light the empty paper is around each point, so shadows and yellow light go away. */
function clean(px, w, h, look) {
  const cell = Math.max(8, Math.round(Math.max(w, h) / 48)), gw = Math.ceil(w / cell), gh = Math.ceil(h / cell), paper = [0, 1, 2].map(() => new Float32Array(gw * gh)), light = new Float32Array(gw * gh);
  for (let gy = 0; gy < gh; gy++) for (let gx = 0; gx < gw; gx++) {
    const count = [0, 1, 2].map(() => new Uint32Array(256)), step = Math.max(1, Math.floor(cell / 14));
    let all = 0;
    for (let y = gy * cell; y < Math.min(h, (gy + 1) * cell); y += step) for (let x = gx * cell; x < Math.min(w, (gx + 1) * cell); x += step) {
      const i = (y * w + x) * 4; count[0][px[i]]++; count[1][px[i + 1]]++; count[2][px[i + 2]]++; all++;
    }
    for (let c = 0; c < 3; c++) { let left = all * .15, v = 255; while (v > 0 && (left -= count[c][v]) > 0) v--; paper[c][gy * gw + gx] = v; }
    light[gy * gw + gx] = paper[0][gy * gw + gx] * .3 + paper[1][gy * gw + gx] * .59 + paper[2][gy * gw + gx] * .11;
  }
  // Paper spreads out from the lightest spot: a shadow gets darker little by little, a picture or a
  // colored heading starts with a jump. What isn't paper goes by the paper around it.
  const ok = new Uint8Array(gw * gh), most = light.reduce((m, v) => Math.max(m, v), 1), own = paper.map(p => p.slice());
  const around = (i, f) => { const x = i % gw, y = (i - x) / gw; for (let v = Math.max(0, y - 1); v <= Math.min(gh - 1, y + 1); v++) for (let u = Math.max(0, x - 1); u <= Math.min(gw - 1, x + 1); u++) if (v !== y || u !== x) f(v * gw + u); };
  let grow = [];
  for (let i = 0; i < ok.length; i++) if (light[i] >= most * .94) { ok[i] = 1; grow.push(i); }
  for (let round = 0; round < 4 && grow.length; round++) {
    while (grow.length) { const i = grow.pop(); around(i, j => { if (!ok[j] && [0, 1, 2].every(c => own[c][j] > own[c][i] * .8)) { ok[j] = 1; grow.push(j); } }); }
    const full = ok.slice();
    for (let c = 0; c < 3; c++) for (let i = 0; i < ok.length; i++) if (ok[i]) paper[c][i] = own[c][i];
    for (let left = full.reduce((s, v) => s + !v, 0); left > 0;) {
      const now = full.slice();
      for (let i = 0; i < now.length; i++) if (!now[i]) {
        const sum = [0, 0, 0]; let near = 0;
        around(i, j => { if (now[j]) { near++; for (let c = 0; c < 3; c++) sum[c] += paper[c][j]; } });
        if (near) { for (let c = 0; c < 3; c++) paper[c][i] = sum[c] / near; full[i] = 1; left--; }
      }
    }
    // Paper on the other side of a wide picture isn't reached, but it's about as light.
    for (let i = 0; i < ok.length; i++) if (!ok[i] && [0, 1, 2].every(c => own[c][i] > paper[c][i] * .74)) { ok[i] = 1; grow.push(i); }
  }
  const smooth = paper.map(p => gw > 4 && gh > 4 ? blur(p, gw, gh) : p);
  // From dark ink to clean paper; black and white has a much steeper step.
  const curve = new Uint8Array(1024), [from, to] = look === 'bw' ? [.6, .78] : [.13, .9];
  for (let i = 0; i < 1024; i++) { const v = Math.max(0, Math.min(1, (i / 800 - from) / (to - from))); curve[i] = 255 * (look === 'bw' ? v : Math.pow(v, 1.1)); }
  for (let y = 0, i = 0; y < h; y++) {
    const gy = Math.max(0, Math.min(gh - 1.001, (y + .5) / cell - .5)), y0 = gy | 0, fy = gy - y0, below = y0 + 1 < gh ? gw : 0;
    for (let x = 0; x < w; x++, i += 4) {
      const gx = Math.max(0, Math.min(gw - 1.001, (x + .5) / cell - .5)), x0 = gx | 0, fx = gx - x0, g = y0 * gw + x0, right = x0 + 1 < gw ? 1 : 0;
      const at = p => (p[g] * (1 - fx) + p[g + right] * fx) * (1 - fy) + (p[g + below] * (1 - fx) + p[g + below + right] * fx) * fy;
      const r = px[i] / Math.max(24, at(smooth[0])), n = px[i + 1] / Math.max(24, at(smooth[1])), b = px[i + 2] / Math.max(24, at(smooth[2]));
      if (look === 'color') { px[i] = curve[Math.min(1023, r * 800 | 0)]; px[i + 1] = curve[Math.min(1023, n * 800 | 0)]; px[i + 2] = curve[Math.min(1023, b * 800 | 0)]; }
      else px[i] = px[i + 1] = px[i + 2] = curve[Math.min(1023, (r * .3 + n * .59 + b * .11) * 800 | 0)];
    }
  }
}

if (typeof self !== 'undefined' && typeof document === 'undefined') self.onmessage = e => {
  const m = e.data;
  try {
    if (m.do === 'find') { self.postMessage({id: m.id, corners: findPaper(m.data, m.w, m.h)}); return; }
    const out = flatten(m.data, m.w, m.h, m.corners, m.tw, m.th, m.trim);
    if (m.look !== 'photo') clean(out, m.tw, m.th, m.look);
    self.postMessage({id: m.id, data: out, w: m.tw, h: m.th}, [out.buffer]);
  } catch (error) { self.postMessage({id: m.id, error: String(error)}); }
};
