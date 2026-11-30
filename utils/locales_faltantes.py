"""
Huente Locales — temperaturas faltantes y carga masiva.

Un "espacio" es punto activo × día × turno. Está cubierto si existe al menos una lectura válida
(no excluida) de cualquier origen (web, AppSheet o carga). El reporte lista los espacios vacíos de
los últimos 30/60/90 días (hasta ayer) y se descarga como Excel. Ese mismo Excel, con la columna
Temperatura completada, se sube de vuelta: se valida completo en memoria y, si no hay errores, se
graba en `loc_temp_lectura` con origen 'carga'. El archivo no se guarda en ninguna parte.
"""

from __future__ import annotations

import io
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional, Tuple

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from utils import locales_db as L

PERIODOS = (30, 60, 90)
HORA_TURNO = {"apertura": time(12, 0), "tarde": time(16, 30), "cierre": time(20, 30)}
TURNO_LABEL = {t[0]: t[1] for t in L.TURNOS}
TURNO_ID = {t[1].lower(): t[0] for t in L.TURNOS}
COLUMNAS = ("Sucursal", "Código", "Equipo / producto", "Tipo", "Rango °C", "Fecha", "Turno",
            "Temperatura °C", "Hora (opcional)", "Acción correctiva", "Responsable")
MAX_FILAS_CARGA = 20000


def rango_fechas(dias: int, hoy: Optional[date] = None) -> Tuple[date, date]:
    hoy = hoy or date.today()
    return hoy - timedelta(days=dias), hoy - timedelta(days=1)


def faltantes(cur, sucursal_ids: List[int], desde: date, hasta: date, clase: str = "") -> Tuple[List[dict], Dict[int, dict]]:
    """(filas faltantes, resumen por sucursal)."""
    if not sucursal_ids:
        return [], {}
    marcas = ",".join(["%s"] * len(sucursal_ids))
    filtro_clase = "AND p.clase = %s" if clase in ("equipo", "producto") else ""
    params: list = list(sucursal_ids) + ([clase] if filtro_clase else [])
    cur.execute(
        f"""SELECT p.id, p.codigo, p.nombre, p.tipo, p.clase, p.rango_min, p.rango_max, p.sucursal_id,
                   s.nombre_sucursal
            FROM loc_punto p JOIN Sucursales s ON s.sucursal_id = p.sucursal_id
            WHERE p.activo = 1 AND p.sucursal_id IN ({marcas}) {filtro_clase}
            ORDER BY s.nombre_sucursal, p.clase = 'producto', p.orden, p.nombre""",
        params,
    )
    puntos = list(cur.fetchall() or [])
    if not puntos:
        return [], {}
    ids = [p["id"] for p in puntos]
    cur.execute(
        f"""SELECT DISTINCT punto_id, fecha, turno FROM loc_temp_lectura
            WHERE dudoso = 0 AND fecha BETWEEN %s AND %s AND punto_id IN ({",".join(["%s"] * len(ids))})""",
        [desde, hasta] + ids,
    )
    hechos = {(r["punto_id"], r["fecha"], r["turno"]) for r in (cur.fetchall() or [])}

    dias = [desde + timedelta(days=i) for i in range((hasta - desde).days + 1)]
    filas: List[dict] = []
    resumen: Dict[int, dict] = {}
    for p in puntos:
        r = resumen.setdefault(p["sucursal_id"], {"sucursal": p["nombre_sucursal"], "puntos": 0, "esperados": 0,
                                                  "faltan": 0, "por_turno": defaultdict(int), "por_punto": {}})
        r["puntos"] += 1
        faltan_p = 0
        for d in dias:
            for tid, _, _, _ in L.TURNOS:
                r["esperados"] += 1
                if (p["id"], d, tid) in hechos:
                    continue
                faltan_p += 1
                r["faltan"] += 1
                r["por_turno"][tid] += 1
                filas.append({
                    "sucursal": p["nombre_sucursal"], "codigo": p["codigo"], "nombre": p["nombre"],
                    "tipo": p["tipo"], "rango": f"{float(p['rango_min']):g} a {float(p['rango_max']):g}",
                    "fecha": d, "turno": tid,
                })
        r["por_punto"][p["nombre"]] = faltan_p
    for r in resumen.values():
        r["cumplimiento"] = round(100 * (r["esperados"] - r["faltan"]) / r["esperados"], 1) if r["esperados"] else 100.0
        r["por_turno"] = {TURNO_LABEL[t]: r["por_turno"].get(t, 0) for t in L.TURNO_IDS}
        r["peores"] = sorted(((n, k) for k, n in r["por_punto"].items() if n), reverse=True)[:3]
    return filas, resumen


# --------------------------------------------------------------------------- Excel


