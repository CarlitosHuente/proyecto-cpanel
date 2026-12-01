"""
Huente Locales — Administración (escritorio, dentro del menú principal). Permiso: locales.config.
Panel del día por sucursal, personas (personal y responsables) y equipos de todas las sucursales.
"""

from __future__ import annotations

from datetime import date

from flask import current_app, flash, redirect, render_template, request, session, url_for

from routes.locales_routes import P_CONFIG, locales_bp
from utils import locales_admin as A
from utils import locales_db as L
from utils import locales_fotos as FOTOS
from utils.auth import login_requerido, permiso_modulo
from utils.db import get_db_connection


def _conn():
    conn = get_db_connection()
    try:
        A.asegurar(conn)
    except Exception:
        conn.close()
        raise
    return conn


def _filtro_sucursal(cur):
    sucs = A.sucursales(cur)
    pedida = request.values.get("sucursal", type=int)
    return sucs, (pedida if pedida in {s["sucursal_id"] for s in sucs} else None)


@locales_bp.route("/admin")
@login_requerido
@permiso_modulo(P_CONFIG)
def admin():
    conn = _conn()
    try:
        with conn.cursor() as cur:
            filas = A.panel(cur)
            fotos = A.fotos_pendientes(cur)
    finally:
        conn.close()
    return render_template("locales/admin/panel.html", filas=filas, fotos=fotos, hoy=date.today(),
                           turno=L.turno_actual(), turnos=L.TURNOS, seccion="panel")


@locales_bp.route("/admin/personas", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def admin_personas():
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sucs, suc_sel = _filtro_sucursal(cur)
        validas = {s["sucursal_id"] for s in sucs}
        if request.method == "POST":
            accion = request.form.get("accion")
            usuario = session.get("usuario", "")
            sid = request.form.get("sucursal_id", type=int)
            if sid not in validas:
                flash("Elige una sucursal válida.", "danger")
            elif accion == "guardar":
                err, n = A.guardar_persona(
                    conn, request.form.get("orig_sucursal", type=int), request.form.get("orig_nombre", ""), sid,
                    request.form.get("nombre", ""), bool(request.form.get("personal")),
                    bool(request.form.get("responsable")), bool(request.form.get("activo")),
                    bool(request.form.get("historial")))
                if err:
                    flash(err, "danger")
                else:
                    flash("Guardado." + (f" Se corrigió el nombre en {n} registros del historial." if n else ""), "success")
                    current_app.logger.info("Locales admin: persona %s → %s por %s (historial %s)",
                                            request.form.get("orig_nombre"), request.form.get("nombre"), usuario, n)
            elif accion == "eliminar":
                nombre = request.form.get("orig_nombre", "")
                A.eliminar_persona(conn, sid, nombre)
                flash(f"«{nombre}» eliminado de las listas. Su historial se conserva.", "success")
                current_app.logger.info("Locales admin: persona eliminada %s/%s por %s", sid, nombre, usuario)
            elif accion == "unificar":
                viejo, nuevo = request.form.get("orig_nombre", ""), request.form.get("nuevo", "")
                if nuevo == "__nuevo__":
                    A.guardar_persona(conn, sid, viejo, sid, viejo, bool(request.form.get("personal")),
                                      bool(request.form.get("responsable")) or not request.form.get("personal"), True, False)
                    flash(f"«{viejo}» agregado a la lista.", "success")
                elif nuevo:
                    n = A.unificar(conn, sid, viejo, nuevo)
                    flash(f"«{viejo}» unificado con «{nuevo}»: {n} registros corregidos.", "success")
            return redirect(url_for("locales.admin_personas", sucursal=request.values.get("filtro") or None))
        with conn.cursor() as cur:
            lista = A.personas(cur, suc_sel)
            sueltos = A.sin_ficha(cur, suc_sel)
    finally:
        conn.close()
    nombres_suc = {s["sucursal_id"]: s["nombre_sucursal"] for s in sucs}
    por_suc = {}
    for p in lista:
        por_suc.setdefault(p["sucursal_id"], []).append(p["nombre"])
    return render_template("locales/admin/personas.html", personas=lista, sueltos=sueltos, sucursales=sucs,
                           suc_sel=suc_sel, nombres_suc=nombres_suc, por_suc=por_suc, seccion="personas",
                           dias=A.DIAS_HISTORIAL)


@locales_bp.route("/admin/equipos", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def admin_equipos():
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sucs, suc_sel = _filtro_sucursal(cur)
        if request.method == "POST":
            pid = request.form.get("id", type=int)
            if request.form.get("accion") == "eliminar" and pid:
                res = A.eliminar_equipo(conn, pid)
                flash("Equipo eliminado." if res == "eliminado" else
                      "El equipo tiene lecturas guardadas: quedó desactivado para no perder el historial SEREMI.",
                      "success" if res == "eliminado" else "warning")
            else:
                if not pid and request.form.get("sucursal_id", type=int) not in {s["sucursal_id"] for s in sucs}:
                    err = "Elige la sucursal del equipo nuevo."
                else:
                    err = A.guardar_equipo(conn, pid, request.form)
                flash(err or ("Equipo guardado." if pid else "Equipo agregado."), "danger" if err else "success")
            return redirect(url_for("locales.admin_equipos", sucursal=request.values.get("filtro") or None))
        with conn.cursor() as cur:
            lista = A.equipos(cur, suc_sel)
    finally:
        conn.close()
    return render_template("locales/admin/equipos.html", equipos=lista, sucursales=sucs, suc_sel=suc_sel,
                           tipos=list(L.RANGOS_TIPO), rangos=L.RANGOS_TIPO, seccion="equipos")


@locales_bp.route("/admin/fotos", methods=["POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def admin_fotos():
    res = FOTOS.procesar_pendientes(limite=10)
    flash(f"Drive: {res['subidas']} fotos copiadas, {res['errores']} con error." if res.get("script") else
          "El Apps Script todavía no acepta la carpeta locales.", "info")
    return redirect(url_for("locales.admin"))
