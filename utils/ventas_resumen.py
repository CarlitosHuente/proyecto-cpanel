"""
Resumen de ventas comerciales en MySQL (rendimiento).

Problema: el dashboard cargaba en memoria TODAS las líneas cobradas de `ventas_comercial`
(~800 mil) y les aplicaba las reglas de NETO en cada arranque de proceso (~25 s).

Solución: al subir cada archivo se guarda su resumen ya calculado:
  - ventas_comercial_resumen:     neto y cantidad por (día, sucursal, familia, producto)
  - ventas_comercial_boletas_dia: boletas distintas y su neto por (día, sucursal) y por
                                  (día, sucursal, familia) → ticket promedio exacto
  - ventas_comercial_resumen_carga: qué cargas ya tienen resumen y con qué versión de reglas

El resumen se calcula con `procesar_neto_comercial_mismo_que_dashboard` (las mismas reglas
del dashboard), carga por carga. Como las reglas son por línea y cada boleta pertenece a un
solo día y sucursal (verificado en producción), los totales son los mismos que con las líneas.

Seguridad: `sheet_cache` usa el resumen solo si TODAS las cargas lo tienen en la versión
actual (RESUMEN_VERSION). Si falta alguna, o se cambian las reglas de NETO y se sube la
versión, vuelve sola a leer las líneas (más lento, mismo resultado) hasta reconstruir
(Configuración → Ventas Comercial → Resumen de ventas).
"""

from __future__ import annotations

import pandas as pd

# Subir este número cuando cambien las reglas de NETO / presentación en
# `procesar_neto_comercial_mismo_que_dashboard`: obliga a reconstruir el resumen.
RESUMEN_VERSION = 1

T_RESUMEN = "ventas_comercial_resumen"
T_BOLETAS = "ventas_comercial_boletas_dia"
T_ESTADO = "ventas_comercial_resumen_carga"

