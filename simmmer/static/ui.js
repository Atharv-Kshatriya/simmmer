/* Small behaviours shared by every page: copy, show/hide, and pictures that drift inside their frames. */
(() => {
  'use strict';
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  document.addEventListener('click', e => {
    const copy = e.target.closest('[data-copy]');
    if (copy) {
      const src = document.getElementById(copy.dataset.copy), was = copy.textContent;
      navigator.clipboard.writeText(src.value || src.innerText).then(
        () => { copy.textContent = 'Copied'; setTimeout(() => { copy.textContent = was; }, 1600); },
        () => { copy.textContent = 'Copy failed: select the text by hand'; });
    }
    const show = e.target.closest('[data-show]');
    if (show) {
      const f = document.getElementById(show.dataset.show), hidden = f.type === 'password';
      f.type = hidden ? 'text' : 'password';
      show.textContent = hidden ? 'Hide' : 'Show';
      show.setAttribute('aria-pressed', hidden);
    }
  });
  if (calm) return;
  // Pictures marked data-drift move slower than the page, like a view through a window.
  const drift = [...document.querySelectorAll('[data-drift]')], seen = new Set();
  if (!drift.length) return;
  const move = () => seen.forEach(el => {
    const r = el.parentElement.getBoundingClientRect(), p = (r.top + r.height / 2 - innerHeight / 2) / (innerHeight + r.height);
    el.style.transform = `translate3d(0,${(-p * 13).toFixed(2)}%,0) scale(1.14)`;
  });
  let id = 0; const ask = () => { if (!id) id = requestAnimationFrame(() => { id = 0; move(); }); };
  const io = new IntersectionObserver(l => { l.forEach(e => (e.isIntersecting ? seen.add(e.target.querySelector(':scope > [data-drift]')) : seen.delete(e.target.querySelector(':scope > [data-drift]')))); ask(); }, { rootMargin: '10%' });
  drift.forEach(el => io.observe(el.parentElement));
  addEventListener('scroll', ask, { passive: true }); addEventListener('resize', ask);
})();
