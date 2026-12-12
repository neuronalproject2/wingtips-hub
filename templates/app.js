// Petit confort côté navigateur. Le site reste entièrement lisible sans JavaScript.
(function () {
  var store = {
    get: function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  };

  // Mémorise la langue d'interface choisie dans le menu du haut
  document.querySelectorAll('[data-ui-lang]').forEach(function (a) {
    a.addEventListener('click', function () { store.set('wingtips-ui-lang', a.dataset.uiLang); });
  });

  // Filtre texte et filtre de langue des articles
  var q = document.getElementById('q'), alang = document.getElementById('alang');
  var cards = Array.prototype.slice.call(document.querySelectorAll('.card'));
  var norm = function (s) { return s.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, ''); };
  cards.forEach(function (c) { c._t = norm(c.textContent); });
  if (alang) alang.value = store.get('wingtips-article-lang') || '';
  function apply() {
    var terms = q ? norm(q.value).split(/\s+/).filter(Boolean) : [];
    var l = alang ? alang.value : '';
    cards.forEach(function (c) {
      var ok = (!l || c.dataset.lang === l) && terms.every(function (t) { return c._t.indexOf(t) !== -1; });
      c.classList.toggle('hidden', !ok);
    });
  }
  if (q) q.addEventListener('input', apply);
  if (alang) alang.addEventListener('change', function () { store.set('wingtips-article-lang', alang.value); apply(); });
  apply();

  // Badge « nouveau » : articles publiés depuis la visite précédente
  var last = store.get('wingtips-last-visit'), label = document.body.dataset.new || 'new';
  if (last) cards.forEach(function (c) {
    var t = c.querySelector('time');
    if (t && new Date(t.getAttribute('datetime')) > new Date(last)) {
      var b = document.createElement('span'); b.className = 'badge'; b.textContent = label;
      c.querySelector('.meta').prepend(b);
    }
  });
  store.set('wingtips-last-visit', new Date().toISOString());

  // Rubriques de liens : on retient celles que vous avez ouvertes ou fermées
  document.querySelectorAll('.side details.sec').forEach(function (d, i) {
    var k = 'wingtips-sec-' + i, v = store.get(k);
    if (v !== null) d.open = v === '1';
    else if (window.matchMedia('(max-width: 900px)').matches) d.open = false;
    d.addEventListener('toggle', function () { store.set(k, d.open ? '1' : '0'); });
  });

  // Vignettes qui ne se chargent pas
  document.querySelectorAll('.card img').forEach(function (img) {
    var drop = function () { img.remove(); };
    if (img.complete && img.naturalWidth === 0) drop(); else img.addEventListener('error', drop);
  });

  // QR code de don (bibliothèque qrcodejs chargée seulement si activée dans config.toml)
  window.addEventListener('load', function () {
    document.querySelectorAll('[data-qr]').forEach(function (el) {
      if (!window.QRCode) { var n = el.nextElementSibling; if (n && n.tagName === 'SMALL') n.remove(); el.remove(); return; }
      new QRCode(el, { text: el.dataset.qr, width: 120, height: 120, colorDark: '#14202e', colorLight: '#ffffff' });
    });
  });
})();
