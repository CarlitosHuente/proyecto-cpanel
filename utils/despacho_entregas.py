"""
Entregas (celular) — servicio para que el equipo de despacho cambie estados y suba fotos.

Trabaja sobre las mismas tablas de DespachoWeb / AppSheet (`Orden`, `Detalle O.C`) y agrega
una bitácora propia `despacho_entrega_log` (se crea sola) con quién cambió qué, notas de
"no se pudo entregar" y las fotos de respaldo.

Las fotos se guardan en uploads/despacho_web/entregas/<n_orden>/ (no se toca `Orden.respaldo`,
que guarda el PDF de la factura cargada desde la web).
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

from utils.despacho_web_celular import formatear_celular_chile
from utils.despacho_web_maps import normalizar_direccion_maps, url_buscar_direccion
from utils.despacho_web_service import sanear_texto_web
from utils.despacho_web_tables import TBL_DETALLE, TBL_ORDEN

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOTOS_ROOT = os.path.join(BASE_DIR, "uploads", "despacho_web", "entregas")

# Estados que el repartidor puede marcar desde el celular (Anulado / Retiro Costanera quedan
# para la oficina en DespachoWeb).
ESTADOS_OPERATIVOS = ("Pendiente", "Armado", "En Ruta", "Entregada", "Sin contacto")
# Cliente no ubicado / no responde: sale de «por entregar» sin anularse.
ESTADO_SIN_CONTACTO = "Sin contacto"
ESTADOS_POR_ENTREGAR = ("En Ruta", "Armado", "Pendiente", "Retiro Costanera")  # orden en que se muestran

# Siguiente paso natural según el estado actual (botón principal de cada tarjeta).
SIGUIENTE = {
    "Pendiente": ("Armado", "Marcar armada"),
    "Armado": ("En Ruta", "Salir a ruta"),
    "En Ruta": ("Entregada", "Entregar"),
    "Retiro Costanera": ("Entregada", "Entregar"),
}

EXT_FOTO = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
MAX_FOTOS_POR_ENVIO = 6

DDL = """
CREATE TABLE IF NOT EXISTS despacho_entrega_log (
    id INT AUTO_INCREMENT PRIMARY KEY,
    n_orden VARCHAR(64) NOT NULL,
    accion VARCHAR(20) NOT NULL,
    estado_anterior VARCHAR(40) NULL,
    estado_nuevo VARCHAR(40) NULL,
    foto_ruta VARCHAR(255) NULL,
    obs VARCHAR(500) NULL,
    usuario VARCHAR(190) NOT NULL,
    creado_at DATETIME NOT NULL,
    drive_estado VARCHAR(12) NULL,
    drive_url VARCHAR(255) NULL,
    drive_error VARCHAR(255) NULL,
    drive_intentos INT NOT NULL DEFAULT 0,
    drive_intento_at DATETIME NULL,
    local_borrado TINYINT NOT NULL DEFAULT 0,
    KEY idx_del_orden (n_orden, creado_at),
    KEY idx_del_fecha (creado_at),
    KEY idx_del_drive (accion, drive_estado)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# Columnas agregadas después de la primera versión (copia en Drive). Se agregan solas.
_COLUMNAS_NUEVAS = (
    ("drive_estado", "VARCHAR(12) NULL"),
    ("drive_url", "VARCHAR(255) NULL"),
    ("drive_error", "VARCHAR(255) NULL"),
    ("drive_intentos", "INT NOT NULL DEFAULT 0"),
    ("drive_intento_at", "DATETIME NULL"),
    ("local_borrado", "TINYINT NOT NULL DEFAULT 0"),
)

_tabla_ok = False


def asegurar_tabla(conn) -> None:
    global _tabla_ok
    if _tabla_ok:
        return
    with conn.cursor() as cur:
        cur.execute(DDL)
        cur.execute("SHOW COLUMNS FROM despacho_entrega_log")
        existentes = {r["Field"] for r in (cur.fetchall() or [])}
        faltan = [(c, t) for c, t in _COLUMNAS_NUEVAS if c not in existentes]
        for col, tipo in faltan:
            cur.execute(f"ALTER TABLE despacho_entrega_log ADD COLUMN {col} {tipo}")
        if faltan:
            cur.execute(
                "UPDATE despacho_entrega_log SET drive_estado = 'pendiente' "
                "WHERE accion = 'foto' AND drive_estado IS NULL"
            )
    conn.commit()
    _tabla_ok = True


# --------------------------------------------------------------------------- utilidades


def nombre_corto(usuario: Optional[str]) -> str:
    """'cristobal.perez@huentelauquen.cl' -> 'Cristobal'."""
    u = (usuario or "").split("@")[0]
    u = re.split(r"[._\-]", u)[0] if u else ""
    return u[:1].upper() + u[1:] if u else "—"


def _carpeta_orden(n_orden: str) -> str:
    seguro = re.sub(r"[^A-Za-z0-9_-]", "_", str(n_orden).strip())[:64] or "sin_orden"
    return seguro


def url_maps(orden: dict) -> str:
    return url_buscar_direccion(
        normalizar_direccion_maps(orden.get("direccion") or "", orden.get("comuna") or "")
    )


def celular_e164(orden: dict) -> Optional[str]:
    return formatear_celular_chile(orden.get("celular"))


def url_tel(orden: dict) -> Optional[str]:
    cel = celular_e164(orden)
    return f"tel:{cel}" if cel else None


def mensaje_whatsapp(orden: dict, detalle: List[dict]) -> str:
    """Mismo contenido que la columna 'Mensaje Whatsapp' de AppSheet."""
    fecha_oc = orden.get("fecha_oc")
    fecha_estado = orden.get("fecha_estado")
    f_oc = fecha_oc.strftime("%d/%m/%Y") if hasattr(fecha_oc, "strftime") else (fecha_oc or "")
    f_est = fecha_estado.strftime("%d/%m/%Y %H:%M") if hasattr(fecha_estado, "strftime") else ""
    lineas = ", ".join(f"{_cant(d.get('cantidad'))} x {d.get('producto')}" for d in detalle)
    return (
        f"🧾 Orden N° {orden.get('n_orden')}\n"
        f"📆 Fecha: {f_oc}\n"
        f"👤 Cliente: {orden.get('cliente') or ''}\n"
        f"📍 Dirección: {orden.get('direccion') or ''}\n"
        f"📦 Estado: {orden.get('estado') or ''}\n"
        f"🕐 Fecha Estado: {f_est}\n"
        f"📋 Detalle: {lineas}"
    )


def mensaje_aviso(orden: dict) -> Optional[str]:
    """Mensaje que se precarga en WhatsApp según el estado (None = chat vacío)."""
    nombre = (orden.get("cliente") or "").strip()
    saludo = f"Hola {nombre}" if nombre else "Hola"
    n = orden.get("n_orden")
    estado = orden.get("estado")
    if estado in ("Pendiente", "Armado", "En Ruta"):
        return f"{saludo}, lo contactamos de Huentelauquen por su pedido {n}, su despacho va en camino."
    if estado == "Retiro Costanera":
        return (f"{saludo}, lo contactamos de Huentelauquen por su pedido {n}, "
                "el cual se encuentra disponible para retiro.\n"
                "Para retiro en Costanera Center 5to Piso, desde las 10:00 a las 21:00 hrs todos los dias.")
    return None


def url_whatsapp(orden: dict, texto: Optional[str] = None) -> Optional[str]:
    cel = celular_e164(orden)
    if not cel:
        return None
    url = f"https://wa.me/{cel.lstrip('+')}"
    if texto:
        url += "?text=" + quote(texto)
    return url


def _cant(v) -> str:
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f == int(f) else f"{f:g}"


_DIAS = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre")


def fecha_larga(d: Optional[datetime] = None) -> str:
    d = d or datetime.now()
    return f"{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month - 1]}"


def _inicio_hoy() -> datetime:
    return datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)


