/* Consultas IA · Proyectos: hilos de conversación que se guardan (contexto + mensajes). */
(function () {
  "use strict";
  var tab = document.getElementById("tabProyectos");
  if (!tab) return;
  var BASE = tab.dataset.urlBase.replace(/\/$/, "");

  var lista = document.getElementById("cprLista");
  var vacio = document.getElementById("cprVacio");
  var panel = document.getElementById("cprPanel");
  var titulo = document.getElementById("cprTitulo");
  var metaEl = document.getElementById("cprMeta");
  var ctx = document.getElementById("cprContexto");
  var ctxEstado = document.getElementById("cprCtxEstado");
  var ctxBox = document.getElementById("cprCtxBox");
  var hilo = document.getElementById("cprHilo");
  var form = document.getElementById("cprForm");
  var txt = document.getElementById("cprPregunta");
  var btn = document.getElementById("cprEnviar");
  var actual = null;
  var cargado = false;

  function esc(t) {
    var d = document.createElement("div");
    d.textContent = t == null ? "" : String(t);
    return d.innerHTML;
  }
  function markdown(md) {
    if (window.marked && window.DOMPurify) return DOMPurify.sanitize(marked.parse(md || "", { gfm: true }));
    return "<pre style='white-space:pre-wrap'>" + esc(md) + "</pre>";
  }
  function usd(n) { return "USD " + Number(n || 0).toFixed(3); }
  function fecha(s) {
    if (!s) return "";
    var d = new Date(String(s).replace(" ", "T"));
    return isNaN(d) ? s : d.toLocaleString("es-CL", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  }
  async function api(url, body) {
    var opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    var r = await fetch(url, opt);
    var d;
    try { d = await r.json(); } catch (e) { throw new Error("Respuesta inválida del servidor (" + r.status + ")."); }
    if (!d.ok) throw new Error(d.error || "Error.");
    return d;
  }

  async function cargarLista(seleccionar) {
    try {
      var d = await api(BASE);
      if (!d.proyectos.length) {
        lista.innerHTML = '<div class="list-group-item bg-dark text-muted border-secondary small">Aún no hay proyectos.</div>';
        return;
      }
      lista.innerHTML = d.proyectos.map(function (p) {
        return '<div class="list-group-item bg-dark text-white border-secondary cpr-item' + (actual === p.id ? " active" : "") +
          '" data-id="' + p.id + '"><div class="small fw-semibold text-truncate" title="' + esc(p.nombre) + '">' + esc(p.nombre) +
          '</div><div class="cia-meta">' + (p.empresa === "agricola" ? "Agrícola" : "Comercial") + " · " + p.preguntas +
          " msj · " + usd(p.costo_usd) + "<br>" + esc(fecha(p.actualizado_at)) + "</div></div>";
      }).join("");
      lista.querySelectorAll(".cpr-item").forEach(function (el) {
        el.addEventListener("click", function () { abrir(Number(el.dataset.id)); });
      });
      if (seleccionar) abrir(seleccionar);
    } catch (e) {
      lista.innerHTML = '<div class="list-group-item bg-dark text-danger border-secondary small">' + esc(e.message) + "</div>";
    }
  }

  function burbuja(m) {
    var div = document.createElement("div");
    if (m.rol === "user") {
      div.className = "cpr-msg-user";
      div.innerHTML = '<div class="cia-meta mb-1">Tú · ' + esc(fecha(m.creado_at)) + "</div>" + esc(m.contenido);
    } else {
      div.className = "cpr-msg-ia";
      var pasos = (m.pasos || []).map(function (p) {
        return "<li><code>" + esc(p.herramienta) + "</code> " + esc(JSON.stringify(p.parametros || {})) +
          "<br><span class='text-muted'>" + esc(p.resumen || "") + "</span></li>";
      }).join("");
      div.innerHTML = '<div class="cia-respuesta">' + markdown(m.contenido) + "</div>" +
        '<div class="cia-meta mt-1">' + (m.error ? '<span class="text-danger">error</span> · ' : "") +
        usd(m.costo_usd) + (m.segundos != null ? " · " + String(m.segundos).replace(".", ",") + " s" : "") +
        " · " + esc(fecha(m.creado_at)) + "</div>" +
        (pasos ? '<details class="text-white small"><summary class="text-muted">Datos usados</summary><ol class="mt-1 mb-0">' + pasos + "</ol></details>" : "");
    }
    return div;
  }

  async function abrir(id) {
    actual = id;
    lista.querySelectorAll(".cpr-item").forEach(function (el) { el.classList.toggle("active", Number(el.dataset.id) === id); });
    try {
      var d = await api(BASE + "/" + id);
      vacio.classList.add("d-none");
      panel.classList.remove("d-none");
      titulo.textContent = d.proyecto.nombre;
      var costo = d.mensajes.reduce(function (a, m) { return a + (m.costo_usd || 0); }, 0);
      metaEl.textContent = (d.proyecto.empresa === "agricola" ? "Agrícola" : "Comercial") + " · " +
        d.mensajes.filter(function (m) { return m.rol === "user"; }).length + " mensajes · " + usd(costo) +
        (d.proyecto.tiene_resumen ? " · los mensajes antiguos están resumidos" : "");
      ctx.value = d.proyecto.contexto || "";
      ctxEstado.textContent = "";
      if (!d.mensajes.length) ctxBox.open = true;
      hilo.innerHTML = "";
      if (!d.mensajes.length) {
        hilo.innerHTML = '<div class="text-muted small">Sin mensajes todavía. Puedes partir anotando el contexto arriba y luego hacer la primera pregunta.</div>';
      }
      d.mensajes.forEach(function (m) { hilo.appendChild(burbuja(m)); });
      hilo.scrollTop = hilo.scrollHeight;
    } catch (e) {
      vacio.classList.remove("d-none");
      panel.classList.add("d-none");
      vacio.innerHTML = '<span class="text-danger">' + esc(e.message) + "</span>";
    }
  }

  document.getElementById("cprNuevoBtn").addEventListener("click", function () {
    document.getElementById("cprNuevoForm").classList.toggle("d-none");
    document.getElementById("cprNuevoNombre").focus();
  });
  document.getElementById("cprNuevoForm").addEventListener("submit", async function (e) {
    e.preventDefault();
    var nombre = document.getElementById("cprNuevoNombre").value.trim();
    try {
      var d = await api(BASE, { nombre: nombre, empresa: document.getElementById("cprNuevoEmpresa").value });
      document.getElementById("cprNuevoNombre").value = "";
      this.classList.add("d-none");
      cargarLista(d.id);
    } catch (err) { alertaSuave(err.message); }
  });

  function alertaSuave(msg) {
    ctxEstado.textContent = msg;
    if (panel.classList.contains("d-none")) { vacio.classList.remove("d-none"); vacio.innerHTML = '<span class="text-danger">' + esc(msg) + "</span>"; }
  }

  document.getElementById("cprGuardarCtx").addEventListener("click", async function () {
    if (!actual) return;
    try {
      await api(BASE + "/" + actual + "/editar", { contexto: ctx.value });
      ctxEstado.textContent = "Guardado.";
    } catch (e) { ctxEstado.textContent = e.message; }
  });

  document.getElementById("cprRenombrar").addEventListener("click", async function () {
    if (!actual) return;
    var nuevo = (window.prompt("Nuevo nombre del proyecto:", titulo.textContent) || "").trim();
    if (!nuevo) return;
    try { await api(BASE + "/" + actual + "/editar", { nombre: nuevo }); titulo.textContent = nuevo; cargarLista(); }
    catch (e) { ctxEstado.textContent = e.message; }
  });

  document.getElementById("cprArchivar").addEventListener("click", async function () {
    if (!actual) return;
    if (!window.confirm("¿Archivar este proyecto? Dejará de aparecer en la lista (no se borra de la base).")) return;
    try {
      await api(BASE + "/" + actual + "/archivar", {});
      actual = null; panel.classList.add("d-none"); vacio.classList.remove("d-none");
      vacio.textContent = "Proyecto archivado.";
      cargarLista();
    } catch (e) { ctxEstado.textContent = e.message; }
  });

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    var p = txt.value.trim();
    if (!p || !actual) return;
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> Analizando...';
    if (hilo.querySelector(".text-muted.small") && hilo.children.length === 1) hilo.innerHTML = "";
    hilo.appendChild(burbuja({ rol: "user", contenido: p, creado_at: new Date().toISOString() }));
    var espera = document.createElement("div");
    espera.className = "text-muted small mb-3";
    espera.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> Claude está revisando los datos…';
    hilo.appendChild(espera);
    hilo.scrollTop = hilo.scrollHeight;
    txt.value = "";
    try {
      var d = await api(BASE + "/" + actual + "/preguntar", { pregunta: p });
      espera.remove();
      hilo.appendChild(burbuja({ rol: "assistant", contenido: d.respuesta_md, costo_usd: d.costo_usd, segundos: d.segundos,
        pasos: d.pasos, creado_at: new Date().toISOString() }));
      if (d.supuestos_nuevos && d.supuestos_nuevos.length) {
        ctx.value = d.contexto || ctx.value;
        ctxEstado.textContent = "Se agregaron " + d.supuestos_nuevos.length + " supuesto(s) al contexto.";
      }
      cargarLista();
    } catch (err) {
      espera.className = "text-danger small mb-3";
      espera.textContent = err.message;
      txt.value = p;
    } finally {
      btn.disabled = false;
      btn.innerHTML = '<i class="bi bi-send me-1"></i>Enviar';
      hilo.scrollTop = hilo.scrollHeight;
    }
  });

  txt.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) form.requestSubmit();
  });

  var btnTab = document.getElementById("btnTabProyectos");
  function activar() { if (!cargado) { cargado = true; cargarLista(); } try { localStorage.setItem("consultas_tab", "proyectos"); } catch (e) {} }
  if (btnTab) {
    btnTab.addEventListener("shown.bs.tab", activar);
    document.querySelector('[data-bs-target="#tabRapida"]').addEventListener("shown.bs.tab", function () {
      try { localStorage.setItem("consultas_tab", "rapida"); } catch (e) {}
    });
    try {
      if (localStorage.getItem("consultas_tab") === "proyectos" && window.bootstrap) {
        new bootstrap.Tab(btnTab).show();
      }
    } catch (e) {}
  }
})();
