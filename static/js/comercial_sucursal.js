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

  function fmtFecha(iso) {
    var p = String(iso || "").split("-");
    return p.length === 3 ? p[2] + "-" + p[1] + "-" + p[0] : iso;
  }

  // Boletas del archivo nuevo que ya estaban en otra carga → esas ventas quedarían al doble.
  async function revisarRepetidas(reporte) {
    var conRep = reporte.filter(function (r) { return r.estado === "ok" && r.repetidas && r.repetidas.length; });
    if (!conRep.length) return false;
    var txt = "⚠ ATENCIÓN: boletas que YA estaban cargadas (esas ventas quedarían contadas dos veces):\n\n";
    conRep.forEach(function (r) {
      r.repetidas.forEach(function (x) {
        var per = x.desde === x.hasta ? fmtFecha(x.desde) : fmtFecha(x.desde) + " al " + fmtFecha(x.hasta);
        txt += "• " + r.archivo + ": " + x.boletas + " boletas del " + per + " ya están en la carga #" + x.carga_id + " (" + x.archivo + ")\n";
      });
    });
    txt += "\n¿Quitar esas boletas de los archivos recién subidos?\n(Aceptar = quitarlas del archivo nuevo · Cancelar = dejarlas y revisar en el historial)";
    if (!confirm(txt)) return false;
    var res = [];
    for (var i = 0; i < conRep.length; i++) {
      try {
        var resp = await fetch("/config/comercial/quitar-repetidas/" + conRep[i].carga_id, { method: "POST" });
        var d = await resp.json();
        res.push(conRep[i].archivo + ": " + (d.success ? d.lineas_quitadas + " líneas quitadas" : "error: " + d.error));
      } catch (err) {
        res.push(conRep[i].archivo + ": error " + err);
      }
    }
    alert(res.join("\n"));
    return true;
  }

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
      var quitadas = await revisarRepetidas(data.reporte || []);
      if (data.success || quitadas) location.reload();
    } catch (err) {
      alert(err);
    } finally {
      btn.disabled = false;
      btn.innerHTML = '<i class="fas fa-cloud-upload-alt me-2"></i> Procesar archivos';
    }
  });
})();

/* Revisar días faltantes por sucursal (bajo demanda). */
(function () {
  "use strict";
  var btn = document.getElementById("btnDiasFaltantes");
  if (!btn) return;
  var out = document.getElementById("resultadoDiasFaltantes");
  var sel = document.getElementById("periodoDiasFaltantes");

  function esc(t) {
    var d = document.createElement("div");
    d.textContent = t == null ? "" : String(t);
    return d.innerHTML;
  }
  function fmt(iso) {
    if (!iso) return "—";
    var p = iso.split("-");
    return p[2] + "-" + p[1] + "-" + p[0];
  }

  function pintar(data) {
    var filas = (data.sucursales || []).map(function (s) {
      var ok = !s.dias_faltantes && !s.atraso_dias;
      var det = "";
      if (s.rangos.length) {
        det += '<ul class="mb-1 ps-3">' + s.rangos.map(function (r) {
          return "<li>" + esc(r.texto) + (r.dias > 1 ? ' <span class="text-muted">(' + r.dias + " días)</span>" : "") + "</li>";
        }).join("") + "</ul>";
      }
      if (s.atraso_dias) {
        det += '<div class="text-info small"><i class="fas fa-clock me-1"></i>' + esc(s.atraso_texto) +
          " (" + s.atraso_dias + " días; puede ser la semana aún no subida)</div>";
      }
      if (ok) det = '<span class="text-success"><i class="fas fa-check me-1"></i>Completo</span>';
      return "<tr>" +
        "<td><strong>" + esc(s.sucursal) + "</strong>" + (s.nueva ? '<div class="small text-muted">desde ' + fmt(s.primera_venta_en_periodo) + "</div>" : "") + "</td>" +
        "<td>" + fmt(s.ultima_venta) + "</td>" +
        '<td class="text-center">' + (s.dias_faltantes ? '<span class="badge bg-warning text-dark">' + s.dias_faltantes + "</span>" : '<span class="text-muted">0</span>') + "</td>" +
        "<td>" + det + "</td></tr>";
    }).join("");
    var html = '<p class="text-muted small mb-2">Periodo revisado: ' + fmt(data.inicio) + " al " + fmt(data.fin) +
      " (último día con ventas cargadas). Un día faltante = ninguna venta registrada ese día en esa sucursal.</p>";
    html += '<div class="table-responsive"><table class="table table-dark table-sm align-middle">' +
      "<thead><tr><th>Sucursal</th><th>Última venta</th><th class=\"text-center\">Días faltantes</th><th>Detalle</th></tr></thead><tbody>" +
      (filas || '<tr><td colspan="4" class="text-muted text-center">No hay ventas en el periodo.</td></tr>') + "</tbody></table></div>";
    if (data.sin_datos && data.sin_datos.length) {
      html += '<p class="text-muted small mb-0">Sin ventas en este periodo: ' + data.sin_datos.map(esc).join(", ") + ".</p>";
    }
    out.innerHTML = html;
  }

  btn.addEventListener("click", async function () {
    btn.disabled = true;
    if (window.HuenteBukLoading) HuenteBukLoading.mostrar(["Revisando días con ventas por sucursal…"]);
    try {
      var res = await fetch(btn.dataset.url + "?dias=" + encodeURIComponent(sel.value));
      var data = await res.json();
      if (data.success === false) throw new Error(data.error || "Error");
      pintar(data);
    } catch (err) {
      out.innerHTML = '<div class="alert alert-danger py-2">No se pudo revisar: ' + esc(err.message || err) + "</div>";
    } finally {
      btn.disabled = false;
      if (window.HuenteBukLoading) HuenteBukLoading.ocultar();
    }
  });
})();

