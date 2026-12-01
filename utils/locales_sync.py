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


# --------------------------------------------------------------------------- aceite, recepción, turno

# En AppSheet cada ítem era foto + texto libre (sin "bien/mal"): se marca con observación solo si el
# texto describe un problema; "Sin novedad", "Limpio y ordenado", "Ok"… quedan como bien.
_PROBLEMA = ("suci", "falt", "desorden", "mejor", "polvo", "roto", "rota", " malo", " mala", " mal ", " no ", "sin limpiar",
             "abiert", "mojad", "problem", "pendient", "apagad", "vaci", "derram", "quebr", "dañ", "cochin", "grasa",
             "basura", "podria", "podría", "regular", "descuadr", "no coincide", "hongo", "olor", "atascad", "tapad")

_COLS_TURNO = (  # (ítem, columna foto, columna observación) en la hoja Cambio_Turno
    ("freidora", "FREIDORA/PAILA 1", "RESUMEN PAILA"),
    ("piso", "RESPALDO PISO", "OBS PISO"),
    ("pc", "ESTADO PC", "OBS PC"),
    ("cocina", "RESPALDO COCINA", "OBS COCINA"),
    ("cajas", "RESPALDO CAJAS", "OBS CAJA"),
    ("mercaderia", "REPOSICION MERCADERIA", "OBS MERCADERIA"),
    ("cooler", "RELLENAR COOLER", "OBS COOLER"),
    ("vitrina", "LIMPIEZA VITRINA", "OBS VITRINA"),
    ("lavaplatos", "ESTADO LAVAPLATO", "OBS LAVAPLATO"),
)


def _si(v) -> bool:
    return str(v or "").strip().lower() in ("si", "sí", "s", "true", "1", "yes", "y")


def _estado_turno(obs: Optional[str]) -> str:
    t = " " + " ".join((obs or "").lower().split()) + " "
    return "obs" if any(p in t for p in _PROBLEMA) else "bien"


def _cumple(v) -> Optional[int]:
    t = str(v or "").strip().lower()
    if t.startswith("no"):
        return 0
    return 1 if t.startswith("cumple") or t in ("si", "sí") else None


def importar_modulos(conn, df_aceite: Optional[pd.DataFrame] = None, df_recepcion: Optional[pd.DataFrame] = None,
                     df_turno: Optional[pd.DataFrame] = None, df_personal: Optional[pd.DataFrame] = None) -> dict:
    """Cambio de aceite, recepción, cambio de turno y personal de AppSheet → base (idempotente por clave)."""
    from utils import locales_modulos as M
    from utils import locales_personal as PE

    M.asegurar_tablas(conn)
    PE.asegurar_tablas(conn)
    res = {"aceite_nuevas": 0, "recepcion_nuevas": 0, "turno_nuevas": 0, "personal_nuevas": 0, "omitidas": 0}
    with conn.cursor() as cur:
        mapa_suc = L.mapa_sucursales(cur)

    def suc(v):
        return L.id_sucursal(mapa_suc, v)

    if df_aceite is not None and not df_aceite.empty:
        filas = []
        for r in _norm_cols(df_aceite).to_dict("records"):
            sid, f = suc(r.get("SUCURSAL")), _fecha(r.get("FECHA"))
            tipo = _txt(r.get("TIPO_MANTENIMIENTO"), 12)
            tipo = next((t for t in M.TIPOS_ACEITE if tipo and t.lower() == tipo.lower()), None)
            if not sid or not f or f < FECHA_MINIMA or not tipo:
                res["omitidas"] += 1
                continue
            litros = L.parse_temp(r.get("CANTIDAD (LTS)"))
            if litros is not None and not (0 < litros <= 200):
                litros = None
            filas.append((sid, f.date(), f, M.EQUIPO_ACEITE, tipo, litros, _txt(r.get("OBSERVACIONES")),
                          _txt(r.get("RESPONSABLE"), 120), _txt(r.get("USUARIO"), 190),
                          M.clave("ac", sid, f.isoformat(), tipo, litros)))
        with conn.cursor() as cur:
            for i in range(0, len(filas), 1000):
                cur.executemany(
                    """INSERT IGNORE INTO loc_aceite (sucursal_id, fecha, registrado_at, equipo, tipo, litros, obs,
                           responsable, usuario, origen, clave) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'appsheet',%s)""",
                    filas[i:i + 1000])
                res["aceite_nuevas"] += cur.rowcount
        conn.commit()

    if df_recepcion is not None and not df_recepcion.empty:
        filas = []
        for r in _norm_cols(df_recepcion).to_dict("records"):
            sid, f = suc(r.get("SUCURSAL")), _fecha(r.get("FECHA"))
            producto = _txt(r.get("PRODUCTO"), 60)
            if not sid or not f or f < FECHA_MINIMA or not producto:
                res["omitidas"] += 1
                continue
            temp = L.parse_temp(r.get("TEMPERATURA"))
            if temp is not None and L.es_dudosa(temp):
                temp = None
            elab, venc = _fecha(r.get("ELABORACION")), _fecha(r.get("VENCIMIENTO"))
            resultado = "Rechazado" if str(r.get("RECEPCION") or "").strip().lower().startswith("rech") else "Aceptado"
            filas.append((sid, f.date(), f, producto, L.parse_temp(r.get("CANTIDAD")), _txt(r.get("LOTE"), 40),
                          elab.date() if elab else None, venc.date() if venc else None, temp,
                          1 if _si(r.get("DAÑO ENVASE")) else 0, 0 if str(r.get("LIMPIO") or "").strip().lower() == "no" else 1,
                          resultado, _txt(r.get("RESPALDO")), _txt(r.get("RESPONSABLE"), 120), _txt(r.get("EMAIL"), 190),
                          M.clave("rc", sid, f.isoformat(), producto, r.get("LOTE"), r.get("CANTIDAD"))))
        with conn.cursor() as cur:
            for i in range(0, len(filas), 1000):
                cur.executemany(
                    """INSERT IGNORE INTO loc_recepcion (sucursal_id, fecha, registrado_at, producto, cantidad, lote,
                           elaboracion, vencimiento, temperatura, envase_danado, limpio, resultado, foto_appsheet,
                           responsable, usuario, origen, clave)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'appsheet',%s)""",
                    filas[i:i + 1000])
                res["recepcion_nuevas"] += cur.rowcount
        conn.commit()

    if df_turno is not None and not df_turno.empty:
        registros = _norm_cols(df_turno).to_dict("records")
        # Varias filas antiguas no traen sucursal: se deduce del correo del local.
        por_correo: dict = {}
        for r in registros:
            sid, u = suc(r.get("SUCURSAL")), (_txt(r.get("USUARIO"), 190) or "").lower()
            if sid and u:
                por_correo.setdefault(u, {}).setdefault(sid, 0)
                por_correo[u][sid] += 1
        with conn.cursor() as cur:
            for r in registros:
                u = (_txt(r.get("USUARIO"), 190) or "").lower()
                sid = suc(r.get("SUCURSAL")) or (max(por_correo[u], key=por_correo[u].get) if u in por_correo else None)
                f = _fecha(r.get("FECHA"))
                if not sid or not f or f < FECHA_MINIMA:
                    res["omitidas"] += 1
                    continue
                cl = M.clave("tu", sid, f.isoformat(), r.get("RESPONSABLE"))
                cur.execute(
                    """INSERT IGNORE INTO loc_turno (sucursal_id, fecha, registrado_at, obs_general, responsable,
                           usuario, origen, clave) VALUES (%s,%s,%s,%s,%s,%s,'appsheet',%s)""",
                    (sid, f.date(), f, _txt(r.get("OBS GENERAL"), 500), _txt(r.get("RESPONSABLE"), 120), u or None, cl))
                if cur.rowcount != 1:
                    continue
                tid = cur.lastrowid
                items = []
                for cod, col_foto, col_obs in _COLS_TURNO:
                    obs = _txt(r.get(col_obs))
                    if cod == "freidora" and not obs and not _txt(r.get(col_foto)):
                        continue
                    items.append((tid, cod, _estado_turno(obs), obs, _txt(r.get(col_foto))))
                cur.executemany(
                    "INSERT IGNORE INTO loc_turno_item (turno_id, item, estado, obs, foto_appsheet) VALUES (%s,%s,%s,%s,%s)",
                    items)
                res["turno_nuevas"] += 1
        conn.commit()

    if df_personal is not None and not df_personal.empty:
        filas = []
        for r in _norm_cols(df_personal).to_dict("records"):
            sid, f = suc(r.get("SUCURSAL")), _fecha(r.get("FECHA"))
            nombre = PE.limpiar_nombre(_txt(r.get("NOMBRE TRABAJADOR"), 120) or "")
            if not sid or not f or f < FECHA_MINIMA or not nombre:
                res["omitidas"] += 1
                continue
            salud = 0 if str(r.get("SALUD") or "").strip().lower().startswith("no") else 1
            filas.append((sid, f.date(), f, nombre, *[_cumple(r.get(col)) for _, _, col, _ in PE.CRITERIOS], salud,
                          _txt(r.get("OBSERVACIONES")), _txt(r.get("RESPONSABLE"), 120),
                          M.clave("pe", sid, f.isoformat(), nombre)))
        cols = ", ".join(PE.CODIGOS)
        with conn.cursor() as cur:
            for i in range(0, len(filas), 1000):
                cur.executemany(
                    f"""INSERT IGNORE INTO loc_personal (sucursal_id, fecha, registrado_at, nombre, {cols}, salud, obs,
                            responsable, origen, clave)
                        VALUES (%s, %s, %s, %s, {', '.join(['%s'] * len(PE.CODIGOS))}, %s, %s, %s, 'appsheet', %s)""",
                    filas[i:i + 1000])
                res["personal_nuevas"] += cur.rowcount
            cur.execute("SELECT COUNT(*) AS n FROM loc_trabajador")
            vacia = not int((cur.fetchone() or {}).get("n") or 0)
        conn.commit()
        if vacia:
            res["trabajadores_sembrados"] = PE.sembrar_trabajadores(conn)
    return res


def sincronizar_modulos(forzar: bool = False, descargar: Callable[[str], pd.DataFrame] = _descargar) -> Optional[dict]:
    """Igual que sincronizar() pero para aceite, recepción y (si tiene URL publicada) cambio de turno."""
    global _ultima_mod
    if not forzar and time.time() - _ultima_mod < CADA_SEG:
        return None
    if not _lock_mod.acquire(blocking=False):
        return None
    try:
        _ultima_mod = time.time()
        from utils.sheet_cache import URLS

        dfs = {k: (descargar(k) if k in URLS else None) for k in ("cambio_aceite", "recepcion_mercaderia", "cambio_turno", "registro_personal")}
        conn = get_db_connection()
        try:
            res = importar_modulos(conn, dfs["cambio_aceite"], dfs["recepcion_mercaderia"], dfs["cambio_turno"],
                                   dfs["registro_personal"])
        finally:
            conn.close()
        log.info("Locales: sincronización AppSheet (módulos) %s", res)
        return res
    except Exception as exc:  # noqa: BLE001
        log.warning("Locales: no se pudo sincronizar módulos con AppSheet: %s", exc)
        return {"error": str(exc)[:200]}
    finally:
        _lock_mod.release()


_ultima_mod = 0.0
_lock_mod = threading.Lock()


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
