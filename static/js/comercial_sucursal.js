/* Carga de ventas comerciales: sucursal elegida en pantalla.
 * - Historial: cambiar la sucursal de una carga (select .sel-suc-carga + botón .btn-guardar-suc).
 * - Formulario de carga: una lista de sucursales por archivo, precargada según el nombre.
 */
(function () {
  "use strict";

  // ---------- Historial: cambiar sucursal de una carga ----------
  document.querySelectorAll(".sel-suc-carga").forEach(function (sel) {
    var btn = sel.parentElement.querySelector(".btn-guardar-suc");
    sel.addEventListener("change", function () {
      btn.classList.toggle("d-none", sel.value === sel.dataset.actual);
    });
    btn.addEventListener("click", async function () {
      var id = sel.dataset.id;
      if (!confirm("¿Cambiar la sucursal de la carga #" + id + " a «" + sel.value + "»?")) return;
      btn.disabled = true;
      try {
        var res = await fetch("/config/comercial/sucursal/" + id, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sucursal: sel.value }),
        });
        var data = await res.json();
        if (data.success) location.reload();
        else alert(data.error || "No se pudo cambiar la sucursal.");
      } catch (err) {
        alert(err);
      } finally {
        btn.disabled = false;
      }
    });
  });

  // ---------- Formulario de carga ----------
  var form = document.getElementById("uploadFormComercial");
  if (!form) return;
  var input = document.getElementById("archivos_comercial");
  var cont = document.getElementById("sucursalesArchivos");
  var oficiales = JSON.parse(form.dataset.sucursales || "[]");

  function escapar(t) {
    var d = document.createElement("div");
    d.textContent = t;
    return d.innerHTML;
  }

  function opciones(sugerida) {
    var html = '<option value="">— Elegir sucursal —</option>';
    oficiales.forEach(function (s) {
      html += '<option value="' + escapar(s) + '"' + (s === sugerida ? " selected" : "") + ">" + escapar(s) + "</option>";
    });
    return html;
  }

  function pintar(sugerencias) {
    if (!input.files.length) {
      cont.innerHTML = "";
      return;
    }
    var filas = Array.from(input.files).map(function (f, i) {
      var sug = (sugerencias[i] && sugerencias[i].sucursal) || "";
      return (
        "<tr><td class=\"text-break\">" + escapar(f.name) + "</td><td>" +
        '<select class="form-select form-select-sm bg-dark text-white ' + (sug ? "border-secondary" : "border-warning") +
        ' sel-suc-archivo" required>' + opciones(sug) + "</select>" +
        (sug ? "" : '<small class="text-warning">No se reconoció en el nombre: elígela.</small>') +
        "</td></tr>"
      );
    });
    cont.innerHTML =
      '<table class="table table-dark table-sm align-middle mb-0"><thead><tr><th>Archivo</th><th style="width:45%">Sucursal</th></tr></thead><tbody>' +
      filas.join("") + "</tbody></table>";
    cont.querySelectorAll(".sel-suc-archivo").forEach(function (s) {
      s.addEventListener("change", function () {
        s.classList.toggle("border-warning", !s.value);
        s.classList.toggle("border-secondary", !!s.value);
      });
    });
  }

  input.addEventListener("change", async function () {
    var nombres = Array.from(input.files).map(function (f) { return f.name; });
    pintar([]);
    if (!nombres.length) return;
    try {
      var res = await fetch(form.dataset.urlSugerir, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ archivos: nombres }),
      });
      var data = await res.json();
      pintar(data.sugerencias || []);
    } catch (err) {
      pintar([]); // sin sugerencias: se elige a mano
    }
  });

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    if (input.files.length === 0) return;
    var sels = Array.from(cont.querySelectorAll(".sel-suc-archivo"));
    if (sels.length !== input.files.length || sels.some(function (s) { return !s.value; })) {
      alert("Elige la sucursal de cada archivo antes de procesar.");
      return;
    }
    var btn = document.getElementById("btnUploadComercial");
    btn.disabled = true;
    btn.innerHTML = '<i class="fas fa-spinner fa-spin me-2"></i> Procesando...';
    var fd = new FormData();
    Array.from(input.files).forEach(function (f, i) {
      fd.append("archivos_comercial", f);
      fd.append("sucursales", sels[i].value);
    });
    try {
      var res = await fetch(form.dataset.urlUpload, { method: "POST", body: fd });
      var data = await res.json();
      var msg = data.mensaje || "";
      if (data.reporte && data.reporte.length) {
        msg += "\n" + data.reporte.map(function (r) {
          return r.archivo + ": " + (r.estado === "ok" ? r.sucursal + " · " + r.registros + " filas" : r.error);
        }).join("\n");
      }
      alert(data.success ? msg : "Error: " + (data.error || msg || JSON.stringify(data)));
      if (data.success) location.reload();
    } catch (err) {
      alert(err);
    } finally {
      btn.disabled = false;
      btn.innerHTML = '<i class="fas fa-cloud-upload-alt me-2"></i> Procesar archivos';
    }
  });
})();
