/* Viztus marketing site (www.viztus.com, Webflow): language switch without Webflow Localization.
   Swedish is the page itself; other languages are looked up by the Swedish text.
   Add a language: add an entry to LANGS and a dictionary below with the same Swedish keys. */
(function () {
  'use strict';
  var KEY = 'viztus-lang', DEFAULT = 'sv';
  var LANGS = { sv: 'SV', en: 'EN' };

  var T = {
    en: {
      /* header + footer */
      'Så fungerar det': 'How it works', 'Upplevelsen': 'The experience', 'Statistik': 'Statistics', 'Frågor': 'Questions',
      'Logga in': 'Log in', 'Testa betan': 'Try the beta',
      'Visningar man kan gå runt i.': 'Viewings you can walk around in.', 'Företaget': 'Company', 'Kontakt': 'Contact', 'Juridik': 'Legal',
      'Integritet': 'Privacy', 'Villkor': 'Terms', 'Personuppgifter': 'Personal data',
      '© 2026 Viztus · En tjänst från Nassau, gjord i Stockholm': '© 2026 Viztus · A service from Nassau, made in Stockholm',
      'Beta · Öppnas stegvis': 'Beta · Opening gradually',
      /* page */
      'Beta för mäklare': 'Beta for real estate agents',
      'Kliv in före visningen.': 'Step inside before the viewing.',
      'Viztus gör bostaden till en 3D-visning som spekulanten går runt helt fritt i virtuellt, i mobilen eller på datorn.': 'Viztus turns the home into a 3D viewing that prospective buyers walk through freely, virtually, on their phone or computer.',
      'Ingen app. Bara en länk.': 'No app. Just a link.',
      'Så produceras en virtuell visning.': 'How a virtual viewing is produced.',
      'Från inspelning till färdig länk i tre steg.': 'From recording to finished link in three steps.',
      '360-video': '360 video', 'Molnet': 'The cloud', 'Visning': 'Viewing',
      'Spela in 360-video': 'Record 360 video',
      'Gå genom bostaden med en 360-kamera och filma hela vägen. Kameran fångar allt runt omkring medan du går.': 'Walk through the home with a 360 camera and film all the way. The camera captures everything around you as you walk.',
      'Molnet gör resten': 'The cloud does the rest',
      'Filmen laddas upp och bearbetas automatiskt i molnet, från början till slut.': 'The video is uploaded and processed automatically in the cloud, from start to finish.',
      'Bearbetas i molnet': 'Processing in the cloud',
      'Visningen är klar att dela': 'The viewing is ready to share',
      'En länk i annonsen räcker. Visningen öppnas i mobilen eller på datorn.': 'A link in the listing is enough. The viewing opens on mobile or computer.',
      'Professionella 360-foton kan vara med': 'Professional 360 photos can be included',
      'De visas som hotspots i visningen och placeras ut helt automatiskt.': 'They appear as hotspots in the viewing and are placed fully automatically.',
      'Här kliver spekulanten in.': 'This is where the buyer steps in.',
      'Egen takt, egen väg och valfri skärm.': 'Their own pace, their own path and any screen.',
      'Öppnas med en länk': 'Opens with a link',
      'Fungerar i webbläsaren på dator, surfplatta och mobil.': 'Works in the browser on computer, tablet and mobile.',
      'Gå fritt och titta där du vill': 'Walk freely and look where you want',
      'Tangenter och mus på datorn, skärmkontroll för rörelse och AR-vridning av mobilen.': 'Keyboard and mouse on computer, on-screen controls for movement and AR-style turning of the phone.',
      'Hitta rätt direkt': 'Find the right place instantly',
      'Välj ett rum i planritningen så är du där.': 'Pick a room in the floor plan and you are there.',
      'Mät i rummet': 'Measure in the room',
      'Välj två punkter och läs av måttet.': 'Pick two points and read off the measurement.',
      'Anpassning efter bandbredd': 'Adapts to bandwidth',
      'Välj lätt eller hög kvalitet efter uppkopplingen.': 'Choose light or high quality depending on your connection.',
      'Stanna vid en hotspot': 'Stop at a hotspot',
      'Öppna ett 360-foto och se dig om i rummet.': 'Open a 360 photo and look around the room.',
      'Se vad som väcker intresse.': 'See what sparks interest.',
      'Besöksstatistiken från Probe visar vilka rutter spekulanterna tar och åt vilket håll de tittar. Det hjälper både mäklare och säljare att förstå intresset.': 'Visitor statistics from Probe show which routes prospective buyers take and which way they look. It helps both agents and sellers understand the interest.',
      'Rutter': 'Routes', 'Blickriktning': 'Gaze direction',
      'Bra att veta.': 'Good to know.',
      'Kan jag se en visning?': 'Can I see a viewing?',
      'Inte öppet än. Hemmen är privata. Hör av dig så berättar vi mer.': 'Not open yet. The homes are private. Get in touch and we will tell you more.',
      'Vad betyder beta?': 'What does beta mean?',
      'Att tjänsten fungerar men att vi fortfarande optimerar och utvecklar. Vi släpper in några i taget.': 'That the service works but we are still optimising and developing it. We let in a few at a time.',
      'Vad kostar det?': 'What does it cost?',
      'Priset är inte satt än. Tjänsten behöver testas ihop med CMS-system med skarpa objekt först.': 'The price is not set yet. The service first needs to be tested together with CMS systems using live listings.',
      'Vem ligger bakom?': 'Who is behind it?',
      'Nassau, en designstudio i Stockholm, som även gör besöksstatistiktjänsten Probe.': 'Nassau, a design studio in Stockholm, which also makes the visitor statistics service Probe.',
      'Vill du testa på ett objekt?': 'Want to try it on a property?',
      'Berätta kort om bostaden, så hör vi av oss.': 'Tell us briefly about the home and we will get back to you.',
      'Mejla oss': 'Email us',
      /* drawings */
      'Vardagsrummet': 'Living room', '360-foto': '360 photo', 'Dator': 'Computer', 'Mobil': 'Mobile', 'Lätt': 'Light', 'Hög': 'High',
      'Trådmodell av ett hus med gångvägen genom rummen': 'Wireframe of a house with the walking path through the rooms',
      'Trådmodell av en människa som ser sig omkring': 'Wireframe of a person looking around',
      /* head */
      'Viztus – 3D-visningar av bostäder för mäklare': 'Viztus – 3D viewings of homes for real estate agents',
      'Viztus gör bostaden till en 3D-visning som spekulanten går runt helt fritt i virtuellt, i mobilen eller på datorn. Beta för mäklare, en tjänst från Nassau.': 'Viztus turns a home into a 3D viewing that prospective buyers walk through freely and virtually, on mobile or computer. Beta for real estate agents, a service from Nassau.'
    }
  };

  var ATTRS = ['aria-label', 'title', 'alt', 'placeholder'];
  var cur = DEFAULT, root = document.documentElement;
  var origText = new WeakMap();

  function norm(s) { return s.replace(/\s+/g, ' ').trim(); }
  function stored() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }
  function save(l) { try { localStorage.setItem(KEY, l); } catch (e) {} }
  function pick() {
    var q = null; try { q = new URLSearchParams(location.search).get('lang'); } catch (e) {}
    if (q && LANGS[q]) return q;
    var s = stored(); if (s && LANGS[s]) return s;
    var n = (navigator.languages && navigator.languages[0]) || navigator.language || 'sv';
    return /^sv|^nb|^no|^da|^fi/i.test(n) ? 'sv' : 'en';
  }

  function tr(text, lang) { var d = T[lang]; return d ? d[norm(text)] : undefined; }

  function textNode(n, lang) {
    var o = origText.get(n);
    if (o === undefined) { o = n.nodeValue; if (!norm(o)) return; origText.set(n, o); }
    if (lang === DEFAULT) { if (n.nodeValue !== o) n.nodeValue = o; return; }
    var t = tr(o, lang);
    if (t === undefined) return;
    var m = /^(\s*)[\s\S]*?(\s*)$/.exec(o);
    n.nodeValue = m[1] + t + m[2];
  }

  function attrs(el, lang) {
    for (var i = 0; i < ATTRS.length; i++) {
      var a = ATTRS[i]; if (!el.hasAttribute || !el.hasAttribute(a)) continue;
      var k = 'data-vz-o-' + a, o = el.getAttribute(k);
      if (o === null) { o = el.getAttribute(a); el.setAttribute(k, o); }
      if (lang === DEFAULT) { el.setAttribute(a, o); continue; }
      var t = tr(o, lang); if (t !== undefined) el.setAttribute(a, t);
    }
  }

  function walk(node, lang) {
    if (node.nodeType === 3) { textNode(node, lang); return; }
    if (node.nodeType !== 1) return;
    var tag = node.nodeName.toLowerCase(); if (tag === 'script' || tag === 'style') return;
    attrs(node, lang);
    var w = document.createTreeWalker(node, 5 /* elements + text */, null), n;
    while ((n = w.nextNode())) {
      if (n.nodeType === 3) { if (n.parentNode && /^(script|style)$/i.test(n.parentNode.nodeName)) continue; textNode(n, lang); }
      else attrs(n, lang);
    }
  }

  function head(lang) {
    var els = document.querySelectorAll('title,meta[name="description"],meta[property="og:title"],meta[property="og:description"],meta[name="twitter:title"],meta[name="twitter:description"]');
    for (var i = 0; i < els.length; i++) {
      var el = els[i], isT = el.nodeName === 'TITLE', cur_ = isT ? el.textContent : el.getAttribute('content');
      var o = el.getAttribute('data-vz-o'); if (o === null) { o = cur_ || ''; el.setAttribute('data-vz-o', o); }
      var v = lang === DEFAULT ? o : (tr(o, lang) !== undefined ? tr(o, lang) : o);
      if (isT) el.textContent = v; else el.setAttribute('content', v);
    }
  }

  function updateButtons() {
    var other = cur === 'sv' ? 'en' : 'sv';
    var bs = document.querySelectorAll('[data-vz-lang]');
    for (var i = 0; i < bs.length; i++) {
      bs[i].textContent = LANGS[other];
      bs[i].setAttribute('aria-label', other === 'en' ? 'Switch to English' : 'Byt till svenska');
      bs[i].setAttribute('lang', other);
    }
  }

  var busy = false;
  function apply(lang) {
    busy = true; cur = lang; root.lang = lang;
    walk(document.body, lang); head(lang); updateButtons();
    root.classList.remove('vz-pending');
    setTimeout(function () { busy = false; }, 0);
  }

  function button() {
    if (document.querySelector('[data-vz-lang]')) return;
    var t = document.querySelector('[data-theme-toggle]');
    var b = document.createElement('button');
    b.type = 'button'; b.setAttribute('data-vz-lang', '');
    b.style.cssText = 'font:500 13px Inter,sans-serif;letter-spacing:.04em;background:none;border:1px solid var(--_theme---text-muted,#888);color:var(--_theme---text-muted,#888);border-radius:6px;padding:4px 8px;margin:0 8px;cursor:pointer;line-height:1';
    b.addEventListener('click', function () { var n = cur === 'sv' ? 'en' : 'sv'; save(n); apply(n); });
    if (t && t.parentNode) t.parentNode.insertBefore(b, t);
    else { b.style.cssText += ';position:fixed;right:12px;bottom:12px;z-index:50;background:var(--_theme---background,#fff)'; document.body.appendChild(b); }
  }

  function init() {
    button(); apply(pick());
    if (window.MutationObserver) {
      new MutationObserver(function (muts) {
        if (busy || cur === DEFAULT) { if (!document.querySelector('[data-vz-lang]')) button(); return; }
        busy = true;
        for (var i = 0; i < muts.length; i++) for (var j = 0; j < muts[i].addedNodes.length; j++) walk(muts[i].addedNodes[j], cur);
        updateButtons(); setTimeout(function () { busy = false; }, 0);
      }).observe(document.body, { childList: true, subtree: true });
    }
  }

  window.viztusLang = { set: function (l) { if (LANGS[l]) { save(l); apply(l); } }, get: function () { return cur; } };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
  setTimeout(function () { root.classList.remove('vz-pending'); }, 2000);
})();
