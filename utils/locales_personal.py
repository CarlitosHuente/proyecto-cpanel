"""
Huente Locales — control de higiene del personal (manipuladores de alimentos), reemplaza la hoja
Registro_Personal de AppSheet.

- loc_trabajador: trabajadores de cada local (se agregan desde la pantalla o en Configuración).
- loc_personal:   una evaluación por trabajador y día (volver a guardar el mismo día corrige).
Criterios: 1 = cumple, 0 = no cumple, NULL = no aplica / sin dato (mascarilla en el historial).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from utils import locales_db as L

# (código, etiqueta, columna AppSheet/SEREMI, acción correctiva sugerida)
CRITERIOS = (
    ("pelo", "Pelo limpio", "PELO LIMPIO", "Corregir pelo."),
    ("afeitado", "Afeitado", "AFEITADO", "Afeitar."),
    ("unas", "Uñas cortas", "¿UÑAS CORTAS?", "Corregir uñas."),
    ("joyas", "Sin joyas", "AUSENCIA DE JOYAS", "Retirar joyas."),
    ("uniforme", "Uniforme limpio", "UNIFORME LIMPIO", "Corregir uniforme."),
    ("cofia", "Cofia bien puesta", "COFIA BIEN PUESTA", "Ajustar cofia."),
    ("mascarilla", "Mascarilla", "MASCARILLA", "Corregir mascarilla."),
)
CODIGOS = tuple(c[0] for c in CRITERIOS)

DDL = (
    """
    CREATE TABLE IF NOT EXISTS loc_trabajador (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sucursal_id INT NOT NULL,
        nombre VARCHAR(120) NOT NULL,
        activo TINYINT NOT NULL DEFAULT 1,
        creado_at DATETIME NULL,
        UNIQUE KEY uq_ltr (sucursal_id, nombre)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    f"""
    CREATE TABLE IF NOT EXISTS loc_personal (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sucursal_id INT NOT NULL,
        fecha DATE NOT NULL,
        registrado_at DATETIME NOT NULL,
        trabajador_id INT NULL,
        nombre VARCHAR(120) NOT NULL,
        {' '.join(f'{c} TINYINT NULL,' for c in CODIGOS)}
        salud TINYINT NOT NULL DEFAULT 1,
        obs VARCHAR(255) NULL,
        responsable VARCHAR(120) NULL,
        usuario VARCHAR(190) NULL,
        origen VARCHAR(10) NOT NULL,
        dudoso TINYINT NOT NULL DEFAULT 0,
        editado_por VARCHAR(190) NULL,
        editado_at DATETIME NULL,
        clave VARCHAR(80) NOT NULL,
        UNIQUE KEY uq_lpe_clave (clave),
        KEY idx_lpe_suc_fecha (sucursal_id, fecha)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS loc_personal_visita (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sucursal_id INT NOT NULL,
        fecha DATE NOT NULL,
        trabajador_id INT NOT NULL,
        creado_por VARCHAR(190) NULL,
        creado_at DATETIME NOT NULL,
        UNIQUE KEY uq_lpv (sucursal_id, fecha, trabajador_id),
        KEY idx_lpv_trab (trabajador_id, fecha)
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


def limpiar_nombre(nombre: str) -> str:
    return " ".join((nombre or "").split())[:120]


def trabajadores(cur, sucursal_id: int, solo_activos: bool = True) -> List[dict]:
    cur.execute(
        "SELECT id, nombre, activo FROM loc_trabajador WHERE sucursal_id = %s"
        + (" AND activo = 1" if solo_activos else "") + " ORDER BY activo DESC, nombre",
        (sucursal_id,),
    )
    return list(cur.fetchall() or [])


def agregar_trabajador(conn, sucursal_id: int, nombre: str) -> Optional[int]:
    nombre = limpiar_nombre(nombre)
    if len(nombre) < 2:
        return None
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO loc_trabajador (sucursal_id, nombre, activo, creado_at) VALUES (%s, %s, 1, %s)
               ON DUPLICATE KEY UPDATE activo = 1""",
            (sucursal_id, nombre, datetime.now()),
        )
        cur.execute("SELECT id FROM loc_trabajador WHERE sucursal_id = %s AND nombre = %s", (sucursal_id, nombre))
        tid = (cur.fetchone() or {}).get("id")
    conn.commit()
    return tid


