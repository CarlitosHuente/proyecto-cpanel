/* Huente Locales: colores en vivo, acción correctiva obligatoria si está fuera de rango. */
(function () {
  "use strict";
  var form = document.querySelector("[data-temperaturas]");
  if (!form) return;
  var resumen = document.querySelector("[data-resumen]");

  function num(v) {
    v = String(v || "").trim().replace(",", ".");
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
    var fuera = n !== null && !isNaN(n) && (n < min || n > max);
    caja.classList.toggle("ok", n !== null && !isNaN(n) && !fuera);
    caja.classList.toggle("mal", fuera || (n !== null && isNaN(n)));
    fila.classList.toggle("fuera", fuera);
    acc.hidden = !fuera;
    return { lleno: n !== null && !isNaN(n), fuera: fuera };
  }

  function actualizar() {
    var filas = form.querySelectorAll("[data-fila]");
    var llenos = 0, fuera = 0;
    filas.forEach(function (f) { var r = pintar(f); if (r.lleno) llenos++; if (r.fuera) fuera++; });
    if (resumen) resumen.textContent = llenos + " de " + filas.length + " registrados" + (fuera ? " · " + fuera + " fuera de rango" : "");
  }

  form.addEventListener("input", function (ev) {
    if (ev.target.matches("[data-temp]")) actualizar();
  });
  form.addEventListener("change", function (ev) {
    if (ev.target.matches("[data-accion-sel]")) {
      var otra = ev.target.parentNode.querySelector("[data-otra]");
      otra.hidden = ev.target.value !== "__otra__";
      if (!otra.hidden) otra.focus();
    }
  });
  form.addEventListener("submit", function (ev) {
    var falta = null;
    form.querySelectorAll("[data-fila].fuera").forEach(function (f) {
      var sel = f.querySelector("[data-accion-sel]"), otra = f.querySelector("[data-otra]");
      var ok = sel.value && (sel.value !== "__otra__" || otra.value.trim());
      if (!ok && !falta) falta = sel;
    });
    if (falta) {
      ev.preventDefault();
      falta.focus();
      alert("Hay temperaturas fuera de rango: indica qué se hizo antes de guardar.");
    }
  });
  actualizar();
})();