def excel_faltantes(filas: List[dict], titulo: str) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Faltantes"
    ws.append(COLUMNAS)
    for f in filas:
        ws.append([f["sucursal"], f["codigo"], f["nombre"], f["tipo"], f["rango"], f["fecha"],
                   TURNO_LABEL[f["turno"]], None, None, None, None])
    negrita = Font(bold=True, color="FFFFFF")
    for c in ws[1]:
        c.font = negrita
        c.fill = PatternFill("solid", fgColor="1F2328")
        c.alignment = Alignment(vertical="center", wrap_text=True)
    amarillo = PatternFill("solid", fgColor="FFF4C2")
    for fila in ws.iter_rows(min_row=2, min_col=8, max_col=11):
        for c in fila:
            c.fill = amarillo
    for fila in ws.iter_rows(min_row=2, min_col=6, max_col=6):
        for c in fila:
            c.number_format = "DD-MM-YYYY"
    anchos = (14, 10, 24, 14, 11, 12, 10, 15, 14, 34, 22)
    for i, w in enumerate(anchos, start=1):
        ws.column_dimensions[chr(64 + i)].width = w
    ws.freeze_panes = "A2"
    if filas:
        ws.auto_filter.ref = f"A1:K{len(filas) + 1}"
        dv = DataValidation(type="list", formula1='"Apertura,Tarde,Cierre"', allow_blank=False)
        ws.add_data_validation(dv)
        dv.add(f"G2:G{len(filas) + 1}")

    inst = wb.create_sheet("Instrucciones")
    for linea in (
        titulo,
        "",
        "1. Completa la columna «Temperatura °C» (amarilla) solo en las filas que quieras cargar.",
        "   Usa coma o punto decimal y el signo menos para negativos (ej.: -18,5).",
        "2. Opcional: Hora (HH:MM), Acción correctiva (si está fuera de rango) y Responsable.",
        "3. No cambies Código, Fecha ni Turno: identifican el espacio que se completa.",
        "   Puedes borrar las filas que no vas a completar.",
        "4. Sube el archivo en Huente Locales → Temperaturas faltantes → Cargar Excel.",
        "",
        "La carga es todo o nada: si una fila tiene un error, no se guarda ninguna y se indica la fila.",
        "Las filas cuyo espacio ya tiene una temperatura registrada se omiten (no se sobrescriben).",
        "El archivo no se guarda en el servidor: solo se lee para alimentar la base.",
    ):
        inst.append([linea])
    inst["A1"].font = Font(bold=True, size=13)
    inst.column_dimensions["A"].width = 100

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _fecha_celda(v) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _hora_celda(v) -> Optional[time]:
    if v is None or v == "":
        return None
    if isinstance(v, time):
        return v
    if isinstance(v, datetime):
        return v.time()
    if isinstance(v, (int, float)) and 0 <= v < 1:  # fracción de día de Excel
        minutos = round(v * 24 * 60)
        return time(minutos // 60 % 24, minutos % 60)
    s = str(v).strip().lower().replace("hrs", "").replace("h", "").strip()
    for fmt in ("%H:%M", "%H.%M", "%H:%M:%S", "%H"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            continue
    return None


def leer_carga(cur, archivo, hoy: Optional[date] = None) -> Tuple[List[dict], List[str], int]:
    """
    Lee y valida el Excel en memoria. Devuelve (filas listas, errores, filas sin temperatura).
    Cada fila lista trae punto, sucursal, fecha, turno, registrado_at, temperatura, acción, responsable.
    """
    hoy = hoy or date.today()
    try:
        wb = load_workbook(io.BytesIO(archivo.read()), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001
        return [], ["El archivo no es un Excel válido (.xlsx)."], 0
    ws = wb["Faltantes"] if "Faltantes" in wb.sheetnames else wb.worksheets[0]
    filas_iter = ws.iter_rows(values_only=True)
    try:
        encabezado = [str(c or "").strip().lower() for c in next(filas_iter)]
    except StopIteration:
        return [], ["El Excel está vacío."], 0

    def col(nombre):
        n = nombre.lower()
        return encabezado.index(n) if n in encabezado else None

    idx = {k: col(k) for k in ("Código", "Fecha", "Turno", "Temperatura °C", "Hora (opcional)",
                                "Acción correctiva", "Responsable")}
    faltan_cols = [k for k in ("Código", "Fecha", "Turno", "Temperatura °C") if idx[k] is None]
    if faltan_cols:
        return [], ["Faltan columnas: " + ", ".join(faltan_cols) + ". Usa el Excel descargado del reporte."], 0

    cur.execute("SELECT id, codigo, nombre, sucursal_id, rango_min, rango_max FROM loc_punto")
    puntos = {p["codigo"].strip().upper(): p for p in (cur.fetchall() or [])}

    listas: List[dict] = []
    errores: List[str] = []
    vacias = 0
    vistos = set()
    limite = hoy - timedelta(days=366)
    for n, fila in enumerate(filas_iter, start=2):
        if n - 1 > MAX_FILAS_CARGA:
            errores.append(f"El archivo supera {MAX_FILAS_CARGA} filas.")
            break
        get = lambda k: fila[idx[k]] if idx[k] is not None and idx[k] < len(fila) else None  # noqa: E731
        temp_raw = get("Temperatura °C")
        if temp_raw is None or str(temp_raw).strip() == "":
            vacias += 1
            continue
        cod = str(get("Código") or "").strip().upper()
        p = puntos.get(cod)
        f = _fecha_celda(get("Fecha"))
        turno = TURNO_ID.get(str(get("Turno") or "").strip().lower())
        t = L.parse_temp(temp_raw)
        h_raw = get("Hora (opcional)")
        h = _hora_celda(h_raw)
        problemas = []
        if not p:
            problemas.append(f"código «{cod or 'vacío'}» no existe")
        if not f:
            problemas.append("fecha no válida (usa dd-mm-aaaa)")
        elif f >= hoy:
            problemas.append("la fecha debe ser anterior a hoy")
        elif f < limite:
            problemas.append("la fecha tiene más de un año")
        if not turno:
            problemas.append("turno debe ser Apertura, Tarde o Cierre")
        if t is None:
            problemas.append(f"temperatura «{temp_raw}» no es un número")
        elif L.es_dudosa(t):
            problemas.append(f"{t} °C no parece real")
        if h_raw not in (None, "") and h is None:
            problemas.append(f"hora «{h_raw}» no válida (usa HH:MM)")
        if problemas:
            errores.append(f"Fila {n}: " + "; ".join(problemas) + ".")
            continue
        clave = (p["id"], f, turno)
        if clave in vistos:
            errores.append(f"Fila {n}: {p['nombre']} {f:%d-%m-%Y} {TURNO_LABEL[turno]} está repetida en el archivo.")
            continue
        vistos.add(clave)
        listas.append({
            "fila": n, "punto_id": p["id"], "nombre": p["nombre"], "sucursal_id": p["sucursal_id"],
            "fecha": f, "turno": turno, "temperatura": t,
            "registrado_at": datetime.combine(f, h or HORA_TURNO[turno]),
            "fuera": L.fuera_de_rango(t, p["rango_min"], p["rango_max"]),
            "accion": (str(get("Acción correctiva") or "").strip()[:255] or None),
            "responsable": (str(get("Responsable") or "").strip()[:120] or None),
        })
    wb.close()
    return listas, errores, vacias


def guardar_carga(conn, filas: List[dict], usuario: str) -> Dict[str, int]:
    """Graba las filas validadas. Omite los espacios que ya tienen temperatura (no sobrescribe)."""
    res = {"guardadas": 0, "omitidas": 0, "fuera": 0}
    if not filas:
        return res
    with conn.cursor() as cur:
        ids = sorted({f["punto_id"] for f in filas})
        fechas = [f["fecha"] for f in filas]
        cur.execute(
            f"""SELECT DISTINCT punto_id, fecha, turno FROM loc_temp_lectura
                WHERE dudoso = 0 AND fecha BETWEEN %s AND %s AND punto_id IN ({",".join(["%s"] * len(ids))})""",
            [min(fechas), max(fechas)] + ids,
        )
        ocupados = {(r["punto_id"], r["fecha"], r["turno"]) for r in (cur.fetchall() or [])}
        ahora = datetime.now()
        for f in filas:
            if (f["punto_id"], f["fecha"], f["turno"]) in ocupados:
                res["omitidas"] += 1
                continue
            cur.execute(
                """INSERT IGNORE INTO loc_temp_lectura
                   (punto_id, sucursal_id, fecha, turno, registrado_at, temperatura, fuera_rango, accion,
                    responsable, usuario, origen, dudoso, clave, obs)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'carga', 0, %s, %s)""",
                (f["punto_id"], f["sucursal_id"], f["fecha"], f["turno"], f["registrado_at"], f["temperatura"],
                 1 if f["fuera"] else 0, f["accion"] if f["fuera"] else None, f["responsable"], usuario,
                 f"carga:{f['punto_id']}:{f['fecha'].isoformat()}:{f['turno']}",
                 f"Carga masiva {ahora:%d-%m-%Y %H:%M}"),
            )
            if cur.rowcount:
                res["guardadas"] += 1
                res["fuera"] += 1 if f["fuera"] else 0
            else:
                res["omitidas"] += 1
    conn.commit()
    return res
