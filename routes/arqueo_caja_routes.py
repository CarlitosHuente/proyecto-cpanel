import io
import os
import secrets
import threading
import time
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import List, Optional

import pandas as pd
from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from utils.arqueo_caja_canal_ui_config import (
    etiqueta_canal,
    load_ui_config,
    normalizar_entradas_config,
    save_ui_config,
    sort_tuple_canal,
)
from utils.arqueo_reporte_tipos import reporte_tipos_pago_mes
from utils.arqueo_tipo_pago_config import (
    listar_grupos_para_ui,
    load_tipos_pago_config,
    normalizar_grupos_config,
    save_tipos_pago_config,
)
from utils.arqueo_caja_import import (
    filas_para_insert,
    leer_arqueo_excel,
    normalizar_canal,
    parse_monto_entrada,
    parse_propina_opcional,
)
from utils.auth import login_requerido, permiso_modulo
from utils.arqueo_db import cerrar_conexion_peticion
from utils.arqueo_db import conexion_arqueo as get_db_connection
from utils.formato_dinero import dinero_presentacion

arqueo_caja_bp = Blueprint("arqueo_caja", __name__, url_prefix="/arqueo-caja")

# Una sola conexión MySQL por petición (ver utils/arqueo_db.py). A nivel app porque
# Contab (prorrateos) también usa el reporte de tipos de pago.
arqueo_caja_bp.teardown_app_request(cerrar_conexion_peticion)

_SESSION_SUC = "arqueo_sucursal_id"


def _recordar_sucursal(sucursal_id) -> None:
    if sucursal_id:
        session[_SESSION_SUC] = int(sucursal_id)


def _sucursal_recordada() -> Optional[int]:
    v = session.get(_SESSION_SUC)
    try:
        return int(v) if v else None
    except (TypeError, ValueError):
        return None


def _listar_sucursales():
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT sucursal_id, nombre_sucursal FROM Sucursales ORDER BY nombre_sucursal"
            )
            return cur.fetchall() or []
    finally:
        conn.close()


def _sumar_sistema_por_canal(rows):
    """rows: list dict desc_cta, debe, haber -> dict canal_norm -> {neto, muestra}"""
    buckets = {}
    for r in rows:
        cn = normalizar_canal(r.get("desc_cta"))
        if not cn:
            continue
        net = Decimal(str(r["debe"])) - Decimal(str(r["haber"]))
        if cn not in buckets:
            buckets[cn] = {"neto": Decimal("0"), "muestra": (r.get("desc_cta") or "").strip()}
        buckets[cn]["neto"] += net
    return buckets


def _fmt_esperado_sistema(val: Decimal) -> str:
    return dinero_presentacion(val)


def _entero_dinero(val) -> int:
    d = Decimal(str(val))
    return int(d.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _num_txt(val) -> str:
    """Monto para precargar un input: sin ".00" si es entero (15000.00 -> 15000)."""
    if val is None:
        return ""
    d = Decimal(str(val))
    if d == d.to_integral_value():
        return str(int(d))
    return format(d.normalize(), "f")


def _parse_fecha(s) -> Optional[date]:
    if not s:
        return None
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _fecha_sugerida_terreno(sucursal_id: int) -> date:
    """Última fecha con captura terreno en esa sucursal + 1; si no hay, última FEC_COMPR en líneas + 1; si no, hoy."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT MAX(fecha) AS mx FROM arqueo_caja_terreno WHERE sucursal_id = %s",
                (sucursal_id,),
            )
            row = cur.fetchone()
            mx = row["mx"] if row else None
            if mx:
                if hasattr(mx, "date"):
                    mx = mx.date()
                return mx + timedelta(days=1)
            cur.execute(
                "SELECT MAX(fec_compr) AS mx FROM arqueo_caja_lineas WHERE sucursal_id = %s",
                (sucursal_id,),
            )
            row2 = cur.fetchone()
            mx2 = row2["mx"] if row2 else None
            if mx2:
                if hasattr(mx2, "date"):
                    mx2 = mx2.date()
                return mx2 + timedelta(days=1)
    finally:
        conn.close()
    return date.today()


def _canales_dropdown(_sucursal_id: int) -> List[dict]:
    """Opciones edición puntual: mismos canales que terreno (globales por import en cualquier sucursal)."""
    merged = _distinct_norms_globales()
    norms = sorted(merged.keys(), key=lambda cn: (sort_tuple_canal(cn), cn))
    out = []
    for cn in norms:
        muestra = merged[cn]
        out.append(
            {
                "norm": cn,
                "etiqueta": etiqueta_canal(cn, muestra),
                "muestra": muestra,
            }
        )
    return out


def _filas_grilla_terreno(sucursal_id: int, fecha: date, caja: int) -> List[dict]:
    """Canales = unión(normas globales en líneas, capturas ya guardadas en terreno para esta caja/fecha).
    Esperado sistema = neto import (DEBE−HABER) solo para esta sucursal y fecha.
    También trae lo ya guardado en la otra caja, para mostrar la diferencia C1+C2 − sistema."""
    norm_map_global = _distinct_norms_globales()
    pref = {}
    otra = {}
    sistema_rows = []
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT desc_cta, debe, haber FROM arqueo_caja_lineas
                   WHERE sucursal_id = %s AND fec_compr = %s ORDER BY id""",
                (sucursal_id, fecha),
            )
            sistema_rows = cur.fetchall() or []
            cur.execute(
                """SELECT caja, canal_norm, canal_raw, monto, propina FROM arqueo_caja_terreno
                   WHERE sucursal_id = %s AND fecha = %s""",
                (sucursal_id, fecha),
            )
            for r in cur.fetchall() or []:
                if int(r.get("caja") or 1) == caja:
                    pref[r["canal_norm"]] = {
                        "monto": r["monto"],
                        "propina": r.get("propina"),
                    }
                else:
                    otra[r["canal_norm"]] = r["monto"]
    finally:
        conn.close()
    sis_buckets = _sumar_sistema_por_canal(sistema_rows)
    norms = set(norm_map_global.keys()) | set(pref.keys())
    norms_sorted = sorted(norms, key=lambda cn: (sort_tuple_canal(cn), cn))
    rows = []
    for cn in norms_sorted:
        p = pref.get(cn, {})
        muestra = norm_map_global.get(cn) or sis_buckets.get(cn, {}).get("muestra") or cn
        lab = etiqueta_canal(cn, muestra)
        m_pref = p.get("monto")
        prop_pref = p.get("propina")
        if cn in sis_buckets:
            esp_txt = _fmt_esperado_sistema(sis_buckets[cn]["neto"])
            esp_num = str(sis_buckets[cn]["neto"])
        else:
            esp_txt = "—"
            esp_num = ""
        otra_m = otra.get(cn)
        rows.append(
            {
                "canonical_norm": cn,
                "etiqueta": lab,
                "esperado_display": esp_txt,
                "esperado_num": esp_num,
                "otra_caja_num": "" if otra_m is None else str(otra_m),
                "otra_caja_display": "—" if otra_m is None else dinero_presentacion(otra_m),
                "monto_pref": _num_txt(m_pref),
                "propina_pref": _num_txt(prop_pref),
            }
        )
    # Canales que solo están en la otra caja (p. ej. "Otro" cargado en edición puntual):
    # se muestran igual para que la diferencia del día sea completa.
    for cn in sorted(set(otra) - norms, key=lambda c: (sort_tuple_canal(c), c)):
        otra_m = otra[cn]
        rows.append(
            {
                "canonical_norm": cn,
                "etiqueta": etiqueta_canal(cn, sis_buckets.get(cn, {}).get("muestra") or cn),
                "esperado_display": _fmt_esperado_sistema(sis_buckets[cn]["neto"]) if cn in sis_buckets else "—",
                "esperado_num": str(sis_buckets[cn]["neto"]) if cn in sis_buckets else "",
                "otra_caja_num": str(otra_m),
                "otra_caja_display": dinero_presentacion(otra_m),
                "monto_pref": "",
                "propina_pref": "",
            }
        )
    return rows


# Catálogo de canales (DISTINCT desc_cta de todas las importaciones). Esa consulta
# recorre toda la tabla de líneas, así que se guarda en memoria y solo se recalcula
# cuando cambian las cargas (importar / revertir / reemplazar) o cada 10 minutos.
_canales_lock = threading.Lock()
_canales_cache = {"ver": None, "t": 0.0, "data": None}
_CANALES_TTL_S = 600


def _version_cargas(cur):
    cur.execute(
        """SELECT COUNT(*) AS n, COALESCE(MAX(carga_id), 0) AS mx,
                  COALESCE(SUM(registros_insertados), 0) AS s
           FROM arqueo_caja_cargas"""
    )
    r = cur.fetchone() or {}
    return (int(r.get("n") or 0), int(r.get("mx") or 0), int(r.get("s") or 0))


