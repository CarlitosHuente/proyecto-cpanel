/* Consultas IA: enviar pregunta, mostrar reporte (markdown sanitizado) e historial. */
(function () {
  "use strict";
  var app = document.getElementById("consultasApp");
  if (!app) return;
  var form = document.getElementById("formConsulta");
  var txt = document.getElementById("pregunta");
  var btn = document.getElementById("btnPreguntar");
  var zona = document.getElementById("zonaRespuesta");
  var out = document.getElementById("respuesta");
  var meta = document.getElementById("metaRespuesta");
  var pregMostrada = document.getElementById("preguntaMostrada");
  var pasos = document.getElementById("listaPasos");

  function esc(t) {
    var d = document.createElement("div");
    d.textContent = t == null ? "" : String(t);
    return d.innerHTML;
  }

  function markdown(md) {
    if (window.marked && window.DOMPurify) {
      return DOMPurify.sanitize(marked.parse(md || "", { gfm: true, breaks: false }));
    }
    return "<pre style='white-space:pre-wrap'>" + esc(md) + "</pre>"; // sin CDN: texto plano
  }

  function miles(n) {
    return Number(n || 0).toLocaleString("es-CL", { maximumFractionDigits: 0 });
  }

  function mostrar(pregunta, d) {
    zona.classList.remove("d-none");
    pregMostrada.textContent = "Pregunta: " + pregunta;
    out.innerHTML = markdown(d.respuesta_md);
    var u = d.uso || {};
    var tokIn = (u.input_tokens || 0) + (u.cache_read_input_tokens || 0) + (u.cache_creation_input_tokens || 0) + (u.cache || 0);
    var partes = [];
    if (d.simulacion) partes.push("Simulación (sin costo) · costo estimado si fuera real: USD " + Number(d.costo_usd || 0).toFixed(3));
    else partes.push("Costo: USD " + Number(d.costo_usd || 0).toFixed(4));
    partes.push("tokens: " + miles(tokIn) + " entrada / " + miles(u.output_tokens) + " salida");
    if (d.segundos != null) partes.push(String(d.segundos).replace(".", ",") + " s");
    if (d.modelo) partes.push(d.modelo);
    meta.textContent = partes.join(" · ");
    pasos.innerHTML = (d.pasos || []).map(function (p) {
      return "<li><code>" + esc(p.herramienta) + "</code> " + esc(JSON.stringify(p.parametros || {})) +
        "<br><span class='text-muted'>" + esc(p.resumen || "") + "</span></li>";
    }).join("") || "<li class='text-muted'>Sin consultas a datos.</li>";
    zona.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function empresaActual() {
    var r = document.querySelector('input[name="empresa"]:checked');
    return r ? r.value : "comercial";
  }

  function aplicarEmpresa() {
    var emp = empresaActual();
    try { localStorage.setItem("consultas_empresa", emp); } catch (e) {}
    document.querySelectorAll(".cia-ejemplo").forEach(function (b) {
      b.classList.toggle("d-none", (b.dataset.empresa || "comercial") !== emp);
    });
    txt.placeholder = emp === "agricola"
      ? "Ej.: ¿Cuánto vendió la Agrícola el mes pasado por canal?"
      : "Ej.: Compara Esc.Militar del año pasado con lo que lleva este año y dime qué bajó y cuánto";
  }

  document.querySelectorAll('input[name="empresa"]').forEach(function (r) {
    r.addEventListener("change", aplicarEmpresa);
  });
  try {
    var guardada = localStorage.getItem("consultas_empresa");
    if (guardada === "agricola") document.getElementById("empAgricola").checked = true;
  } catch (e) {}
  aplicarEmpresa();

  async function preguntar(pregunta) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> Analizando...';
    if (window.HuenteBukLoading) {
      HuenteBukLoading.mostrar(["Leyendo la pregunta…", "Buscando en las ventas…", "Comparando periodos…", "Redactando el reporte…"]);
    }
    try {
      var res = await fetch(app.dataset.urlPreguntar, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pregunta: pregunta, empresa: empresaActual() }),
      });
      var d = await res.json();
      if (!d.ok) throw new Error(d.error || "No se pudo responder.");
      mostrar(d.pregunta_guardada || pregunta, d);
      agregarHistorial(d.id, d.pregunta_guardada || pregunta, d);
    } catch (err) {
      zona.classList.remove("d-none");
      pregMostrada.textContent = "Pregunta: " + pregunta;
      out.innerHTML = '<div class="text-danger">' + esc(err.message || err) + "</div>";
      meta.textContent = "";
      pasos.innerHTML = "";
    } finally {
      btn.disabled = false;
      btn.innerHTML = '<i class="bi bi-send me-1"></i> Consultar';
      if (window.HuenteBukLoading) HuenteBukLoading.ocultar();
    }
  }

  function agregarHistorial(id, pregunta, d) {
    var lista = document.getElementById("historial");
    var vacio = lista.querySelector(".text-muted.small");
    if (vacio && !vacio.classList.contains("cia-hist-item")) vacio.remove();
    var el = document.createElement("div");
    el.className = "list-group-item bg-dark text-white border-secondary cia-hist-item";
    el.dataset.id = id;
    el.innerHTML = '<div class="small text-truncate"></div><div class="cia-meta"></div>';
    el.firstChild.textContent = pregunta;
    el.lastChild.textContent = "ahora · " + (d.simulacion ? "simulación" : "USD " + Number(d.costo_usd || 0).toFixed(3));
    lista.insertBefore(el, lista.firstChild);
    conectar(el);
  }

  function conectar(el) {
    el.addEventListener("click", async function () {
      try {
        var res = await fetch(app.dataset.urlVer.replace(/\/$/, "") + "/" + el.dataset.id);
        var d = await res.json();
        if (d.ok) mostrar(d.pregunta, d);
      } catch (err) { /* sin acción */ }
    });
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var p = txt.value.trim();
    if (p.length < 4) { txt.focus(); return; }
    preguntar(p);
  });
  txt.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) form.requestSubmit();
  });
  document.querySelectorAll(".cia-ejemplo").forEach(function (b) {
    b.addEventListener("click", function () { txt.value = b.textContent.trim(); txt.focus(); });
  });
  document.querySelectorAll(".cia-hist-item").forEach(conectar);
})();
