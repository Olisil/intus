/* Viztus marketing site (www.viztus.com, Webflow). Language support without Webflow Localization:
   Swedish lives at "/", English at "/en" (a real page, crawlable, with hreflang in the page head).
   This script only (1) sets <html lang>, (2) renders the SV | EN switcher using the site's own
   .v-theme-toggle class so it follows the design system, (3) remembers an explicit choice,
   (4) translates the few strings that live inside inline SVG on /en. */
(function () {
  'use strict';
  var KEY = 'viztus-lang';
  var path = location.pathname.replace(/\/+$/, '');
  /* Legal pages exist in both languages under different slugs; map each to its counterpart. */
  var PAIR = { '/integritet': ['sv', '/integritet', '/privacy'], '/villkor': ['sv', '/villkor', '/terms'],
               '/privacy': ['en', '/integritet', '/privacy'], '/terms': ['en', '/villkor', '/terms'] };
  var pair = PAIR[path] || null;
  var lang = pair ? pair[0] : (path === '/en' ? 'en' : 'sv');
  var root = document.documentElement;
  root.lang = lang;

  function get() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }
  function set(v) { try { localStorage.setItem(KEY, v); } catch (e) {} }

  /* An explicit earlier choice of English sends a returning visitor from "/" to "/en".
     Never based on browser language, so crawlers and first-time visitors always get the page they asked for. */
  if (lang === 'sv' && get() === 'en' && path === '' && !/[?&]lang=sv\b/.test(location.search)) {
    location.replace('/en' + location.hash); return;
  }
  if (/[?&]lang=sv\b/.test(location.search)) set('sv');

  var SVG = {
    'Vardagsrummet': 'Living room', '360-foto': '360 photo', 'Dator': 'Computer', 'Mobil': 'Mobile', 'Lätt': 'Light', 'Hög': 'High',
    'Trådmodell av ett hus med gångvägen genom rummen': 'Wireframe of a house with the walking path through the rooms',
    'Trådmodell av en människa som ser sig omkring': 'Wireframe of a person looking around'
  };

  var css = '' +
    '.vz-lang{display:inline-flex;align-items:center;gap:4px;margin-right:8px}' +
    '.vz-lang .vz-lang-btn{width:auto;min-width:36px;padding:0 10px;font:500 13px/1 Inter,system-ui,sans-serif;letter-spacing:.04em;text-decoration:none;opacity:.6;transition:opacity 200ms ease,background-color 200ms ease}' +
    '.vz-lang .vz-lang-btn:hover,.vz-lang .vz-lang-btn:focus-visible{opacity:1}' +
    '.vz-lang .vz-lang-btn[aria-current="page"]{opacity:1;background-color:color-mix(in srgb,currentColor 10%,transparent);cursor:default}' +
    '.vz-lang-float{position:fixed;right:12px;bottom:12px;z-index:50}';
  var st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);

  function mk(code, label, href, name) {
    var a = document.createElement('a');
    a.className = 'v-theme-toggle vz-lang-btn';
    a.href = href; a.textContent = label;
    a.setAttribute('hreflang', code); a.setAttribute('lang', code); a.setAttribute('title', name);
    a.setAttribute('aria-label', name);
    if (code === lang) a.setAttribute('aria-current', 'page');
    a.addEventListener('click', function (e) {
      if (code === lang) { e.preventDefault(); return; }
      set(code);
    });
    return a;
  }

  function init() {
    if (!document.querySelector('.vz-lang')) {
      var box = document.createElement('div');
      box.className = 'vz-lang'; box.setAttribute('role', 'group'); box.setAttribute('aria-label', lang === 'en' ? 'Language' : 'Språk');
      box.appendChild(mk('sv', 'SV', pair ? pair[1] : '/?lang=sv', 'Svenska'));
      box.appendChild(mk('en', 'EN', pair ? pair[2] : '/en', 'English'));
      var t = document.querySelector('[data-theme-toggle]');
      if (t && t.parentNode) t.parentNode.insertBefore(box, t);
      else { box.classList.add('vz-lang-float'); document.body.appendChild(box); }
    }
    if (lang === 'en') {
      var logos = document.querySelectorAll('a[href="/"]');
      for (var i = 0; i < logos.length; i++) if (!logos[i].closest('.vz-lang')) logos[i].setAttribute('href', '/en');
      var w = document.createTreeWalker(document.body, 5, null), n;
      while ((n = w.nextNode())) {
        if (n.nodeType === 3) {
          if (n.parentNode && /^(script|style)$/i.test(n.parentNode.nodeName)) continue;
          var k = n.nodeValue.replace(/\s+/g, ' ').trim();
          if (SVG[k] && n.parentNode && n.parentNode.closest && n.parentNode.closest('svg')) n.nodeValue = SVG[k];
        } else if (n.getAttribute) {
          var al = n.getAttribute('aria-label'); if (al && SVG[al]) n.setAttribute('aria-label', SVG[al]);
        }
      }
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
  window.viztusLang = { get: function () { return lang; } };
})();