def _invalidar_canales_cache() -> None:
    with _canales_lock:
        _canales_cache.update(ver=None, t=0.0, data=None)
    if hasattr(g, "_arqueo_canales"):
        delattr(g, "_arqueo_canales")


def _distinct_norms_globales() -> dict:
    """canal_norm -> texto muestra (primer desc_cta distinto) según import en arqueo_caja_lineas,
    todas las sucursales. No mutar el dict devuelto."""
    memo = getattr(g, "_arqueo_canales", None)
    if memo is not None:
        return memo
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            ver = _version_cargas(cur)
            now = time.monotonic()
            with _canales_lock:
                if (
                    _canales_cache["data"] is not None
                    and _canales_cache["ver"] == ver
                    and now - _canales_cache["t"] < _CANALES_TTL_S
                ):
                    g._arqueo_canales = _canales_cache["data"]
                    return _canales_cache["data"]
            norms = {}
            cur.execute(
                """SELECT DISTINCT TRIM(desc_cta) AS d FROM arqueo_caja_lineas
                   WHERE TRIM(desc_cta) <> '' ORDER BY d"""
            )
            for r in cur.fetchall() or []:
                if not r.get("d"):
                    continue
                raw = str(r["d"]).strip()
                k = normalizar_canal(raw)
                if k and k not in norms:
                    norms[k] = raw
    finally:
        conn.close()
    with _canales_lock:
        _canales_cache.update(ver=ver, t=time.monotonic(), data=norms)
    g._arqueo_canales = norms
    return norms


@arqueo_caja_bp.route("/")
@login_requerido
@permiso_modulo("arqueo_caja")
def index():
    """Portada: estado de los últimos 7 días por sucursal (sistema, cajas, cuadratura)."""
    hasta = _parse_fecha(request.args.get("hasta") or "") or date.today()
    desde = hasta - timedelta(days=6)
    dias = [desde + timedelta(days=i) for i in range(7)]
    sucursales = _listar_sucursales()
    ids = [x["sucursal_id"] for x in sucursales]
    sis_r, ter_r = _datos_rango(ids, desde, hasta)
    nombres_dia = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
    filas = []
    resumen = {"conciliado": 0, "descuadrado": 0, "falta": 0}
    for suc in sucursales:
        sid = suc["sucursal_id"]
        celdas = []
        for d in dias:
            sis = sis_r.get((sid, d), [])
            ter = ter_r.get((sid, d), [])
            cajas = {int(r.get("caja") or 1) for r in ter}
            c = {
                "fecha": d.isoformat(),
                "sistema": bool(sis),
                "c1": 1 in cajas,
                "c2": 2 in cajas,
                "diff": None,
            }
            if not sis and not ter:
                c["estado"] = "vacio"
            elif sis and not ter:
                c["estado"] = "falta_terreno"
                resumen["falta"] += 1
            elif ter and not sis:
                c["estado"] = "falta_sistema"
                resumen["falta"] += 1
            else:
                td = _armar_cuadratura(sis, ter)["total_diff"]
                c["diff"] = td
                if td == 0:
                    c["estado"] = "conciliado"
                    resumen["conciliado"] += 1
                else:
                    c["estado"] = "descuadrado"
                    resumen["descuadrado"] += 1
            celdas.append(c)
        filas.append({"sucursal_id": sid, "nombre": suc["nombre_sucursal"], "celdas": celdas})
    return render_template(
        "arqueo_caja/index.html",
        dias=[{"iso": d.isoformat(), "nombre": nombres_dia[d.weekday()], "dm": d.strftime("%d/%m")} for d in dias],
        filas=filas,
        resumen=resumen,
        hasta_prev=(hasta - timedelta(days=7)).isoformat(),
        hasta_next=(hasta + timedelta(days=7)).isoformat(),
        es_semana_actual=hasta >= date.today(),
    )


# Archivo subido que espera confirmación (ya había líneas en esas fechas).
_PENDIENTE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "uploads", "arqueo_pendiente"
)
_SESSION_PEND = "arqueo_import_pendiente"
_PENDIENTE_MAX_S = 24 * 3600


def _limpiar_pendientes_viejos() -> None:
    try:
        ahora = time.time()
        for nombre in os.listdir(_PENDIENTE_DIR):
            ruta = os.path.join(_PENDIENTE_DIR, nombre)
            if os.path.isfile(ruta) and ahora - os.path.getmtime(ruta) > _PENDIENTE_MAX_S:
                os.remove(ruta)
    except OSError:
        pass


def _ruta_pendiente(token: str, fn: str) -> str:
    ext = os.path.splitext(fn)[1].lower()[:6]
    return os.path.join(_PENDIENTE_DIR, f"{token}{ext}")


def _borrar_pendiente() -> None:
    pend = session.pop(_SESSION_PEND, None)
    if not pend:
        return
    try:
        os.remove(_ruta_pendiente(pend["token"], pend["fn"]))
    except (OSError, KeyError, TypeError):
        pass


def _cargas_solapadas(cur, sucursal_id: int, fechas: List[date]) -> List[dict]:
    """Líneas ya importadas de esa sucursal en esas fechas, por carga y fecha."""
    if not fechas:
        return []
    ph = ",".join(["%s"] * len(fechas))
    cur.execute(
        f"""SELECT l.carga_id, l.fec_compr, COUNT(*) AS n,
                   c.nombre_archivo, c.fecha_carga, c.usuario
            FROM arqueo_caja_lineas l
            JOIN arqueo_caja_cargas c ON c.carga_id = l.carga_id
            WHERE l.sucursal_id = %s AND l.fec_compr IN ({ph})
            GROUP BY l.carga_id, l.fec_compr, c.nombre_archivo, c.fecha_carga, c.usuario
            ORDER BY l.fec_compr, l.carga_id""",
        (sucursal_id, *fechas),
    )
    return list(cur.fetchall() or [])


