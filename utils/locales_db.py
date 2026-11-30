"""
Huente Locales — datos de los controles de los locales (reemplaza la app AppSheet "Huentelauquen_Locales").

Tablas (se crean solas; ver docs/QUERY_CAMBIOS_PRODUCCION.sql):
- loc_punto          catálogo de puntos de control por sucursal: equipos (refrigeración, bebidas,
                     congelado) y productos (empanadas, quesos), cada uno con su rango.
- loc_responsable    personas que registran, por sucursal (lista a mano).
- loc_temp_lectura   lecturas de temperatura. Desde la web: una por punto, día y turno (se puede
                     corregir dentro del mismo turno). Desde AppSheet / historial: tal cual venían.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

TURNOS = (
    ("apertura", "Apertura", 0, 14),
    ("tarde", "Tarde", 14, 19),
    ("cierre", "Cierre", 19, 24),
)
TURNO_IDS = tuple(t[0] for t in TURNOS)

# Rangos aprobados (30/11/2026, ajustados el mismo día a 0–8 °C para refrigeración y productos).
# Editables por punto en Configuración. Equipos refrigerados que operan bajo cero (COS002, EGA001,
# EM007, VM002, EM004) quedaron en 0–5 °C a la espera de su rango propio.
RANGOS_TIPO = {
    "Refrigeración": (0.0, 8.0),
    "Bebidas": (0.0, 8.0),
    "Congelado": (-25.0, -15.0),
    "Producto": (0.0, 8.0),
}
ACCIONES_CORRECTIVAS = (
    "Se ajustó el termostato",
    "Se cerró bien la puerta / se ordenó la carga",
    "Producto trasladado a otro equipo",
    "Equipo recién abastecido, se vuelve a medir",
    "Se avisó a mantención",
)
TEMP_MIN_VALIDA = -40.0
TEMP_MAX_VALIDA = 60.0

# Catálogo inicial = hoja "Equipos" de AppSheet (código, nombre, sucursal en AppSheet, activo),
# con el tipo asignado según el nombre y las temperaturas históricas.
_SEMILLA_EQUIPOS = (
    ("COS001", "Vitrina Delantera", "Costanera", True),
    ("COS002", "Cooler Cocina", "Costanera", True),
    ("COS003", "Cooler Fábrica", "Costanera", True),
    ("COS004", "Cámara Empanadas", "Costanera", True),
    ("COS005", "Visicooler Helados", "Costanera", True),
    ("EM001", "Vitrina 1", "Esc. Militar", False),
    ("EM002", "Vitrina 2", "Esc. Militar", False),
    ("EM003", "Visicooler Bebidas", "Esc. Militar", False),
    ("EM004", "Visicooler Empanadas", "Esc. Militar", False),
    ("EM005", "Cooler Empanadas", "Esc. Militar", False),
    ("EM006", "Visicooler Doble", "Esc. Militar", True),
    ("EM007", "Cooler Dual Helado", "Esc. Militar", True),
    ("EM008", "Barquillera", "Esc. Militar", True),
    ("EM009", "Mesón Refrigerado", "Esc. Militar", True),
    ("MUT001", "Vitrina Delantera", "MUT", True),
    ("MUT002", "Cooler Empanadas", "MUT", True),
    ("MUT003", "Visicooler Bebidas", "MUT", True),
    ("MUT004", "Cooler Vertical", "MUT", True),
    ("MUT005", "Visicooler Helados", "MUT", True),
    ("EGA001", "Cooler Empanadas", "Plaza Egaña", True),
    ("EGA002", "Vitrina Delantera", "Plaza Egaña", True),
    ("EGA003", "Cooler Bebidas", "Plaza Egaña", True),
    ("EGA004", "Cooler Bodega", "Plaza Egaña", True),
    ("EGA005", "Visicooler Helados", "Plaza Egaña", True),
    ("VM001", "Cooler Empanadas", "Viña", True),
    ("VM002", "Cooler Conservas", "Viña", True),
    ("VM003", "Vitrina Delantera", "Viña", True),
    ("VM004", "Visicooler Bebidas", "Viña", True),
)
_CONGELADOS = {"COS003", "COS005", "EGA005", "MUT005", "EM008"}
_PRODUCTOS = (("EMP", "Empanadas"), ("QUE", "Quesos"))
_PREFIJO_SUCURSAL = {"Costanera": "COS", "Esc. Militar": "EM", "MUT": "MUT", "Plaza Egaña": "EGA",
                     "Viña del Mar": "VM"}

# Nombres de sucursal de AppSheet → nombre en la tabla Sucursales.
ALIAS_SUCURSAL = {"viña": "Viña del Mar", "vina": "Viña del Mar", "vina del mar": "Viña del Mar",
                  "escuela militar": "Esc. Militar", "esc militar": "Esc. Militar",
                  "plaza egana": "Plaza Egaña"}

DDL = (
    """
    CREATE TABLE IF NOT EXISTS loc_punto (
        id INT AUTO_INCREMENT PRIMARY KEY,
        codigo VARCHAR(20) NOT NULL,
        nombre VARCHAR(120) NOT NULL,
        clase VARCHAR(10) NOT NULL,
        tipo VARCHAR(30) NOT NULL,
        sucursal_id INT NOT NULL,
        rango_min DECIMAL(5,1) NOT NULL,
        rango_max DECIMAL(5,1) NOT NULL,
        activo TINYINT NOT NULL DEFAULT 1,
        orden INT NOT NULL DEFAULT 0,
        UNIQUE KEY uq_lp_codigo (codigo),
        KEY idx_lp_sucursal (sucursal_id, activo)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS loc_responsable (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sucursal_id INT NOT NULL,
        nombre VARCHAR(120) NOT NULL,
        activo TINYINT NOT NULL DEFAULT 1,
        UNIQUE KEY uq_lr (sucursal_id, nombre)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS loc_temp_lectura (
        id INT AUTO_INCREMENT PRIMARY KEY,
        punto_id INT NOT NULL,
        sucursal_id INT NOT NULL,
        fecha DATE NOT NULL,
        turno VARCHAR(10) NOT NULL,
        registrado_at DATETIME NOT NULL,
        temperatura DECIMAL(6,2) NOT NULL,
        fuera_rango TINYINT NOT NULL DEFAULT 0,
        accion VARCHAR(255) NULL,
        obs VARCHAR(255) NULL,
        responsable VARCHAR(120) NULL,
        usuario VARCHAR(190) NULL,
        origen VARCHAR(10) NOT NULL,
        dudoso TINYINT NOT NULL DEFAULT 0,
        clave VARCHAR(80) NOT NULL,
        UNIQUE KEY uq_ltl_clave (clave),
        KEY idx_ltl_suc_fecha (sucursal_id, fecha),
        KEY idx_ltl_punto_fecha (punto_id, fecha)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)

_tablas_ok = False


# --------------------------------------------------------------------------- utilidades


def turno_de_hora(h: int) -> str:
    for tid, _, desde, hasta in TURNOS:
        if desde <= h < hasta:
            return tid
    return "cierre"


def turno_actual(ahora: Optional[datetime] = None) -> str:
    return turno_de_hora((ahora or datetime.now()).hour)


def parse_temp(txt) -> Optional[float]:
    if txt is None:
        return None
    s = (str(txt).strip().replace(",", ".").replace("°", "").replace("C", "")
         .replace("\u2212", "-").replace("\u2013", "-").replace(" ", ""))
    if not s:
        return None
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def es_dudosa(t: float) -> bool:
    return t < TEMP_MIN_VALIDA or t > TEMP_MAX_VALIDA


def fuera_de_rango(t: float, rmin, rmax) -> bool:
    return t < float(rmin) or t > float(rmax)


def _tipo_semilla(codigo: str, nombre: str) -> str:
    if codigo in _CONGELADOS:
        return "Congelado"
    if "bebida" in nombre.lower():
        return "Bebidas"
    return "Refrigeración"


def mapa_sucursales(cur) -> Dict[str, int]:
    """nombre normalizado → sucursal_id (incluye alias de AppSheet)."""
    cur.execute("SELECT sucursal_id, nombre_sucursal FROM Sucursales")
    m: Dict[str, int] = {}
    for r in cur.fetchall() or []:
        nombre = (r["nombre_sucursal"] or "").strip()
        m[nombre.lower()] = r["sucursal_id"]
    for alias, real in ALIAS_SUCURSAL.items():
        if real.lower() in m:
            m.setdefault(alias, m[real.lower()])
    return m


def id_sucursal(mapa: Dict[str, int], nombre) -> Optional[int]:
    return mapa.get(str(nombre or "").strip().lower())


# --------------------------------------------------------------------------- esquema y semilla


def asegurar_tablas(conn) -> None:
    global _tablas_ok
    if _tablas_ok:
        return
    with conn.cursor() as cur:
        for ddl in DDL:
            cur.execute(ddl)
        cur.execute("SHOW COLUMNS FROM loc_temp_lectura")
        cols = {r["Field"] for r in (cur.fetchall() or [])}
        if "editado_por" not in cols:
            cur.execute("ALTER TABLE loc_temp_lectura ADD COLUMN editado_por VARCHAR(190) NULL, "
                        "ADD COLUMN editado_at DATETIME NULL")
        cur.execute("SELECT COUNT(*) AS n FROM loc_punto")
        vacio = not (cur.fetchone() or {}).get("n")
    conn.commit()
    if vacio:
        sembrar_catalogo(conn)
    _tablas_ok = True


def sembrar_catalogo(conn) -> int:
    """Carga equipos (hoja Equipos) y productos por sucursal. Solo agrega lo que falta."""
    n = 0
    with conn.cursor() as cur:
        mapa = mapa_sucursales(cur)
        for orden, (codigo, nombre, suc, activo) in enumerate(_SEMILLA_EQUIPOS):
            sid = id_sucursal(mapa, suc)
            if not sid:
                continue
            tipo = _tipo_semilla(codigo, nombre)
            rmin, rmax = RANGOS_TIPO[tipo]
            cur.execute(
                """INSERT IGNORE INTO loc_punto
                   (codigo, nombre, clase, tipo, sucursal_id, rango_min, rango_max, activo, orden)
                   VALUES (%s, %s, 'equipo', %s, %s, %s, %s, %s, %s)""",
                (codigo, nombre, tipo, sid, rmin, rmax, 1 if activo else 0, orden),
            )
            n += cur.rowcount
        rmin, rmax = RANGOS_TIPO["Producto"]
        for suc, pref in _PREFIJO_SUCURSAL.items():
            sid = id_sucursal(mapa, suc)
            if not sid:
                continue
            for i, (cod, nombre) in enumerate(_PRODUCTOS):
                cur.execute(
                    """INSERT IGNORE INTO loc_punto
                       (codigo, nombre, clase, tipo, sucursal_id, rango_min, rango_max, activo, orden)
                       VALUES (%s, %s, 'producto', 'Producto', %s, %s, %s, 1, %s)""",
                    (f"{pref}-{cod}", nombre, sid, rmin, rmax, 900 + i),
                )
                n += cur.rowcount
    conn.commit()
    return n


# --------------------------------------------------------------------------- lecturas


def sucursales_con_puntos(cur) -> List[dict]:
    cur.execute(
        """SELECT s.sucursal_id, s.nombre_sucursal
           FROM Sucursales s
           WHERE EXISTS (SELECT 1 FROM loc_punto p WHERE p.sucursal_id = s.sucursal_id AND p.activo = 1)
           ORDER BY s.nombre_sucursal"""
    )
    return list(cur.fetchall() or [])


def nombre_sucursal(cur, sucursal_id: int) -> str:
    cur.execute("SELECT nombre_sucursal FROM Sucursales WHERE sucursal_id = %s", (sucursal_id,))
    r = cur.fetchone()
    return (r or {}).get("nombre_sucursal") or f"Sucursal {sucursal_id}"


def puntos(cur, sucursal_id: int, solo_activos: bool = True) -> List[dict]:
    cur.execute(
        f"""SELECT id, codigo, nombre, clase, tipo, rango_min, rango_max, activo, orden
            FROM loc_punto WHERE sucursal_id = %s {'AND activo = 1' if solo_activos else ''}
            ORDER BY clase = 'producto', orden, nombre""",
        (sucursal_id,),
    )
    filas = list(cur.fetchall() or [])
    for f in filas:
        f["rango_min"] = float(f["rango_min"])
        f["rango_max"] = float(f["rango_max"])
    return filas


def responsables(cur, sucursal_id: int, solo_activos: bool = True) -> List[dict]:
    cur.execute(
        f"""SELECT id, nombre, activo FROM loc_responsable WHERE sucursal_id = %s
            {'AND activo = 1' if solo_activos else ''} ORDER BY activo DESC, nombre""",
        (sucursal_id,),
    )
    return list(cur.fetchall() or [])


def lecturas_turno(cur, sucursal_id: int, fecha: date, turno: str) -> Dict[int, dict]:
    """Lecturas web ya guardadas para ese turno (para precargar el formulario)."""
    cur.execute(
        """SELECT punto_id, temperatura, accion, obs, responsable, registrado_at, usuario
           FROM loc_temp_lectura
           WHERE sucursal_id = %s AND fecha = %s AND turno = %s AND origen = 'web'""",
        (sucursal_id, fecha, turno),
    )
    return {r["punto_id"]: r for r in (cur.fetchall() or [])}


def avance_dia(cur, sucursal_id: int, fecha: date) -> Dict[str, dict]:
    """Por turno: cuántos puntos activos tienen lectura (cualquier origen) y cuántos fuera de rango."""
    cur.execute("SELECT COUNT(*) AS n FROM loc_punto WHERE sucursal_id = %s AND activo = 1", (sucursal_id,))
    total = int((cur.fetchone() or {}).get("n") or 0)
    cur.execute(
        """SELECT l.turno, COUNT(DISTINCT l.punto_id) AS hechos, SUM(l.fuera_rango) AS fuera
           FROM loc_temp_lectura l JOIN loc_punto p ON p.id = l.punto_id AND p.activo = 1
           WHERE l.sucursal_id = %s AND l.fecha = %s AND l.dudoso = 0
           GROUP BY l.turno""",
        (sucursal_id, fecha),
    )
    por = {r["turno"]: r for r in (cur.fetchall() or [])}
    res = {}
    for tid, label, _, _ in TURNOS:
        r = por.get(tid) or {}
        hechos = int(r.get("hechos") or 0)
        res[tid] = {"label": label, "hechos": hechos, "total": total,
                    "fuera": int(r.get("fuera") or 0), "completo": total > 0 and hechos >= total}
    return res


def guardar_turno(conn, sucursal_id: int, fecha: date, turno: str, valores: Dict[int, dict],
                  responsable: str, usuario: str) -> Tuple[int, List[str]]:
    """
    valores: {punto_id: {"temp": "3,2", "accion": "...", "obs": "..."}}
    Devuelve (guardadas, errores). No guarda nada si hay errores.
    """
    if turno not in TURNO_IDS:
        return 0, ["Turno no válido."]
    responsable = (responsable or "").strip()[:120]
    if not responsable:
        return 0, ["Elige el responsable."]
    with conn.cursor() as cur:
        catalogo = {p["id"]: p for p in puntos(cur, sucursal_id)}
    errores: List[str] = []
    filas = []
    for pid, v in valores.items():
        p = catalogo.get(pid)
        if not p:
            continue
        txt = (v.get("temp") or "").strip()
        if not txt:
            continue
        t = parse_temp(txt)
        if t is None:
            errores.append(f"{p['nombre']}: «{txt}» no es una temperatura.")
            continue
        if es_dudosa(t):
            errores.append(f"{p['nombre']}: {t} °C no parece real (revisa la coma o el signo).")
            continue
        fuera = fuera_de_rango(t, p["rango_min"], p["rango_max"])
        accion = (v.get("accion") or "").strip()[:255]
        filas.append((pid, t, fuera, (accion or None) if fuera else None, (v.get("obs") or "").strip()[:255] or None))
    if errores:
        return 0, errores
    if not filas:
        return 0, ["No hay temperaturas para guardar."]
    ahora = datetime.now()
    with conn.cursor() as cur:
        for pid, t, fuera, accion, obs in filas:
            cur.execute(
                """INSERT INTO loc_temp_lectura
                   (punto_id, sucursal_id, fecha, turno, registrado_at, temperatura, fuera_rango,
                    accion, obs, responsable, usuario, origen, dudoso, clave)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'web', 0, %s)
                   ON DUPLICATE KEY UPDATE registrado_at = VALUES(registrado_at),
                     temperatura = VALUES(temperatura), fuera_rango = VALUES(fuera_rango),
                     accion = VALUES(accion), obs = VALUES(obs), responsable = VALUES(responsable),
                     usuario = VALUES(usuario)""",
                (pid, sucursal_id, fecha, turno, ahora, t, 1 if fuera else 0, accion, obs,
                 responsable, usuario, f"web:{pid}:{fecha.isoformat()}:{turno}"),
            )
    conn.commit()
    return len(filas), []


def clave_importada(*partes) -> str:
    return "as:" + hashlib.sha1("|".join(str(p) for p in partes).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- corrección manual (jefatura)


def lecturas_dia(cur, sucursal_id: int, fecha: date) -> List[dict]:
    """Todas las lecturas del día (web y AppSheet), incluidas las excluidas, para corregir."""
    cur.execute(
        """SELECT l.id, l.turno, l.registrado_at, l.temperatura, l.fuera_rango, l.accion, l.obs,
                  l.responsable, l.usuario, l.origen, l.dudoso, l.editado_por, l.editado_at,
                  p.nombre, p.clase, p.rango_min, p.rango_max
           FROM loc_temp_lectura l JOIN loc_punto p ON p.id = l.punto_id
           WHERE l.sucursal_id = %s AND l.fecha = %s
           ORDER BY FIELD(l.turno, 'apertura', 'tarde', 'cierre'), p.clase = 'producto', p.orden, p.nombre,
                    l.registrado_at""",
        (sucursal_id, fecha),
    )
    filas = list(cur.fetchall() or [])
    for f in filas:
        f["temperatura"] = float(f["temperatura"])
        f["rango_txt"] = f"{float(f['rango_min']):g} a {float(f['rango_max']):g} °C"
    return filas


def corregir_lectura(conn, lectura_id: int, sucursal_id: int, temp_txt: str, accion: str,
                     responsable: str, usuario: str) -> Optional[str]:
    """Corrige temperatura/acción/responsable. Devuelve un error o None."""
    t = parse_temp(temp_txt)
    if t is None:
        return "Temperatura no válida."
    if es_dudosa(t):
        return f"{t} °C no parece real."
    with conn.cursor() as cur:
        cur.execute(
            """SELECT p.rango_min, p.rango_max FROM loc_temp_lectura l JOIN loc_punto p ON p.id = l.punto_id
               WHERE l.id = %s AND l.sucursal_id = %s""",
            (lectura_id, sucursal_id),
        )
        r = cur.fetchone()
        if not r:
            return "Registro no encontrado."
        fuera = fuera_de_rango(t, r["rango_min"], r["rango_max"])
        cur.execute(
            """UPDATE loc_temp_lectura SET temperatura = %s, fuera_rango = %s, accion = %s, responsable = %s,
                      dudoso = 0, editado_por = %s, editado_at = %s
               WHERE id = %s AND sucursal_id = %s""",
            (t, 1 if fuera else 0, (accion or "").strip()[:255] or None, (responsable or "").strip()[:120] or None,
             usuario, datetime.now(), lectura_id, sucursal_id),
        )
    conn.commit()
    return None


def excluir_lectura(conn, lectura_id: int, sucursal_id: int, excluir: bool, usuario: str) -> None:
    """Excluye (o restaura) un registro de informes y avance. No se borra: queda la traza."""
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE loc_temp_lectura SET dudoso = %s, editado_por = %s, editado_at = %s
               WHERE id = %s AND sucursal_id = %s""",
            (1 if excluir else 0, usuario, datetime.now(), lectura_id, sucursal_id),
        )
    conn.commit()