# --------------------------------------------------------------------------- lecturas


def contadores(cur) -> Dict[str, int]:
    cur.execute(
        f"""
        SELECT
            SUM(estado = 'Pendiente') AS pendiente,
            SUM(estado = 'Armado') AS armado,
            SUM(estado = 'En Ruta') AS en_ruta,
            SUM(estado = 'Entregada' AND fecha_estado >= %s) AS entregadas_hoy,
            SUM(estado = 'Retiro Costanera') AS retiro
        FROM {TBL_ORDEN}
        WHERE estado IN ('Pendiente', 'Armado', 'En Ruta', 'Entregada', 'Retiro Costanera')
        """,
        (_inicio_hoy(),),
    )
    row = cur.fetchone() or {}
    return {k: int(row.get(k) or 0) for k in ("pendiente", "armado", "en_ruta", "entregadas_hoy", "retiro")}


ORDENES = ("auto", "num_desc", "num_asc")


def listar_ordenes(cur, pestana: str = "pend", buscar: str = "", limite: int = 150, orden: str = "auto") -> List[dict]:
    """
    pestana: 'pend' (Pendiente/Armado/En Ruta), 'retiro' (Retiro Costanera), 'ok' (entregadas últimos 7 días),
             'todas' (cualquier estado, últimos 30 días por fecha de estado).
    orden: 'auto' (estado y comuna / fecha), 'num_desc' o 'num_asc' (por N° de orden).
    """
    params: list = []
    where = []
    if pestana == "ok":
        where.append("o.estado = 'Entregada' AND o.fecha_estado >= %s")
        params.append(_inicio_hoy() - timedelta(days=6))
        orden_sql = "o.fecha_estado DESC"
    elif pestana == "todas":
        where.append(
            "(o.fecha_estado >= %s OR o.estado IN ('Pendiente', 'Armado', 'En Ruta', 'Retiro Costanera'))"
        )
        params.append(_inicio_hoy() - timedelta(days=30))
        orden_sql = "o.fecha_estado DESC"
    elif pestana == "retiro":
        where.append("o.estado = 'Retiro Costanera'")
        orden_sql = "o.fecha_estado ASC, o.n_orden ASC"
    else:
        where.append("o.estado IN ('Pendiente', 'Armado', 'En Ruta')")
        orden_sql = (
            "FIELD(o.estado, 'En Ruta', 'Armado', 'Pendiente'), "
            "o.comuna ASC, o.n_orden ASC"
        )

    if orden in ("num_desc", "num_asc"):
        sentido = "DESC" if orden == "num_desc" else "ASC"
        orden_sql = f"CAST(o.n_orden AS UNSIGNED) {sentido}, o.n_orden {sentido}"

    q = (buscar or "").strip()
    if q:
        like = f"%{q}%"
        where.append(
            "(o.n_orden LIKE %s OR o.cliente LIKE %s OR o.comuna LIKE %s OR o.direccion LIKE %s)"
        )
        params.extend([like, like, like, like])

    cur.execute(
        f"""
        SELECT o.n_orden, o.cliente, o.estado, o.comuna, o.direccion, o.celular, o.transporte,
               o.fecha_estado, o.obs,
               (SELECT COUNT(*) FROM {TBL_DETALLE} d WHERE d.n_orden = o.n_orden) AS n_items,
               (SELECT COUNT(*) FROM despacho_entrega_log l
                 WHERE l.n_orden = o.n_orden AND l.accion = 'foto') AS n_fotos
        FROM {TBL_ORDEN} o
        WHERE {' AND '.join(where)}
        ORDER BY {orden_sql}
        LIMIT {int(limite)}
        """,
        params,
    )
    filas = []
    for row in cur.fetchall() or []:
        r = {k: (sanear_texto_web(v) if isinstance(v, str) else v) for k, v in row.items()}
        r["n_items"] = int(r.get("n_items") or 0)
        r["n_fotos"] = int(r.get("n_fotos") or 0)
        r["siguiente"] = SIGUIENTE.get(r.get("estado"))
        r["url_maps"] = url_maps(r)
        r["url_tel"] = url_tel(r)
        r["url_wa"] = url_whatsapp(r, mensaje_aviso(r))
        filas.append(r)
    return filas


