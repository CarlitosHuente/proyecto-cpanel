"""
Huente Locales — módulos Cambio de aceite, Recepción de mercadería y Cambio de turno.

Tablas (se crean solas):
- loc_aceite       relleno / filtrado / cambio de aceite de la freidora o paila del local.
- loc_recepcion    recepción de mercadería con lote, fechas, temperatura y resultado.
- loc_turno        cambio de turno (cabecera) + loc_turno_item (un estado por ítem del checklist).
- loc_foto         fotos de cualquier módulo (en el servidor; copia en Drive cuando el Apps Script
                   acepte la carpeta "locales", ver utils/locales_fotos.py).

Todas llevan origen (web / appsheet), dudoso (= excluido de informes) y quién corrigió.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from utils import locales_db as L

EQUIPO_ACEITE = "Freidora/Paila"
TIPOS_ACEITE = ("Relleno", "Filtrado", "Cambio")
PRODUCTOS_RECEPCION = ("Empanadas", "Quesos", "Otro")
TEMP_RECEPCION_MAX = 8.0  # mismo criterio que productos refrigerados

ITEMS_TURNO = (
    ("freidora", "Freidora / paila"),
    ("piso", "Piso"),
    ("pc", "PC"),
    ("cocina", "Cocina"),
    ("cajas", "Cajas"),
    ("mercaderia", "Reposición de mercadería"),
    ("cooler", "Cooler (relleno)"),
    ("vitrina", "Limpieza de vitrina"),
    ("lavaplatos", "Lavaplatos"),
)
ITEM_LABEL = dict(ITEMS_TURNO)

_COMUNES = """
    responsable VARCHAR(120) NULL,
    usuario VARCHAR(190) NULL,
    origen VARCHAR(10) NOT NULL,
    dudoso TINYINT NOT NULL DEFAULT 0,
    editado_por VARCHAR(190) NULL,
    editado_at DATETIME NULL,
    clave VARCHAR(80) NOT NULL,
