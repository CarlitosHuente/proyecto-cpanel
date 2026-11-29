#!/usr/bin/env python3
"""
Corrige ventas_comercial.sucursal en cargas cuya sucursal NO está en la lista oficial
(utils/ventas_excel_import.SUCURSALES_COMERCIAL), reconociéndola por el nombre de archivo.
No toca cargas que ya tienen una sucursal oficial (respeta los cambios hechos a mano en
Configuración → Cargas comerciales). Las que no se reconocen se listan para corregirlas en pantalla.

Uso (desde la raíz del proyecto, con .env y venv activo):
  python scripts/fix_sucursal_ventas_comercial.py          # aplica cambios
  python scripts/fix_sucursal_ventas_comercial.py --dry-run # solo muestra qué haría

Luego refresca el cache del dashboard (/refresh en la app o reinicio).
"""
import argparse
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from utils.env_config import load_env

load_env()

from utils.db import get_db_connection
from utils.ventas_resumen import asegurar_tablas, cambiar_sucursal_resumen
from utils.ventas_excel_import import (
    SUCURSALES_COMERCIAL,
    SUCURSALES_COMERCIAL_HISTORICAS,
    sugerir_sucursal_comercial,
)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="No escribe en BD, solo lista cambios.")
    args = ap.parse_args()

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            asegurar_tablas(cur)  # antes de cualquier UPDATE (el CREATE hace commit implícito; --dry-run seguro)
            cur.execute(
                """
                SELECT c.carga_id, c.nombre_archivo,
                       (SELECT v.sucursal FROM ventas_comercial v WHERE v.carga_id = c.carga_id LIMIT 1) AS sucursal
                FROM cargas_comercial c ORDER BY c.carga_id
                """
            )
            cargas = cur.fetchall()
        total_rows = 0
        for row in cargas:
            cid = row["carga_id"]
            actual = row["sucursal"]
            if actual is None or actual in SUCURSALES_COMERCIAL or actual in SUCURSALES_COMERCIAL_HISTORICAS:
                continue
            nombre = row["nombre_archivo"] or ""
            nuevo = sugerir_sucursal_comercial(nombre)
            if not nuevo:
                print(f"carga_id={cid} archivo={nombre!r} sucursal={actual!r}: NO RECONOCIDA, corregir en pantalla")
                continue
            print(f"carga_id={cid} archivo={nombre!r}: {actual!r} -> {nuevo!r}")
            with conn.cursor() as cur3:
                cur3.execute(
                    "UPDATE ventas_comercial SET sucursal = %s WHERE carga_id = %s",
                    (nuevo, cid),
                )
                total_rows += cur3.rowcount
                cambiar_sucursal_resumen(cur3, cid, nuevo)
        if args.dry_run:
            conn.rollback()
        else:
            conn.commit()
        print(f"Hecho. {'[dry-run]' if args.dry_run else ''} Filas que {'cambiarían' if args.dry_run else 'actualizadas'} en total (suma por carga): {total_rows}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