def cambiar_estado_trabajador(conn, sucursal_id: int, trabajador_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE loc_trabajador SET activo = 1 - activo WHERE id = %s AND sucursal_id = %s",
                    (trabajador_id, sucursal_id))
    conn.commit()


def sembrar_trabajadores(conn, dias: int = 60, minimo: int = 3) -> int:
    """Primera vez: arma la lista de cada local con quienes aparecen en el historial reciente."""
    desde = date.today() - timedelta(days=dias)
    with conn.cursor() as cur:
        cur.execute(
            """INSERT IGNORE INTO loc_trabajador (sucursal_id, nombre, activo, creado_at)
               SELECT sucursal_id, nombre, 1, NOW() FROM loc_personal
               WHERE fecha >= %s AND dudoso = 0 GROUP BY sucursal_id, nombre HAVING COUNT(*) >= %s""",
            (desde, minimo),
        )
        n = cur.rowcount
        # "Joel" y "Joel Rojas" son la misma persona: queda solo el nombre más completo.
        cur.execute("SELECT id, sucursal_id, nombre FROM loc_trabajador")
        todos = list(cur.fetchall() or [])
        cortos = [t["id"] for t in todos if any(o["sucursal_id"] == t["sucursal_id"] and
                  o["nombre"].lower().startswith(t["nombre"].lower() + " ") for o in todos)]
        if cortos:
            cur.execute(f"DELETE FROM loc_trabajador WHERE id IN ({','.join(['%s'] * len(cortos))})", cortos)
            n -= len(cortos)
    conn.commit()
    return n


def evaluaciones_dia(cur, sucursal_id: int, fecha: date) -> Dict[str, dict]:
    """{nombre en minúsculas: evaluación} del día (la última si hay varias)."""
    cur.execute(
        "SELECT * FROM loc_personal WHERE sucursal_id = %s AND fecha = %s AND dudoso = 0 ORDER BY registrado_at",
        (sucursal_id, fecha),
    )
    return {r["nombre"].strip().lower(): r for r in cur.fetchall() or []}


def incumplimientos(r: dict) -> List[str]:
    malos = [label for cod, label, _, _ in CRITERIOS if r.get(cod) == 0]
    if r.get("salud") == 0:
        malos.append("Salud no óptima")
    return malos