"""

DDL = (
    f"""
    CREATE TABLE IF NOT EXISTS loc_aceite (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sucursal_id INT NOT NULL,
        fecha DATE NOT NULL,
        registrado_at DATETIME NOT NULL,
        equipo VARCHAR(40) NOT NULL,
        tipo VARCHAR(12) NOT NULL,
        litros DECIMAL(6,1) NULL,
        obs VARCHAR(255) NULL,
        {_COMUNES}
        UNIQUE KEY uq_la_clave (clave),
        KEY idx_la_suc_fecha (sucursal_id, fecha)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    f"""
    CREATE TABLE IF NOT EXISTS loc_recepcion (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sucursal_id INT NOT NULL,
        fecha DATE NOT NULL,
        registrado_at DATETIME NOT NULL,
        producto VARCHAR(60) NOT NULL,
        cantidad DECIMAL(9,1) NULL,
        lote VARCHAR(40) NULL,
        elaboracion DATE NULL,
        vencimiento DATE NULL,
        temperatura DECIMAL(5,1) NULL,
        envase_danado TINYINT NOT NULL DEFAULT 0,
        limpio TINYINT NOT NULL DEFAULT 1,
        resultado VARCHAR(10) NOT NULL,
        motivo VARCHAR(255) NULL,
        foto_appsheet VARCHAR(255) NULL,
        {_COMUNES}
        UNIQUE KEY uq_lrc_clave (clave),
        KEY idx_lrc_suc_fecha (sucursal_id, fecha)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    f"""
    CREATE TABLE IF NOT EXISTS loc_turno (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sucursal_id INT NOT NULL,
        fecha DATE NOT NULL,
        registrado_at DATETIME NOT NULL,
        obs_general VARCHAR(500) NULL,
        {_COMUNES}
        UNIQUE KEY uq_lt_clave (clave),
        KEY idx_lt_suc_fecha (sucursal_id, fecha)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS loc_turno_item (
        id INT AUTO_INCREMENT PRIMARY KEY,
        turno_id INT NOT NULL,
        item VARCHAR(20) NOT NULL,
        estado VARCHAR(4) NOT NULL,
        obs VARCHAR(255) NULL,
        foto_appsheet VARCHAR(255) NULL,
        UNIQUE KEY uq_lti (turno_id, item)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS loc_foto (
        id INT AUTO_INCREMENT PRIMARY KEY,
        modulo VARCHAR(12) NOT NULL,
        registro_id INT NOT NULL,
        item VARCHAR(20) NULL,
        ruta VARCHAR(255) NOT NULL,
        usuario VARCHAR(190) NULL,
        creado_at DATETIME NOT NULL,
        drive_estado VARCHAR(12) NOT NULL DEFAULT 'pendiente',
        drive_url VARCHAR(255) NULL,
        drive_error VARCHAR(255) NULL,
        drive_intentos INT NOT NULL DEFAULT 0,
        drive_intento_at DATETIME NULL,
        local_borrado TINYINT NOT NULL DEFAULT 0,
        KEY idx_lf_registro (modulo, registro_id),
        KEY idx_lf_drive (drive_estado)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)

_ok = False


def asegurar_tablas(conn) -> None:
    global _ok
    L.asegurar_tablas(conn)
    if _ok:
        return
    with conn.cursor() as cur:
        for ddl in DDL:
            cur.execute(ddl)
    conn.commit()
    _ok = True


def clave(*partes) -> str:
    return "as:" + hashlib.sha1("|".join(str(p) for p in partes).encode("utf-8")).hexdigest()


def parse_num(txt) -> Optional[float]:
    return L.parse_temp(txt)


def parse_fecha(txt) -> Optional[date]:
    if txt is None or txt == "":
        return None
    if isinstance(txt, datetime):
        return txt.date()
    if isinstance(txt, date):
        return txt
    s = str(txt).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y"):
        try:
            return datetime.strptime(s[:10] if fmt == "%Y-%m-%d" else s, fmt).date()
        except ValueError:
            continue
    return None


def fecha_hora_registro(valor: Optional[str], ahora: Optional[datetime] = None) -> Optional[datetime]:
    """Jefatura puede registrar con fecha/hora pasada (datetime-local). None = ahora."""
    if not valor:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            f = datetime.strptime(valor.strip(), fmt)
        except ValueError:
            continue
        ahora = ahora or datetime.now()
        if f > ahora or f < ahora - timedelta(days=366):
            return None
        return f
    return None


# --------------------------------------------------------------------------- aceite


def guardar_aceite(conn, sucursal_id: int, tipo: str, litros_txt: str, responsable: str, obs: str,
                   usuario: str, cuando: Optional[datetime] = None) -> Tuple[Optional[int], List[str]]:
    errores = []
    if tipo not in TIPOS_ACEITE:
        errores.append("Elige si fue relleno, filtrado o cambio.")
    litros = parse_num(litros_txt) if (litros_txt or "").strip() else None
    if tipo in ("Relleno", "Cambio") and litros is None:
        errores.append("Indica cuántos litros.")
    if litros is not None and not (0 < litros <= 200):
        errores.append("Los litros deben estar entre 0 y 200.")
    responsable = (responsable or "").strip()[:120]
    if not responsable:
        errores.append("Elige el responsable.")
    if errores:
        return None, errores
    cuando = cuando or datetime.now()
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO loc_aceite (sucursal_id, fecha, registrado_at, equipo, tipo, litros, obs,
                                       responsable, usuario, origen, clave)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'web', %s)""",
            (sucursal_id, cuando.date(), cuando, EQUIPO_ACEITE, tipo, litros, (obs or "").strip()[:255] or None,
             responsable, usuario, f"web:{sucursal_id}:{cuando.isoformat()}:{tipo}"),
        )
        nuevo = cur.lastrowid
    conn.commit()
    return nuevo, []


def estado_aceite(cur, sucursal_id: int) -> Dict[str, Optional[dict]]:
    """Último registro de cada tipo (para 'hace X días')."""
    res = {}
    for t in TIPOS_ACEITE:
        cur.execute(
            """SELECT registrado_at, litros, responsable FROM loc_aceite
               WHERE sucursal_id = %s AND tipo = %s AND dudoso = 0 ORDER BY registrado_at DESC LIMIT 1""",
            (sucursal_id, t),
        )
        r = cur.fetchone()
        if r:
            r["dias"] = (date.today() - r["registrado_at"].date()).days
        res[t] = r
    return res


def ultimos(cur, tabla: str, sucursal_id: int, limite: int = 15) -> List[dict]:
    assert tabla in ("loc_aceite", "loc_recepcion", "loc_turno")
    cur.execute(f"SELECT * FROM {tabla} WHERE sucursal_id = %s ORDER BY registrado_at DESC, id DESC LIMIT %s",
                (sucursal_id, int(limite)))
    return list(cur.fetchall() or [])


# --------------------------------------------------------------------------- recepción


def guardar_recepcion(conn, sucursal_id: int, form: dict, usuario: str,
                      cuando: Optional[datetime] = None) -> Tuple[Optional[int], List[str], List[str]]:
    """Devuelve (id, errores, avisos)."""
    errores: List[str] = []
    avisos: List[str] = []
    producto = (form.get("producto") or "").strip()
    if producto == "Otro":
        producto = (form.get("producto_otro") or "").strip()[:60]
    if not producto:
        errores.append("Indica el producto.")
    cantidad = parse_num(form.get("cantidad"))
    if cantidad is None or cantidad <= 0:
        errores.append("Indica la cantidad recibida.")
    elab = parse_fecha(form.get("elaboracion"))
    venc = parse_fecha(form.get("vencimiento"))
    hoy = (cuando or datetime.now()).date()
    if not venc:
        errores.append("Indica la fecha de vencimiento.")
    if elab and elab > hoy:
        errores.append("La elaboración no puede ser futura.")
    if elab and venc and venc <= elab:
        errores.append("El vencimiento debe ser posterior a la elaboración.")
    temp_txt = (form.get("temperatura") or "").strip()
    temp = parse_num(temp_txt) if temp_txt else None
    if temp_txt and temp is None:
        errores.append("La temperatura no es un número.")
    if temp is not None and L.es_dudosa(temp):
        errores.append(f"{temp} °C no parece real.")
    envase = form.get("envase_danado") == "si"
    limpio = form.get("limpio") != "no"
    resultado = form.get("resultado") if form.get("resultado") in ("Aceptado", "Rechazado") else ""
    motivo = (form.get("motivo") or "").strip()[:255]
    if not resultado:
        errores.append("Indica si se acepta o se rechaza.")
    vencido = venc is not None and venc < hoy
    if resultado == "Aceptado" and vencido:
        errores.append("El producto está vencido: no se puede aceptar.")
    if resultado == "Rechazado" and not motivo:
        errores.append("Indica el motivo del rechazo.")
    responsable = (form.get("responsable") or "").strip()[:120]
    if not responsable:
        errores.append("Elige el responsable.")
    if errores:
        return None, errores, avisos
    if resultado == "Aceptado":
        if temp is not None and temp > TEMP_RECEPCION_MAX:
            avisos.append(f"Se aceptó con {temp:g} °C (sobre {TEMP_RECEPCION_MAX:g} °C).")
        if envase:
            avisos.append("Se aceptó con envase dañado.")
        if not limpio:
            avisos.append("Se aceptó sin estar limpio.")
        if venc and (venc - hoy).days <= 2:
            avisos.append(f"Vence pronto ({venc:%d-%m-%Y}).")
    cuando = cuando or datetime.now()
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO loc_recepcion (sucursal_id, fecha, registrado_at, producto, cantidad, lote,
                    elaboracion, vencimiento, temperatura, envase_danado, limpio, resultado, motivo,
                    responsable, usuario, origen, clave)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'web', %s)""",
            (sucursal_id, cuando.date(), cuando, producto, cantidad, (form.get("lote") or "").strip()[:40] or None,
             elab, venc, temp, 1 if envase else 0, 1 if limpio else 0, resultado, motivo or None,
             responsable, usuario, f"web:{sucursal_id}:{cuando.isoformat()}:{producto}"[:80]),
        )
        nuevo = cur.lastrowid
    conn.commit()
    return nuevo, [], avisos


# --------------------------------------------------------------------------- cambio de turno


def guardar_turno(conn, sucursal_id: int, form: dict, con_foto: set, usuario: str,
                  cuando: Optional[datetime] = None) -> Tuple[Optional[int], List[str]]:
    """form: estado_<item> = bien|obs, obs_<item>; con_foto: ítems que traen foto en esta subida."""
    errores = []
    items = []
    for cod, label in ITEMS_TURNO:
        estado = form.get(f"estado_{cod}")
        obs = (form.get(f"obs_{cod}") or "").strip()[:255]
        if estado not in ("bien", "obs"):
            errores.append(f"{label}: marca «Bien» o «Con observación».")
            continue
        if estado == "obs":
            if not obs:
                errores.append(f"{label}: escribe la observación.")
            if cod not in con_foto:
                errores.append(f"{label}: con observación la foto es obligatoria.")
        items.append((cod, estado, obs or None))
    responsable = (form.get("responsable") or "").strip()[:120]
    if not responsable:
        errores.append("Elige el responsable.")
    if errores:
        return None, errores
    cuando = cuando or datetime.now()
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO loc_turno (sucursal_id, fecha, registrado_at, obs_general, responsable, usuario, origen, clave)
               VALUES (%s, %s, %s, %s, %s, %s, 'web', %s)""",
            (sucursal_id, cuando.date(), cuando, (form.get("obs_general") or "").strip()[:500] or None,
             responsable, usuario, f"web:{sucursal_id}:{cuando.isoformat()}:turno"),
        )
        tid = cur.lastrowid
        cur.executemany(
            "INSERT INTO loc_turno_item (turno_id, item, estado, obs) VALUES (%s, %s, %s, %s)",
            [(tid, cod, est, obs) for cod, est, obs in items],
        )
    conn.commit()
    return tid, []


def items_de_turnos(cur, ids: List[int]) -> Dict[int, List[dict]]:
    if not ids:
        return {}
    cur.execute(
        f"SELECT turno_id, item, estado, obs, foto_appsheet FROM loc_turno_item WHERE turno_id IN ({','.join(['%s'] * len(ids))})",
        ids,
    )
    orden = {c: i for i, (c, _) in enumerate(ITEMS_TURNO)}
    res: Dict[int, List[dict]] = {}
    for r in cur.fetchall() or []:
        r["label"] = ITEM_LABEL.get(r["item"], r["item"])
        res.setdefault(r["turno_id"], []).append(r)
    for v in res.values():
        v.sort(key=lambda x: orden.get(x["item"], 99))
    return res


# --------------------------------------------------------------------------- exclusión (jefatura)


def excluir(conn, tabla: str, registro_id: int, excluir_: bool, usuario: str) -> None:
    assert tabla in ("loc_aceite", "loc_recepcion", "loc_turno")
    with conn.cursor() as cur:
        cur.execute(f"UPDATE {tabla} SET dudoso = %s, editado_por = %s, editado_at = %s WHERE id = %s",
                    (1 if excluir_ else 0, usuario, datetime.now(), registro_id))
    conn.commit()
