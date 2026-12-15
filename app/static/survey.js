// Questionnaire (/anketa/<key>): saves the whole form a moment after each change, and when the page is hidden,
// so nothing typed is lost. Without scripts the buttons at the bottom still save.
(function () {
  var form = document.getElementById("sv-form");
  var status = document.getElementById("sv-status");
  if (!form || !window.fetch) return;
  var timer = null, dirty = false;

  function data() {
    var fd = new FormData(form);
    fd.append("auto", "1");
    return fd;
  }

  function save() {
    timer = null;
    if (!dirty) return;
    dirty = false;
    status.textContent = "Сохраняю…";
    status.classList.remove("err");
    fetch(location.pathname, { method: "POST", body: data(), credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (j) { status.textContent = "Сохранено " + j.at + " · отвечено " + j.n + " из " + j.total; })
      .catch(function () {
        dirty = true;
        status.textContent = "Не удалось сохранить — проверьте интернет. Попробую ещё раз.";
        status.classList.add("err");
        timer = setTimeout(save, 8000);
      });
  }

  function changed() {
    dirty = true;
    if (timer) clearTimeout(timer);
    timer = setTimeout(save, 1200);
  }

  form.addEventListener("input", changed);
  form.addEventListener("change", changed);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden" && dirty && navigator.sendBeacon) {
      if (navigator.sendBeacon(location.pathname, data())) dirty = false;
    }
  });
})();