/* Resumen de ventas: estado y (re)construcción en tandas. */
(function () {
  "use strict";
  var card = document.getElementById("cardResumenVentas");
  if (!card) return;
  var txt = document.getElementById("estadoResumenVentas");
  var btnCompletar = document.getElementById("btnCompletarResumen");
  var btnTodo = document.getElementById("btnReconstruirResumen");
  var prog = document.getElementById("progresoResumen");
  var barra = prog.querySelector(".progress-bar");
  var ocupado = false;

  async function estado(todas) {
    var res = await fetch(card.dataset.urlEstado + (todas ? "?todas=1" : ""));
    return res.json();
  }

  function pintar(e) {
    if (!e.success) {
      txt.innerHTML = '<span class="text-danger">No se pudo consultar: ' + (e.error || "error") + "</span>";
      return;
    }
    var listas = e.cargas - e.pendientes.length;
    if (e.completo) {
      txt.innerHTML = '<span class="text-success"><i class="fas fa-check me-1"></i>Al día</span> · ' + e.cargas + " cargas con resumen.";
      btnCompletar.classList.add("d-none");
    } else {
      txt.innerHTML = '<span class="text-warning"><i class="fas fa-exclamation-triangle me-1"></i>Incompleto</span> · ' +
        listas + " de " + e.cargas + " cargas con resumen. Mientras falte, el dashboard usa las líneas (más lento).";
      btnCompletar.classList.remove("d-none");
    }
  }

  async function procesar(ids) {
    if (ocupado || !ids.length) return;
    ocupado = true;
    btnCompletar.disabled = btnTodo.disabled = true;
    prog.classList.remove("d-none");
    var errores = [];
    for (var i = 0; i < ids.length; i += 10) {
      var lote = ids.slice(i, i + 10);
      try {
        var res = await fetch(card.dataset.urlReconstruir, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cargas: lote }),
        });
        var d = await res.json();
        (d.errores || []).forEach(function (x) { errores.push("#" + x.carga_id + ": " + x.error); });
      } catch (err) {
        errores.push(String(err));
      }
      var pct = Math.round(Math.min(i + 10, ids.length) * 100 / ids.length);
      barra.style.width = pct + "%";
      txt.textContent = "Armando resumen… " + Math.min(i + 10, ids.length) + " de " + ids.length + " cargas";
    }
    prog.classList.add("d-none");
    btnCompletar.disabled = btnTodo.disabled = false;
    ocupado = false;
    pintar(await estado());
    if (errores.length) alert("Algunas cargas no se pudieron resumir:\n" + errores.slice(0, 10).join("\n"));
  }

  btnCompletar.addEventListener("click", async function () {
    var e = await estado();
    if (e.success) procesar(e.pendientes);
  });
  btnTodo.addEventListener("click", async function () {
    if (!confirm("¿Reconstruir el resumen de TODAS las cargas? Úsalo si se corrigieron ventas directo en la base. Toma unos minutos.")) return;
    var e = await estado(true);
    if (e.success) procesar(e.todas || []);
  });

  estado().then(pintar).catch(function (err) {
    txt.innerHTML = '<span class="text-danger">No se pudo consultar: ' + err + "</span>";
  });
})();
