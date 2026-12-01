"""
Huente Locales (/locales) — app de los locales en la web: menú de módulos + registro de temperaturas.

Permisos: `locales` (todo), `locales.temperatura` (registrar), `locales.cocina` (cambio de aceite,
recepción de mercadería y cambio de turno), `locales.config` (equipos, rangos, responsables,
corrección de registros y sincronización con AppSheet). Ver diccionario § Huente Locales.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from flask import (Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

from utils import locales_db as L
from utils import locales_faltantes as F
from utils import locales_fotos as FOTOS
from utils import locales_modulos as M
from utils import locales_personal as PE
from utils import locales_sync
from utils.auth import login_requerido, permiso_alguno, permiso_modulo, tiene_permiso
from utils.db import get_db_connection

locales_bp = Blueprint("locales", __name__, url_prefix="/locales")

P_TEMP = "locales.temperatura"
P_CONFIG = "locales.config"
P_COCINA = "locales.cocina"

# Módulos del menú (mismo orden que la hoja Menu de AppSheet). endpoint=None: aún en AppSheet.
MODULOS = (
    ("Control sanitario", (
        ("temperatura", "Temperatura", "azul", "M10 13.5V5a2 2 0 1 1 4 0v8.5a4 4 0 1 1-4 0zM12 9v7", "locales.temperatura", None),
        ("productos", "Productos", "azul", "M3 18l2.5-8.5L19 6l2 12zM3 18h18M9 13h.01M14 11h.01M15 15h.01", "locales.temperatura", "productos"),
        ("personal", "Personal", "azul", "M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0", "locales.personal", None),
        ("sanitizacion", "Sanitización diaria", "azul", "M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5L18 18M6 18l2.5-2.5M15.5 8.5L18 6", None, None),
    )),
    ("Cocina y local", (
        ("cambio_aceite", "Cambio aceite", "ambar", "M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z", "locales.aceite", None),
        ("calidad_aceite", "Calidad aceite", "ambar", "M9 3h6M10 3v6L5 19a1.5 1.5 0 0 0 1.3 2h11.4a1.5 1.5 0 0 0 1.3-2L14 9V3M7.5 14h9", None, None),
        ("mantenciones", "Mantenciones", "ambar", "M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z", None, None),
        ("recepcion", "Recepción mercadería", "ambar", "M3.5 7.5L12 3l8.5 4.5v9L12 21l-8.5-4.5zM3.5 7.5L12 12l8.5-4.5M12 12v9", "locales.recepcion", None),
        ("cambio_turno", "Cambio de turno", "ambar", "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2", "locales.turno", None),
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
@permiso_alguno("locales", P_TEMP, P_COCINA, P_CONFIG)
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
            permiso = P_COCINA if endpoint in ("locales.aceite", "locales.recepcion", "locales.turno") else P_TEMP
            habilitado = bool(endpoint) and tiene_permiso(rol, permiso)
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
        PE.asegurar_tablas(conn)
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
                elif accion == "trabajador":
                    nombre = PE.limpiar_nombre(request.form.get("nombre", ""))
                    if PE.agregar_trabajador(conn, sid, nombre):
                        flash(f"«{nombre}» agregado al personal.", "success")
                    if request.form.get("tambien_responsable") and nombre:
                        cur.execute("""INSERT INTO loc_responsable (sucursal_id, nombre, activo) VALUES (%s, %s, 1)
                                       ON DUPLICATE KEY UPDATE activo = 1""", (sid, nombre))
                elif accion == "trabajador_estado":
                    PE.cambiar_estado_trabajador(conn, sid, request.form.get("id", type=int))
                elif accion in ("trabajador_mover", "responsable_mover"):
                    tabla = "loc_trabajador" if accion == "trabajador_mover" else "loc_responsable"
                    nueva = request.form.get("sucursal_nueva", type=int)
                    if nueva in {o["sucursal_id"] for o in (opciones or [])} and \
                            PE.mover(conn, tabla, request.form.get("id", type=int), sid, nueva):
                        flash(f"Movido a {L.nombre_sucursal(cur, nueva)}.", "success")
                elif accion == "responsable_estado":
                    cur.execute(
                        "UPDATE loc_responsable SET activo = 1 - activo WHERE id=%s AND sucursal_id=%s",
                        (request.form.get("id", type=int), sid),
                    )
                conn.commit()
                return redirect(url_for("locales.configuracion"))
            pts = L.puntos(cur, sid, solo_activos=False) if sid else []
            resp = L.responsables(cur, sid, solo_activos=False) if sid else []
            trab = PE.trabajadores(cur, sid, solo_activos=False) if sid else []
            nombre = L.nombre_sucursal(cur, sid) if sid else ""
    finally:
        conn.close()
    return render_template("locales/configuracion.html", sucursal=nombre, opciones=opciones,
                           puntos=pts, responsables=resp, trabajadores=trab, sucursal_id=sid, tipos=[t for t in L.RANGOS_TIPO if t != "Producto"])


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
    mod = locales_sync.sincronizar_modulos(forzar=True) or {}
    if res and "error" not in res:
        extra = "" if "error" in mod else (f", {mod.get('aceite_nuevas', 0)} de aceite, {mod.get('recepcion_nuevas', 0)} recepciones"
                                           f" y {mod.get('turno_nuevas', 0)} cambios de turno")
        flash(f"AppSheet: {res['equipos_nuevas']} lecturas de equipos y {res['productos_nuevas']} de productos nuevas{extra}.", "success")
    else:
        flash("No se pudo leer la planilla de AppSheet: " + ((res or {}).get("error") or "ocupado, intenta en un minuto"), "danger")
    current_app.logger.info("Locales: sincronización manual %s %s", res, mod)
    return redirect(url_for("locales.configuracion"))


# =========================================================================== Cocina y local


def _conn_mod():
    conn = get_db_connection()
    try:
        M.asegurar_tablas(conn)
    except Exception:
        conn.close()
        raise
    return conn


def _usuario() -> str:
    return session.get("usuario", "")


def _cuando():
    """Jefatura puede registrar algo que se hizo antes (fecha y hora); el local, siempre 'ahora'."""
    return M.fecha_hora_registro(request.form.get("cuando")) if _puede_config() else None


def _sin_sucursal():
    flash("Tu usuario no tiene sucursal asignada.", "warning")
    return redirect(url_for("locales.menu"))


def _ctx_comun(cur, sid):
    return {"responsables": L.responsables(cur, sid), "sucursal": L.nombre_sucursal(cur, sid),
            "puede_config": _puede_config(), "ahora": datetime.now(), "sync_drive": True,
            "sync_drive_url": url_for("locales.sincronizar_fotos")}


def _guardar_fotos(conn, modulo, registro_id, archivos):
    """archivos: [(item, FileStorage)]. Devuelve cuántas se guardaron; los errores no anulan el registro."""
    n = 0
    for item, f in archivos:
        try:
            if FOTOS.guardar(conn, modulo, registro_id, f, _usuario(), item=item):
                n += 1
        except Exception as exc:  # noqa: BLE001
            current_app.logger.warning("Locales: foto %s/%s no guardada: %s", modulo, registro_id, exc)
    return n


@locales_bp.route("/aceite", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_COCINA)
def aceite():
    conn = _conn_mod()
    try:
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
            if not sid:
                return _sin_sucursal()
            if request.method == "POST":
                tipo = request.form.get("tipo", "")
                nuevo, errores = M.guardar_aceite(conn, sid, tipo, request.form.get("litros", ""),
                                                  request.form.get("responsable", ""), request.form.get("obs", ""),
                                                  _usuario(), _cuando())
                if errores:
                    flash(" ".join(errores), "danger")
                    session["loc_borrador_mod"] = {"mod": "aceite", "form": request.form.to_dict()}
                    return redirect(url_for("locales.aceite"))
                litros = M.parse_num(request.form.get("litros"))
                flash(f"{tipo} de aceite registrado" + (f" ({litros:g} L)." if litros else "."), "success")
                return redirect(url_for("locales.menu"))
            ctx = _ctx_comun(cur, sid)
            estado = M.estado_aceite(cur, sid)
            historial = M.ultimos(cur, "loc_aceite", sid, 12)
    finally:
        conn.close()
    previo = session.pop("loc_borrador_mod", None)
    form = previo["form"] if previo and previo.get("mod") == "aceite" else {}
    return render_template("locales/aceite.html", opciones=opciones, estado=estado, historial=historial,
                           tipos=M.TIPOS_ACEITE, equipo=M.EQUIPO_ACEITE, form=form, **ctx)


@locales_bp.route("/recepcion", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_COCINA)
def recepcion():
    conn = _conn_mod()
    try:
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
            if not sid:
                return _sin_sucursal()
            if request.method == "POST":
                nuevo, errores, avisos = M.guardar_recepcion(conn, sid, request.form, _usuario(), _cuando())
                if errores:
                    flash(" ".join(errores), "danger")
                    session["loc_borrador_mod"] = {"mod": "recepcion", "form": request.form.to_dict()}
                    return redirect(url_for("locales.recepcion"))
                n = _guardar_fotos(conn, "recepcion", nuevo, [("guia", f) for f in request.files.getlist("foto")][:4])
                msg = f"Recepción de {request.form.get('producto_otro') or request.form.get('producto')} " \
                      f"({request.form.get('resultado', '').lower()}) registrada" + (f" con {n} foto{'s' if n != 1 else ''}." if n else ".")
                flash(msg + (" Ojo: " + " ".join(avisos) if avisos else ""), "warning" if avisos else "success")
                return redirect(url_for("locales.menu"))
            ctx = _ctx_comun(cur, sid)
            historial = M.ultimos(cur, "loc_recepcion", sid, 12)
            fotos = FOTOS.fotos_de(cur, "recepcion", [h["id"] for h in historial])
    finally:
        conn.close()
    previo = session.pop("loc_borrador_mod", None)
    form = previo["form"] if previo and previo.get("mod") == "recepcion" else {}
    return render_template("locales/recepcion.html", opciones=opciones, historial=historial, fotos=fotos,
                           productos=M.PRODUCTOS_RECEPCION, temp_max=M.TEMP_RECEPCION_MAX, form=form,
                           hoy=date.today(), **ctx)


@locales_bp.route("/turno", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_COCINA)
def turno():
    conn = _conn_mod()
    try:
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
            if not sid:
                return _sin_sucursal()
            if request.method == "POST":
                archivos = [(cod, request.files.get(f"foto_{cod}")) for cod, _ in M.ITEMS_TURNO]
                archivos = [(c, f) for c, f in archivos if f and f.filename]
                nuevo, errores = M.guardar_turno(conn, sid, request.form, {c for c, _ in archivos}, _usuario(), _cuando())
                if errores:
                    flash(" ".join(errores[:4]) + (" …" if len(errores) > 4 else ""), "danger")
                    session["loc_borrador_mod"] = {"mod": "turno", "form": request.form.to_dict()}
                    return redirect(url_for("locales.turno"))
                n = _guardar_fotos(conn, "turno", nuevo, archivos)
                obs = sum(1 for cod, _ in M.ITEMS_TURNO if request.form.get(f"estado_{cod}") == "obs")
                flash("Cambio de turno registrado" + (f": {obs} con observación y {n} foto{'s' if n != 1 else ''}." if obs else ": todo bien."),
                      "warning" if obs else "success")
                return redirect(url_for("locales.menu"))
            ctx = _ctx_comun(cur, sid)
            historial = M.ultimos(cur, "loc_turno", sid, 8)
            items = M.items_de_turnos(cur, [h["id"] for h in historial])
            fotos = FOTOS.fotos_de(cur, "turno", [h["id"] for h in historial])
    finally:
        conn.close()
    previo = session.pop("loc_borrador_mod", None)
    form = previo["form"] if previo and previo.get("mod") == "turno" else {}
    for h in historial:
        h["items"] = items.get(h["id"], [])
        h["n_obs"] = sum(1 for i in h["items"] if i["estado"] == "obs")
        h["fotos"] = {f["item"]: f for f in fotos.get(h["id"], [])}
    return render_template("locales/turno.html", opciones=opciones, historial=historial, items=M.ITEMS_TURNO,
                           form=form, **ctx)


@locales_bp.route("/registro/<modulo>/<int:registro_id>/excluir", methods=["POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def excluir_registro(modulo, registro_id):
    tablas = {"aceite": "loc_aceite", "recepcion": "loc_recepcion", "turno": "loc_turno"}
    if modulo not in tablas:
        abort(404)
    excluir_ = request.form.get("accion") != "restaurar"
    conn = _conn_mod()
    try:
        M.excluir(conn, tablas[modulo], registro_id, excluir_, _usuario())
    finally:
        conn.close()
    flash("Registro excluido de los informes." if excluir_ else "Registro restaurado.", "success")
    return redirect(url_for(f"locales.{modulo}") + f"#r{registro_id}")


@locales_bp.route("/foto/<int:foto_id>")
@login_requerido
@permiso_alguno(P_COCINA, P_CONFIG)
def ver_foto(foto_id):
    conn = _conn_mod()
    try:
        with conn.cursor() as cur:
            f = FOTOS.foto(cur, foto_id)
    finally:
        conn.close()
    if not f or (_sucursal_fija() and int(_sucursal_fija()) != f["sucursal_id"]) or (not _sucursal_fija() and not _puede_config()):
        abort(404)
    if f["archivo"]:
        return send_file(f["archivo"], max_age=86400)
    if f.get("drive_url"):
        return redirect(f["drive_url"])
    abort(404)


@locales_bp.route("/fotos/sincronizar", methods=["POST"])
@login_requerido
@permiso_alguno(P_COCINA, P_CONFIG)
def sincronizar_fotos():
    """Copia a Drive las fotos pendientes (lo llama el navegador al abrir una pantalla)."""
    return jsonify({"ok": True, **FOTOS.procesar_pendientes(limite=4)})


# =========================================================================== Personal (control sanitario)


@locales_bp.route("/personal", methods=["GET", "POST"])
@login_requerido
@permiso_modulo(P_TEMP)
def personal():
    """Higiene del personal: una evaluación por trabajador y día (igual que la hoja Registro_Personal)."""
    hoy = date.today()
    fecha = hoy
    if _puede_config():
        try:
            pedida = datetime.strptime(request.values.get("fecha", ""), "%Y-%m-%d").date()
            if hoy - timedelta(days=7) <= pedida <= hoy:
                fecha = pedida
        except ValueError:
            pass
    conn = get_db_connection()
    try:
        PE.asegurar_tablas(conn)
        with conn.cursor() as cur:
            sid, opciones = _sucursal_activa(cur)
            if not sid:
                return _sin_sucursal()
            if request.method == "POST":
                volver = url_for("locales.personal", fecha=fecha.isoformat() if fecha != hoy else None)
                if request.form.get("accion") == "nuevo":
                    nombre = request.form.get("nombre", "")
                    if PE.agregar_trabajador(conn, sid, nombre):
                        flash(f"«{PE.limpiar_nombre(nombre)}» agregado a la lista.", "success")
                    else:
                        flash("Escribe el nombre del trabajador.", "warning")
                    return redirect(volver + "#lista")
                if request.form.get("accion") == "llamar":
                    nombre = PE.llamar(conn, sid, fecha, request.form.get("trabajador_id", type=int) or 0, _usuario())
                    if nombre:
                        flash(f"«{nombre}» agregado {'hoy' if fecha == hoy else 'ese día'} como apoyo. Mañana vuelve a su sucursal.", "success")
                    else:
                        flash("Elige a quién llamar.", "warning")
                    return redirect(volver + "#lista")
                if request.form.get("accion") == "soltar":
                    ok_ = PE.soltar(conn, sid, fecha, request.form.get("trabajador_id", type=int) or 0)
                    flash("Quitado del día." if ok_ else "Ya fue evaluado aquí: no se puede quitar (jefatura puede excluir el registro).",
                          "success" if ok_ else "warning")
                    return redirect(volver + "#lista")
                if request.form.get("accion") == "estado" and _puede_config():
                    PE.cambiar_estado_trabajador(conn, sid, request.form.get("id", type=int))
                    return redirect(volver + "#lista")
                cuando = None
                if fecha != hoy:
                    cuando = datetime.combine(fecha, datetime.now().time()).replace(microsecond=0)
                n, errores, avisos = PE.guardar_dia(conn, sid, fecha, request.form, request.form.get("responsable", ""),
                                                    _usuario(), cuando)
                if errores:
                    flash(" ".join(errores), "danger")
                    session["loc_borrador_mod"] = {"mod": "personal", "form": request.form.to_dict()}
                    return redirect(volver)
                msg = f"Personal: {n} evaluado{'s' if n != 1 else ''}."
                flash(msg + (" Ojo: " + " ".join(avisos) if avisos else ""), "warning" if avisos else "success")
                return redirect(url_for("locales.menu"))
            lista = PE.trabajadores(cur, sid, solo_activos=False)
            de_visita = PE.visitas(cur, sid, fecha)
            fuera_hoy = PE.prestados(cur, sid, fecha)
            otras = PE.disponibles_otras(cur, sid, fecha)
            hechas = PE.evaluaciones_dia(cur, sid, fecha)
            historial = PE.ultimos(cur, sid, 7)
            responsables = L.responsables(cur, sid)
            ya = {r["nombre"].lower() for r in responsables}
            if de_visita:
                cur.execute(f"""SELECT DISTINCT r.nombre FROM loc_responsable r JOIN loc_trabajador t
                                ON t.sucursal_id = r.sucursal_id AND t.nombre = r.nombre AND r.activo = 1
                                WHERE t.id IN ({','.join(['%s'] * len(de_visita))})""", [v["id"] for v in de_visita])
                responsables = responsables + [{"nombre": r["nombre"]} for r in cur.fetchall() or [] if r["nombre"].lower() not in ya]
            nombre_suc = L.nombre_sucursal(cur, sid)
    finally:
        conn.close()
    previo = session.pop("loc_borrador_mod", None)
    form = previo["form"] if previo and previo.get("mod") == "personal" else {}
    activos = [t for t in lista if t["activo"]] + de_visita
    for t in activos:
        t["fuera"] = fuera_hoy.get(t["id"])
        t["hoy"] = hechas.get(t["nombre"].strip().lower())
        t["malos_hoy"] = PE.incumplimientos(t["hoy"]) if t["hoy"] else []
    dias = []
    for r in historial:
        if not dias or dias[-1]["fecha"] != r["fecha"]:
            dias.append({"fecha": r["fecha"], "filas": []})
        dias[-1]["filas"].append(r)
    responsable_sel = form.get("responsable") or next((h["responsable"] for h in hechas.values() if h.get("responsable")), "")
    return render_template(
        "locales/personal.html", sucursal=nombre_suc, opciones=opciones, fecha=fecha, hoy=hoy, trabajadores=activos,
        inactivos=[t for t in lista if not t["activo"]], criterios=PE.CRITERIOS, dias=dias, form=form,
        responsables=responsables, responsable_sel=responsable_sel, puede_config=_puede_config(),
        evaluados=sum(1 for t in activos if t["hoy"]), otras=otras,
        n_lista=sum(1 for t in activos if not t["fuera"]),
    )


@locales_bp.route("/personal/<int:registro_id>/excluir", methods=["POST"])
@login_requerido
@permiso_modulo(P_CONFIG)
def personal_excluir(registro_id):
    excluir_ = request.form.get("accion") != "restaurar"
    conn = get_db_connection()
    try:
        PE.excluir(conn, registro_id, excluir_, _usuario())
    finally:
        conn.close()
    flash("Registro excluido de los informes." if excluir_ else "Registro restaurado.", "success")
    return redirect(url_for("locales.personal") + f"#p{registro_id}")

from routes import locales_admin_routes  # noqa: E402,F401  (registra /locales/admin en este blueprint)
