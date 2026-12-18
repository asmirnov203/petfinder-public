/* Small helpers for a site used on phones, often on a weak connection. */
/* No inline scripts or onclick= anywhere (the Content-Security-Policy forbids them): pages carry data-* attributes
   and this file wires them up. It is loaded at the end of every page. */
window.PF = (() => {
  let strings = {};
  try { strings = JSON.parse(document.getElementById('pf-t').textContent); } catch (e) {}
  const T = (k) => strings[k] || k;
  const store = {
    get() { try { return JSON.parse(localStorage.getItem('pf_reports') || '[]'); } catch (e) { return []; } },
    set(list) { try { localStorage.setItem('pf_reports', JSON.stringify(list.slice(0, 10))); } catch (e) {} },
  };

  // Downscale in the browser: a 5 MB phone photo becomes ~300 KB, which matters
  // on a weak mobile network. Re-drawing on a canvas also drops EXIF/GPS.
  async function shrink(file) {
    try {
      const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
      const s = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
      const c = document.createElement('canvas');
      c.width = Math.round(bmp.width * s); c.height = Math.round(bmp.height * s);
      c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
      const blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.85));
      return blob ? new File([blob], 'photo.jpg', { type: 'image/jpeg' }) : file;
    } catch (e) {
      return file; // e.g. HEIC on some Android browsers: the server converts it
    }
  }

  function initForm() {
    const form = document.getElementById('report-form');
    const input = document.getElementById('photos');
    const pv = document.getElementById('previews');
    const err = document.getElementById('client-err');

    form.querySelectorAll('input[name=species]').forEach(r => r.addEventListener('change', () => {
      const a = { cat: 'cat', other: 'rabbit' }[r.value] || 'dog';  // "other" uses the rabbit drawings
      document.querySelectorAll('#guide img').forEach(i => { i.src = `/static/guide/${a}-${i.dataset.k}.png`; });
    }));

    input.addEventListener('change', () => {
      pv.innerHTML = '';
      const files = [...input.files].slice(0, 3);
      files.forEach(f => { const im = document.createElement('img'); im.src = URL.createObjectURL(f); pv.appendChild(im); });
      if (input.files.length > 3) pv.insertAdjacentHTML('beforeend', `<p class="meta">${T('js_first3')}</p>`);
      // one photo finds the animal much less often than three (eval: +13 points), so ask softly; never required
      if (input.files.length === 1) pv.insertAdjacentHTML('beforeend', `<p class="meta tip-inline">${T('js_one_photo')}</p>`);
      if (files.length) err.hidden = true;
    });

    // Place suggestions in the script the person types in (Serbs use both; the server stores Latin)
    const area = form.area;
    const pickList = () => area.setAttribute('list', /[\u0400-\u04FF]/.test(area.value) ? 'places-cyr' : 'places');
    area.addEventListener('input', pickList); pickList();

    const say = (msg, el) => { err.textContent = msg; err.hidden = false; (el || err).scrollIntoView({ behavior: 'smooth', block: 'center' }); if (el) el.focus(); };

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!input.files.length) return say(T('err_photo'), input.closest('.step'));
      if (!form.area.value.trim()) return say(T('err_area'), form.area);
      if (!form.contact_phone.value.trim() && !form.contact_email.value.trim())
        return say(T('err_phone'), form.contact_phone);
      if (form.contact_email.value.trim() && !form.contact_email.checkValidity())
        return say(T('err_email'), form.contact_email);
      if (!form.consent.checked) return say(T('err_consent'), form.consent);

      const btn = document.getElementById('submit');
      btn.disabled = true; document.getElementById('sending').hidden = false; err.hidden = true;
      try {
        const fd = new FormData(form);
        fd.delete('photos');
        for (const f of [...input.files].slice(0, 3)) fd.append('photos', await shrink(f));
        const r = await fetch(form.action, { method: 'POST', body: fd });
        if (r.redirected) { location.href = r.url; return; }
        document.open(); document.write(await r.text()); document.close();  // server error page with the message
      } catch (e) {
        btn.disabled = false; document.getElementById('sending').hidden = true;
        say(T('js_net'));
      }
    });
  }

  // "Add photos" on the private page: shrink in the browser like the main form, and send as soon as photos
  // are picked when the input asks for it (one tap instead of two). Without JS the plain form still works.
  async function sendPhotos(form) {
    const input = form.querySelector('input[type=file]');
    if (!input.files.length || form.dataset.busy) return;
    form.dataset.busy = '1';
    const note = form.querySelector('.sending'); if (note) note.hidden = false;
    try {
      const fd = new FormData();
      for (const f of [...input.files].slice(0, 3)) fd.append('photos', await shrink(f));
      const r = await fetch(form.action, { method: 'POST', body: fd });
      location.href = r.redirected ? r.url : location.pathname;  // the private page again, maybe with an error message
    } catch (e) {
      form.submit();  // let the browser try with the original files
    }
  }

  // Remember the private link on this phone so people do not lose it.
  function remember(token, kind, area) {
    const list = store.get().filter(x => x.t !== token);
    list.unshift({ t: token, k: kind, a: area, d: Date.now() });
    store.set(list);
  }
  function forget(token) { store.set(store.get().filter(x => x.t !== token)); }

  function renderMine(el) {
    const list = store.get();
    el.hidden = !list.length;
    if (!list.length) return;
    el.querySelector('ul').innerHTML = list.map(x =>
      `<li><a href="/r/${encodeURIComponent(x.t)}">${x.k === 'lost' ? '🔴 ' + T('kind_lost') : '🟢 ' + T('kind_found')} · ${String(x.a || '').replace(/[<>&"]/g, '')}</a></li>`).join('');
  }

  async function share(url, title) {
    if (navigator.share) { try { await navigator.share({ title, text: title, url }); return; } catch (e) { return; } }
    try { await navigator.clipboard.writeText(url); alert(T('js_copied')); }
    catch (e) { prompt(T('js_copy_prompt'), url); }
  }

  // /grupa login page: once "yes" is pressed in the Telegram bot, on to the session (group_web.login_done). Checked
  // every 3 s and at once when the volunteer comes back from Telegram to this tab; the login lives 10 minutes.
  function waitLogin(next) {
    const t0 = Date.now();
    let timer = null;
    const check = async () => {
      if (Date.now() - t0 > 10 * 60 * 1000) { clearInterval(timer); location.reload(); return; }
      try {
        const r = await fetch('/grupa/prijava/stanje', { credentials: 'same-origin', cache: 'no-store' });
        const s = await r.json();
        if (s.ok) { clearInterval(timer); location.href = next; } else if (s.gone) { clearInterval(timer); location.reload(); }
      } catch (e) {}  // a weak connection: the next try
    };
    timer = setInterval(check, 3000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) check(); });
  }

  // Wire up the page
  const $ = (sel) => document.querySelector(sel);
  if ($('#report-form')) initForm();
  const mine = $('#mine');
  if (mine) renderMine(mine);
  const me = $('#pf-remember');
  if (me) remember(me.dataset.token, me.dataset.kind, me.dataset.area);
  const wait = $('#gl-wait');
  if (wait) waitLogin(wait.dataset.next);

  // /grupa/sajtovi: photos from other sites, centred and enlarged on the animal ("x% y% zoom"); a photo that does
  // not load (the post was removed) gives way to its note.
  function photoGone(img) {
    const a = img.closest('.gextph');
    if (!a) return;
    a.querySelector('.gextwrap').hidden = true;
    a.querySelector('.gnophoto').hidden = false;
  }
  document.querySelectorAll('img[data-focus]').forEach((img) => {
    const [x, y, z] = img.dataset.focus.split(' ').map(Number);
    img.style.objectPosition = `${x}% ${y}%`;
    img.style.transformOrigin = `${x}% ${y}%`;
    img.style.transform = `scale(${z})`;
    if (img.complete && !img.naturalWidth) photoGone(img);
  });
  document.addEventListener('error', (ev) => { if (ev.target.matches && ev.target.matches('img[data-focus]')) photoGone(ev.target); }, true);

  function copyText(text) {  // Safari: execCommand inside the click itself, where the clipboard API may be refused
    const ta = document.createElement('textarea');
    ta.value = text; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    ta.remove();
    if (!ok && navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
  }

  document.addEventListener('click', (ev) => {
    const cp = ev.target.closest('[data-copy]');
    if (cp) { copyText(cp.dataset.copy); cp.textContent = '✓ ' + cp.dataset.copy; }
    const sh = ev.target.closest('[data-share]');
    if (sh) share(location.origin + (sh.dataset.url || location.pathname), sh.dataset.title);
    if (ev.target.closest('[data-print]')) window.print();
    const fa = ev.target.closest('[data-forget-all]');
    if (fa && confirm(fa.dataset.confirm)) { store.set([]); if (mine) renderMine(mine); }  // shared phone of a volunteer
  });
  document.addEventListener('focusin', (ev) => {
    if (ev.target.matches('input[data-select]')) ev.target.select();  // an invite link, to copy
  });
  document.addEventListener('change', (ev) => {
    if (ev.target.matches('input[data-autosubmit]')) sendPhotos(ev.target.form);
    if (ev.target.matches('input[data-check-all]')) {
      document.querySelectorAll(`input[name="ids"][form="${ev.target.dataset.checkAll}"]`).forEach((b) => { b.checked = ev.target.checked; });
    }
  });
  document.addEventListener('submit', (ev) => {
    const f = ev.target;
    if (f.classList.contains('addphoto')) { ev.preventDefault(); sendPhotos(f); return; }
    if (f.dataset.confirm && !confirm(f.dataset.confirm)) { ev.preventDefault(); return; }
    if (f.dataset.confirmN) {  // admin: delete the checked reports
      const n = document.querySelectorAll(`input[name="ids"][form="${f.id}"]:checked`).length;
      if (!n || !confirm(f.dataset.confirmN.replace('{n}', n))) { ev.preventDefault(); return; }
    }
    if (f.dataset.forget) forget(f.dataset.forget);
  });

  return { initForm, remember, forget, renderMine, share };
})();