def _guardar_import(sucursal_id: int, fn: str, filas, modo: str):
    """Inserta la carga. modo='reemplazar' borra antes las líneas de esa sucursal en las
    fechas del archivo. Devuelve (carga_id, n_borradas, cargas_afectadas)."""
    usuario = session.get("usuario", "")
    fechas = sorted({_a_fecha(fc) for fc, *_ in filas})
    borradas = 0
    afectadas: List[int] = []
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            if modo == "reemplazar" and fechas:
                ph = ",".join(["%s"] * len(fechas))
                cur.execute(
                    f"""SELECT DISTINCT carga_id FROM arqueo_caja_lineas
                        WHERE sucursal_id = %s AND fec_compr IN ({ph})""",
                    (sucursal_id, *fechas),
                )
                afectadas = [r["carga_id"] for r in cur.fetchall() or []]
                cur.execute(
                    f"""DELETE FROM arqueo_caja_lineas
                        WHERE sucursal_id = %s AND fec_compr IN ({ph})""",
                    (sucursal_id, *fechas),
                )
                borradas = cur.rowcount
                if afectadas:
                    ph2 = ",".join(["%s"] * len(afectadas))
                    cur.execute(
                        f"""UPDATE arqueo_caja_cargas c
                            SET registros_insertados = (
                                SELECT COUNT(*) FROM arqueo_caja_lineas l WHERE l.carga_id = c.carga_id)
                            WHERE c.carga_id IN ({ph2})""",
                        afectadas,
                    )
                    # Cargas que quedaron sin líneas: se quitan del historial.
                    cur.execute(
                        f"""DELETE FROM arqueo_caja_cargas
                            WHERE carga_id IN ({ph2}) AND registros_insertados = 0""",
                        afectadas,
                    )
            cur.execute(
                """INSERT INTO arqueo_caja_cargas (sucursal_id, nombre_archivo, registros_insertados, usuario)
                   VALUES (%s, %s, 0, %s)""",
                (sucursal_id, fn[:250], usuario),
            )
            carga_id = cur.lastrowid
            sql_linea = """INSERT INTO arqueo_caja_lineas
                (carga_id, sucursal_id, fec_compr, n_comp, cod_comp, desc_cta, debe, haber)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"""
            batch = [
                (carga_id, sucursal_id, fc, nc, cc, dc, db, hb)
                for fc, nc, cc, dc, db, hb in filas
            ]
            cur.executemany(sql_linea, batch)
            cur.execute(
                "UPDATE arqueo_caja_cargas SET registros_insertados = %s WHERE carga_id = %s",
                (len(batch), carga_id),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _invalidar_canales_cache()
    return carga_id, borradas, afectadas


def _render_import(sucursales, conflicto=None):
    conn = get_db_connection()
    cargas = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT c.carga_id, c.fecha_carga, c.nombre_archivo, c.registros_insertados, c.usuario,
                          s.nombre_sucursal
                   FROM arqueo_caja_cargas c
                   JOIN Sucursales s ON s.sucursal_id = c.sucursal_id
                   ORDER BY c.carga_id DESC LIMIT 25"""
            )
            cargas = cur.fetchall() or []
    finally:
        conn.close()
    return render_template(
        "arqueo_caja/import.html",
        sucursales=sucursales,
        cargas=cargas,
        conflicto=conflicto,
        sucursal_default=_sucursal_recordada(),
    )


@arqueo_caja_bp.route("/import", methods=["GET", "POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def importar():
    sucursales = _listar_sucursales()
    if request.method == "POST" and request.form.get("token"):
        return _importar_confirmar()
    if request.method == "POST":
        sucursal_id = request.form.get("sucursal_id", type=int)
        f = request.files.get("archivo")
        if not sucursal_id:
            flash("Seleccioná una sucursal.", "warning")
            return redirect(url_for("arqueo_caja.importar"))
        if not f or not f.filename:
            flash("Seleccioná un archivo Excel o CSV.", "warning")
            return redirect(url_for("arqueo_caja.importar"))
        _recordar_sucursal(sucursal_id)
        fn = secure_filename(f.filename)
        try:
            contenido = f.stream.read()
            data, avisos = leer_arqueo_excel(io.BytesIO(contenido), fn)
            filas = filas_para_insert(data)
        except Exception as ex:
            flash(f"Error al leer el archivo: {ex}", "danger")
            return redirect(url_for("arqueo_caja.importar"))
        if not filas:
            flash("No quedaron filas válidas para importar.", "warning")
            return redirect(url_for("arqueo_caja.importar"))

        fechas = sorted({_a_fecha(fc) for fc, *_ in filas})
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                solapadas = _cargas_solapadas(cur, sucursal_id, fechas)
        finally:
            conn.close()

        if solapadas:
            # Guardar el archivo y pedir confirmación: reemplazar, agregar o cancelar.
            _borrar_pendiente()
            os.makedirs(_PENDIENTE_DIR, exist_ok=True)
            _limpiar_pendientes_viejos()
            token = secrets.token_hex(16)
            with open(_ruta_pendiente(token, fn), "wb") as out:
                out.write(contenido)
            session[_SESSION_PEND] = {"token": token, "fn": fn, "sucursal_id": sucursal_id}
            nombre_suc = next(
                (x["nombre_sucursal"] for x in sucursales if x["sucursal_id"] == sucursal_id),
                str(sucursal_id),
            )
            por_fecha = {}
            for fc, *_ in filas:
                d = _a_fecha(fc)
                por_fecha[d] = por_fecha.get(d, 0) + 1
            fechas_solap = sorted({_a_fecha(r["fec_compr"]) for r in solapadas})
            por_carga = {}
            for r in solapadas:
                d = _a_fecha(r["fec_compr"])
                x = por_carga.setdefault(
                    r["carga_id"],
                    {
                        "carga_id": r["carga_id"],
                        "nombre_archivo": r["nombre_archivo"],
                        "fecha_carga": r["fecha_carga"],
                        "usuario": r["usuario"],
                        "desde": d,
                        "hasta": d,
                        "n_fechas": 0,
                        "n": 0,
                    },
                )
                x["desde"] = min(x["desde"], d)
                x["hasta"] = max(x["hasta"], d)
                x["n_fechas"] += 1
                x["n"] += int(r["n"])
            conflicto = {
                "nombre_archivo": fn,
                "sucursal_id": sucursal_id,
                "nombre_sucursal": nombre_suc,
                "n_filas": len(filas),
                "fechas_archivo": fechas,
                "fechas_solapadas": fechas_solap,
                "lineas_nuevas_solapadas": sum(por_fecha.get(d, 0) for d in fechas_solap),
                "lineas_existentes": sum(int(r["n"]) for r in solapadas),
                "detalle": sorted(por_carga.values(), key=lambda x: x["carga_id"]),
            }
            return _render_import(sucursales, conflicto=conflicto)

        try:
            carga_id, _, _ = _guardar_import(sucursal_id, fn, filas, "agregar")
        except Exception as ex:
            flash(f"Error al guardar en base de datos: {ex}", "danger")
            return redirect(url_for("arqueo_caja.importar"))
        for a in avisos:
            flash(a, "info")
        flash(f"Carga #{carga_id} guardada: {len(filas)} líneas.", "success")
        return redirect(url_for("arqueo_caja.importar"))

    return _render_import(sucursales)


def _importar_confirmar():
    pend = session.get(_SESSION_PEND)
    accion = "cancelar" if request.form.get("accion") == "cancelar" else "confirmar"
    token = (request.form.get("token") or "").strip()
    if not pend or not token or not secrets.compare_digest(token, str(pend.get("token", ""))):
        flash("La importación pendiente ya no está disponible. Volvé a subir el archivo.", "warning")
        return redirect(url_for("arqueo_caja.importar"))
    if accion == "cancelar":
        _borrar_pendiente()
        flash("Importación cancelada: no se guardó nada.", "info")
        return redirect(url_for("arqueo_caja.importar"))
    modo = request.form.get("modo")
    if modo not in ("reemplazar", "agregar"):
        flash("Elegí reemplazar o agregar.", "warning")
        return redirect(url_for("arqueo_caja.importar"))
    fn = pend["fn"]
    sucursal_id = int(pend["sucursal_id"])
    try:
        with open(_ruta_pendiente(pend["token"], fn), "rb") as fh:
            contenido = fh.read()
        data, avisos = leer_arqueo_excel(io.BytesIO(contenido), fn)
        filas = filas_para_insert(data)
    except Exception as ex:
        _borrar_pendiente()
        flash(f"No se pudo recuperar el archivo pendiente: {ex}. Volvé a subirlo.", "danger")
        return redirect(url_for("arqueo_caja.importar"))
    try:
        carga_id, borradas, afectadas = _guardar_import(sucursal_id, fn, filas, modo)
    except Exception as ex:
        flash(f"Error al guardar en base de datos: {ex}", "danger")
        return redirect(url_for("arqueo_caja.importar"))
    _borrar_pendiente()
    for a in avisos:
        flash(a, "info")
    if modo == "reemplazar":
        cargas_txt = ", ".join(f"#{c}" for c in afectadas)
        flash(
            f"Carga #{carga_id} guardada: {len(filas)} líneas. "
            f"Se reemplazaron {borradas} líneas anteriores de esas fechas (cargas {cargas_txt}).",
            "success",
        )
    else:
        flash(
            f"Carga #{carga_id} guardada: {len(filas)} líneas (agregadas a las que ya había en esas fechas).",
            "success",
        )
    return redirect(url_for("arqueo_caja.importar"))


@arqueo_caja_bp.route("/revertir/<int:carga_id>", methods=["POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def revertir(carga_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM arqueo_caja_cargas WHERE carga_id = %s", (carga_id,))
            n = cur.rowcount
        conn.commit()
    except Exception as ex:
        conn.rollback()
        flash(f"No se pudo revertir: {ex}", "danger")
        return redirect(url_for("arqueo_caja.importar"))
    finally:
        conn.close()
    _invalidar_canales_cache()
    if n:
        flash(f"Carga #{carga_id} revertida.", "success")
    else:
        flash("No se encontró esa carga.", "warning")
    return redirect(url_for("arqueo_caja.importar"))


@arqueo_caja_bp.route("/canales-ui", methods=["GET", "POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def canales_ui():
    """Etiquetas y orden de canales (JSON en instance/; conciliación sigue por canal_norm)."""
    norm_map = _distinct_norms_globales()
    norms_sorted = sorted(norm_map.keys(), key=lambda cn: (sort_tuple_canal(cn), cn))
    cfg = load_ui_config()
    by_norm = {}
    for e in cfg.get("entries", []):
        k = normalizar_canal(e.get("canonical_norm", "") or "")
        if k:
            by_norm[k] = e

    if request.method == "POST":
        canons = request.form.getlist("canonical_norm")
        labels = request.form.getlist("label")
        sorts = request.form.getlist("sort")
        entries_in = []
        for i, cn in enumerate(canons):
            cn = (cn or "").strip()
            if not cn:
                continue
            lab = (labels[i] if i < len(labels) else "") or ""
            lab = str(lab).strip()
            sort_raw = (sorts[i] if i < len(sorts) else "9999") or "9999"
            try:
                srt = int(sort_raw)
            except (TypeError, ValueError):
                srt = 9999
            entries_in.append({"canonical_norm": cn, "label": lab, "sort": srt})
        entries_in.extend(
            [
                x
                for x in cfg.get("entries", [])
                if normalizar_canal(x.get("canonical_norm", "")) not in norm_map
            ]
        )
        save_ui_config({"entries": normalizar_entradas_config(entries_in)})
        flash("Configuración de canales guardada.", "success")
        return redirect(url_for("arqueo_caja.canales_ui"))

    filas = []
    for cn in norms_sorted:
        muestra = norm_map[cn]
        ex = by_norm.get(cn, {})
        try:
            sort_val = int(ex.get("sort", 9999))
        except (TypeError, ValueError):
            sort_val = 9999
        filas.append(
            {
                "canonical_norm": cn,
                "muestra_bd": muestra,
                "label": (ex.get("label") or "").strip(),
                "sort": sort_val,
                "etiqueta": etiqueta_canal(cn, muestra),
            }
        )
    return render_template(
        "arqueo_caja/canales_ui.html",
        filas=filas,
        config_path="instance/arqueo_canales_ui.json",
    )


@arqueo_caja_bp.route("/terreno", methods=["GET", "POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def terreno():
    sucursales = _listar_sucursales()

    if request.method == "POST" and request.form.get("bulk_terreno") == "1":
        sucursal_id = request.form.get("sucursal_id", type=int)
        fecha = _parse_fecha(request.form.get("fecha") or "")
        caja = request.form.get("caja", type=int) or 1
        if caja not in (1, 2):
            caja = 1
        if not sucursal_id or not fecha:
            flash("Faltan sucursal o fecha.", "warning")
            return redirect(url_for("arqueo_caja.terreno"))
        canons = request.form.getlist("canon_norm")
        montos = request.form.getlist("monto")
        propinas = request.form.getlist("propina")
        usuario = session.get("usuario", "")
        nm_global = _distinct_norms_globales()
        if len(montos) < len(canons):
            montos.extend([""] * (len(canons) - len(montos)))
        if len(propinas) < len(canons):
            propinas.extend([""] * (len(canons) - len(propinas)))
        # Validar todo antes de escribir (mismo resultado que antes: si un monto es
        # inválido no se guarda nada) y luego escribir en 2 sentencias agrupadas.
        upserts = []
        borrar = []
        for cn, mraw, praw in zip(canons, montos, propinas):
            cn = (cn or "").strip()
            if not cn:
                continue
            mraw = (mraw or "").strip()
            if not mraw:
                borrar.append((sucursal_id, fecha, caja, cn))
                continue
            try:
                monto = parse_monto_entrada(mraw)
            except Exception:
                flash(f"Monto inválido para canal {cn}.", "danger")
                return redirect(
                    url_for(
                        "arqueo_caja.terreno",
                        sucursal_id=sucursal_id,
                        fecha=fecha.isoformat(),
                        caja=caja,
                    )
                )
            try:
                propina = parse_propina_opcional(praw)
            except Exception:
                flash(f"Propina inválida para canal {cn}.", "danger")
                return redirect(
                    url_for(
                        "arqueo_caja.terreno",
                        sucursal_id=sucursal_id,
                        fecha=fecha.isoformat(),
                        caja=caja,
                    )
                )
            muestra = nm_global.get(cn, cn)
            canal_raw = etiqueta_canal(cn, muestra)[:255]
            upserts.append(
                (sucursal_id, fecha, caja, canal_raw, cn, monto, propina, None, usuario)
            )
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                if borrar:
                    cur.executemany(
                        """DELETE FROM arqueo_caja_terreno
                           WHERE sucursal_id=%s AND fecha=%s AND caja=%s AND canal_norm=%s""",
                        borrar,
                    )
                if upserts:
                    cur.executemany(
                        """INSERT INTO arqueo_caja_terreno
                        (sucursal_id, fecha, caja, canal_raw, canal_norm, monto, propina, notas, usuario)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON DUPLICATE KEY UPDATE
                        canal_raw=VALUES(canal_raw), monto=VALUES(monto), propina=VALUES(propina),
                        usuario=VALUES(usuario)""",
                        upserts,
                    )
            conn.commit()
        except Exception as ex:
            conn.rollback()
            flash(f"Error al guardar: {ex}", "danger")
            return redirect(
                url_for(
                    "arqueo_caja.terreno",
                    sucursal_id=sucursal_id,
                    fecha=fecha.isoformat() if fecha else "",
                    caja=caja,
                )
            )
        finally:
            conn.close()
        _recordar_sucursal(sucursal_id)
        despues = (request.form.get("despues") or "").strip()
        if despues == "caja2" and caja == 1:
            flash("Caja 1 guardada. Ahora cargá la Caja 2.", "success")
            return redirect(
                url_for("arqueo_caja.terreno", sucursal_id=sucursal_id, fecha=fecha.isoformat(), caja=2)
            )
        if despues == "cuadratura":
            flash(f"Caja {caja} guardada.", "success")
            return redirect(
                url_for(
                    "arqueo_caja.cuadratura",
                    sucursal_id=sucursal_id,
                    fecha=fecha.isoformat(),
                    vista="dia",
                )
            )
        flash("Totales terreno guardados.", "success")
        return redirect(
            url_for(
                "arqueo_caja.terreno",
                sucursal_id=sucursal_id,
                fecha=fecha.isoformat(),
                caja=caja,
            )
        )

    capturas_agrupadas = []
    if "sucursal_id" in request.args:
        filtro_suc = request.args.get("sucursal_id", type=int)
        _recordar_sucursal(filtro_suc)
    else:
        # Primera entrada: abrir con la última sucursal usada ("Todas" envía sucursal_id vacío).
        filtro_suc = _sucursal_recordada()
    filtro_fecha = _parse_fecha(request.args.get("fecha") or "")
    filtro_caja = request.args.get("caja", type=int) or None
    if filtro_caja not in (None, 1, 2):
        filtro_caja = None

    fecha_default = _fecha_sugerida_terreno(filtro_suc) if filtro_suc else date.today()
    caja_grilla = request.args.get("caja", type=int) or 1
    if caja_grilla not in (1, 2):
        caja_grilla = 1
    fecha_grilla = filtro_fecha
    if filtro_suc and not fecha_grilla:
        fecha_grilla = fecha_default
    mostrar_grilla = bool(filtro_suc and fecha_grilla)
    canales_filas = []
    if mostrar_grilla:
        canales_filas = _filas_grilla_terreno(filtro_suc, fecha_grilla, caja_grilla)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            q = """SELECT t.sucursal_id, t.fecha, t.caja, s.nombre_sucursal AS nombre_sucursal,
                          COUNT(*) AS n_lineas,
                          COALESCE(SUM(t.monto), 0) AS total_monto,
                          MAX(t.usuario) AS usuario
                   FROM arqueo_caja_terreno t
                   JOIN Sucursales s ON s.sucursal_id = t.sucursal_id
                   WHERE 1=1"""
            params = []
            if filtro_suc:
                q += " AND t.sucursal_id = %s"
                params.append(filtro_suc)
            if filtro_caja in (1, 2):
                q += " AND t.caja = %s"
                params.append(filtro_caja)
            q += """ GROUP BY t.sucursal_id, t.fecha, t.caja, s.nombre_sucursal
                     ORDER BY t.fecha DESC, s.nombre_sucursal, t.caja LIMIT 120"""
            cur.execute(q, params)
            for row in cur.fetchall() or []:
                r = dict(row)
                fe = r["fecha"]
                r["fecha_iso"] = fe.isoformat() if hasattr(fe, "isoformat") else str(fe)[:10]
                capturas_agrupadas.append(r)
    finally:
        conn.close()

    fecha_form_val = (
        fecha_grilla.isoformat()
        if fecha_grilla
        else (filtro_fecha.isoformat() if filtro_fecha else fecha_default.isoformat())
    )
    caja_form_default = filtro_caja if filtro_caja in (1, 2) else caja_grilla

    ref_nav = fecha_grilla or fecha_default
    return render_template(
        "arqueo_caja/terreno.html",
        fecha_prev=(ref_nav - timedelta(days=1)).isoformat(),
        fecha_next=(ref_nav + timedelta(days=1)).isoformat(),
        hay_sistema_dia=any(r.get("esperado_num") for r in canales_filas),
        sucursales=sucursales,
        capturas_agrupadas=capturas_agrupadas,
        filtro_suc=filtro_suc,
        filtro_fecha=filtro_fecha.isoformat() if filtro_fecha else "",
        filtro_caja=filtro_caja or "",
        fecha_form_val=fecha_form_val,
        caja_form_default=caja_form_default,
        mostrar_grilla=mostrar_grilla,
        fecha_grilla=fecha_grilla.isoformat() if fecha_grilla else "",
        caja_grilla=caja_grilla,
        canales_filas=canales_filas,
    )


@arqueo_caja_bp.route("/terreno/bundle/eliminar", methods=["POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def terreno_eliminar_bundle():
    sucursal_id = request.form.get("sucursal_id", type=int)
    fecha = _parse_fecha(request.form.get("fecha") or "")
    caja = request.form.get("caja", type=int) or 1
    if caja not in (1, 2):
        caja = 1
    if not sucursal_id or not fecha:
        flash("Faltan datos para eliminar.", "warning")
        return redirect(url_for("arqueo_caja.terreno"))
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """DELETE FROM arqueo_caja_terreno
                   WHERE sucursal_id = %s AND fecha = %s AND caja = %s""",
                (sucursal_id, fecha, caja),
            )
            n = cur.rowcount
        conn.commit()
    except Exception as ex:
        conn.rollback()
        flash(f"No se pudo eliminar: {ex}", "danger")
        return redirect(
            url_for(
                "arqueo_caja.terreno",
                sucursal_id=sucursal_id,
                fecha=fecha.isoformat(),
                caja=caja,
            )
        )
    finally:
        conn.close()
    flash(f"Captura terreno eliminada ({n} filas).", "success")
    return redirect(
        url_for(
            "arqueo_caja.terreno",
            sucursal_id=sucursal_id,
            fecha=fecha.isoformat(),
            caja=caja,
        )
    )


@arqueo_caja_bp.route("/terreno/bundle/notas", methods=["POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def terreno_bundle_notas():
    """Replica la misma observación en todas las filas terreno de ese día (y caja o ambas cajas)."""
    sucursal_id = request.form.get("sucursal_id", type=int)
    fecha = _parse_fecha(request.form.get("fecha") or "")
    caja = request.form.get("caja", type=int)
    todas_cajas = request.form.get("todas_cajas") == "1"
    semana_ref = _parse_fecha(request.form.get("semana_ref") or "")
    vista_ret = (request.form.get("vista_ret") or "").strip().lower()
    notas = (request.form.get("notas") or "").strip()[:500] or None
    if not todas_cajas:
        caja = caja or 1
        if caja not in (1, 2):
            caja = 1
    if not sucursal_id or not fecha:
        flash("Faltan datos para guardar la observación.", "warning")
        return redirect(url_for("arqueo_caja.cuadratura"))
    conn = get_db_connection()
    n = 0
    try:
        with conn.cursor() as cur:
            if todas_cajas:
                cur.execute(
                    """UPDATE arqueo_caja_terreno SET notas=%s
                       WHERE sucursal_id=%s AND fecha=%s""",
                    (notas, sucursal_id, fecha),
                )
            else:
                cur.execute(
                    """UPDATE arqueo_caja_terreno SET notas=%s
                       WHERE sucursal_id=%s AND fecha=%s AND caja=%s""",
                    (notas, sucursal_id, fecha, caja),
                )
            n = cur.rowcount
        conn.commit()
    except Exception as ex:
        conn.rollback()
        flash(f"No se pudo guardar: {ex}", "danger")
        return redirect(url_for("arqueo_caja.cuadratura"))
    finally:
        conn.close()
    if n == 0:
        flash(
            "No hay captura terreno ese día: cargá la grilla terreno antes de anotar.",
            "warning",
        )
    elif todas_cajas:
        flash("Observación guardada en todos los canales del día (Caja 1 y Caja 2).", "success")
    else:
        flash("Observación guardada en todos los canales de esa caja y día.", "success")
    if vista_ret == "semana" and semana_ref:
        return redirect(
            url_for(
                "arqueo_caja.cuadratura",
                sucursal_id=sucursal_id,
                fecha=semana_ref.isoformat(),
                vista="semana",
            )
        )
    return redirect(
        url_for(
            "arqueo_caja.cuadratura",
            sucursal_id=sucursal_id,
            fecha=fecha.isoformat(),
            vista="dia",
        )
    )


@arqueo_caja_bp.route("/terreno/editar/<int:registro_id>", methods=["GET", "POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def terreno_editar(registro_id):
    conn = get_db_connection()
    reg = None
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT t.*, s.nombre_sucursal FROM arqueo_caja_terreno t
                   JOIN Sucursales s ON s.sucursal_id = t.sucursal_id WHERE t.id = %s""",
                (registro_id,),
            )
            reg = cur.fetchone()
    finally:
        conn.close()
    if not reg:
        flash("Registro no encontrado.", "warning")
        return redirect(url_for("arqueo_caja.terreno"))

    if request.method == "GET":
        fe = reg["fecha"]
        fds = fe.isoformat() if hasattr(fe, "isoformat") else str(fe)[:10]
        cj = int(reg.get("caja") or 1)
        if cj not in (1, 2):
            cj = 1
        return redirect(
            url_for(
                "arqueo_caja.terreno",
                sucursal_id=reg["sucursal_id"],
                fecha=fds,
                caja=cj,
            )
        )

    canales_opciones = _canales_dropdown(reg["sucursal_id"])

    if request.method == "POST":
        fecha = _parse_fecha(request.form.get("fecha") or "")
        caja = request.form.get("caja", type=int) or 1
        if caja not in (1, 2):
            caja = 1
        canal_sel = (request.form.get("canal") or "").strip()
        canal_otro = (request.form.get("canal_otro") or "").strip()
        if canal_sel == "__OTRO__":
            canal_txt = canal_otro
            if not canal_txt.strip():
                flash('Escribí el canal en "Otro".', "warning")
                return redirect(url_for("arqueo_caja.terreno_editar", registro_id=registro_id))
            cn = normalizar_canal(canal_txt)
            canal_raw_display = canal_txt[:255]
        else:
            cn = normalizar_canal(canal_sel)
            muestra = _distinct_norms_globales().get(cn, cn)
            canal_raw_display = etiqueta_canal(cn, muestra)[:255]
        notas = (request.form.get("notas") or "").strip()[:500]
        monto_raw = request.form.get("monto", "")
        propina_raw = request.form.get("propina", "")
        try:
            monto = parse_monto_entrada(monto_raw)
        except Exception:
            flash("Monto inválido.", "warning")
            return redirect(url_for("arqueo_caja.terreno_editar", registro_id=registro_id))
        try:
            propina = parse_propina_opcional(propina_raw)
        except Exception:
            flash("Propina inválida.", "warning")
            return redirect(url_for("arqueo_caja.terreno_editar", registro_id=registro_id))
        if not fecha or not cn:
            flash("Completá fecha y canal.", "warning")
            return redirect(url_for("arqueo_caja.terreno_editar", registro_id=registro_id))
        usuario = session.get("usuario", "")
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT id FROM arqueo_caja_terreno
                       WHERE sucursal_id = %s AND fecha = %s AND caja = %s AND canal_norm = %s AND id <> %s""",
                    (reg["sucursal_id"], fecha, caja, cn, registro_id),
                )
                if cur.fetchone():
                    flash(
                        "Ya existe otro registro con esa sucursal, fecha, caja y canal. No se guardó.",
                        "danger",
                    )
                    return redirect(url_for("arqueo_caja.terreno_editar", registro_id=registro_id))
                cur.execute(
                    """UPDATE arqueo_caja_terreno SET fecha=%s, caja=%s, canal_raw=%s, canal_norm=%s,
                       monto=%s, propina=%s, notas=%s, usuario=%s WHERE id=%s""",
                    (
                        fecha,
                        caja,
                        canal_raw_display,
                        cn,
                        monto,
                        propina,
                        notas or None,
                        usuario,
                        registro_id,
                    ),
                )
            conn.commit()
        except Exception as ex:
            conn.rollback()
            flash(f"Error al actualizar: {ex}", "danger")
            return redirect(url_for("arqueo_caja.terreno_editar", registro_id=registro_id))
        finally:
            conn.close()
        flash("Registro actualizado.", "success")
        return redirect(
            url_for(
                "arqueo_caja.terreno",
                sucursal_id=reg["sucursal_id"],
                fecha=fecha.isoformat(),
                caja=caja,
            )
        )

    return render_template(
        "arqueo_caja/terreno_editar.html",
        reg=reg,
        canales_opciones=canales_opciones,
    )


def _lunes_semana(d: date) -> date:
    """Lunes ISO de la semana que contiene d."""
    return d - timedelta(days=d.weekday())


def _sort_filas_resumen(filas: List[dict], key: str, desc: bool) -> List[dict]:
    if not key or not filas:
        return filas
    ks = {
        "etiqueta": lambda r: (r.get("etiqueta") or "").lower(),
        "norm": lambda r: (r.get("canal_norm") or "").lower(),
        "sistema": lambda r: r.get("sistema") or Decimal("0"),
        "terreno": lambda r: r.get("terreno") or Decimal("0"),
        "diff": lambda r: r.get("diff") or Decimal("0"),
    }
    if key == "propina":
        lo = Decimal("-999999999999999999")
        hi = Decimal("999999999999999999")

        def pk(r):
            p = r.get("propina")
            if p is None:
                return hi if desc else lo
            return Decimal(str(p))

        return sorted(filas, key=pk, reverse=desc)
    if key not in ks:
        return filas
    return sorted(filas, key=ks[key], reverse=desc)


def _neto_linea_row(r: dict) -> Decimal:
    return Decimal(str(r["debe"])) - Decimal(str(r["haber"]))


def _sort_detalle_auditoria(rows: List[dict], key: str, desc: bool) -> List[dict]:
    if not key or not rows:
        return rows
    ks = {
        "fecha": lambda r: str(r.get("fec_compr") or ""),
        "tipo": lambda r: (r.get("cod_comp") or "").lower(),
        "n_comp": lambda r: str(r.get("n_comp") or ""),
        "desc": lambda r: (r.get("desc_cta") or "").lower(),
        "debe": lambda r: Decimal(str(r.get("debe") or 0)),
        "haber": lambda r: Decimal(str(r.get("haber") or 0)),
        "neto": lambda r: _neto_linea_row(r),
    }
    if key not in ks:
        return rows
    return sorted(rows, key=ks[key], reverse=desc)


def _armar_cuadratura(sistema_rows, terreno_rows, detalle_sistema=None):
    """Concilia sistema (sucursal/día) vs terreno sumando Caja 1 + Caja 2 por canal.

    sistema_rows: dicts desc_cta, debe, haber en orden de id (define el texto muestra).
    terreno_rows: dicts canal_norm, canal_raw, monto, notas, propina, caja ordenados por caja, canal_norm.
    """
    terreno_map = {}
    for r in terreno_rows:
        cn = r["canal_norm"]
        if cn not in terreno_map:
            terreno_map[cn] = {
                "monto": Decimal("0"),
                "canal_raw": r["canal_raw"],
                "notas": [],
                "propina_sum": Decimal("0"),
                "tiene_propina": False,
            }
        entry = terreno_map[cn]
        entry["monto"] += Decimal(str(r["monto"]))
        if r.get("propina") is not None:
            entry["propina_sum"] += Decimal(str(r["propina"]))
            entry["tiene_propina"] = True
        nota = (r.get("notas") or "").strip()
        if nota:
            entry["notas"].append(nota)

    terreno_agg = {}
    for cn, entry in terreno_map.items():
        uniq_notas = list(dict.fromkeys(entry["notas"]))
        if len(uniq_notas) <= 1:
            notas_txt = uniq_notas[0] if uniq_notas else None
        else:
            notas_txt = " · ".join(uniq_notas)
        terreno_agg[cn] = {
            "monto": entry["monto"],
            "canal_raw": entry["canal_raw"],
            "notas": notas_txt,
            "propina": entry["propina_sum"] if entry["tiene_propina"] else None,
        }
    terreno_map = terreno_agg

    sis_buckets = _sumar_sistema_por_canal(sistema_rows)
    canales = sorted(set(sis_buckets.keys()) | set(terreno_map.keys()))
    filas = []
    total_diff = Decimal("0")
    total_propina = Decimal("0")
    notas_vals: List[str] = []
    for cn in canales:
        snet = sis_buckets.get(cn, {}).get("neto", Decimal("0"))
        smuestra = sis_buckets.get(cn, {}).get("muestra", cn)
        tinfo = terreno_map.get(cn)
        tmont = tinfo["monto"] if tinfo else Decimal("0")
        diff = tmont - snet
        total_diff += diff
        if tinfo and tinfo.get("propina") is not None:
            total_propina += Decimal(str(tinfo["propina"]))
        if tinfo and (tinfo.get("notas") or "").strip():
            notas_vals.append((tinfo.get("notas") or "").strip())
        filas.append(
            {
                "canal_norm": cn,
                "etiqueta": etiqueta_canal(cn, smuestra),
                "sistema_muestra": smuestra,
                "sistema": snet,
                "terreno": tmont,
                "terreno_raw": tinfo["canal_raw"] if tinfo else None,
                "propina": tinfo.get("propina") if tinfo else None,
                "diff": diff,
                "descuadrado": diff != 0,
                "sin_terreno": tinfo is None,
                "sin_sistema": cn not in sis_buckets,
            }
        )
    uniq_notas = list(dict.fromkeys(notas_vals))
    if len(uniq_notas) <= 1:
        notas_bundle = uniq_notas[0] if uniq_notas else ""
    else:
        notas_bundle = " · ".join(uniq_notas)
    return {
        "filas": filas,
        "total_diff": total_diff,
        "total_propina_terreno": total_propina,
        "notas_bundle": notas_bundle,
        "detalle_sistema": detalle_sistema if detalle_sistema is not None else [],
        "hay_sistema": len(sistema_rows) > 0,
        "hay_terreno": len(terreno_map) > 0,
    }


def _cuadratura_data(sucursal_id: int, fecha: date):
    """Cuadratura de un día: 2 consultas (antes 3, una repetida)."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, fec_compr, n_comp, cod_comp, desc_cta, debe, haber FROM arqueo_caja_lineas
                   WHERE sucursal_id = %s AND fec_compr = %s ORDER BY n_comp, desc_cta, id""",
                (sucursal_id, fecha),
            )
            detalle_sistema = list(cur.fetchall() or [])
            cur.execute(
                """SELECT canal_norm, canal_raw, monto, notas, propina, caja FROM arqueo_caja_terreno
                   WHERE sucursal_id = %s AND fecha = %s ORDER BY caja, canal_norm""",
                (sucursal_id, fecha),
            )
            terreno_rows = cur.fetchall() or []
    finally:
        conn.close()
    # El texto "muestra" de cada canal es el de la primera línea importada (orden id).
    sistema_rows = sorted(detalle_sistema, key=lambda r: r["id"])
    return _armar_cuadratura(sistema_rows, terreno_rows, detalle_sistema)


def _a_fecha(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()


def _datos_rango(sucursal_ids: List[int], desde: date, hasta: date):
    """Sistema agregado por (sucursal, día, desc_cta) y terreno del rango, en 2 consultas.
    Devuelve (sis, ter): dict (sucursal_id, fecha) -> lista de filas."""
    sis, ter = {}, {}
    if not sucursal_ids:
        return sis, ter
    ph = ",".join(["%s"] * len(sucursal_ids))
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            # GROUP BY binario: no mezcla textos que MySQL considera iguales (mayúsculas,
            # tildes); normalizar_canal los une igual que antes al sumar por canal.
            cur.execute(
                f"""SELECT sucursal_id, fec_compr, MIN(desc_cta) AS desc_cta,
                           SUM(debe) AS debe, SUM(haber) AS haber, MIN(id) AS mid
                    FROM arqueo_caja_lineas
                    WHERE sucursal_id IN ({ph}) AND fec_compr BETWEEN %s AND %s
                    GROUP BY sucursal_id, fec_compr, CAST(desc_cta AS BINARY)
                    ORDER BY mid""",
                (*sucursal_ids, desde, hasta),
            )
            for r in cur.fetchall() or []:
                sis.setdefault((r["sucursal_id"], _a_fecha(r["fec_compr"])), []).append(r)
            cur.execute(
                f"""SELECT sucursal_id, fecha, canal_norm, canal_raw, monto, notas, propina, caja
                    FROM arqueo_caja_terreno
                    WHERE sucursal_id IN ({ph}) AND fecha BETWEEN %s AND %s
                    ORDER BY sucursal_id, fecha, caja, canal_norm""",
                (*sucursal_ids, desde, hasta),
            )
            for r in cur.fetchall() or []:
                ter.setdefault((r["sucursal_id"], _a_fecha(r["fecha"])), []).append(r)
    finally:
        conn.close()
    return sis, ter


@arqueo_caja_bp.route("/cuadratura", methods=["GET"])
@login_requerido
@permiso_modulo("arqueo_caja")
def cuadratura():
    sucursales = _listar_sucursales()
    sucursal_id = request.args.get("sucursal_id", type=int)
    fecha = _parse_fecha(request.args.get("fecha") or "")
    vista = (request.args.get("vista") or "dia").strip().lower()
    if vista not in ("dia", "semana"):
        vista = "dia"
    # Sin parámetros: precargar el formulario (última sucursal + ayer) sin consultar.
    sucursal_form = sucursal_id
    fecha_form = fecha
    if not request.args:
        sucursal_form = _sucursal_recordada()
        fecha_form = date.today() - timedelta(days=1)
    elif sucursal_id:
        _recordar_sucursal(sucursal_id)
    paso = 7 if vista == "semana" else 1
    fecha_prev = (fecha - timedelta(days=paso)).isoformat() if fecha else ""
    fecha_next = (fecha + timedelta(days=paso)).isoformat() if fecha else ""
    data = None
    semana_filas = []
    suma_semana_diff = Decimal("0")
    suma_semana_propina = Decimal("0")
    lunes_iso = ""
    domingo_iso = ""
    if sucursal_id and fecha:
        if vista == "semana":
            lunes = _lunes_semana(fecha)
            domingo = lunes + timedelta(days=6)
            lunes_iso = lunes.isoformat()
            domingo_iso = domingo.isoformat()
            es = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
            sis_r, ter_r = _datos_rango([sucursal_id], lunes, domingo)
            for i in range(7):
                d = lunes + timedelta(days=i)
                dd = _armar_cuadratura(
                    sis_r.get((sucursal_id, d), []), ter_r.get((sucursal_id, d), [])
                )
                hay = dd["hay_sistema"] or dd["hay_terreno"]
                td = dd["total_diff"]
                tp = dd.get("total_propina_terreno", Decimal("0"))
                conc = td == Decimal("0")
                if not hay:
                    estado = "Sin datos"
                    row_cls = "table-secondary"
                elif conc:
                    estado = "Conciliado"
                    row_cls = ""
                else:
                    estado = "Descuadrado"
                    row_cls = "table-danger"
                if hay:
                    suma_semana_diff += td
                    suma_semana_propina += tp
                semana_filas.append(
                    {
                        "dia": es[i],
                        "fecha_iso": d.isoformat(),
                        "estado": estado,
                        "row_cls": row_cls,
                        "hay_datos": hay,
                        "total_diff": td,
                        "total_propina": tp,
                        "notas": dd.get("notas_bundle") or "",
                    }
                )
        else:
            data = _cuadratura_data(sucursal_id, fecha)
    return render_template(
        "arqueo_caja/cuadratura.html",
        sucursales=sucursales,
        sucursal_id=sucursal_id,
        fecha=fecha.isoformat() if fecha else "",
        sucursal_form=sucursal_form,
        fecha_form=fecha_form.isoformat() if fecha_form else "",
        fecha_prev=fecha_prev,
        fecha_next=fecha_next,
        vista=vista,
        data=data,
        semana_filas=semana_filas,
        suma_semana_diff=suma_semana_diff,
        suma_semana_propina=suma_semana_propina,
        lunes_iso=lunes_iso,
        domingo_iso=domingo_iso,
    )


@arqueo_caja_bp.route("/cuadratura/auditoria", methods=["GET"])
@login_requerido
@permiso_modulo("arqueo_caja")
def auditoria():
    sucursal_id = request.args.get("sucursal_id", type=int)
    fecha = _parse_fecha(request.args.get("fecha") or "")
    if not sucursal_id or not fecha:
        flash("Indicá sucursal y fecha.", "warning")
        return redirect(url_for("arqueo_caja.cuadratura"))
    data = _cuadratura_data(sucursal_id, fecha)
    ord_res = request.args.get("ord_res", "").strip()
    dir_res_desc = request.args.get("dir_res", "asc").strip().lower() == "desc"
    ord_det = request.args.get("ord_det", "").strip()
    dir_det_desc = request.args.get("dir_det", "asc").strip().lower() == "desc"
    data = {
        **data,
        "filas": _sort_filas_resumen(list(data["filas"]), ord_res, dir_res_desc),
        "detalle_sistema": _sort_detalle_auditoria(
            list(data["detalle_sistema"]), ord_det, dir_det_desc
        ),
    }
    nombre_suc = ""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT nombre_sucursal FROM Sucursales WHERE sucursal_id = %s",
                (sucursal_id,),
            )
            row = cur.fetchone()
            if row:
                nombre_suc = row["nombre_sucursal"]
    finally:
        conn.close()
    return render_template(
        "arqueo_caja/auditoria.html",
        sucursal_id=sucursal_id,
        nombre_suc=nombre_suc,
        fecha=fecha.isoformat(),
        data=data,
        ord_res=ord_res,
        dir_res="desc" if dir_res_desc else "asc",
        ord_det=ord_det,
        dir_det="desc" if dir_det_desc else "asc",
    )


@arqueo_caja_bp.route("/cuadratura/export.xlsx", methods=["GET"])
@login_requerido
@permiso_modulo("arqueo_caja")
def export_auditoria_xlsx():
    sucursal_id = request.args.get("sucursal_id", type=int)
    fecha = _parse_fecha(request.args.get("fecha") or "")
    if not sucursal_id or not fecha:
        flash("Indicá sucursal y fecha.", "warning")
        return redirect(url_for("arqueo_caja.cuadratura"))
    data = _cuadratura_data(sucursal_id, fecha)
    nombre_suc = str(sucursal_id)
    terreno_rows = []
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT nombre_sucursal FROM Sucursales WHERE sucursal_id = %s",
                (sucursal_id,),
            )
            row = cur.fetchone()
            if row:
                nombre_suc = row["nombre_sucursal"]
            cur.execute(
                """SELECT caja, canal_raw, canal_norm, monto, propina, notas, usuario
                   FROM arqueo_caja_terreno
                   WHERE sucursal_id = %s AND fecha = %s
                   ORDER BY caja, canal_norm""",
                (sucursal_id, fecha),
            )
            terreno_rows = cur.fetchall() or []
    finally:
        conn.close()

    resumen = []
    for f in data["filas"]:
        resumen.append(
            {
                "Cajas": "1+2",
                "Nombre_pantalla": f["etiqueta"],
                "Canal_norm": f["canal_norm"],
                "Etiqueta_sistema": f["sistema_muestra"],
                "Sistema_neto": _entero_dinero(f["sistema"]),
                "Terreno": _entero_dinero(f["terreno"]),
                "Propina_info": _entero_dinero(f["propina"])
                if f.get("propina") is not None
                else "",
                "Diferencia": _entero_dinero(f["diff"]),
            }
        )
    df_r = pd.DataFrame(resumen)
    det = []
    for r in data["detalle_sistema"]:
        det.append(
            {
                "FEC_COMPR": r["fec_compr"],
                "N_COMP": r["n_comp"],
                "COD_COMP": r.get("cod_comp") or "",
                "DESC_CTA": r["desc_cta"],
                "DEBE": _entero_dinero(r["debe"]),
                "HABER": _entero_dinero(r["haber"]),
                "Neto": _entero_dinero(Decimal(str(r["debe"])) - Decimal(str(r["haber"]))),
            }
        )
    df_d = pd.DataFrame(det)
    tlist = [
        {
            "Caja": r["caja"],
            "Canal_raw": r["canal_raw"],
            "Canal_norm": r["canal_norm"],
            "Monto": _entero_dinero(r["monto"]),
            "Propina": _entero_dinero(r["propina"]) if r.get("propina") is not None else "",
            "Notas": r.get("notas") or "",
            "Usuario": r.get("usuario") or "",
        }
        for r in terreno_rows
    ]
    df_t = pd.DataFrame(tlist) if tlist else pd.DataFrame({"Mensaje": ["Sin captura terreno"]})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df_r.to_excel(w, sheet_name="Resumen_cuadratura", index=False)
        if not df_d.empty:
            df_d.to_excel(w, sheet_name="Detalle_sistema", index=False)
        else:
            pd.DataFrame({"Mensaje": ["Sin líneas sistema para esta fecha"]}).to_excel(
                w, sheet_name="Detalle_sistema", index=False
            )
        df_t.to_excel(w, sheet_name="Terreno_captura", index=False)
    buf.seek(0)
    safe = secure_filename(f"auditoria_arqueo_{nombre_suc}_{fecha}.xlsx")
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={safe}"},
    )


def _cambiar_canal_terreno(registro_id: int, nuevo_canon: str, usuario: str) -> Optional[str]:
    """
    Cambia canal_norm de una fila terreno. Si ya existe fila destino (misma sucursal/fecha/caja/canal),
    suma montos y elimina la fila origen. Devuelve mensaje de error o None si OK.
    """
    nuevo_canon = normalizar_canal(nuevo_canon)
    if not nuevo_canon:
        return "Canal inválido."
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM arqueo_caja_terreno WHERE id = %s", (registro_id,))
            reg = cur.fetchone()
            if not reg:
                return "Registro no encontrado."
            if reg["canal_norm"] == nuevo_canon:
                return None
            muestra = _distinct_norms_globales().get(nuevo_canon, nuevo_canon)
            canal_raw = etiqueta_canal(nuevo_canon, muestra)[:255]
            cur.execute(
                """SELECT id, monto, propina FROM arqueo_caja_terreno
                   WHERE sucursal_id=%s AND fecha=%s AND caja=%s AND canal_norm=%s AND id<>%s""",
                (
                    reg["sucursal_id"],
                    reg["fecha"],
                    reg["caja"],
                    nuevo_canon,
                    registro_id,
                ),
            )
            otro = cur.fetchone()
            if otro:
                m1 = Decimal(str(reg["monto"]))
                m2 = Decimal(str(otro["monto"]))
                p1 = reg.get("propina")
                p2 = otro.get("propina")
                if p1 is not None or p2 is not None:
                    prop_sum = (Decimal(str(p1)) if p1 is not None else Decimal("0")) + (
                        Decimal(str(p2)) if p2 is not None else Decimal("0")
                    )
                    prop_val = prop_sum
                else:
                    prop_val = None
                cur.execute(
                    """UPDATE arqueo_caja_terreno SET monto=%s, propina=%s, usuario=%s
                       WHERE id=%s""",
                    (m1 + m2, prop_val, usuario, otro["id"]),
                )
                cur.execute("DELETE FROM arqueo_caja_terreno WHERE id=%s", (registro_id,))
            else:
                cur.execute(
                    """UPDATE arqueo_caja_terreno SET canal_norm=%s, canal_raw=%s, usuario=%s
                       WHERE id=%s""",
                    (nuevo_canon, canal_raw, usuario, registro_id),
                )
        conn.commit()
    except Exception as ex:
        conn.rollback()
        return str(ex)
    finally:
        conn.close()
    return None


MESES_ES = [
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
]


@arqueo_caja_bp.route("/tipos-pago", methods=["GET", "POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def tipos_pago_config():
    """Agrupa canales (EFECTIVO, REDELCOM…) en tipos de pago para el reporte mensual."""
    canales_bd = _distinct_norms_globales()
    canales_lista = sorted(
        canales_bd.keys(), key=lambda cn: (sort_tuple_canal(cn), etiqueta_canal(cn, canales_bd[cn]))
    )
    if request.method == "POST":
        grupos_in = []
        ids = request.form.getlist("grupo_id")
        labels = request.form.getlist("grupo_label")
        sorts = request.form.getlist("grupo_sort")
        canales_multi = request.form.getlist("grupo_canales")
        for i, gid in enumerate(ids):
            canales_txt = canales_multi[i] if i < len(canales_multi) else ""
            canales = [c.strip() for c in canales_txt.split(",") if c.strip()]
            grupos_in.append(
                {
                    "id": gid,
                    "label": labels[i] if i < len(labels) else gid,
                    "sort": sorts[i] if i < len(sorts) else 9999,
                    "canales": canales,
                }
            )
        save_tipos_pago_config({"grupos": normalizar_grupos_config(grupos_in)})
        flash("Tipos de pago guardados.", "success")
        return redirect(url_for("arqueo_caja.tipos_pago_config"))
    cfg = load_tipos_pago_config()
    grupos = cfg.get("grupos") or []
    if not grupos:
        grupos = [{"id": "", "label": "", "sort": 1, "canales": []}]
    filas_ui = []
    for grp in grupos:
        filas_ui.append(
            {
                "id": grp.get("id", ""),
                "label": grp.get("label", ""),
                "sort": grp.get("sort", 9999),
                "canales_csv": ", ".join(grp.get("canales") or []),
            }
        )
    return render_template(
        "arqueo_caja/tipos_pago_config.html",
        filas=filas_ui,
        canales_sugeridos=[
            {"norm": cn, "etiqueta": etiqueta_canal(cn, canales_bd[cn])} for cn in canales_lista
        ],
    )


@arqueo_caja_bp.route("/reporte-tipos-pago", methods=["GET", "POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def reporte_tipos_pago():
    hoy = date.today()
    anio = request.args.get("anio", type=int) or request.form.get("anio", type=int) or hoy.year
    mes = request.args.get("mes", type=int) or request.form.get("mes", type=int) or hoy.month
    if mes < 1:
        mes = 12
        anio -= 1
    elif mes > 12:
        mes = 1
        anio += 1
    fuente = (request.args.get("fuente") or request.form.get("fuente") or "terreno").strip().lower()
    if fuente not in ("terreno", "sistema"):
        fuente = "terreno"
    sucursal_id = request.args.get("sucursal_id", type=int) or request.form.get(
        "sucursal_id", type=int
    )

    if request.method == "POST" and request.form.get("accion") == "corregir":
        reg_id = request.form.get("registro_id", type=int)
        nuevo = (request.form.get("nuevo_canal") or "").strip()
        anio_ret = request.form.get("anio", type=int) or anio
        mes_ret = request.form.get("mes", type=int) or mes
        fuente_ret = (request.form.get("fuente") or fuente).strip().lower()
        suc_ret = request.form.get("sucursal_id", type=int)
        if not reg_id or not nuevo:
            flash("Indicá registro y nuevo tipo de pago (canal).", "warning")
        else:
            err = _cambiar_canal_terreno(reg_id, nuevo, session.get("usuario", ""))
            if err:
                flash(f"No se pudo corregir: {err}", "danger")
            else:
                flash("Condición de pago actualizada.", "success")
        return redirect(
            url_for(
                "arqueo_caja.reporte_tipos_pago",
                anio=anio_ret,
                mes=mes_ret,
                fuente=fuente_ret,
                sucursal_id=suc_ret or "",
            )
        )

    reporte = reporte_tipos_pago_mes(
        anio,
        mes,
        fuente=fuente,
        incluir_detalle=(fuente == "terreno"),
        sucursal_id=sucursal_id,
    )
    sucursales = _listar_sucursales()
    nombre_suc_filtro = ""
    if sucursal_id:
        for s in sucursales:
            if s["sucursal_id"] == sucursal_id:
                nombre_suc_filtro = s["nombre_sucursal"]
                break
    canales_opts = _canales_dropdown(0)
    meses_opts = [(i, MESES_ES[i - 1]) for i in range(1, 13)]
    anios_opts = list(range(hoy.year - 2, hoy.year + 2))
    return render_template(
        "arqueo_caja/reporte_tipos_pago.html",
        reporte=reporte,
        anio=anio,
        mes=mes,
        mes_nombre=MESES_ES[mes - 1],
        fuente=fuente,
        sucursal_id=sucursal_id,
        nombre_suc_filtro=nombre_suc_filtro,
        sucursales=sucursales,
        meses_opts=meses_opts,
        anios_opts=anios_opts,
        canales_opts=canales_opts,
    )


# ---------------------------------------------------------------------------
# PDF desde correo (IMAP) — bandeja de visualización (no DespachoWeb)
# ---------------------------------------------------------------------------


def _token_sync_ok() -> bool:
    from utils.env_config import mail_sync_token

    expected = mail_sync_token()
    if not expected:
        return False
    got = (request.headers.get("X-Mail-Sync-Token") or request.args.get("token") or "").strip()
    if not got:
        return False
    return secrets.compare_digest(got, expected)


@arqueo_caja_bp.route("/correo-pdf")
@login_requerido
@permiso_modulo("arqueo_caja")
def correo_pdf():
    from utils.correo_pdf_service import imap_configurado, listar_pdfs

    incluir = (request.args.get("incluir_ignored") or "").strip() in ("1", "true", "si", "sí")
    filas = listar_pdfs(incluir_ignored=incluir)
    return render_template(
        "arqueo_caja/correo_pdf.html",
        filas=filas,
        imap_ok=imap_configurado(),
        incluir_ignored=incluir,
    )


@arqueo_caja_bp.route("/correo-pdf/sync", methods=["POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def correo_pdf_sync():
    from utils.correo_pdf_service import sync_from_imap

    result = sync_from_imap()
    if result.get("ok"):
        flash(
            f"Sincronización OK: {result.get('nuevos', 0)} nuevo(s), "
            f"{result.get('duplicados', 0)} duplicado(s).",
            "success",
        )
    else:
        flash(result.get("error") or "Error al sincronizar.", "danger")
    return redirect(url_for("arqueo_caja.correo_pdf"))


@arqueo_caja_bp.route("/correo-pdf/sync-token", methods=["POST", "GET"])
def correo_pdf_sync_token():
    """Endpoint para cron cPanel. Requiere MAIL_SYNC_TOKEN (header o ?token=)."""
    if not _token_sync_ok():
        return jsonify({"ok": False, "error": "Unauthorized"}), 403
    from utils.correo_pdf_service import sync_from_imap

    result = sync_from_imap()
    status = 200 if result.get("ok") else 500
    return jsonify(result), status


@arqueo_caja_bp.route("/correo-pdf/<int:row_id>/ver")
@login_requerido
@permiso_modulo("arqueo_caja")
def correo_pdf_ver(row_id: int):
    from utils.correo_pdf_service import obtener_pdf, path_for_row

    row = obtener_pdf(row_id)
    if not row:
        abort(404)
    path = path_for_row(row_id)
    if not path.is_file():
        flash("El archivo PDF no está en disco.", "warning")
        return redirect(url_for("arqueo_caja.correo_pdf"))
    return send_file(
        path,
        mimetype="application/pdf",
        as_attachment=False,
        download_name=row.get("filename") or f"{row_id}.pdf",
    )


@arqueo_caja_bp.route("/correo-pdf/<int:row_id>/descargar")
@login_requerido
@permiso_modulo("arqueo_caja")
def correo_pdf_descargar(row_id: int):
    from utils.correo_pdf_service import obtener_pdf, path_for_row

    row = obtener_pdf(row_id)
    if not row:
        abort(404)
    path = path_for_row(row_id)
    if not path.is_file():
        flash("El archivo PDF no está en disco.", "warning")
        return redirect(url_for("arqueo_caja.correo_pdf"))
    return send_file(
        path,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=row.get("filename") or f"{row_id}.pdf",
    )


@arqueo_caja_bp.route("/correo-pdf/<int:row_id>/ignorar", methods=["POST"])
@login_requerido
@permiso_modulo("arqueo_caja")
def correo_pdf_ignorar(row_id: int):
    from utils.correo_pdf_service import ignorar_pdf

    if ignorar_pdf(row_id):
        flash("PDF marcado como ignorado.", "info")
    else:
        flash("No se encontró el registro.", "warning")
    return redirect(url_for("arqueo_caja.correo_pdf"))
