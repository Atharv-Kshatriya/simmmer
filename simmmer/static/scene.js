/* The camera flight on the landing page, and the smoke over every skyline.
   The city is a set of finished pictures. Scrolling picks the picture; this file draws the sky
   and the name behind it, and the smoke in front of it. Without this file a still picture stays. */
(() => {
  'use strict';
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches || !!(navigator.connection && navigator.connection.saveData);
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v)), ease = p => p * p * (3 - 2 * p), mix = (a, b, p) => a + (b - a) * p;
  const picture = url => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url; });

  // ---- smoke: 40 looping pictures in one 8 x 5 sheet; the chimney sits at (.3, 1) of each
  const PW = 224, PH = 420;
  let sheet = null, sheetAsked = false;
  const smoke = (c, x, y, h, time, alpha) => {
    if (!sheet || h < 6) return;
    const k = calm ? 7 : Math.floor(time * 14) % 40, w = h * PW / PH;
    c.globalAlpha = alpha; c.drawImage(sheet, (k % 8) * PW, Math.floor(k / 8) * PH, PW, PH, x - w * .3, y - h * .995, w, h); c.globalAlpha = 1;
  };
  const askSheet = (url, then) => { if (!sheetAsked) { sheetAsked = true; picture(url).then(i => { sheet = i; then(); }, () => {}); } };
  const loop = (el, draw) => {            // runs only while the element is on screen
    let on = false, id = 0;
    const tick = now => { id = 0; if (!on) return; draw(now / 1000); if (!calm) id = requestAnimationFrame(tick); };
    const wake = () => { if (on && !id) id = requestAnimationFrame(tick); };
    new IntersectionObserver(l => { on = l[l.length - 1].isIntersecting; wake(); }, { rootMargin: '15%' }).observe(el);
    return wake;
  };
  const fit = (canvas, most) => {
    const r = canvas.getBoundingClientRect(), d = Math.min(devicePixelRatio || 1, most), w = Math.round(r.width * d), h = Math.round(r.height * d);
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    return { w, h, d };
  };

  // ---- a still skyline with smoke on it: data-smoke is a list of [x, y, height] as parts of the picture
  document.querySelectorAll('canvas[data-smoke]').forEach(cv => {
    const spots = JSON.parse(cv.dataset.smoke), img = cv.parentElement.querySelector('img'), c = cv.getContext('2d');
    const wake = loop(cv, time => {
      const { w, h } = fit(cv, 1.5), iw = img.naturalWidth, ih = img.naturalHeight; if (!iw) return;
      const s = Math.max(w / iw, h / ih), at = getComputedStyle(img).objectPosition.split(' ').map(v => parseFloat(v) / 100);
      c.clearRect(0, 0, w, h);
      spots.forEach(([x, y, k], i) => smoke(c, (w - iw * s) * at[0] + x * iw * s, (h - ih * s) * at[1] + y * ih * s, k * ih * s, time + i * 1.7, i ? .5 : .85));
    });
    askSheet(cv.dataset.sheet, wake); img.addEventListener('load', wake); addEventListener('resize', wake);
  });

  // ---- the flight
  const cv = document.querySelector('canvas[data-flight]'); if (!cv) return;
  const stage = cv.parentElement, c = cv.getContext('2d'), mark = stage.querySelector('.mark'), stops = [...document.querySelectorAll('[data-stop]')], v = cv.dataset.v;
  const tall = innerWidth / innerHeight < .8, dir = `${cv.dataset.flight}/${tall ? 'tall' : 'wide'}`, N = tall ? 81 : 121, name = i => `${dir}/${String(i).padStart(3, '0')}.webp?v=${v}`;
  const files = new Array(N).fill(null), ready = new Map();                // compressed files, and the few pictures unpacked near the camera
  let vents = [], anchors = [], cam = null, drawn = -1, want = 0, px = 0, py = 0, tx = 0, ty = 0, dirty = true, word = null, shown = false;

  const unpack = i => {
    if (ready.has(i) || !files[i]) return;
    ready.set(i, null);
    createImageBitmap(files[i]).then(b => { ready.set(i, b); dirty = true; wake(); }, () => ready.delete(i));
  };
  const near = f => {                                                     // the closest picture we have, and keep its neighbours unpacked
    const i = Math.round(f); let best = null, gap = 1e9;
    for (let k = i - 7; k <= i + 7; k++) if (k >= 0 && k < N) unpack(k);
    for (let k = 1; k < N && !files[i]; k++) { if (files[i - k]) { unpack(i - k); break; } if (files[i + k]) { unpack(i + k); break; } }
    for (const [k, b] of ready) { const g = Math.abs(k - f); if (b && g < gap) { gap = g; best = b; } }
    for (const [k, b] of ready) if (b && b !== best && Math.abs(k - f) > 26) { b.close(); ready.delete(k); }
    return best;
  };
  const measure = () => {
    const mid = innerHeight / 2;
    anchors = stops.map((el, i) => { const r = el.getBoundingClientRect(); return [i ? r.top + scrollY + r.height / 2 - mid : 0, +el.dataset.stop * (N - 1)]; });
    word = null; dirty = true;
  };
  const target = () => {
    const y = scrollY; let k = 0; while (k < anchors.length - 2 && y > anchors[k + 1][0]) k++;
    const [a, b] = [anchors[k], anchors[k + 1]], p = clamp((y - a[0]) / Math.max(1, b[0] - a[0]), 0, 1);
    return calm ? (p < .5 ? a[1] : b[1]) : mix(a[1], b[1], ease(clamp((p - .1) / .8, 0, 1)));      // the camera rests a little at each stop
  };
  const paintWord = d => {                                                // the name from the logo, drawn once and then waved like hot air
    const r = mark.getBoundingClientRect(), s = stage.getBoundingClientRect(), b = mark.viewBox.baseVal, k = r.width * d / b.width, o = document.createElement('canvas'), g = o.getContext('2d');
    o.width = Math.ceil(b.width * k); o.height = Math.ceil(b.height * k); g.scale(k, k); g.translate(-b.x, -b.y);
    g.fillStyle = getComputedStyle(mark).color; g.fill(new Path2D(mark.querySelector('path').getAttribute('d')));
    return { o, x: (r.left - s.left) * d, y: (r.top - s.top) * d };
  };
  const SKY = [[[172, 30, 10], [236, 78, 22], [255, 178, 84]], [[52, 13, 10], [136, 34, 18], [240, 112, 44]]];

  const draw = time => {
    if (!anchors.length) return;
    want = target(); cam = cam === null || calm ? want : cam + (want - cam) * .13; if (Math.abs(want - cam) < .02) cam = want;
    tx += (px - tx) * .06; ty += (py - ty) * .06;
    const t = cam / (N - 1), open = 1 - ease(clamp(t / .13, 0, 1)), sky = t < .17 || t > .8;
    if (!sky && !dirty && cam === drawn) return;
    const { w, h, d } = fit(cv, 1.6), pic = near(cam); if (!pic) return;
    dirty = false; drawn = cam;
    const s = Math.max(w / pic.width, h / pic.height) * (1 + .012 * open), iw = pic.width * s, ih = pic.height * s;
    const x = (w - iw) * (tall ? .5 : .62) - tx * 7 * d, y = (h - ih) * .5 + open * h * (tall ? .16 : .13) - ty * 4 * d;
    if (sky) {
      const e = ease(clamp((t - .35) / .5, 0, 1)), g = c.createLinearGradient(0, 0, 0, y + ih * .42), col = k => `rgb(${SKY[0][k].map((a, i) => Math.round(mix(a, SKY[1][k][i], e))).join()})`;
      g.addColorStop(0, col(0)); g.addColorStop(.5, col(1)); g.addColorStop(1, col(2)); c.fillStyle = g; c.fillRect(0, 0, w, h);
      if (open > .01) {
        if (!word) word = paintWord(d);
        const o = word.o, step = Math.max(2, Math.round(3 * d)), lift = (1 - open) * h * .12; c.globalAlpha = clamp(open * 1.6, 0, 1);
        for (let r = 0; r < o.height; r += step) {
          const q = r / o.height, a = calm ? 0 : (.35 + q * q * 2.6) * d, dx = a * (Math.sin(r / d * .085 - time * 3.1) + .6 * Math.sin(r / d * .21 - time * 5.3));
          c.drawImage(o, 0, r, o.width, step, word.x + dx + tx * 16 * d, word.y + r - lift + ty * 9 * d, o.width, step);
        }
        c.globalAlpha = 1;
      }
    }
    c.drawImage(pic, x, y, iw, ih);
    if (sky && vents.length) {
      const i = clamp(cam, 0, N - 1), a = vents[Math.floor(i)], b = vents[Math.ceil(i)], f = i % 1, night = t > .5 ? .62 : 1;
      Object.keys(a).forEach((k, n) => { if (a[k] && b[k]) { const at = a[k].map((q, j) => mix(q, b[k][j], f)); smoke(c, x + at[0] * iw, y + at[1] * ih, at[2] * ih * (n ? 6.5 : 25), time + n * 1.7, (n ? .5 : .95) * night); } });
    }
    if (!shown) { shown = true; stage.classList.add('live'); }
  };
  const wake = loop(stage, draw);

  // Load the four stops first, then ever finer steps between them, so an early scroll already moves.
  const order = [], seen = new Set(), add = i => { if (i >= 0 && i < N && !seen.has(i)) { seen.add(i); order.push(i); } };
  stops.forEach(el => add(Math.round(+el.dataset.stop * (N - 1))));
  if (!calm) for (const k of [12, 6, 3, 1]) for (let i = 0; i < N; i += k) add(i);
  const next = () => { const i = order.shift(); if (i === undefined) return; fetch(name(i)).then(r => (r.ok ? r.blob() : Promise.reject())).then(b => { files[i] = b; dirty = true; wake(); }, () => {}).then(next); };
  fetch(`${dir}/vents.json?v=${v}`).then(r => r.json()).then(j => { vents = j; }, () => {});
  measure(); next(); next(); next(); next();
  askSheet(cv.dataset.sheet, wake);
  if (document.fonts) document.fonts.ready.then(() => { measure(); wake(); });
  addEventListener('resize', () => { measure(); wake(); }); addEventListener('load', () => { measure(); wake(); }); addEventListener('scroll', wake, { passive: true });
  if (!calm && matchMedia('(pointer: fine)').matches) addEventListener('pointermove', e => { px = e.clientX / innerWidth * 2 - 1; py = e.clientY / innerHeight * 2 - 1; }, { passive: true });
})();
