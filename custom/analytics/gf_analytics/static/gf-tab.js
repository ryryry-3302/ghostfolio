// Injected into Ghostfolio's pages by the gateway: adds an "Analytics" tab next to "Accounts"
// (desktop top bar and the mobile menu). Clones Ghostfolio's own element so it looks native;
// it is a plain link (full page load), so Angular's router is not involved.
(() => {
  'use strict';
  const HREF = '/analytics/';
  const lang = location.pathname.split('/')[1];
  if (/^[a-z]{2}$/.test(lang)) {
    try { localStorage.setItem('gfa-lang', lang); } catch (_) { /* storage disabled */ }
  }

  const isAccounts = (a) => {
    try { return /\/accounts\/?$/.test(new URL(a.getAttribute('href') || '', location.href).pathname); }
    catch (_) { return false; }
  };

  function relabel(el) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node;
    let done = false;
    while ((node = walker.nextNode())) {
      if (!done && node.nodeValue.trim()) { node.nodeValue = 'Analytics'; done = true; } else if (done) node.nodeValue = '';
    }
  }

  function addAfter(anchor, wrapper, id) {
    if (document.getElementById(id)) return;
    const clone = wrapper.cloneNode(true);
    clone.id = id;
    const a = clone.matches('a') ? clone : clone.querySelector('a');
    a.setAttribute('href', HREF);
    a.classList.remove('fw-bold', 'text-decoration-underline', 'active');
    a.removeAttribute('aria-current');
    relabel(a);
    wrapper.after(clone);
  }

  function ensure() {
    for (const a of document.querySelectorAll('mat-toolbar li > a')) {
      if (isAccounts(a)) { addAfter(a, a.parentElement, 'gfa-tab'); break; }
    }
    for (const a of document.querySelectorAll('.mat-mdc-menu-panel a[mat-menu-item], .mat-mdc-menu-panel a.mat-mdc-menu-item')) {
      if (isAccounts(a)) { addAfter(a, a, 'gfa-menu-tab'); break; }
    }
  }

  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; ensure(); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  ensure();
})();
