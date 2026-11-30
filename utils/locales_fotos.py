"""
Huente Locales — fotos de los módulos (recepción, cambio de turno).

Se guardan en uploads/locales/<modulo>/<registro_id>/ y en la tabla loc_foto. La copia a Drive
(contabilidad/locales) se activa sola cuando el Apps Script publicado acepte la carpeta "locales"
(ping), igual que las fotos de Entregas; hasta entonces quedan pendientes en el servidor. Las
confirmadas en Drive se borran del servidor a los FOTOS_DIAS_SERVIDOR días (60 por defecto).
"""

from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import List, Optional

from utils import despacho_entregas_drive as D
from utils.db import get_db_connection

log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOTOS_ROOT = os.path.join(BASE_DIR, "uploads", "locales")
CARPETA_DRIVE = "locales"
EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
MODULOS = {"recepcion": "loc_recepcion", "turno": "loc_turno", "aceite": "loc_aceite"}

_lock = threading.Lock()
_script_ok_hasta = 0.0
_script_no_hasta = 0.0
_ultima_limpieza = 0.0


def guardar(conn, modulo: str, registro_id: int, archivo, usuario: str, item: Optional[str] = None) -> Optional[int]:
    """Guarda una foto (FileStorage). Devuelve el id o None si no venía archivo."""
    if not archivo or not getattr(archivo, "filename", ""):
        return None
    ext = os.path.splitext(archivo.filename)[1].lower()
    if ext not in EXT and not (archivo.mimetype or "").startswith("image/"):
        raise ValueError(f"«{archivo.filename}» no es una foto.")
    if ext not in EXT:
        ext = ".jpg"
    carpeta = os.path.join(FOTOS_ROOT, modulo, str(int(registro_id)))
    os.makedirs(carpeta, exist_ok=True)
    ahora = datetime.now()
    nombre = f"{item or 'foto'}-{ahora:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}{ext}"
    archivo.save(os.path.join(carpeta, nombre))
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO loc_foto (modulo, registro_id, item, ruta, usuario, creado_at)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (modulo, registro_id, item, f"{modulo}/{int(registro_id)}/{nombre}", usuario, ahora),
        )
        fid = cur.lastrowid
    conn.commit()
    return fid


def fotos_de(cur, modulo: str, ids: List[int]) -> dict:
    """{registro_id: [foto, ...]}"""
    if not ids:
        return {}
    cur.execute(
        f"""SELECT id, registro_id, item, drive_estado, drive_url, local_borrado FROM loc_foto
            WHERE modulo = %s AND registro_id IN ({','.join(['%s'] * len(ids))}) ORDER BY id""",
        [modulo] + list(ids),
    )
    res: dict = {}
    for r in cur.fetchall() or []:
        res.setdefault(r["registro_id"], []).append(r)
    return res


def foto(cur, foto_id: int) -> Optional[dict]:
    cur.execute("SELECT * FROM loc_foto WHERE id = %s", (int(foto_id),))
    r = cur.fetchone()
    if not r or r["modulo"] not in MODULOS:
        return None
    cur.execute(f"SELECT sucursal_id FROM {MODULOS[r['modulo']]} WHERE id = %s", (r["registro_id"],))
    s = cur.fetchone()
    r["sucursal_id"] = (s or {}).get("sucursal_id")
    ruta = os.path.normpath(os.path.join(FOTOS_ROOT, r["ruta"]))
    r["archivo"] = ruta if ruta.startswith(os.path.normpath(FOTOS_ROOT) + os.sep) and os.path.isfile(ruta) else None
    return r


def hay_pendientes(cur) -> bool:
    cur.execute("SELECT 1 FROM loc_foto WHERE drive_estado IN ('pendiente','error') AND drive_intentos < 15 LIMIT 1")
    return cur.fetchone() is not None


def _script_listo() -> bool:
    global _script_ok_hasta, _script_no_hasta
    ahora = time.time()
    if ahora < _script_ok_hasta:
        return True
    if ahora < _script_no_hasta:
        return False
    ok = D.script_acepta(CARPETA_DRIVE)
    if ok:
        _script_ok_hasta = ahora + 6 * 3600
    else:
        _script_no_hasta = ahora + 1800
    return ok


def procesar_pendientes(limite: int = 5) -> dict:
    """Sube a Drive lo pendiente (si el script ya acepta la carpeta) y limpia lo antiguo."""
    global _ultima_limpieza
    res = {"subidas": 0, "errores": 0, "borradas": 0, "script": None}
    if not D.drive_activo() or not _lock.acquire(blocking=False):
        return res
    try:
        listo = _script_listo()
        res["script"] = listo
        conn = get_db_connection()
        try:
            if listo:
                with conn.cursor() as cur:
                    cur.execute(
                        """SELECT id, modulo, registro_id, ruta FROM loc_foto
                           WHERE local_borrado = 0 AND drive_intentos < 15 AND (drive_estado = 'pendiente'
                             OR (drive_estado = 'error' AND drive_intento_at < %s - INTERVAL LEAST(POW(2, drive_intentos), 360) MINUTE))
                           ORDER BY id LIMIT %s""",
                        (datetime.now(), int(limite)),
                    )
                    filas = cur.fetchall() or []
                for f in filas:
                    with conn.cursor() as cur:
                        cur.execute(
                            """UPDATE loc_foto SET drive_estado='subiendo', drive_intento_at=%s,
                               drive_intentos = drive_intentos + 1 WHERE id=%s AND drive_estado IN ('pendiente','error')""",
                            (datetime.now(), f["id"]),
                        )
                        tomada = cur.rowcount == 1
                    conn.commit()
                    if not tomada:
                        continue
                    ruta = os.path.join(FOTOS_ROOT, f["ruta"])
                    if os.path.isfile(ruta):
                        nombre = f"{f['modulo']}_{f['registro_id']}_{os.path.basename(ruta)}"
                        ok, info = D.subir_archivo(ruta, nombre, D._mime(ruta), carpeta=CARPETA_DRIVE)
                    else:
                        ok, info = False, "archivo local no existe"
                    with conn.cursor() as cur:
                        if ok:
                            cur.execute("UPDATE loc_foto SET drive_estado='ok', drive_url=%s, drive_error=NULL WHERE id=%s", (info, f["id"]))
                            res["subidas"] += 1
                        else:
                            cur.execute("UPDATE loc_foto SET drive_estado='error', drive_error=%s WHERE id=%s", (info[:250], f["id"]))
                            res["errores"] += 1
                    conn.commit()
            if time.time() - _ultima_limpieza > 3600:
                _ultima_limpieza = time.time()
                limite_f = datetime.now() - timedelta(days=D.dias_servidor())
                with conn.cursor() as cur:
                    cur.execute("""SELECT id, ruta FROM loc_foto WHERE drive_estado='ok' AND local_borrado=0
                                   AND creado_at < %s LIMIT 500""", (limite_f,))
                    viejas = cur.fetchall() or []
                raiz = os.path.normpath(FOTOS_ROOT) + os.sep
                for f in viejas:
                    ruta = os.path.normpath(os.path.join(FOTOS_ROOT, f["ruta"]))
                    if ruta.startswith(raiz) and os.path.isfile(ruta):
                        try:
                            os.remove(ruta)
                        except OSError:
                            continue
                    with conn.cursor() as cur:
                        cur.execute("UPDATE loc_foto SET local_borrado=1 WHERE id=%s", (f["id"],))
                    res["borradas"] += 1
                conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("Locales fotos: %s", exc)
    finally:
        _lock.release()
    return res
