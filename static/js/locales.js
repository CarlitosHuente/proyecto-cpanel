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
