"""
Informes SEREMI de temperaturas leyendo desde la base (Huente Locales) en vez de la planilla.

Devuelve DataFrames con las MISMAS columnas que los CSV de AppSheet, así seremi_routes.py no cambia
su lógica de grillas e impresión. Antes de leer, trae lo nuevo de AppSheet (máx. cada 20 min).
SEREMI_TEMPERATURAS=sheet vuelve a leer la planilla como antes.
"""

from __future__ import annotations

import os

import pandas as pd

from utils import locales_db as L
from utils import locales_sync
from utils.db import get_db_connection

HOJAS = ("temperatura_equipos", "temperatura_productos", "equipos_info")
HOJAS_MODULOS = ("cambio_aceite", "recepcion_mercaderia", "registro_personal")


def desde_db(hoja: str) -> bool:
    if hoja in HOJAS_MODULOS:
        return (os.environ.get("SEREMI_MODULOS") or "db").strip().lower() != "sheet"
    return hoja in HOJAS and (os.environ.get("SEREMI_TEMPERATURAS") or "db").strip().lower() != "sheet"


def _num(v):
    return "" if v is None else f"{float(v):g}"


def _modulos(hoja: str) -> pd.DataFrame:
    """Cambio de aceite / recepción con las columnas del CSV de AppSheet (en mayúsculas)."""
    from utils import locales_modulos as M

    locales_sync.sincronizar_modulos()
    conn = get_db_connection()
    try:
        M.asegurar_tablas(conn)
        with conn.cursor() as cur:
            if hoja == "cambio_aceite":
                cur.execute("""SELECT s.nombre_sucursal, a.registrado_at, a.equipo, a.tipo, a.litros, a.responsable, a.obs
                               FROM loc_aceite a JOIN Sucursales s ON s.sucursal_id = a.sucursal_id WHERE a.dudoso = 0""")
                filas = [{"SUCURSAL": r["nombre_sucursal"], "FECHA": r["registrado_at"], "EQUIPO": r["equipo"],
                          "TIPO_MANTENIMIENTO": r["tipo"], "CANTIDAD (LTS)": _num(r["litros"]),
                          "RESPONSABLE": r["responsable"] or "", "OBSERVACIONES": r["obs"] or ""}
                         for r in cur.fetchall() or []]
                cols = ["SUCURSAL", "FECHA", "EQUIPO", "TIPO_MANTENIMIENTO", "CANTIDAD (LTS)", "RESPONSABLE", "OBSERVACIONES"]
            elif hoja == "registro_personal":
                from utils import locales_personal as PE

                PE.asegurar_tablas(conn)
                cur.execute("""SELECT s.nombre_sucursal, p.* FROM loc_personal p
                               JOIN Sucursales s ON s.sucursal_id = p.sucursal_id WHERE p.dudoso = 0""")
                txt = {1: "Cumple", 0: "No Cumple", None: ""}
                filas = []
                for r in cur.fetchall() or []:
                    fila = {"FECHA": r["registrado_at"], "SUCURSAL": r["nombre_sucursal"], "NOMBRE TRABAJADOR": r["nombre"]}
                    for cod, _, col, _ in PE.CRITERIOS:
                        fila[col] = txt.get(r[cod], "")
                    fila.update({"SALUD": "Optima" if r["salud"] else "No Optima", "OBSERVACIONES": r["obs"] or "",
                                 "RESPONSABLE": r["responsable"] or ""})
                    filas.append(fila)
                cols = ["FECHA", "SUCURSAL", "NOMBRE TRABAJADOR"] + [c[2] for c in PE.CRITERIOS] + ["SALUD", "OBSERVACIONES", "RESPONSABLE"]
            else:
                cur.execute("""SELECT s.nombre_sucursal, r.* FROM loc_recepcion r
                               JOIN Sucursales s ON s.sucursal_id = r.sucursal_id WHERE r.dudoso = 0""")
                filas = [{"SUCURSAL": r["nombre_sucursal"], "FECHA": r["registrado_at"], "PRODUCTO": r["producto"],
                          "CANTIDAD": _num(r["cantidad"]), "LOTE": r["lote"] or "",
                          "ELABORACION": r["elaboracion"].strftime("%d/%m/%Y") if r["elaboracion"] else "",
                          "VENCIMIENTO": r["vencimiento"].strftime("%d/%m/%Y") if r["vencimiento"] else "",
                          "TEMPERATURA": _num(r["temperatura"]),
                          "DAÑO ENVASE": "Si" if r["envase_danado"] else "No", "LIMPIO": "Si" if r["limpio"] else "No",
                          "RECEPCION": r["resultado"] + (f" ({r['motivo']})" if r.get("motivo") else ""),
                          "RESPONSABLE": r["responsable"] or ""}
                         for r in cur.fetchall() or []]
                cols = ["SUCURSAL", "FECHA", "PRODUCTO", "CANTIDAD", "LOTE", "ELABORACION", "VENCIMIENTO",
                        "TEMPERATURA", "DAÑO ENVASE", "LIMPIO", "RECEPCION", "RESPONSABLE"]
    finally:
        conn.close()
    df = pd.DataFrame(filas, columns=cols)
    df["FECHA"] = pd.to_datetime(df["FECHA"])
    return df


