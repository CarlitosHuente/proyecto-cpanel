"""
Huente Locales (/locales) — app de los locales en la web: menú de módulos + registro de temperaturas.

Permisos: `locales` (todo), `locales.temperatura` (registrar), `locales.config` (equipos, rangos,
responsables y sincronización con AppSheet). Ver diccionario § Huente Locales.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from flask import Blueprint, Response, current_app, flash, redirect, render_template, request, session, url_for

from utils import locales_db as L
from utils import locales_faltantes as F
from utils import locales_sync
from utils.auth import login_requerido, permiso_alguno, permiso_modulo, tiene_permiso
from utils.db import get_db_connection

locales_bp = Blueprint("locales", __name__, url_prefix="/locales")

P_TEMP = "locales.temperatura"
P_CONFIG = "locales.config"

# Módulos del menú (mismo orden que la hoja Menu de AppSheet). endpoint=None: aún en AppSheet.
MODULOS = (
    ("Control sanitario", (
        ("temperatura", "Temperatura", "azul", "M10 13.5V5a2 2 0 1 1 4 0v8.5a4 4 0 1 1-4 0zM12 9v7", "locales.temperatura", None),
        ("productos", "Productos", "azul", "M3 18l2.5-8.5L19 6l2 12zM3 18h18M9 13h.01M14 11h.01M15 15h.01", "locales.temperatura", "productos"),
        ("personal", "Personal", "azul", "M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0", None, None),
        ("sanitizacion", "Sanitización diaria", "azul", "M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5L18 18M6 18l2.5-2.5M15.5 8.5L18 6", None, None),
    )),
    ("Cocina y local", (
        ("cambio_aceite", "Cambio aceite", "ambar", "M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z", None, None),
        ("calidad_aceite", "Calidad aceite", "ambar", "M9 3h6M10 3v6L5 19a1.5 1.5 0 0 0 1.3 2h11.4a1.5 1.5 0 0 0 1.3-2L14 9V3M7.5 14h9", None, None),
        ("mantenciones", "Mantenciones", "ambar", "M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z", None, None),
        ("recepcion", "Recepción mercadería", "ambar", "M3.5 7.5L12 3l8.5 4.5v9L12 21l-8.5-4.5zM3.5 7.5L12 12l8.5-4.5M12 12v9", None, None),
        ("cambio_turno", "Cambio de turno", "ambar", "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2", None, None),
    )),
)


def _sucursal_fija():
    return session.get("sucursal_id")


def _puede_config() -> bool:
    return tiene_permiso(session.get("rol", "invitado"), P_CONFIG)


def _sucursal_activa(cur):
    """(sucursal_id, lista para selector o None). Usuario de local: su sucursal, sin elegir."""
    fija = _sucursal_fija()
    if fija:
        return int(fija), None
    if not _puede_config():
        # Usuario de local sin sucursal asignada: no ve ninguna (no se le ofrecen todas).
        return None, None
    opciones = L.sucursales_con_puntos(cur)
    elegida = request.args.get("sucursal_id", type=int) or session.get("loc_sucursal")
    ids = {o["sucursal_id"] for o in opciones}
    if elegida not in ids:
        elegida = opciones[0]["sucursal_id"] if opciones else None
    if elegida:
        session["loc_sucursal"] = elegida
    return elegida, opciones


def _conn():
    conn = get_db_connection()
    try:
        L.asegurar_tablas(conn)
    except Exception:
        conn.close()
        raise
    return conn


@locales_bp.route("/")
@login_requerido
@permiso_alguno("locales", P_TEMP, P_CONFIG)
def menu():
    hoy = date.today()
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
            nombre = L.nombre_sucursal(cur, sid) if sid else "Sin sucursal"
            avance = L.avance_dia(cur, sid, hoy) if sid else {}
    finally:
        conn.close()
    turno = L.turno_actual()
    pendiente_temp = bool(avance) and not avance[turno]["completo"]
    rol = session.get("rol", "invitado")
    grupos = []
    for titulo, items in MODULOS:
        mods = []
        for mid, label, tono, d, endpoint, ancla in items:
            habilitado = bool(endpoint) and tiene_permiso(rol, P_TEMP)
            href = url_for(endpoint) + (f"#{ancla}" if ancla else "") if habilitado else None
            mods.append({"id": mid, "label": label, "tono": tono, "d": d, "href": href,
                         "pendiente": habilitado and mid in ("temperatura", "productos") and pendiente_temp})
        grupos.append({"titulo": titulo, "items": mods})
    from utils.despacho_entregas import fecha_larga

    return render_template(
        "locales/menu.html", grupos=grupos, sucursal=nombre, opciones=opciones, sucursal_id=sid,
        hoy_txt=fecha_larga(), turno=turno, turno_label=dict((t[0], t[1]) for t in L.TURNOS)[turno],
        avance=avance, puede_config=_puede_config(),
    )


@locales_bp.route("/temperatura", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_TEMP)
def temperatura():
    hoy = date.today()
    fecha = hoy
    # Jefatura puede corregir días anteriores (hasta 7); el local solo el día de hoy.
    if _puede_config():
        try:
            pedida = datetime.strptime(request.values.get("fecha", ""), "%Y-%m-%d").date()
            if hoy - timedelta(days=7) <= pedida <= hoy:
                fecha = pedida
        except ValueError:
            pass
    turno = request.values.get("turno") or L.turno_actual()
    if turno not in L.TURNO_IDS:
        turno = L.turno_actual()

    conn = _conn()
    try:
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
            if not sid:
                flash("Tu usuario no tiene sucursal asignada.", "warning")
                return redirect(url_for("locales.menu"))
            if request.method == "POST":
                valores = {}
                for clave, val in request.form.items():
                    if clave.startswith("t_"):
                        try:
                            pid = int(clave[2:])
                        except ValueError:
                            continue
                        accion = request.form.get(f"a_{pid}") or ""
                        if accion == "__otra__":
                            accion = request.form.get(f"o_{pid}") or ""
                        valores[pid] = {"temp": val, "accion": accion}
                n, errores = L.guardar_turno(conn, sid, fecha, turno, valores,
                                             request.form.get("responsable", ""), session.get("usuario", ""))
                if errores:
                    for e in errores[:6]:
                        flash(e, "danger")
                    session["loc_borrador"] = {"turno": turno, "fecha": fecha.isoformat(),
                                               "form": request.form.to_dict()}
                    return redirect(url_for("locales.temperatura", turno=turno, fecha=fecha.isoformat()))
                session.pop("loc_borrador", None)
                with conn.cursor() as c2:
                    sin_accion = [p["nombre"] for p in L.puntos(c2, sid) if p["id"] in valores
                                  and (L.parse_temp(valores[p["id"]]["temp"]) is not None)
                                  and L.fuera_de_rango(L.parse_temp(valores[p["id"]]["temp"]), p["rango_min"], p["rango_max"])
                                  and not (valores[p["id"]]["accion"] or "").strip()]
                msg = f"Turno {dict((t[0], t[1]) for t in L.TURNOS)[turno].lower()} guardado: {n} temperaturas."
                if sin_accion:
                    flash(msg + " Fuera de rango sin acción anotada: " + ", ".join(sin_accion) + ".", "warning")
                else:
                    flash(msg, "success")
                return redirect(url_for("locales.menu"))

            pts = L.puntos(cur, sid)
            guardadas = L.lecturas_turno(cur, sid, fecha, turno)
            resp = L.responsables(cur, sid)
            avance = L.avance_dia(cur, sid, fecha)
            nombre = L.nombre_sucursal(cur, sid)
    finally:
        conn.close()

    borrador = session.pop("loc_borrador", None)  # se usa una sola vez (tras un error)
    form_previo = borrador["form"] if borrador and borrador.get("turno") == turno and borrador.get("fecha") == fecha.isoformat() else {}
    responsable_sel = form_previo.get("responsable") or next((g["responsable"] for g in guardadas.values() if g.get("responsable")), "")
    for p in pts:
        g = guardadas.get(p["id"])
        p["valor"] = form_previo.get(f"t_{p['id']}") if form_previo else (f"{float(g['temperatura']):g}" if g else "")
        p["accion"] = form_previo.get(f"a_{p['id']}") if form_previo else ((g or {}).get("accion") or "")
        p["rango_txt"] = f"{p['rango_min']:g} a {p['rango_max']:g} °C"
    return render_template(
        "locales/temperatura.html", sucursal=nombre, opciones=opciones, fecha=fecha, hoy=hoy,
        turno=turno, turnos=L.TURNOS, avance=avance,
        equipos=[p for p in pts if p["clase"] == "equipo"], productos=[p for p in pts if p["clase"] == "producto"],
        responsables=resp, responsable_sel=responsable_sel, acciones=L.ACCIONES_CORRECTIVAS,
        puede_config=_puede_config(), ya_guardado=bool(guardadas), con_borrador=bool(form_previo),
        clave_borrador=f"loc-temp:{sid}:{fecha.isoformat()}:{turno}",
    )


@locales_bp.route("/configuracion", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def configuracion():
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
            if request.method == "POST" and sid:
                accion = request.form.get("accion")
                if accion == "puntos":
                    for p in L.puntos(cur, sid, solo_activos=False):
                        pid = p["id"]
                        rmin = L.parse_temp(request.form.get(f"min_{pid}"))
                        rmax = L.parse_temp(request.form.get(f"max_{pid}"))
                        nombre = (request.form.get(f"nom_{pid}") or p["nombre"]).strip()[:120]
                        activo = 1 if request.form.get(f"act_{pid}") else 0
                        if rmin is None or rmax is None or rmin >= rmax:
                            flash(f"{p['nombre']}: rango no válido, no se cambió.", "warning")
                            continue
                        cur.execute(
                            "UPDATE loc_punto SET nombre=%s, rango_min=%s, rango_max=%s, activo=%s WHERE id=%s AND sucursal_id=%s",
                            (nombre, rmin, rmax, activo, pid, sid),
                        )
                    flash("Equipos y rangos guardados.", "success")
                elif accion == "nuevo_punto":
                    nombre = (request.form.get("nombre") or "").strip()[:120]
                    clase = "producto" if request.form.get("clase") == "producto" else "equipo"
                    tipo = request.form.get("tipo") if clase == "equipo" else "Producto"
                    if tipo not in L.RANGOS_TIPO:
                        tipo = "Refrigeración"
                    if nombre:
                        rmin, rmax = L.RANGOS_TIPO[tipo]
                        cur.execute("SELECT COUNT(*) AS n FROM loc_punto WHERE sucursal_id=%s", (sid,))
                        n = int((cur.fetchone() or {}).get("n") or 0) + 1
                        cur.execute(
                            """INSERT INTO loc_punto (codigo, nombre, clase, tipo, sucursal_id, rango_min, rango_max, activo, orden)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s)""",
                            (f"S{sid}-{datetime.now():%y%m%d%H%M%S}", nombre, clase, tipo, sid, rmin, rmax, 500 + n),
                        )
                        flash(f"«{nombre}» agregado con rango {rmin:g} a {rmax:g} °C.", "success")
                elif accion == "responsable":
                    nombre = " ".join((request.form.get("nombre") or "").split())[:120]
                    if nombre:
                        cur.execute(
                            """INSERT INTO loc_responsable (sucursal_id, nombre, activo) VALUES (%s, %s, 1)
                               ON DUPLICATE KEY UPDATE activo = 1""",
                            (sid, nombre),
                        )
                        flash(f"«{nombre}» agregado.", "success")
                elif accion == "responsable_estado":
                    cur.execute(
                        "UPDATE loc_responsable SET activo = 1 - activo WHERE id=%s AND sucursal_id=%s",
                        (request.form.get("id", type=int), sid),
                    )
                conn.commit()
                return redirect(url_for("locales.configuracion"))
            pts = L.puntos(cur, sid, solo_activos=False) if sid else []
            resp = L.responsables(cur, sid, solo_activos=False) if sid else []
            nombre = L.nombre_sucursal(cur, sid) if sid else ""
    finally:
        conn.close()
    return render_template("locales/configuracion.html", sucursal=nombre, opciones=opciones,
                           puntos=pts, responsables=resp, tipos=[t for t in L.RANGOS_TIPO if t != "Producto"])


@locales_bp.route("/registros", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def registros():
    """Corrección manual de lecturas (jefatura): editar o excluir, con traza de quién y cuándo."""
    try:
        fecha = datetime.strptime(request.values.get("fecha", ""), "%Y-%m-%d").date()
    except ValueError:
        fecha = date.today()
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
        if request.method == "POST" and sid:
            lid = request.form.get("id", type=int)
            accion = request.form.get("accion")
            usuario = session.get("usuario", "")
            if accion == "corregir":
                err = L.corregir_lectura(conn, lid, sid, request.form.get("temperatura", ""),
                                         request.form.get("accion_correctiva", ""),
                                         request.form.get("responsable", ""), usuario)
                flash(err or "Registro corregido.", "danger" if err else "success")
            elif accion in ("excluir", "restaurar"):
                L.excluir_lectura(conn, lid, sid, accion == "excluir", usuario)
                flash("Registro excluido de los informes." if accion == "excluir" else "Registro restaurado.", "success")
            return redirect(url_for("locales.registros", fecha=fecha.isoformat()) + (f"#r{lid}" if lid else ""))
        with conn.cursor() as cur:
            filas = L.lecturas_dia(cur, sid, fecha) if sid else []
            nombre = L.nombre_sucursal(cur, sid) if sid else ""
    finally:
        conn.close()
    turnos = dict((t[0], t[1]) for t in L.TURNOS)
    return render_template("locales/registros.html", sucursal=nombre, opciones=opciones, fecha=fecha,
                           hoy=date.today(), filas=filas, turnos=turnos)


def _filtros_faltantes(cur):
    dias = request.values.get("dias", type=int)
    if dias not in F.PERIODOS:
        dias = 30
    clase = request.values.get("clase", "")
    if clase not in ("equipo", "producto"):
        clase = ""
    opciones = L.sucursales_con_puntos(cur)
    validos = {o["sucursal_id"] for o in opciones}
    pedida = request.values.get("sucursal", type=int)
    ids = [pedida] if pedida in validos else sorted(validos)
    return dias, clase, opciones, (pedida if pedida in validos else None), ids


@locales_bp.route("/faltantes", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def faltantes():
    """Reporte de temperaturas faltantes (30/60/90 días) + carga masiva del mismo Excel."""
    resultado = None
    locales_sync.sincronizar()  # que cuente lo último registrado en AppSheet (máx. cada 20 min)
    conn = _conn()
    try:
        if request.method == "POST":
            archivo = request.files.get("archivo")
            if not archivo or not archivo.filename:
                flash("Elige el Excel a cargar.", "warning")
            elif not archivo.filename.lower().endswith((".xlsx", ".xlsm")):
                flash("El archivo debe ser Excel (.xlsx).", "danger")
            else:
                with conn.cursor() as cur:
                    filas, errores, vacias = F.leer_carga(cur, archivo)
                resultado = {"errores": errores, "vacias": vacias, "validas": len(filas), "nombre": archivo.filename}
                if not errores:
                    resultado.update(F.guardar_carga(conn, filas, session.get("usuario", "")))
                    current_app.logger.info("Locales: carga masiva %s por %s: %s", archivo.filename,
                                            session.get("usuario"), {k: v for k, v in resultado.items() if k != "errores"})
        with conn.cursor() as cur:
            dias, clase, opciones, suc_sel, ids = _filtros_faltantes(cur)
            desde, hasta = F.rango_fechas(dias)
            filas, resumen = F.faltantes(cur, ids, desde, hasta, clase)
    finally:
        conn.close()
    total = {"esperados": sum(r["esperados"] for r in resumen.values()), "faltan": len(filas)}
    total["cumplimiento"] = round(100 * (total["esperados"] - total["faltan"]) / total["esperados"], 1) if total["esperados"] else 100.0
    return render_template("locales/faltantes.html", dias=dias, clase=clase, opciones=opciones, suc_sel=suc_sel,
                           desde=desde, hasta=hasta, resumen=sorted(resumen.values(), key=lambda r: r["sucursal"]),
                           total=total, periodos=F.PERIODOS, resultado=resultado)


@locales_bp.route("/faltantes/excel")
@login_requerido
@permiso_modulo(P_CONFIG)
def faltantes_excel():
    conn = _conn()
    try:
        with conn.cursor() as cur:
            dias, clase, opciones, suc_sel, ids = _filtros_faltantes(cur)
            desde, hasta = F.rango_fechas(dias)
            filas, _ = F.faltantes(cur, ids, desde, hasta, clase)
            nombre_suc = next((o["nombre_sucursal"] for o in opciones if o["sucursal_id"] == suc_sel), "Todas")
    finally:
        conn.close()
    titulo = f"Temperaturas faltantes · {nombre_suc} · {desde:%d-%m-%Y} a {hasta:%d-%m-%Y} ({len(filas)} espacios)"
    datos = F.excel_faltantes(filas, titulo)
    import unicodedata
    suc_ascii = unicodedata.normalize("NFKD", nombre_suc).encode("ascii", "ignore").decode().replace(" ", "_").replace(".", "")
    archivo = f"temperaturas_faltantes_{suc_ascii}_{dias}d_{hasta:%Y%m%d}.xlsx"
    return Response(datos, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{archivo}"', "Cache-Control": "no-store"})


@locales_bp.route("/sincronizar", methods=["POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def sincronizar():
    res = locales_sync.sincronizar(forzar=True)
    if res and "error" not in res:
        flash(f"AppSheet: {res['equipos_nuevas']} lecturas de equipos y {res['productos_nuevas']} de productos nuevas.", "success")
    else:
        flash("No se pudo leer la planilla de AppSheet: " + ((res or {}).get("error") or "ocupado, intenta en un minuto"), "danger")
    current_app.logger.info("Locales: sincronización manual %s", res)
    return redirect(url_for("locales.configuracion"))
