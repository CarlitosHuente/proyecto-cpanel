"""
Huente Locales — administración (jefatura/superusuario): panel del día, personas y equipos de todas las
sucursales en una sola pantalla de escritorio.

Personas = trabajadores (control de higiene) + responsables (firman los registros), unificados por
sucursal y nombre. Renombrar puede corregir también el historial; renombrar a un nombre que ya existe
unifica a las dos personas.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from utils import locales_db as L
from utils import locales_faltantes as F
from utils import locales_modulos as M
from utils import locales_personal as PE

# Tablas con columna `responsable` (por sucursal) que se corrigen al renombrar.
TABLAS_RESPONSABLE = ("loc_temp_lectura", "loc_aceite", "loc_recepcion", "loc_turno", "loc_personal")
DIAS_HISTORIAL = 90


def asegurar(conn) -> None:
    M.asegurar_tablas(conn)
    PE.asegurar_tablas(conn)


def sucursales(cur) -> List[dict]:
    return L.sucursales_con_puntos(cur)


# --------------------------------------------------------------------------- panel


def panel(cur, hoy: Optional[date] = None) -> List[dict]:
    hoy = hoy or date.today()
    filas = []
    sucs = sucursales(cur)
    ids = [s["sucursal_id"] for s in sucs]
    desde, hasta = F.rango_fechas(7, hoy)
    _, resumen7 = F.faltantes(cur, ids, desde, hasta)
    for s in sucs:
        sid = s["sucursal_id"]
        r = {"sucursal_id": sid, "nombre": s["nombre_sucursal"], "temp": L.avance_dia(cur, sid, hoy)}
        r7 = resumen7.get(sid) or {}
        esp = r7.get("esperados") or 0
        r["temp7"] = round(100 * (esp - (r7.get("faltan") or 0)) / esp) if esp else None
        cur.execute("SELECT COUNT(*) n FROM loc_trabajador WHERE sucursal_id=%s AND activo=1", (sid,))
        r["personal_total"] = int(cur.fetchone()["n"])
        cur.execute("""SELECT SUM(v.sucursal_id = %s) llegan, SUM(t.sucursal_id = %s AND v.sucursal_id <> %s) salen
                       FROM loc_personal_visita v JOIN loc_trabajador t ON t.id = v.trabajador_id WHERE v.fecha = %s""",
                    (sid, sid, sid, hoy))
        x = cur.fetchone()
        r["personal_total"] += int(x["llegan"] or 0) - int(x["salen"] or 0)
        r["apoyos"] = int(x["llegan"] or 0)
        cur.execute("""SELECT COUNT(DISTINCT nombre) n,
                              SUM(salud=0 OR pelo=0 OR afeitado=0 OR unas=0 OR joyas=0 OR uniforme=0 OR cofia=0 OR mascarilla=0) nc
                       FROM loc_personal WHERE sucursal_id=%s AND fecha=%s AND dudoso=0""", (sid, hoy))
        x = cur.fetchone()
        r["personal_hoy"], r["personal_nc"] = int(x["n"] or 0), int(x["nc"] or 0)
        cur.execute("SELECT MAX(registrado_at) t, SUM(fecha=%s) hoy FROM loc_turno WHERE sucursal_id=%s AND dudoso=0", (hoy, sid))
        x = cur.fetchone()
        r["turno_ultimo"], r["turno_hoy"] = x["t"], int(x["hoy"] or 0)
        cur.execute("SELECT MAX(registrado_at) t FROM loc_aceite WHERE sucursal_id=%s AND tipo='Cambio' AND dudoso=0", (sid,))
        t = cur.fetchone()["t"]
        r["aceite_dias"] = (hoy - t.date()).days if t else None
        cur.execute("""SELECT COUNT(*) n, SUM(resultado='Rechazado') rech FROM loc_recepcion
                       WHERE sucursal_id=%s AND fecha >= %s AND dudoso=0""", (sid, hoy - timedelta(days=6)))
        x = cur.fetchone()
        r["recep7"], r["recep7_rech"] = int(x["n"] or 0), int(x["rech"] or 0)
        filas.append(r)
    return filas


def fotos_pendientes(cur) -> dict:
    cur.execute("SELECT drive_estado, COUNT(*) n FROM loc_foto GROUP BY drive_estado")
    return {r["drive_estado"]: int(r["n"]) for r in cur.fetchall() or []}


# --------------------------------------------------------------------------- personas


def _clave(sid: int, nombre: str) -> Tuple[int, str]:
    return int(sid), nombre.strip().lower()


def personas(cur, sucursal_id: Optional[int] = None) -> List[dict]:
    """Una fila por (sucursal, nombre) con sus roles, estado y uso en el historial."""
    filtro, args = ("WHERE sucursal_id = %s", (sucursal_id,)) if sucursal_id else ("", ())
    res: Dict[Tuple[int, str], dict] = {}
    for tabla, rol in (("loc_trabajador", "personal"), ("loc_responsable", "responsable")):
        cur.execute(f"SELECT id, sucursal_id, nombre, activo FROM {tabla} {filtro}", args)
        for r in cur.fetchall() or []:
            p = res.setdefault(_clave(r["sucursal_id"], r["nombre"]), {
                "sucursal_id": r["sucursal_id"], "nombre": r["nombre"], "personal": False, "responsable": False,
                "activo": False, "evaluaciones": 0, "firmas": 0, "ultima": None})
            p[rol] = True
            p[f"{rol}_id"] = r["id"]
            p["activo"] = p["activo"] or bool(r["activo"])
    desde = date.today() - timedelta(days=DIAS_HISTORIAL)
    cur.execute(f"""SELECT sucursal_id, nombre, COUNT(*) n, MAX(fecha) u FROM loc_personal
                    WHERE fecha >= %s AND dudoso = 0 {('AND sucursal_id = %s' if sucursal_id else '')}
                    GROUP BY sucursal_id, nombre""", (desde,) + args)
    for r in cur.fetchall() or []:
        p = res.get(_clave(r["sucursal_id"], r["nombre"]))
        if p:
            p["evaluaciones"] += int(r["n"])
            p["ultima"] = max(filter(None, (p["ultima"], r["u"])))
    for t in TABLAS_RESPONSABLE:
        cur.execute(f"""SELECT sucursal_id, responsable nombre, COUNT(*) n, MAX(fecha) u FROM {t}
                        WHERE fecha >= %s AND responsable IS NOT NULL AND responsable <> '' {('AND sucursal_id = %s' if sucursal_id else '')}
                        GROUP BY sucursal_id, responsable""", (desde,) + args)
        for r in cur.fetchall() or []:
            p = res.get(_clave(r["sucursal_id"], r["nombre"]))
            if p:
                p["firmas"] += int(r["n"])
                p["ultima"] = max(filter(None, (p["ultima"], r["u"])))
    return sorted(res.values(), key=lambda p: (not p["activo"], p["sucursal_id"], p["nombre"].lower()))


def sin_ficha(cur, sucursal_id: Optional[int] = None) -> List[dict]:
    """Nombres usados en los últimos 90 días (evaluados o firmando) que no están en ninguna lista."""
    conocidos = {_clave(p["sucursal_id"], p["nombre"]) for p in personas(cur, sucursal_id)}
    desde = date.today() - timedelta(days=DIAS_HISTORIAL)
    extra, args = ("AND sucursal_id = %s", (sucursal_id,)) if sucursal_id else ("", ())
    usos: Dict[Tuple[int, str], dict] = {}
    consultas = [("SELECT sucursal_id, nombre, COUNT(*) n, MAX(fecha) u FROM loc_personal WHERE fecha >= %s "
                  f"AND dudoso = 0 {extra} GROUP BY sucursal_id, nombre")]
    consultas += [f"SELECT sucursal_id, responsable nombre, COUNT(*) n, MAX(fecha) u FROM {t} WHERE fecha >= %s "
                  f"AND responsable IS NOT NULL AND responsable <> '' {extra} GROUP BY sucursal_id, responsable"
                  for t in TABLAS_RESPONSABLE]
    for sql in consultas:
        cur.execute(sql, (desde,) + args)
        for r in cur.fetchall() or []:
            k = _clave(r["sucursal_id"], r["nombre"])
            if k in conocidos:
                continue
            u = usos.setdefault(k, {"sucursal_id": r["sucursal_id"], "nombre": r["nombre"].strip(), "usos": 0, "ultima": None})
            u["usos"] += int(r["n"])
            u["ultima"] = max(filter(None, (u["ultima"], r["u"])))
    return sorted(usos.values(), key=lambda u: (u["sucursal_id"], -u["usos"]))


def _renombrar_historial(cur, sid: int, viejo: str, nuevo: str) -> int:
    n = 0
    cur.execute("UPDATE loc_personal SET nombre = %s WHERE sucursal_id = %s AND nombre = %s", (nuevo, sid, viejo))
    n += cur.rowcount
    for t in TABLAS_RESPONSABLE:
        cur.execute(f"UPDATE {t} SET responsable = %s WHERE sucursal_id = %s AND responsable = %s", (nuevo, sid, viejo))
        n += cur.rowcount
    return n


def _rol(cur, tabla: str, sid_orig: int, nombre_orig: str, sid: int, nombre: str, quiere: bool, activo: bool) -> None:
    cur.execute(f"SELECT id FROM {tabla} WHERE sucursal_id = %s AND nombre = %s", (sid_orig, nombre_orig))
    actual = cur.fetchone()
    cur.execute(f"SELECT id FROM {tabla} WHERE sucursal_id = %s AND nombre = %s", (sid, nombre))
    destino = cur.fetchone()
    if not quiere:
        if actual:
            cur.execute(f"DELETE FROM {tabla} WHERE id = %s", (actual["id"],))
        return
    if actual and destino and actual["id"] != destino["id"]:
        cur.execute(f"DELETE FROM {tabla} WHERE id = %s", (actual["id"],))
        actual = None
    if actual:
        cur.execute(f"UPDATE {tabla} SET sucursal_id = %s, nombre = %s, activo = %s WHERE id = %s",
                    (sid, nombre, 1 if activo else 0, actual["id"]))
    elif destino:
        cur.execute(f"UPDATE {tabla} SET activo = %s WHERE id = %s", (1 if activo else 0, destino["id"]))
    else:
        extra = ", creado_at" if tabla == "loc_trabajador" else ""
        cur.execute(f"INSERT INTO {tabla} (sucursal_id, nombre, activo{extra}) VALUES (%s, %s, %s{', %s' if extra else ''})",
                    (sid, nombre, 1 if activo else 0) + ((datetime.now(),) if extra else ()))


def guardar_persona(conn, sid_orig: Optional[int], nombre_orig: str, sid: int, nombre: str, personal: bool,
                    responsable: bool, activo: bool, corregir_historial: bool) -> Tuple[Optional[str], int]:
    """Crea o edita una persona. Devuelve (error, registros del historial corregidos)."""
    nombre = PE.limpiar_nombre(nombre)
    if len(nombre) < 2:
        return "Escribe el nombre.", 0
    if not (personal or responsable):
        return "Marca si es personal, responsable o ambos (o usa Eliminar).", 0
    sid_orig = sid_orig or sid
    nombre_orig = PE.limpiar_nombre(nombre_orig) or nombre
    corregidos = 0
    with conn.cursor() as cur:
        _rol(cur, "loc_trabajador", sid_orig, nombre_orig, sid, nombre, personal, activo)
        _rol(cur, "loc_responsable", sid_orig, nombre_orig, sid, nombre, responsable, activo)
        if corregir_historial and nombre_orig != nombre and sid_orig == sid:
            corregidos = _renombrar_historial(cur, sid, nombre_orig, nombre)
    conn.commit()
    return None, corregidos


def eliminar_persona(conn, sid: int, nombre: str) -> int:
    """Borra a la persona de las listas. El historial (evaluaciones y firmas) se conserva."""
    n = 0
    with conn.cursor() as cur:
        for t in ("loc_trabajador", "loc_responsable"):
            cur.execute(f"DELETE FROM {t} WHERE sucursal_id = %s AND nombre = %s", (sid, nombre))
            n += cur.rowcount
    conn.commit()
    return n


def unificar(conn, sid: int, viejo: str, nuevo: str) -> int:
    """Corrige un nombre del historial (sin ficha) al de una persona de la lista."""
    with conn.cursor() as cur:
        n = _renombrar_historial(cur, sid, viejo, PE.limpiar_nombre(nuevo))
    conn.commit()
    return n


# --------------------------------------------------------------------------- equipos


def equipos(cur, sucursal_id: Optional[int] = None) -> List[dict]:
    filtro, args = ("WHERE p.sucursal_id = %s", (sucursal_id,)) if sucursal_id else ("", ())
    cur.execute(
        f"""SELECT p.*, s.nombre_sucursal,
                   (SELECT COUNT(*) FROM loc_temp_lectura l WHERE l.punto_id = p.id) AS lecturas,
                   (SELECT MAX(fecha) FROM loc_temp_lectura l WHERE l.punto_id = p.id) AS ultima
            FROM loc_punto p JOIN Sucursales s ON s.sucursal_id = p.sucursal_id {filtro}
            ORDER BY s.nombre_sucursal, p.clase, p.activo DESC, p.orden, p.nombre""", args)
    return list(cur.fetchall() or [])


def guardar_equipo(conn, pid: Optional[int], form: dict) -> Optional[str]:
    nombre = " ".join((form.get("nombre") or "").split())[:120]
    rmin, rmax = L.parse_temp(form.get("rango_min")), L.parse_temp(form.get("rango_max"))
    tipo = form.get("tipo") if form.get("tipo") in L.RANGOS_TIPO else None
    sid = int(form.get("sucursal_id") or 0)
    if not nombre:
        return "Escribe el nombre del equipo."
    if rmin is None or rmax is None or rmin >= rmax:
        return f"{nombre}: el rango no es válido (mínimo menor que máximo)."
    with conn.cursor() as cur:
        if pid:
            cur.execute("UPDATE loc_punto SET nombre=%s, tipo=COALESCE(%s, tipo), rango_min=%s, rango_max=%s, activo=%s WHERE id=%s",
                        (nombre, tipo, rmin, rmax, 1 if form.get("activo") else 0, pid))
        else:
            clase = "producto" if tipo == "Producto" else "equipo"
            cur.execute("SELECT COALESCE(MAX(orden), 0) + 1 AS o FROM loc_punto WHERE sucursal_id=%s", (sid,))
            orden = cur.fetchone()["o"]
            cur.execute("""INSERT INTO loc_punto (codigo, nombre, clase, tipo, sucursal_id, rango_min, rango_max, activo, orden)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s)""",
                        (f"S{sid}-{datetime.now():%y%m%d%H%M%S}", nombre, clase, tipo or "Refrigeración", sid, rmin, rmax, orden))
    conn.commit()
    return None


def eliminar_equipo(conn, pid: int) -> str:
    """Sin lecturas se borra; con lecturas solo se desactiva (los informes SEREMI las necesitan)."""
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) n FROM loc_temp_lectura WHERE punto_id = %s", (pid,))
        if int(cur.fetchone()["n"]):
            cur.execute("UPDATE loc_punto SET activo = 0 WHERE id = %s", (pid,))
            res = "desactivado"
        else:
            cur.execute("DELETE FROM loc_punto WHERE id = %s", (pid,))
            res = "eliminado"
    conn.commit()
    return res
