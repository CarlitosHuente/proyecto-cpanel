/* Huente Locales: colores en vivo, botón ± para negativos y borrador local que no se pierde. */
(function () {
  "use strict";
  var form = document.querySelector("[data-temperaturas]");
  if (!form) return;
  var resumen = document.querySelector("[data-resumen]");
  var claveBorrador = form.getAttribute("data-borrador");
  var vieneDelServidor = form.getAttribute("data-servidor") === "1";

  function num(v) {
    v = String(v || "").trim().replace(",", ".").replace("−", "-");
    if (v === "" || v === "-" || v === ".") return null;
    var n = Number(v);
    return isNaN(n) ? NaN : n;
  }

  function pintar(fila) {
    var inp = fila.querySelector("[data-temp]");
    var caja = inp.closest(".l-temp");
    var acc = fila.querySelector("[data-accion]");
    var n = num(inp.value);
    var min = parseFloat(fila.getAttribute("data-min")), max = parseFloat(fila.getAttribute("data-max"));
    var valido = n !== null && !isNaN(n);
    var fuera = valido && (n < min || n > max);
    caja.classList.toggle("ok", valido && !fuera);
    caja.classList.toggle("mal", fuera || (n !== null && isNaN(n)));
    fila.classList.toggle("fuera", fuera);
    acc.hidden = !fuera;
    return { lleno: valido, fuera: fuera };
  }

  function actualizar() {
    var filas = form.querySelectorAll("[data-fila]");
    var llenos = 0, fuera = 0;
    filas.forEach(function (f) { var r = pintar(f); if (r.lleno) llenos++; if (r.fuera) fuera++; });
    if (resumen) resumen.textContent = llenos + " de " + filas.length + " registrados" + (fuera ? " · " + fuera + " fuera de rango" : "");
  }

  // ---- Borrador en este dispositivo (sobrevive a recargas, cambios de pestaña o errores)
  function leerBorrador() {
    try { return JSON.parse(localStorage.getItem(claveBorrador) || "null"); } catch (e) { return null; }
  }
  function guardarBorrador() {
    var datos = {};
    form.querySelectorAll("input[name], select[name]").forEach(function (el) {
      if (el.type !== "hidden" && el.value) datos[el.name] = el.value;
    });
    try { localStorage.setItem(claveBorrador, JSON.stringify({ t: Date.now(), d: datos })); } catch (e) { /* sin espacio o privado */ }
  }
  function restaurarBorrador() {
    var b = leerBorrador();
    if (!b || !b.d || Date.now() - b.t > 24 * 3600 * 1000) return;
    Object.keys(b.d).forEach(function (nombre) {
      var el = form.querySelector('[name="' + nombre.replace(/"/g, "") + '"]');
      if (el && !el.value) el.value = b.d[nombre];
      if (el && el.matches("[data-accion-sel]") && el.value === "__otra__") {
        el.parentNode.querySelector("[data-otra]").hidden = false;
      }
    });
  }
  if (claveBorrador) {
    if (vieneDelServidor) {
      // El servidor ya trae lo guardado (o lo que se envió con error): eso manda.
      try { localStorage.removeItem(claveBorrador); } catch (e) { /* nada */ }
    } else {
      restaurarBorrador();
    }
  }

  form.addEventListener("input", function (ev) {
    if (ev.target.matches("[data-temp]")) actualizar();
    guardarBorrador();
  });
  form.addEventListener("change", function (ev) {
    if (ev.target.matches("[data-accion-sel]")) {
      var otra = ev.target.parentNode.querySelector("[data-otra]");
      otra.hidden = ev.target.value !== "__otra__";
      if (!otra.hidden) otra.focus();
    }
    guardarBorrador();
  });

  // ---- Botón ±: el teclado numérico del celular no siempre trae el signo menos
  form.addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-signo]");
    if (!b) return;
    var inp = b.parentNode.querySelector("[data-temp]");
    var v = String(inp.value || "").trim().replace("−", "-");
    inp.value = v.charAt(0) === "-" ? v.slice(1) : "-" + v;
    inp.focus();
    actualizar();
    guardarBorrador();
  });

  // Sin el responsable no se envía: se avisa y no se pierde nada.
  form.addEventListener("submit", function (ev) {
    var resp = form.querySelector('[name="responsable"]');
    if (resp && !resp.value.trim()) {
      ev.preventDefault();
      resp.focus();
      resp.scrollIntoView({ block: "center" });
      alert("Elige o escribe el responsable antes de guardar.");
    }
  });

  actualizar();
})();