def guardar_dia(conn, sucursal_id: int, fecha: date, form: dict, responsable: str, usuario: str,
                cuando: Optional[datetime] = None) -> Tuple[int, List[str], List[str]]:
    """Guarda a los trabajadores marcados como presentes. form: ev_<id>=1, nc_<id>_<criterio>=1,
    salud_<id>=no, obs_<id>. Devuelve (n guardados, errores, avisos)."""
    errores, avisos = [], []
    responsable = limpiar_nombre(responsable)
    if not responsable:
        errores.append("Elige el responsable.")
    with conn.cursor() as cur:
        lista = {t["id"]: t for t in trabajadores(cur, sucursal_id, solo_activos=False)}
        lista.update({t["id"]: t for t in visitas(cur, sucursal_id, fecha)})
    elegidos = []
    for clave in form:
        if clave.startswith("ev_"):
            try:
                tid = int(clave[3:])
            except ValueError:
                continue
            if tid in lista:
                elegidos.append(tid)
    if not elegidos:
        errores.append("Marca al menos a un trabajador presente.")
    if errores:
        return 0, errores, avisos
    cuando = cuando or datetime.now()
    filas = []
    for tid in elegidos:
        t = lista[tid]
        valores = {c: (0 if form.get(f"nc_{tid}_{c}") else 1) for c in CODIGOS}
        salud = 0 if form.get(f"salud_{tid}") == "no" else 1
        obs = (form.get(f"obs_{tid}") or "").strip()[:255] or None
        malos = [label for cod, label, _, _ in CRITERIOS if valores[cod] == 0]
        if salud == 0:
            avisos.append(f"{t['nombre']}: salud no óptima, no debe manipular alimentos.")
        elif malos and not obs:
            avisos.append(f"{t['nombre']} no cumple: {', '.join(m.lower() for m in malos)}.")
        filas.append((sucursal_id, fecha, cuando, tid, t["nombre"], *[valores[c] for c in CODIGOS], salud, obs,
                      responsable, usuario, f"web:{sucursal_id}:{fecha.isoformat()}:{tid}"))
    cols = ", ".join(CODIGOS)
    with conn.cursor() as cur:
        cur.executemany(
            f"""INSERT INTO loc_personal (sucursal_id, fecha, registrado_at, trabajador_id, nombre, {cols}, salud, obs,
                    responsable, usuario, origen, clave)
                VALUES (%s, %s, %s, %s, %s, {', '.join(['%s'] * len(CODIGOS))}, %s, %s, %s, %s, 'web', %s)
                ON DUPLICATE KEY UPDATE registrado_at = VALUES(registrado_at), {', '.join(f'{c} = VALUES({c})' for c in CODIGOS)},
                    salud = VALUES(salud), obs = VALUES(obs), responsable = VALUES(responsable), usuario = VALUES(usuario),
                    dudoso = 0""",
            filas,
        )
    conn.commit()
    return len(filas), [], avisos


def ultimos(cur, sucursal_id: int, dias: int = 7) -> List[dict]:
    cur.execute(
        """SELECT * FROM loc_personal WHERE sucursal_id = %s AND fecha >= %s
           ORDER BY fecha DESC, registrado_at DESC, id DESC LIMIT 200""",
        (sucursal_id, date.today() - timedelta(days=dias)),
    )
    filas = list(cur.fetchall() or [])
    for r in filas:
        r["malos"] = incumplimientos(r)
    return filas


def excluir(conn, registro_id: int, excluir_: bool, usuario: str) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE loc_personal SET dudoso = %s, editado_por = %s, editado_at = %s WHERE id = %s",
                    (1 if excluir_ else 0, usuario, datetime.now(), registro_id))
    conn.commit()


def mover(conn, tabla: str, registro_id: int, sucursal_actual: int, sucursal_nueva: int) -> bool:
    """Cambia de sucursal a un trabajador o responsable. Si allá ya existe con el mismo nombre, se reactiva
    ese y este queda inactivo (no se duplica)."""
    assert tabla in ("loc_trabajador", "loc_responsable")
    with conn.cursor() as cur:
        cur.execute(f"SELECT nombre FROM {tabla} WHERE id = %s AND sucursal_id = %s", (registro_id, sucursal_actual))
        fila = cur.fetchone()
        if not fila or sucursal_nueva == sucursal_actual:
            return False
        cur.execute(f"SELECT id FROM {tabla} WHERE sucursal_id = %s AND nombre = %s", (sucursal_nueva, fila["nombre"]))
        otro = cur.fetchone()
        if otro:
            cur.execute(f"UPDATE {tabla} SET activo = 1 WHERE id = %s", (otro["id"],))
            cur.execute(f"UPDATE {tabla} SET activo = 0 WHERE id = %s", (registro_id,))
        else:
            cur.execute(f"UPDATE {tabla} SET sucursal_id = %s, activo = 1 WHERE id = %s", (sucursal_nueva, registro_id))
    conn.commit()
    return True


# --------------------------------------------------------------------------- apoyo de otra sucursal (por el día)