def obtener_orden(cur, n_orden: str) -> Optional[dict]:
    cur.execute(f"SELECT * FROM {TBL_ORDEN} WHERE n_orden = %s", (n_orden,))
    row = cur.fetchone()
    if not row:
        return None
    return {k: (sanear_texto_web(v) if isinstance(v, str) else v) for k, v in row.items()}


def listar_detalle(cur, n_orden: str) -> List[dict]:
    cur.execute(
        f"SELECT producto, cantidad, total FROM {TBL_DETALLE} WHERE n_orden = %s ORDER BY detalle_id",
        (n_orden,),
    )
    filas = cur.fetchall() or []
    for f in filas:
        f["producto"] = sanear_texto_web(f.get("producto"))
        f["cantidad_txt"] = _cant(f.get("cantidad"))
    return filas


def listar_historial(cur, n_orden: str, limite: int = 30) -> List[dict]:
    cur.execute(
        """
        SELECT id, accion, estado_anterior, estado_nuevo, foto_ruta, obs, usuario, creado_at,
               drive_estado, drive_url, local_borrado
        FROM despacho_entrega_log
        WHERE n_orden = %s
        ORDER BY creado_at DESC, id DESC
        LIMIT %s
        """,
        (n_orden, int(limite)),
    )
    filas = cur.fetchall() or []
    for f in filas:
        f["quien"] = nombre_corto(f.get("usuario"))
    return filas


