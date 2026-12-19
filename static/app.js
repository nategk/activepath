// Active Path app shell: tag page-to-page view transitions as forward (push) or back (pop),
// and give the app bar a hairline once the page scrolls. Loaded in <head> on every view.
(function () {
  const depth = u => { try { return /\/activepath\/?$/.test(new URL(u, location.href).pathname) ? 0 : 1; } catch (e) { return 1; } };
  const kind = (from, to, nav) => {
    if (depth(to) < depth(from)) return 'back';
    if (nav === 'traverse' && depth(to) <= depth(from) && from !== to) return 'back';
    return 'forward';
  };
  addEventListener('pageswap', e => {
    if (!e.viewTransition || !e.activation) return;
    e.viewTransition.types.add(kind(location.href, e.activation.entry.url, e.activation.navigationType));
  });
  addEventListener('pagereveal', e => {
    if (!e.viewTransition || !window.navigation || !navigation.activation || !navigation.activation.from) return;
    e.viewTransition.types.add(kind(navigation.activation.from.url, location.href, navigation.activation.navigationType));
  });
  addEventListener('DOMContentLoaded', () => {
    const bar = document.querySelector('.appbar'); if (!bar) return;
    const f = () => bar.classList.toggle('scrolled', scrollY > 4); addEventListener('scroll', f, {passive: true}); f();
  });
})();