def visitas(cur, sucursal_id: int, fecha: date) -> List[dict]:
    """Trabajadores de otras sucursales llamados a esta sucursal ese día."""
    cur.execute(
        """SELECT t.id, t.nombre, t.activo, v.id AS visita_id, s.nombre_sucursal AS origen
           FROM loc_personal_visita v JOIN loc_trabajador t ON t.id = v.trabajador_id
           JOIN Sucursales s ON s.sucursal_id = t.sucursal_id
           WHERE v.sucursal_id = %s AND v.fecha = %s ORDER BY t.nombre""",
        (sucursal_id, fecha),
    )
    return [dict(r, visita=True) for r in cur.fetchall() or []]


def prestados(cur, sucursal_id: int, fecha: date) -> Dict[int, str]:
    """{trabajador_id: sucursal donde está ese día} para los de esta sucursal que fueron llamados."""
    cur.execute(
        """SELECT v.trabajador_id, s.nombre_sucursal FROM loc_personal_visita v
           JOIN loc_trabajador t ON t.id = v.trabajador_id AND t.sucursal_id = %s
           JOIN Sucursales s ON s.sucursal_id = v.sucursal_id WHERE v.fecha = %s""",
        (sucursal_id, fecha),
    )
    return {r["trabajador_id"]: r["nombre_sucursal"] for r in cur.fetchall() or []}


def disponibles_otras(cur, sucursal_id: int, fecha: date) -> List[dict]:
    """Trabajadores activos de las demás sucursales que se pueden llamar ese día."""
    cur.execute(
        """SELECT t.id, t.nombre, s.nombre_sucursal AS origen FROM loc_trabajador t
           JOIN Sucursales s ON s.sucursal_id = t.sucursal_id
           WHERE t.activo = 1 AND t.sucursal_id <> %s
             AND NOT EXISTS (SELECT 1 FROM loc_personal_visita v WHERE v.trabajador_id = t.id AND v.fecha = %s)
           ORDER BY s.nombre_sucursal, t.nombre""",
        (sucursal_id, fecha),
    )
    return list(cur.fetchall() or [])


def llamar(conn, sucursal_id: int, fecha: date, trabajador_id: int, usuario: str) -> Optional[str]:
    """Agrega por ese día a un trabajador de otra sucursal. Devuelve su nombre o None."""
    with conn.cursor() as cur:
        cur.execute("SELECT nombre, sucursal_id FROM loc_trabajador WHERE id = %s AND activo = 1", (trabajador_id,))
        t = cur.fetchone()
        if not t or t["sucursal_id"] == sucursal_id:
            return None
        # Si ya estaba llamado en otra sucursal ese día, se mueve aquí (está en un solo lugar).
        cur.execute("DELETE FROM loc_personal_visita WHERE trabajador_id = %s AND fecha = %s", (trabajador_id, fecha))
        cur.execute(
            """INSERT INTO loc_personal_visita (sucursal_id, fecha, trabajador_id, creado_por, creado_at)
               VALUES (%s, %s, %s, %s, %s)""",
            (sucursal_id, fecha, trabajador_id, usuario, datetime.now()),
        )
    conn.commit()
    return t["nombre"]


def soltar(conn, sucursal_id: int, fecha: date, trabajador_id: int) -> bool:
    """Quita el llamado del día (si aún no fue evaluado aquí)."""
    with conn.cursor() as cur:
        cur.execute("""SELECT 1 FROM loc_personal WHERE sucursal_id = %s AND fecha = %s AND trabajador_id = %s
                       AND dudoso = 0""", (sucursal_id, fecha, trabajador_id))
        if cur.fetchone():
            return False
        cur.execute("DELETE FROM loc_personal_visita WHERE sucursal_id = %s AND fecha = %s AND trabajador_id = %s",
                    (sucursal_id, fecha, trabajador_id))
    conn.commit()
    return True
