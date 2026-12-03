"""
Entregas — pantalla para celular del equipo de despacho (/entregas).

Permiso: `despacho_web.entregas` (quien tiene `despacho_web` completo también entra).
Ver diccionario § Entregas.
"""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from utils.auth import login_requerido, permiso_modulo
from utils.db import get_db_connection
from utils import despacho_entregas as svc
from utils import despacho_entregas_drive as drive

PERMISO = "despacho_web.entregas"

entregas_bp = Blueprint("entregas", __name__, url_prefix="/entregas")


def _conn():
    conn = get_db_connection()
    try:
        svc.asegurar_tabla(conn)
    except Exception:
        conn.close()
        raise
    return conn


def _usuario() -> str:
    return session.get("usuario") or "desconocido"


def _quiere_json() -> bool:
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _responder_error(msg: str, destino: str, code: int = 400):
    if _quiere_json():
        return jsonify({"ok": False, "error": msg}), code
    flash(msg, "danger")
    return redirect(destino)


@entregas_bp.route("/")
@login_requerido
@permiso_modulo(PERMISO)
def lista():
    pestana = request.args.get("tab", "pend")
    if pestana not in ("pend", "retiro", "ok", "todas"):
        pestana = "pend"
    buscar = request.args.get("q", "").strip()[:80]
    # El orden elegido se recuerda en la sesión (el chofer no tiene que volver a elegirlo).
    if request.args.get("orden") in svc.ORDENES:
        session["entregas_orden"] = request.args["orden"]
    orden = session.get("entregas_orden", "auto")
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cont = svc.contadores(cur)
            ordenes = svc.listar_ordenes(cur, pestana, buscar, orden=orden)
            pendientes_drive = drive.hay_trabajo(cur)
    finally:
        conn.close()

    return render_template(
        "entregas/lista.html",
        ordenes=ordenes,
        cont=cont,
        pestana=pestana,
        buscar=buscar,
        orden=orden,
        usuario_corto=svc.nombre_corto(_usuario()),
        hoy_txt=svc.fecha_larga(),
        sync_drive=pendientes_drive or drive.toca_limpieza(),
    )


@entregas_bp.route("/salir-a-ruta", methods=["POST"])
@login_requerido
@permiso_modulo(PERMISO)
def salir_a_ruta():
    conn = _conn()
    try:
        nums = svc.salir_a_ruta(conn, _usuario())
    finally:
        conn.close()
    if nums:
        flash(f"{len(nums)} órdenes pasaron a En ruta.", "success")
    else:
        flash("No había órdenes armadas.", "info")
    return redirect(url_for("entregas.lista"))


@entregas_bp.route("/<n_orden>")
@login_requerido
@permiso_modulo(PERMISO)
def orden(n_orden):
    conn = _conn()
    try:
        with conn.cursor() as cur:
            o = svc.obtener_orden(cur, n_orden)
            if not o:
                flash(f"Orden N° {n_orden} no encontrada.", "warning")
                return redirect(url_for("entregas.lista"))
            detalle = svc.listar_detalle(cur, n_orden)
            historial = svc.listar_historial(cur, n_orden)
    finally:
        conn.close()
    fotos = [h for h in historial if h["accion"] == "foto"]
    return render_template(
        "entregas/orden.html",
        o=o,
        detalle=detalle,
        historial=[h for h in historial if h["accion"] != "foto"],
        fotos=fotos,
        siguiente=svc.SIGUIENTE.get(o.get("estado")),
        estados=svc.ESTADOS_OPERATIVOS,
        url_maps=svc.url_maps(o),
        url_tel=svc.url_tel(o),
        url_wa=svc.url_whatsapp(o, svc.mensaje_aviso(o)),
        abrir=request.args.get("abrir", ""),
        sync_drive=any(f.get("drive_estado") != "ok" and not f.get("local_borrado") for f in fotos),
    )


@entregas_bp.route("/<n_orden>/estado", methods=["POST"])
@login_requerido
@permiso_modulo(PERMISO)
def cambiar_estado(n_orden):
    estado = (request.form.get("estado") or "").strip()
    obs = (request.form.get("obs") or "").strip()
    volver = request.form.get("volver") or ""
    detalle_url = url_for("entregas.orden", n_orden=n_orden)
    fotos = request.files.getlist("fotos")
    conn = _conn()
    try:
        _, nuevo = svc.cambiar_estado(conn, n_orden, estado, _usuario(), obs or None)
        n_fotos = svc.guardar_fotos(conn, n_orden, _usuario(), fotos) if fotos else 0
    except ValueError as e:
        return _responder_error(str(e), detalle_url)
    except Exception as e:  # noqa: BLE001
        current_app.logger.exception("Entregas: error cambiando estado %s: %s", n_orden, e)
        return _responder_error("No se pudo guardar. Revisa la conexión e intenta otra vez.",
                                detalle_url, 500)
    finally:
        conn.close()

    if nuevo == "Entregada":
        destino = url_for("entregas.listo", n_orden=n_orden)
    elif volver == "lista":
        flash(f"Orden N° {n_orden}: {nuevo}.", "success")
        destino = url_for("entregas.lista")
    else:
        flash(f"Orden N° {n_orden}: {nuevo}.", "success")
        destino = detalle_url
    if _quiere_json():
        return jsonify({"ok": True, "estado": nuevo, "fotos": n_fotos, "redirect": destino})
    return redirect(destino)


