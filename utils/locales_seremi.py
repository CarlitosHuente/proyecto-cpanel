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


def desde_db(hoja: str) -> bool:
    return hoja in HOJAS and (os.environ.get("SEREMI_TEMPERATURAS") or "db").strip().lower() != "sheet"


def dataframe(hoja: str) -> pd.DataFrame:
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