/* Módulos Cocina y local: opciones condicionales, fotos comprimidas, validación y borrador local. */
(function () {
  "use strict";
  var form = document.querySelector("form[data-modulo]");
  if (!form) return;
  var modulo = form.getAttribute("data-modulo");
  var MAX_LADO = 1600, CALIDAD = 0.75;
  var boton = document.querySelector("[data-guardar]");
  var resumen = document.querySelector("[data-resumen]");

  function valor(nombre) {
    var el = form.querySelector('[name="' + nombre + '"]:checked') || form.querySelector('[name="' + nombre + '"]:not([type=radio])');
    return el ? el.value : "";
  }
  function num(v) {
    v = String(v || "").trim().replace(",", ".").replace("−", "-");
    if (v === "") return null;
    var n = Number(v);
    return isNaN(n) ? NaN : n;
  }

  // ---- Campos que aparecen según otra respuesta: data-si="campo=valor"
  function condicionales() {
    form.querySelectorAll("[data-si]").forEach(function (el) {
      var p = el.getAttribute("data-si").split("=");
      var ver = valor(p[0]) === p[1];
      el.hidden = !ver;
      el.required = ver;
    });
  }

  // ---- Fotos: se comprimen en el celular antes de enviar (menos datos y más rápido)
  function comprimir(file) {
    return new Promise(function (resolve) {
      if (!/^image\//.test(file.type || "") || !window.HTMLCanvasElement) return resolve(file);
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        var k = Math.min(1, MAX_LADO / Math.max(img.naturalWidth, img.naturalHeight));
        if (k === 1 && file.size < 900 * 1024) { URL.revokeObjectURL(url); return resolve(file); }
        var c = document.createElement("canvas");
        c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        c.toBlob(function (blob) {
          if (!blob) return resolve(file);
          resolve(new File([blob], (file.name || "foto").replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg" }));
        }, "image/jpeg", CALIDAD);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(file); };
      img.src = url;
    });
  }
  form.querySelectorAll("[data-foto-caja]").forEach(function (caja) {
    var inp = caja.querySelector("[data-foto]");
    var prev = caja.querySelector("[data-foto-prev]");
    var quitar = caja.querySelector("[data-foto-quitar]");
    var txt = caja.querySelector("[data-foto-txt]");
    var textoOriginal = txt.textContent;
    function pintar() {
      var f = inp.files && inp.files[0];
      if (prev.src) URL.revokeObjectURL(prev.src);
      prev.hidden = quitar.hidden = !f;
      prev.removeAttribute("src");
      if (f) prev.src = URL.createObjectURL(f);
      txt.textContent = f ? "Cambiar foto" : textoOriginal;
      actualizar();
    }
    inp.addEventListener("change", function () {
      var f = inp.files && inp.files[0];
      if (!f) return pintar();
      comprimir(f).then(function (nuevo) {
        if (nuevo !== f && window.DataTransfer) {
          try { var dt = new DataTransfer(); dt.items.add(nuevo); inp.files = dt.files; } catch (e) { /* se envía la original */ }
        }
        pintar();
      });
    });
    quitar.addEventListener("click", function () { inp.value = ""; pintar(); });
  });

  // ---- Cambio de turno: «Observación» abre nota + foto
  function items() {
    var faltan = 0, obs = 0;
    form.querySelectorAll("[data-item]").forEach(function (it) {
      var cod = it.getAttribute("data-item");
      var est = valor("estado_" + cod);
      var det = it.querySelector("[data-item-det]");
      det.hidden = est !== "obs";
      det.querySelector('[name="obs_' + cod + '"]').required = est === "obs";
      it.classList.toggle("obs", est === "obs");
      if (!est) faltan++;
      if (est === "obs") obs++;
    });
    if (resumen) resumen.textContent = faltan ? "Faltan " + faltan + " ítems" : (obs ? obs + " con observación" : "Todo bien");
  }
  var todoBien = form.querySelector("[data-todo-bien]");
  if (todoBien) todoBien.addEventListener("click", function () {
    form.querySelectorAll('[data-item] input[value="bien"]').forEach(function (r) {
      if (!valor(r.name)) r.checked = true;
    });
    actualizar(); guardarBorrador();
  });

  // ---- Aceite: litros rápidos; en filtrado los litros son opcionales
  form.querySelectorAll("[data-chip]").forEach(function (b) {
    b.addEventListener("click", function () {
      var l = form.querySelector("[data-litros]"); l.value = b.getAttribute("data-chip"); guardarBorrador();
    });
  });

  // ---- Recepción: temperatura y fechas en vivo
  function recepcion() {
    var t = form.querySelector("[data-temp-rec]");
    if (!t) return;
    var n = num(t.value), max = parseFloat(form.getAttribute("data-temp-max"));
    t.classList.toggle("ok", n !== null && !isNaN(n) && n <= max);
    t.classList.toggle("mal", n !== null && (isNaN(n) || n > max));
    var aviso = form.querySelector("[data-aviso-venc]");
    var elab = form.querySelector("[data-elab]").value, venc = form.querySelector("[data-venc]").value;
    var hoy = form.getAttribute("data-hoy"), msg = "";
    if (venc && elab && venc <= elab) msg = "El vencimiento debe ser posterior a la elaboración.";
    else if (venc && venc < hoy) msg = "Producto vencido: corresponde rechazarlo.";
    aviso.textContent = msg; aviso.hidden = !msg;
  }

  // ---- Personal: marcar presente abre los criterios
  function personal() {
    var n = 0, nc = 0;
    form.querySelectorAll("[data-trab]").forEach(function (t) {
      var ev = t.querySelector('input[name^="ev_"]');
      var det = t.querySelector("[data-trab-det]");
      det.hidden = !ev.checked;
      if (ev.checked) {
        n++;
        if (det.querySelector(".l-crit input:checked")) nc++;
      }
    });
    if (resumen) resumen.textContent = n ? n + " por guardar" + (nc ? " · " + nc + " con algo que no cumple" : "") : "Marca a quienes están en el turno";
    if (boton && !boton.classList.contains("is-loading")) boton.disabled = n === 0;
  }
  var todos = form.querySelector("[data-todos]");
  if (todos) todos.addEventListener("click", function () {
    form.querySelectorAll("[data-pendiente]").forEach(function (c) { c.checked = true; });
    actualizar(); guardarBorrador();
  });

  function actualizar() {
    condicionales();
    if (modulo === "personal") personal();
    if (modulo === "turno") items();
    if (modulo === "recepcion") recepcion();
    var litrosOpc = form.querySelector("[data-litros-opc]");
    if (litrosOpc) litrosOpc.hidden = valor("tipo") !== "Filtrado";
  }

  // ---- Borrador en el celular (sin las fotos): no se pierde si se cierra o recarga
  var clave = form.getAttribute("data-borrador");
  function guardarBorrador() {
    var datos = {};
    form.querySelectorAll("input, select, textarea").forEach(function (el) {
      if (!el.name || el.type === "file") return;
      if (el.type === "radio" || el.type === "checkbox") { if (el.checked) datos[el.name] = el.value; return; }
      if (el.value) datos[el.name] = el.value;
    });
    try { localStorage.setItem(clave, JSON.stringify({ t: Date.now(), d: datos })); } catch (e) { /* nada */ }
  }
  function restaurar() {
    var b;
    try { b = JSON.parse(localStorage.getItem(clave) || "null"); } catch (e) { b = null; }
    if (!b || Date.now() - b.t > 12 * 3600 * 1000) return;
    Object.keys(b.d).forEach(function (k) {
      form.querySelectorAll('[name="' + k + '"]').forEach(function (el) {
        if (el.type === "radio" || el.type === "checkbox") el.checked = el.value === b.d[k];
        else if (!el.value) el.value = b.d[k];
      });
    });
  }
  // Si el servidor devolvió lo enviado (error), eso manda; si no, se recupera el borrador.
  var vieneDelServidor = form.getAttribute("data-servidor") === "1" || modulo !== "personal" && Array.prototype.some.call(
    form.querySelectorAll("input[type=radio]"), function (r) { return r.checked; });
  if (!vieneDelServidor) restaurar();

  form.addEventListener("change", function () { actualizar(); guardarBorrador(); });
  form.addEventListener("input", function () { if (modulo === "recepcion") recepcion(); guardarBorrador(); });

  form.addEventListener("submit", function (ev) {
    actualizar();
    var problemas = [];
    if (modulo === "turno") {
      form.querySelectorAll("[data-item]").forEach(function (it) {
        var cod = it.getAttribute("data-item"), nombre = it.querySelector("b").textContent;
        if (valor("estado_" + cod) !== "obs") return;
        if (!valor("obs_" + cod).trim()) problemas.push(nombre + ": escribe la observación.");
        var f = it.querySelector("[data-foto]");
        if (!(f.files && f.files.length)) problemas.push(nombre + ": falta la foto.");
      });
    }
    if (problemas.length) {
      ev.preventDefault();
      alert(problemas.join("\n"));
      return;
    }
    if (boton) { boton.classList.add("is-loading"); boton.disabled = true; boton.textContent = "Guardando…"; }
    try { localStorage.removeItem(clave); } catch (e) { /* nada */ }
  });
  // Si el navegador bloquea el envío por un campo obligatorio, el botón vuelve a estar disponible.
  form.addEventListener("invalid", function () { if (boton) { boton.disabled = false; } }, true);

  actualizar();
})();