@entregas_bp.route("/<n_orden>/fotos", methods=["POST"])
@login_requerido
@permiso_modulo(PERMISO)
def subir_fotos(n_orden):
    volver = request.form.get("volver") or ""
    detalle_url = url_for("entregas.orden", n_orden=n_orden)
    conn = _conn()
    try:
        with conn.cursor() as cur:
            if not svc.obtener_orden(cur, n_orden):
                return _responder_error(f"Orden N° {n_orden} no encontrada.",
                                        url_for("entregas.lista"), 404)
        n = svc.guardar_fotos(conn, n_orden, _usuario(), request.files.getlist("fotos"))
    except ValueError as e:
        return _responder_error(str(e), detalle_url)
    except Exception as e:  # noqa: BLE001
        current_app.logger.exception("Entregas: error subiendo fotos %s: %s", n_orden, e)
        return _responder_error("No se pudieron subir las fotos. Intenta otra vez.", detalle_url, 500)
    finally:
        conn.close()
    if not n:
        return _responder_error("Elige al menos una foto.", detalle_url)
    flash("1 foto guardada." if n == 1 else f"{n} fotos guardadas.", "success")
    destino = url_for("entregas.listo", n_orden=n_orden) if volver == "listo" else detalle_url
    if _quiere_json():
        return jsonify({"ok": True, "fotos": n, "redirect": destino})
    return redirect(destino)


@entregas_bp.route("/<n_orden>/nota", methods=["POST"])
@login_requerido
@permiso_modulo(PERMISO)
def nota(n_orden):
    detalle_url = url_for("entregas.orden", n_orden=n_orden)
    conn = _conn()
    obs = (request.form.get("obs") or "").strip()
    sin_contacto = request.form.get("sin_contacto") == "1"
    try:
        if sin_contacto:
            if not obs:
                raise ValueError("Escribe qué pasó.")
            svc.cambiar_estado(conn, n_orden, svc.ESTADO_SIN_CONTACTO, _usuario(), obs)
        else:
            svc.registrar_nota(conn, n_orden, _usuario(), obs)
    except ValueError as e:
        return _responder_error(str(e), detalle_url)
    finally:
        conn.close()
    if sin_contacto:
        flash(f"Orden N° {n_orden}: Sin contacto. Sale de la lista; la oficina la revisa.", "success")
        return redirect(url_for("entregas.lista"))
    flash("Nota guardada. La orden sigue en su estado actual.", "success")
    return redirect(detalle_url)


@entregas_bp.route("/<n_orden>/listo")
@login_requerido
@permiso_modulo(PERMISO)
def listo(n_orden):
    conn = _conn()
    try:
        with conn.cursor() as cur:
            o = svc.obtener_orden(cur, n_orden)
            if not o:
                return redirect(url_for("entregas.lista"))
            detalle = svc.listar_detalle(cur, n_orden)
            historial = svc.listar_historial(cur, n_orden)
    finally:
        conn.close()
    entrega = next((h for h in historial if h["accion"] == "estado" and h["estado_nuevo"] == "Entregada"), None)
    n_fotos = sum(1 for h in historial if h["accion"] == "foto")
    texto_wa = svc.mensaje_whatsapp(o, detalle)
    sync_drive = any(h["accion"] == "foto" and h.get("drive_estado") != "ok" for h in historial)
    return render_template(
        "entregas/listo.html",
        sync_drive=sync_drive,
        o=o,
        entrega=entrega,
        n_fotos=n_fotos,
        url_wa=svc.url_whatsapp(o, texto_wa),
    )


@entregas_bp.route("/sincronizar-drive", methods=["POST"])
@login_requerido
@permiso_modulo(PERMISO)
def sincronizar_drive():
    """Sube a Drive las fotos pendientes. Lo llama el navegador después de mostrar la página
    (así el repartidor no espera y la subida corre dentro de una petición normal)."""
    res = drive.procesar_pendientes(limite=5)
    return jsonify({"ok": True, **res})


@entregas_bp.route("/<n_orden>/foto/<int:foto_id>")
@login_requerido
@permiso_modulo(PERMISO)
def ver_foto(n_orden, foto_id):
    conn = _conn()
    try:
        with conn.cursor() as cur:
            ruta, url_drive = svc.foto_de_orden(cur, n_orden, foto_id)
    finally:
        conn.close()
    if not ruta:
        if url_drive:
            return redirect(url_drive)
        abort(404)
    resp = send_file(ruta, max_age=86400)
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp
