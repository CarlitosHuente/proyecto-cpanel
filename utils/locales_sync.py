"""
Huente Locales — importa las temperaturas que se registran en AppSheet (planilla Huentelauquen_Locales)
a la base, mientras convivan las dos apps. También sirve para la carga inicial del historial.

- Lee las hojas publicadas como CSV (mismas URLs que usaba SEREMI, utils/sheet_cache.URLS).
- Idempotente: cada fila lleva una clave (hash de sucursal|equipo|fecha|temperatura), así que
  volver a correrla no duplica nada (también descarta los duplicados exactos de la planilla).
- Limpieza: nombres de sucursal normalizados ("Viña" → "Viña del Mar", espacios), fechas antes de
  2025 descartadas (pruebas), temperaturas imposibles marcadas como dudosas (no se borran).
"""

from __future__ import annotations

import io
import logging
import threading
import time
from datetime import datetime
from typing import Callable, Optional

import pandas as pd
import requests

from utils import locales_db as L
from utils.db import get_db_connection

log = logging.getLogger(__name__)

FECHA_MINIMA = datetime(2025, 1, 1)
CADA_SEG = 20 * 60
_ultima = 0.0
_lock = threading.Lock()


def _descargar(clave: str) -> pd.DataFrame:
    from utils.sheet_cache import URLS

    resp = requests.get(URLS[clave], timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    resp.raise_for_status()
    return pd.read_csv(io.StringIO(resp.content.decode("utf-8")), dtype=str)


def _norm_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip().upper() for c in df.columns]
    return df


def _fecha(v) -> Optional[datetime]:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, datetime):
        return v
    s = str(v).strip()
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M",
                "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        f = pd.to_datetime(s, dayfirst=True, errors="coerce")
        return None if pd.isna(f) else f.to_pydatetime()
    except Exception:  # noqa: BLE001
        return None


def _txt(v, n=255) -> Optional[str]:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    return s[:n] or None


def importar(conn, df_equipos: Optional[pd.DataFrame], df_productos: Optional[pd.DataFrame]) -> dict:
    """Inserta lo que falte. Devuelve conteos."""
    L.asegurar_tablas(conn)
    res = {"equipos_nuevas": 0, "productos_nuevas": 0, "omitidas": 0, "dudosas": 0}
    with conn.cursor() as cur:
        mapa_suc = L.mapa_sucursales(cur)
        cur.execute("SELECT id, codigo, nombre, clase, sucursal_id, rango_min, rango_max FROM loc_punto")
        catalogo = list(cur.fetchall() or [])
    por_codigo = {p["codigo"].upper(): p for p in catalogo}
    por_producto = {(p["sucursal_id"], p["nombre"].strip().lower()): p for p in catalogo if p["clase"] == "producto"}

    def fila(p, f, t, obs, resp, clave_partes):
        dudoso = L.es_dudosa(t)
        fuera = (not dudoso) and L.fuera_de_rango(t, p["rango_min"], p["rango_max"])
        if dudoso:
            res["dudosas"] += 1
        return (p["id"], p["sucursal_id"], f.date(), L.turno_de_hora(f.hour), f, t, 1 if fuera else 0,
                _txt(obs), _txt(resp, 120), 1 if dudoso else 0, L.clave_importada(*clave_partes))

    nuevas_eq, nuevas_pr = [], []
    if df_equipos is not None and not df_equipos.empty:
        for r in _norm_cols(df_equipos).to_dict("records"):
            p = por_codigo.get(str(r.get("EQUIPO") or "").strip().upper())
            f = _fecha(r.get("FECHA"))
            t = L.parse_temp(r.get("TEMPERATURA C°"))
            if not p or not f or t is None or f < FECHA_MINIMA:
                res["omitidas"] += 1
                continue
            nuevas_eq.append(fila(p, f, t, r.get("OBSERVACIONES"), r.get("RESPONSABLE"),
                                  ("eq", p["codigo"], f.isoformat(), t)))
    if df_productos is not None and not df_productos.empty:
        for r in _norm_cols(df_productos).to_dict("records"):
            sid = L.id_sucursal(mapa_suc, r.get("SUCURSAL"))
            p = por_producto.get((sid, str(r.get("PRODUCTO") or "").strip().lower())) if sid else None
            f = _fecha(r.get("FECHA"))
            t = L.parse_temp(r.get("TEMPERATURA C°"))
            if not p or not f or t is None or f < FECHA_MINIMA:
                res["omitidas"] += 1
                continue
            nuevas_pr.append(fila(p, f, t, r.get("OBSERVACIONES"), r.get("RESPONSABLE"),
                                  ("pr", p["codigo"], f.isoformat(), t)))

    sql = """INSERT IGNORE INTO loc_temp_lectura
             (punto_id, sucursal_id, fecha, turno, registrado_at, temperatura, fuera_rango,
              obs, responsable, dudoso, clave, origen)
             VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'appsheet')"""
    with conn.cursor() as cur:
        for lote_ini in range(0, len(nuevas_eq), 1000):
            cur.executemany(sql, nuevas_eq[lote_ini:lote_ini + 1000])
            res["equipos_nuevas"] += cur.rowcount
        for lote_ini in range(0, len(nuevas_pr), 1000):
            cur.executemany(sql, nuevas_pr[lote_ini:lote_ini + 1000])
            res["productos_nuevas"] += cur.rowcount
    conn.commit()
    return res


def sincronizar(forzar: bool = False, descargar: Callable[[str], pd.DataFrame] = _descargar) -> Optional[dict]:
    """Trae lo nuevo de AppSheet. Máximo una vez cada 20 min por proceso (salvo forzar)."""
    global _ultima
    if not forzar and time.time() - _ultima < CADA_SEG:
        return None
    if not _lock.acquire(blocking=False):
        return None
    try:
        _ultima = time.time()
        df_e = descargar("temperatura_equipos")
        df_p = descargar("temperatura_productos")
        conn = get_db_connection()
        try:
            res = importar(conn, df_e, df_p)
        finally:
            conn.close()
        log.info("Locales: sincronización AppSheet %s", res)
        return res
    except Exception as exc:  # noqa: BLE001
        log.warning("Locales: no se pudo sincronizar con AppSheet: %s", exc)
        return {"error": str(exc)[:200]}
    finally:
        _lock.release()