def foto_de_orden(cur, n_orden: str, foto_id: int) -> Tuple[Optional[str], Optional[str]]:
    """(ruta local si existe, enlace de Drive si existe) de una foto, solo si es de esa orden."""
    cur.execute(
        "SELECT foto_ruta, drive_url FROM despacho_entrega_log "
        "WHERE id = %s AND n_orden = %s AND accion = 'foto'",
        (int(foto_id), n_orden),
    )
    row = cur.fetchone()
    if not row:
        return None, None
    ruta = None
    if row.get("foto_ruta"):
        r = os.path.normpath(os.path.join(FOTOS_ROOT, row["foto_ruta"]))
        if r.startswith(os.path.normpath(FOTOS_ROOT) + os.sep) and os.path.isfile(r):
            ruta = r
    return ruta, row.get("drive_url")


# --------------------------------------------------------------------------- escrituras


def _log(cur, n_orden, accion, usuario, estado_anterior=None, estado_nuevo=None,
         foto_ruta=None, obs=None, cuando: Optional[datetime] = None) -> None:
    cur.execute(
        """
        INSERT INTO despacho_entrega_log
            (n_orden, accion, estado_anterior, estado_nuevo, foto_ruta, obs, usuario, creado_at,
             drive_estado)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (n_orden, accion, estado_anterior, estado_nuevo, foto_ruta,
         (obs or "").strip()[:500] or None, usuario, cuando or datetime.now(),
         "pendiente" if accion == "foto" else None),
    )


def cambiar_estado(conn, n_orden: str, estado_nuevo: str, usuario: str,
                   obs: Optional[str] = None) -> Tuple[str, str]:
    """Cambia el estado de la orden y de sus líneas. Devuelve (anterior, nuevo)."""
    if estado_nuevo not in ESTADOS_OPERATIVOS:
        raise ValueError("Estado no válido.")
    ahora = datetime.now()
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT estado FROM {TBL_ORDEN} WHERE n_orden = %s FOR UPDATE", (n_orden,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Orden N° {n_orden} no encontrada.")
        anterior = row.get("estado") or ""
        if anterior == "Anulado":
            raise ValueError("La orden está anulada; consúltalo con la oficina.")
        if anterior != estado_nuevo:
            cur.execute(
                f"UPDATE {TBL_ORDEN} SET estado = %s, fecha_estado = %s WHERE n_orden = %s",
                (estado_nuevo, ahora, n_orden),
            )
            cur.execute(
                f"UPDATE {TBL_DETALLE} SET estado = %s WHERE n_orden = %s",
                (estado_nuevo, n_orden),
            )
            _log(cur, n_orden, "estado", usuario, anterior, estado_nuevo, obs=obs, cuando=ahora)
        elif obs and obs.strip():
            _log(cur, n_orden, "nota", usuario, anterior, anterior, obs=obs, cuando=ahora)
        conn.commit()
        return anterior, estado_nuevo
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def salir_a_ruta(conn, usuario: str) -> List[str]:
    """Pasa todas las órdenes 'Armado' a 'En Ruta'. Devuelve los N° movidos."""
    ahora = datetime.now()
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT n_orden FROM {TBL_ORDEN} WHERE estado = 'Armado' FOR UPDATE")
        nums = [r["n_orden"] for r in (cur.fetchall() or [])]
        for n in nums:
            cur.execute(
                f"UPDATE {TBL_ORDEN} SET estado = 'En Ruta', fecha_estado = %s WHERE n_orden = %s",
                (ahora, n),
            )
            cur.execute(f"UPDATE {TBL_DETALLE} SET estado = 'En Ruta' WHERE n_orden = %s", (n,))
            _log(cur, n, "estado", usuario, "Armado", "En Ruta", obs="Salida a ruta (todas las armadas)",
                 cuando=ahora)
        conn.commit()
        return nums
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def registrar_nota(conn, n_orden: str, usuario: str, obs: str) -> None:
    obs = (obs or "").strip()
    if not obs:
        raise ValueError("Escribe qué pasó.")
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT estado FROM {TBL_ORDEN} WHERE n_orden = %s", (n_orden,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Orden N° {n_orden} no encontrada.")
        _log(cur, n_orden, "nota", usuario, row.get("estado"), row.get("estado"), obs=obs)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def guardar_fotos(conn, n_orden: str, usuario: str, archivos) -> int:
    """Guarda las fotos (FileStorage) y registra cada una. Devuelve cuántas se guardaron."""
    validos = []
    for f in archivos or []:
        if not f or not getattr(f, "filename", ""):
            continue
        ext = os.path.splitext(f.filename)[1].lower() or ".jpg"
        if ext not in EXT_FOTO and not (f.mimetype or "").startswith("image/"):
            raise ValueError(f"«{f.filename}» no es una foto.")
        if ext not in EXT_FOTO:
            ext = ".jpg"
        validos.append((f, ext))
    if not validos:
        return 0
    if len(validos) > MAX_FOTOS_POR_ENVIO:
        raise ValueError(f"Máximo {MAX_FOTOS_POR_ENVIO} fotos por vez.")

    carpeta = _carpeta_orden(n_orden)
    destino = os.path.join(FOTOS_ROOT, carpeta)
    os.makedirs(destino, exist_ok=True)
    ahora = datetime.now()
    guardadas: List[str] = []
    cur = conn.cursor()
    try:
        for f, ext in validos:
            nombre = f"{ahora:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}{ext}"
            f.save(os.path.join(destino, nombre))
            guardadas.append(os.path.join(destino, nombre))
            _log(cur, n_orden, "foto", usuario, foto_ruta=f"{carpeta}/{nombre}", cuando=ahora)
        conn.commit()
        return len(guardadas)
    except Exception:
        conn.rollback()
        for p in guardadas:
            try:
                os.remove(p)
            except OSError:
                pass
        raise
    finally:
        cur.close()