def dataframe(hoja: str) -> pd.DataFrame:
    if hoja in HOJAS_MODULOS:
        return _modulos(hoja)
    if hoja != "equipos_info":
        locales_sync.sincronizar()
    conn = get_db_connection()
    try:
        L.asegurar_tablas(conn)
        with conn.cursor() as cur:
            if hoja == "equipos_info":
                cur.execute(
                    """SELECT p.codigo AS ID_Equipo, p.nombre AS Nombre_Equipo, p.tipo AS Tipo,
                              s.nombre_sucursal AS Sucursal, p.rango_min AS Rango_Min, p.rango_max AS Rango_Max,
                              IF(p.activo = 1, 'TRUE', 'FALSE') AS Activo
                       FROM loc_punto p JOIN Sucursales s ON s.sucursal_id = p.sucursal_id
                       WHERE p.clase = 'equipo'"""
                )
                cols = ["ID_Equipo", "Nombre_Equipo", "Tipo", "Sucursal", "Rango_Min", "Rango_Max", "Activo"]
            elif hoja == "temperatura_equipos":
                cur.execute(
                    """SELECT s.nombre_sucursal AS Sucursal, p.codigo AS Equipo, l.registrado_at AS Fecha,
                              l.temperatura AS `Temperatura C°`, COALESCE(l.accion, l.obs) AS Observaciones,
                              l.responsable AS Responsable
                       FROM loc_temp_lectura l
                       JOIN loc_punto p ON p.id = l.punto_id AND p.clase = 'equipo'
                       JOIN Sucursales s ON s.sucursal_id = l.sucursal_id
                       WHERE l.dudoso = 0"""
                )
                cols = ["Sucursal", "Equipo", "Fecha", "Temperatura C°", "Observaciones", "Responsable"]
            else:
                cur.execute(
                    """SELECT l.registrado_at AS Fecha, p.nombre AS Producto, l.temperatura AS `Temperatura C°`,
                              s.nombre_sucursal AS Sucursal, l.responsable AS Responsable,
                              COALESCE(l.accion, l.obs) AS Observaciones
                       FROM loc_temp_lectura l
                       JOIN loc_punto p ON p.id = l.punto_id AND p.clase = 'producto'
                       JOIN Sucursales s ON s.sucursal_id = l.sucursal_id
                       WHERE l.dudoso = 0"""
                )
                cols = ["Fecha", "Producto", "Temperatura C°", "Sucursal", "Responsable", "Observaciones"]
            filas = cur.fetchall() or []
    finally:
        conn.close()
    df = pd.DataFrame(filas, columns=cols)
    for c in ("Temperatura C°", "Rango_Min", "Rango_Max"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    if "Fecha" in df.columns:
        df["Fecha"] = pd.to_datetime(df["Fecha"])
    if "Responsable" in df.columns:
        df["Responsable"] = df["Responsable"].fillna("")
    df.columns = [c.upper() for c in df.columns]  # igual que el CSV (sheet_cache pasa columnas a mayúsculas)
    return df