DDL = [
    f"""
    CREATE TABLE IF NOT EXISTS {T_RESUMEN} (
        id INT AUTO_INCREMENT PRIMARY KEY,
        carga_id INT NOT NULL,
        fecha DATE NOT NULL,
        sucursal VARCHAR(120) NOT NULL,
        familia VARCHAR(255) NULL,
        descripcion VARCHAR(500) NOT NULL,
        neto DOUBLE NOT NULL,
        cantidad DOUBLE NOT NULL,
        lineas INT NOT NULL,
        KEY idx_vcr_carga (carga_id),
        KEY idx_vcr_fecha (fecha)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {T_BOLETAS} (
        id INT AUTO_INCREMENT PRIMARY KEY,
        carga_id INT NOT NULL,
        fecha DATE NOT NULL,
        sucursal VARCHAR(120) NOT NULL,
        familia VARCHAR(255) NULL,
        es_total TINYINT NOT NULL,
        boletas INT NOT NULL,
        neto DOUBLE NOT NULL,
        KEY idx_vcb_carga (carga_id),
        KEY idx_vcb_fecha (fecha)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {T_ESTADO} (
        carga_id INT NOT NULL PRIMARY KEY,
        version INT NOT NULL,
        lineas INT NOT NULL,
        filas INT NOT NULL,
        construido_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
]

COLUMNAS_VENTAS = ["FECHA", "DESCRIPCION", "FAMILIA", "CANTIDAD", "SUCURSAL", "NETO", "SEMANA", "AÑO"]
COLUMNAS_BOLETAS = ["FECHA", "SUCURSAL", "FAMILIA", "ES_TOTAL", "BOLETAS", "NETO", "SEMANA", "AÑO"]


_tablas_ok = False


def asegurar_tablas(cursor) -> None:
    """Crea las tablas si faltan. Una vez por proceso: en MySQL un CREATE hace commit implícito."""
    global _tablas_ok
    if _tablas_ok:
        return
    for sql in DDL:
        cursor.execute(sql)
    _tablas_ok = True


def _nulo(v):
    return None if v is None or (isinstance(v, float) and pd.isna(v)) or v is pd.NA else v


def borrar_resumen_carga(cursor, carga_id: int) -> None:
    for t in (T_RESUMEN, T_BOLETAS, T_ESTADO):
        cursor.execute(f"DELETE FROM {t} WHERE carga_id = %s", (carga_id,))


def construir_resumen_carga(cursor, carga_id: int) -> dict:
    """
    (Re)calcula el resumen de una carga dentro de la transacción de `cursor`
    (ve las líneas recién insertadas aunque no se haya hecho commit). No hace commit.
    """
    from utils.sheet_cache import lineas_comercial_df

    asegurar_tablas(cursor)
    borrar_resumen_carga(cursor, carga_id)
    df = lineas_comercial_df(" AND carga_id = %s", (carga_id,), cursor=cursor)

    filas_r, filas_b = [], []
    if not df.empty:
        fecha = df["FECHA"].dt.date
        base = df.assign(DIA=fecha)
        g = (
            base.groupby(["DIA", "SUCURSAL", "FAMILIA", "DESCRIPCION"], dropna=False, sort=False)
            .agg(NETO=("NETO", "sum"), CANTIDAD=("CANTIDAD", "sum"), LINEAS=("NETO", "size"))
            .reset_index()
        )
        for r in g.itertuples(index=False):
            filas_r.append((
                carga_id, r.DIA, r.SUCURSAL, _nulo(r.FAMILIA), r.DESCRIPCION,
                float(r.NETO), float(r.CANTIDAD), int(r.LINEAS),
            ))

        con_boleta = base[base["N_BOLETA"].notna()] if "N_BOLETA" in base.columns else base.iloc[0:0]
        if not con_boleta.empty:
            tot = (
                con_boleta.groupby(["DIA", "SUCURSAL"], sort=False)
                .agg(BOLETAS=("N_BOLETA", "nunique"), NETO=("NETO", "sum"))
                .reset_index()
            )
            for r in tot.itertuples(index=False):
                filas_b.append((carga_id, r.DIA, r.SUCURSAL, None, 1, int(r.BOLETAS), float(r.NETO)))
            fam = (
                con_boleta[con_boleta["FAMILIA"].notna()]
                .groupby(["DIA", "SUCURSAL", "FAMILIA"], sort=False)
                .agg(BOLETAS=("N_BOLETA", "nunique"), NETO=("NETO", "sum"))
                .reset_index()
            )
            for r in fam.itertuples(index=False):
                filas_b.append((carga_id, r.DIA, r.SUCURSAL, r.FAMILIA, 0, int(r.BOLETAS), float(r.NETO)))

    for i in range(0, len(filas_r), 1000):
        cursor.executemany(
            f"INSERT INTO {T_RESUMEN} (carga_id, fecha, sucursal, familia, descripcion, neto, cantidad, lineas)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            filas_r[i:i + 1000],
        )
    for i in range(0, len(filas_b), 1000):
        cursor.executemany(
            f"INSERT INTO {T_BOLETAS} (carga_id, fecha, sucursal, familia, es_total, boletas, neto)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s)",
            filas_b[i:i + 1000],
        )
    cursor.execute(
        f"INSERT INTO {T_ESTADO} (carga_id, version, lineas, filas) VALUES (%s,%s,%s,%s)",
        (carga_id, RESUMEN_VERSION, int(len(df)), len(filas_r)),
    )
    return {"carga_id": carga_id, "lineas": int(len(df)), "filas": len(filas_r), "boletas_filas": len(filas_b)}


def cambiar_sucursal_resumen(cursor, carga_id: int, sucursal: str) -> None:
    asegurar_tablas(cursor)
    for t in (T_RESUMEN, T_BOLETAS):
        cursor.execute(f"UPDATE {t} SET sucursal = %s WHERE carga_id = %s", (sucursal, carga_id))


def estado_resumen(cursor) -> dict:
    """Cargas sin resumen vigente (falta o versión antigua)."""
    asegurar_tablas(cursor)
    cursor.execute(
        f"""
        SELECT c.carga_id
        FROM cargas_comercial c
        LEFT JOIN {T_ESTADO} e ON e.carga_id = c.carga_id AND e.version = %s
        WHERE e.carga_id IS NULL
        ORDER BY c.carga_id
        """,
        (RESUMEN_VERSION,),
    )
    pendientes = [int(_valor(r, "carga_id")) for r in cursor.fetchall()]
    cursor.execute("SELECT COUNT(*) AS n FROM cargas_comercial")
    total = int(_valor(cursor.fetchone(), "n"))
    return {
        "version": RESUMEN_VERSION,
        "cargas": total,
        "pendientes": pendientes,
        "completo": not pendientes,
    }


def _valor(fila, clave):
    return fila[clave] if isinstance(fila, dict) else fila[0]


def _con_semana(df: pd.DataFrame) -> pd.DataFrame:
    # Misma derivación que con líneas: semana ISO + año calendario de FECHA.
    df["FECHA"] = pd.to_datetime(df["FECHA"], errors="coerce")
    df["SEMANA"] = df["FECHA"].dt.isocalendar().week
    df["AÑO"] = df["FECHA"].dt.year
    return df


def cargar_desde_resumen(conn):
    """
    (ventas_df, boletas_df) desde el resumen, o None si falta resumen en alguna carga
    (entonces sheet_cache usa las líneas, como antes).
    """
    import pymysql

    cur = conn.cursor(pymysql.cursors.Cursor)
    try:
        if not estado_resumen(cur)["completo"]:
            return None
        cur.execute(
            f"""
            SELECT r.fecha, r.descripcion, r.familia, r.cantidad, r.sucursal, r.neto
            FROM {T_RESUMEN} r
            JOIN cargas_comercial c ON c.carga_id = r.carga_id
            """
        )
        ventas = pd.DataFrame.from_records(
            cur.fetchall(), columns=["FECHA", "DESCRIPCION", "FAMILIA", "CANTIDAD", "SUCURSAL", "NETO"]
        )
        cur.execute(
            f"""
            SELECT b.fecha, b.sucursal, b.familia, b.es_total, b.boletas, b.neto
            FROM {T_BOLETAS} b
            JOIN cargas_comercial c ON c.carga_id = b.carga_id
            """
        )
        boletas = pd.DataFrame.from_records(
            cur.fetchall(), columns=["FECHA", "SUCURSAL", "FAMILIA", "ES_TOTAL", "BOLETAS", "NETO"]
        )
    finally:
        cur.close()

    for c in ("CANTIDAD", "NETO"):
        ventas[c] = pd.to_numeric(ventas[c], errors="coerce").astype(float)
    boletas["NETO"] = pd.to_numeric(boletas["NETO"], errors="coerce").astype(float)
    boletas["BOLETAS"] = pd.to_numeric(boletas["BOLETAS"], errors="coerce").fillna(0).astype(int)
    boletas["ES_TOTAL"] = pd.to_numeric(boletas["ES_TOTAL"], errors="coerce").fillna(0).astype(int)
    return _con_semana(ventas)[COLUMNAS_VENTAS], _con_semana(boletas)[COLUMNAS_BOLETAS]


# ---------------------------------------------------------------------------
# Ticket promedio desde el resumen de boletas (mismo resultado que agrupar
# las líneas por N_BOLETA: cada boleta pertenece a un solo día y sucursal).
# ---------------------------------------------------------------------------

def boletas_para_filtro(boletas: pd.DataFrame, familia) -> pd.DataFrame:
    """Filas a usar: totales del día si no hay filtro de familia; si no, las de esa familia."""
    if familia and familia != "TODOS":
        return boletas[boletas["ES_TOTAL"] == 0]
    return boletas[boletas["ES_TOTAL"] == 1]


def ticket_promedio(boletas_filtradas: pd.DataFrame) -> int:
    if boletas_filtradas is None or boletas_filtradas.empty:
        return 0
    n = int(boletas_filtradas["BOLETAS"].sum())
    if n <= 0:
        return 0
    return int(float(boletas_filtradas["NETO"].sum()) / n)
