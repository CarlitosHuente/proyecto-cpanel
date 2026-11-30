"""
Entregas — copia de las fotos en Google Drive (contabilidad/despachos) y limpieza del servidor.

Camino: Flask → Apps Script `SubirArchivosRender` (accion "imagen", carpeta "despachos") →
DriveApp con la cuenta dueña del script (diccionario § 19; la service account no tiene cuota).

- Cada foto queda en `despacho_entrega_log` con drive_estado: pendiente → subiendo → ok | error.
- La subida la dispara el navegador con POST /entregas/sincronizar-drive después de mostrar la
  página (el repartidor no espera). Sin hilos: en Passenger la conexión saliente desde un hilo
  posterior a la respuesta se cortaba. Si falla, se reintenta al volver a abrir Entregas.
- Fotos con más de FOTOS_DIAS_SERVIDOR días (default 60) y ya confirmadas en Drive se borran del
  servidor (local_borrado = 1); desde la web se abren con el enlace de Drive.

Variables de entorno opcionales:
  ENTREGAS_DRIVE=0                 desactiva la subida a Drive (las fotos quedan solo en el servidor)
  ENTREGAS_DRIVE_WEBHOOK           URL del Apps Script (default: la misma del Libro Mayor / FxR)
  FOTOS_DIAS_SERVIDOR=60           días que se guarda la copia local
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Optional, Tuple

import requests

from utils.db import get_db_connection

log = logging.getLogger(__name__)

WEBHOOK_DEFAULT = (
    "https://script.google.com/macros/s/"
    "AKfycbxUK2SQ_fDaX1wEcTDLfnefcZPCZDp3A5rrqd2gZ6KBHV7qbBuysYTXltBBLXraNGj7/exec"
)
CARPETA_DRIVE = "despachos"
MAX_INTENTOS = 15        # con espera creciente (2, 4, 8… min, máx. 6 h) cubre ~3 días caído
LOTE = 10                 # fotos por pasada
SUBIENDO_VENCE_MIN = 10   # un 'subiendo' más viejo que esto se considera caído
LIMPIEZA_CADA_SEG = 3600

_lock = threading.Lock()
_ultima_limpieza = 0.0


def drive_activo() -> bool:
    return (os.environ.get("ENTREGAS_DRIVE") or "1").strip().lower() not in ("0", "false", "no", "off")


def _webhook() -> str:
    return (os.environ.get("ENTREGAS_DRIVE_WEBHOOK") or WEBHOOK_DEFAULT).strip()


def dias_servidor() -> int:
    try:
        return max(1, int(os.environ.get("FOTOS_DIAS_SERVIDOR") or 60))
    except ValueError:
        return 60


def subir_archivo(ruta: str, nombre: str, mime: str = "image/jpeg", carpeta: str = CARPETA_DRIVE) -> Tuple[bool, str]:
    """Sube un archivo a contabilidad/<carpeta>. Devuelve (ok, url_o_error)."""
    with open(ruta, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    payload = {"accion": "imagen", "carpeta": carpeta, "nombre": nombre, "mime": mime, "base64": b64}
    try:
        resp = requests.post(
            _webhook(),
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "text/plain; charset=utf-8"},
            timeout=90,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"red: {exc}"[:250]
    texto = (resp.text or "").strip()
    if texto.upper().startswith("OK"):
        url = texto[3:].lstrip(":").strip()
        if url.startswith("https://"):
            return True, url[:255]
        return False, "respuesta sin enlace (¿script sin la carpeta despachos?)"
    return False, (texto or f"HTTP {resp.status_code}")[:250]


_script_ok_hasta = 0.0
_script_no_hasta = 0.0


def script_acepta(carpeta: str) -> bool:
    """True si el Apps Script publicado lista esa carpeta en su respuesta al ping (sin caché)."""
    try:
        resp = requests.post(_webhook(), data=b'{"accion":"ping"}',
                             headers={"Content-Type": "text/plain; charset=utf-8"}, timeout=30)
        texto = (resp.text or "").strip()
        return texto.upper().startswith("OK") and carpeta in texto.split(":", 1)[-1].split(",")
    except Exception:  # noqa: BLE001
        return False


def script_listo() -> bool:
    """
    True si el Apps Script publicado ya acepta la carpeta 'despachos' (responde al ping).
    Con la versión anterior del script NO se sube nada: dejaría las fotos en respaldoimagenes
    con enlace público. Las fotos quedan pendientes y se suben cuando se publique la versión nueva.
    """
    global _script_ok_hasta, _script_no_hasta
    ahora = time.time()
    if ahora < _script_ok_hasta:
        return True
    if ahora < _script_no_hasta:
        return False
    try:
        resp = requests.post(
            _webhook(),
            data=b'{"accion":"ping"}',
            headers={"Content-Type": "text/plain; charset=utf-8"},
            timeout=30,
        )
        texto = (resp.text or "").strip()
        ok = texto.upper().startswith("OK") and CARPETA_DRIVE in texto
    except Exception:  # noqa: BLE001
        ok = False
    if ok:
        _script_ok_hasta = ahora + 6 * 3600
    else:
        _script_no_hasta = ahora + 600
        log.warning("Entregas Drive: el Apps Script aún no acepta la carpeta '%s'; fotos quedan pendientes.", CARPETA_DRIVE)
    return ok


def _mime(nombre: str) -> str:
    ext = os.path.splitext(nombre)[1].lower()
    return {".png": "image/png", ".webp": "image/webp", ".heic": "image/heic", ".heif": "image/heif"}.get(ext, "image/jpeg")


# Foto lista para (re)intentar: pendiente, o con error y ya pasó su espera, o 'subiendo' caído.
_ELEGIBLE = """(
    drive_estado = 'pendiente'
    OR (drive_estado = 'error'
        AND (drive_intento_at IS NULL
             OR drive_intento_at < %(ahora)s - INTERVAL LEAST(POW(2, drive_intentos), 360) MINUTE))
    OR (drive_estado = 'subiendo' AND drive_intento_at < %(vence)s)
)"""


def _params() -> dict:
    ahora = datetime.now()
    return {"ahora": ahora, "vence": ahora - timedelta(minutes=SUBIENDO_VENCE_MIN), "max": MAX_INTENTOS}


def _tomar(cur, foto_id: int) -> bool:
    """Marca la foto como 'subiendo' si nadie más la tomó (evita subidas dobles entre procesos)."""
    p = _params()
    p["id"] = foto_id
    cur.execute(
        f"""
        UPDATE despacho_entrega_log
        SET drive_estado = 'subiendo', drive_intento_at = %(ahora)s, drive_intentos = drive_intentos + 1
        WHERE id = %(id)s AND accion = 'foto' AND {_ELEGIBLE}
        """,
        p,
    )
    return cur.rowcount == 1


def procesar_pendientes(limite: int = LOTE) -> dict:
    """Sube a Drive las fotos pendientes y limpia las antiguas. Seguro de llamar en paralelo."""
    from utils.despacho_entregas import FOTOS_ROOT, asegurar_tabla

    res = {"subidas": 0, "errores": 0, "borradas": 0}
    if not _lock.acquire(blocking=False):
        return res
    try:
        conn = get_db_connection()
        try:
            asegurar_tabla(conn)
            if drive_activo() and script_listo():
                with conn.cursor() as cur:
                    p = _params()
                    p["lim"] = int(limite)
                    cur.execute(
                        f"""
                        SELECT id, n_orden, foto_ruta FROM despacho_entrega_log
                        WHERE accion = 'foto' AND local_borrado = 0 AND drive_intentos < %(max)s
                          AND {_ELEGIBLE}
                        ORDER BY id LIMIT %(lim)s
                        """,
                        p,
                    )
                    filas = cur.fetchall() or []
                for f in filas:
                    with conn.cursor() as cur:
                        tomada = _tomar(cur, f["id"])
                    conn.commit()
                    if not tomada:
                        continue
                    ruta = os.path.join(FOTOS_ROOT, f["foto_ruta"] or "")
                    if not os.path.isfile(ruta):
                        ok, info = False, "archivo local no existe"
                    else:
                        nombre = f"{f['n_orden']}_{os.path.basename(ruta)}"
                        ok, info = subir_archivo(ruta, nombre, _mime(ruta))
                    with conn.cursor() as cur:
                        if ok:
                            cur.execute(
                                "UPDATE despacho_entrega_log SET drive_estado='ok', drive_url=%s, drive_error=NULL WHERE id=%s",
                                (info, f["id"]),
                            )
                            res["subidas"] += 1
                        else:
                            cur.execute(
                                "UPDATE despacho_entrega_log SET drive_estado='error', drive_error=%s WHERE id=%s",
                                (info, f["id"]),
                            )
                            res["errores"] += 1
                            log.warning("Entregas Drive: foto %s no subió: %s", f["id"], info)
                    conn.commit()
            res["borradas"] = limpiar_servidor(conn)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.exception("Entregas Drive: %s", exc)
    finally:
        _lock.release()
    return res


def limpiar_servidor(conn, forzar: bool = False) -> int:
    """Borra del servidor las fotos con más de N días que ya están en Drive."""
    global _ultima_limpieza
    from utils.despacho_entregas import FOTOS_ROOT

    if not forzar and time.time() - _ultima_limpieza < LIMPIEZA_CADA_SEG:
        return 0
    _ultima_limpieza = time.time()
    limite = datetime.now() - timedelta(days=dias_servidor())
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, foto_ruta FROM despacho_entrega_log
            WHERE accion = 'foto' AND drive_estado = 'ok' AND local_borrado = 0 AND creado_at < %s
            LIMIT 500
            """,
            (limite,),
        )
        filas = cur.fetchall() or []
    raiz = os.path.normpath(FOTOS_ROOT) + os.sep
    borradas = 0
    for f in filas:
        ruta = os.path.normpath(os.path.join(FOTOS_ROOT, f["foto_ruta"] or ""))
        if ruta.startswith(raiz) and os.path.isfile(ruta):
            try:
                os.remove(ruta)
            except OSError as exc:
                log.warning("Entregas: no se pudo borrar %s: %s", ruta, exc)
                continue
        with conn.cursor() as cur:
            cur.execute("UPDATE despacho_entrega_log SET local_borrado = 1 WHERE id = %s", (f["id"],))
        borradas += 1
        carpeta = os.path.dirname(ruta)
        try:
            if carpeta.startswith(raiz) and not os.listdir(carpeta):
                os.rmdir(carpeta)
        except OSError:
            pass
    conn.commit()
    return borradas


def toca_limpieza() -> bool:
    return time.time() - _ultima_limpieza >= LIMPIEZA_CADA_SEG


def hay_trabajo(cur) -> bool:
    cur.execute(
        f"""
        SELECT 1 FROM despacho_entrega_log
        WHERE accion = 'foto' AND local_borrado = 0 AND drive_intentos < %(max)s AND {_ELEGIBLE}
        LIMIT 1
        """,
        _params(),
    )
    return cur.fetchone() is not None


def lanzar_en_segundo_plano() -> None:
    """Procesa pendientes en un hilo, sin bloquear la respuesta."""
    if _lock.locked():
        return
    threading.Thread(target=procesar_pendientes, name="entregas-drive", daemon=True).start()
