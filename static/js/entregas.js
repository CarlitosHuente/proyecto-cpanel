/* Entregas (celular): hojas, confirmaciones y fotos comprimidas antes de subir. */
(function () {
  "use strict";

  var MAX_LADO = 1600;      // px del lado mayor
  var CALIDAD = 0.75;       // JPEG
  var MAX_FOTOS = 6;

  // ---- Fotos pendientes de Drive: se suben en una petición aparte, sin hacer esperar a nadie
  var sync = document.querySelector("[data-sync-drive]");
  if (sync && window.fetch) {
    fetch(sync.getAttribute("data-sync-drive"), { method: "POST", credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest" }, keepalive: true }).catch(function () {});
  }

  // ---- Aviso flotante
  var toast = document.querySelector("[data-toast]");
  if (toast) setTimeout(function () { toast.remove(); }, 3800);

  // ---- Confirmaciones (formularios y enlaces)
  document.addEventListener("submit", function (ev) {
    var f = ev.target;
    if (f.matches && f.matches("form[data-confirm]") && !window.confirm(f.getAttribute("data-confirm"))) {
      ev.preventDefault();
    }
  }, true);
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest && ev.target.closest("a[data-confirm]");
    if (a && !window.confirm(a.getAttribute("data-confirm"))) ev.preventDefault();
  });

  // ---- Evitar doble envío en formularios simples (los de hojas se manejan abajo)
  document.addEventListener("submit", function (ev) {
    var f = ev.target;
    if (ev.defaultPrevented || f.hasAttribute("data-envio")) return;
    var b = f.querySelector("button[type=submit]");
    if (b) setTimeout(function () { b.disabled = true; b.classList.add("is-loading"); }, 0);
  });

  // ---- Hojas inferiores (<dialog>)
  function abrir(id) {
    var d = document.getElementById(id);
    if (!d) return;
    if (typeof d.showModal === "function") d.showModal(); else d.setAttribute("open", "");
  }
  document.querySelectorAll("[data-abrir]").forEach(function (b) {
    b.addEventListener("click", function () { abrir(b.getAttribute("data-abrir")); });
  });
  document.querySelectorAll("dialog.e-sheet").forEach(function (d) {
    d.addEventListener("click", function (ev) { if (ev.target === d) d.close(); });
    d.querySelectorAll("[data-cerrar]").forEach(function (b) {
      b.addEventListener("click", function () { d.close ? d.close() : d.removeAttribute("open"); });
    });
    if (d.hasAttribute("data-auto-abrir")) abrir(d.id);
  });

  // ---- Fotos
  function comprimir(file) {
    return new Promise(function (resolve) {
      if (!/^image\//.test(file.type || "") || !window.HTMLCanvasElement) return resolve(file);
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        var w = img.naturalWidth, h = img.naturalHeight;
        var k = Math.min(1, MAX_LADO / Math.max(w, h));
        if (k === 1 && file.size < 900 * 1024) { URL.revokeObjectURL(url); return resolve(file); }
        var c = document.createElement("canvas");
        c.width = Math.round(w * k); c.height = Math.round(h * k);
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        c.toBlob(function (blob) {
          if (!blob) return resolve(file);
          var nombre = (file.name || "foto").replace(/\.[^.]+$/, "") + ".jpg";
          resolve(new File([blob], nombre, { type: "image/jpeg" }));
        }, "image/jpeg", CALIDAD);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(file); }; // p. ej. HEIC: se sube tal cual
      img.src = url;
    });
  }

  document.querySelectorAll("form[data-envio]").forEach(function (form) {
    var fotos = [];
    var preview = form.querySelector("[data-preview]");
    var errBox = form.querySelector("[data-error]");
    var submit = form.querySelector("button[type=submit]");
    var textoSubmit = submit ? submit.innerHTML : "";

    function error(msg) {
      if (!errBox) { alert(msg); return; }
      errBox.textContent = msg; errBox.hidden = !msg;
    }

    function pintar() {
      if (!preview) return;
      preview.innerHTML = "";
      preview.hidden = fotos.length === 0;
      fotos.forEach(function (f, i) {
        var ph = document.createElement("div"); ph.className = "e-ph";
        var im = document.createElement("img"); im.className = "e-thumb"; im.alt = "Foto " + (i + 1);
        im.src = f.url;
        var x = document.createElement("button"); x.type = "button"; x.textContent = "×";
        x.setAttribute("aria-label", "Quitar foto " + (i + 1));
        x.addEventListener("click", function () { URL.revokeObjectURL(f.url); fotos.splice(i, 1); pintar(); });
        ph.appendChild(im); ph.appendChild(x); preview.appendChild(ph);
      });
      if (fotos.length) {
        var t = document.createElement("span"); t.className = "e-preview-txt";
        t.textContent = fotos.length === 1 ? "1 foto lista" : fotos.length + " fotos listas";
        preview.appendChild(t);
      }
    }

    form.querySelectorAll("input[data-fotos]").forEach(function (inp) {
      inp.addEventListener("change", function () {
        var lista = Array.prototype.slice.call(inp.files || []);
        inp.value = "";
        if (!lista.length) return;
        error("");
        var espacio = MAX_FOTOS - fotos.length;
        if (lista.length > espacio) { error("Máximo " + MAX_FOTOS + " fotos por vez."); lista = lista.slice(0, Math.max(0, espacio)); }
        Promise.all(lista.map(comprimir)).then(function (res) {
          res.forEach(function (f) { fotos.push({ file: f, url: URL.createObjectURL(f) }); });
          pintar();
        });
      });
    });

    form.addEventListener("submit", function (ev) {
      if (!window.fetch || !window.FormData) return; // envío normal
      ev.preventDefault();
      if (form.hasAttribute("data-requiere-foto") && !fotos.length) { error("Elige al menos una foto."); return; }
      error("");
      var fd = new FormData(form);
      fd.delete("fotos");
      fotos.forEach(function (f) { fd.append("fotos", f.file, f.file.name); });
      if (submit) { submit.disabled = true; submit.classList.add("is-loading"); submit.textContent = fotos.length ? "Subiendo…" : "Guardando…"; }
      fetch(form.action, { method: "POST", body: fd, credentials: "same-origin",
                           headers: { "X-Requested-With": "XMLHttpRequest" } })
        .then(function (r) {
          if (r.redirected && /\/login/.test(r.url)) { throw new Error("sesion"); }
          return r.json().catch(function () { throw new Error("respuesta"); });
        })
        .then(function (j) {
          if (j && j.ok) { window.location.href = j.redirect || window.location.href; return; }
          throw new Error((j && j.error) || "No se pudo guardar.");
        })
        .catch(function (e) {
          var msg = e.message === "sesion" ? "Tu sesión expiró. Vuelve a entrar y repite el cambio."
                  : (e.message === "respuesta" || e.name === "TypeError") ? "Sin conexión o error del servidor. Intenta otra vez."
                  : e.message;
          error(msg);
          if (submit) { submit.disabled = false; submit.classList.remove("is-loading"); submit.innerHTML = textoSubmit; }
        });
    });
  });
})();
