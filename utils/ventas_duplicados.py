"""
Boletas repetidas entre cargas comerciales.

Caso real (2026-11-29): dos archivos semanales consecutivos traían el mismo día de borde, así
que esas ventas quedaban al doble. Un número de boleta (n_comp) es único: si aparece en dos
cargas en la misma fecha, es la misma venta cargada dos veces.

- `boletas_repetidas`: al subir un archivo, en qué otras cargas ya estaban sus boletas.
  Busca solo en las fechas del archivo (índice idx_vc_fecha): rápido aunque la tabla sea grande.
- `quitar_boletas_repetidas`: borra de UNA carga las líneas de boletas que ya están en otra.
"""

from __future__ import annotations


def _v(fila, clave, i):
    return fila[clave] if isinstance(fila, dict) else fila[i]


def boletas_repetidas(cursor, carga_id: int) -> list:
    """[{carga_id, archivo, boletas, desde, hasta}] de otras cargas con boletas de `carga_id`."""
    cursor.execute(
        "SELECT MIN(fecha) AS d, MAX(fecha) AS h FROM ventas_comercial WHERE carga_id = %s",
        (carga_id,),
    )
    r = cursor.fetchone()
    desde, hasta = (_v(r, "d", 0), _v(r, "h", 1)) if r else (None, None)
    if not desde or not hasta:
        return []
    cursor.execute(
        """
        SELECT o.carga_id, c.nombre_archivo, COUNT(DISTINCT n.n_comp) AS boletas,
               MIN(n.fecha) AS desde, MAX(n.fecha) AS hasta
        FROM (
            SELECT DISTINCT n_comp, fecha FROM ventas_comercial
            WHERE carga_id = %s AND n_comp IS NOT NULL AND fecha IS NOT NULL
        ) n
        JOIN ventas_comercial o
          ON o.fecha = n.fecha AND o.n_comp = n.n_comp AND o.carga_id <> %s
        JOIN cargas_comercial c ON c.carga_id = o.carga_id
        WHERE o.fecha BETWEEN %s AND %s
        GROUP BY o.carga_id, c.nombre_archivo
        ORDER BY o.carga_id
        """,
        (carga_id, carga_id, desde, hasta),
    )
    out = []
    for f in cursor.fetchall():
        d, h = _v(f, "desde", 3), _v(f, "hasta", 4)
        out.append({
            "carga_id": int(_v(f, "carga_id", 0)),
            "archivo": _v(f, "nombre_archivo", 1),
            "boletas": int(_v(f, "boletas", 2)),
            "desde": d.isoformat() if hasattr(d, "isoformat") else str(d),
            "hasta": h.isoformat() if hasattr(h, "isoformat") else str(h),
        })
    return out


def quitar_boletas_repetidas(cursor, carga_id: int) -> int:
    """
    Borra de `carga_id` las líneas cuyas boletas (misma fecha y número) ya están en otra carga.
    Devuelve cuántas líneas borró. No hace commit.
    En dos pasos: MySQL no deja borrar de una tabla con una subconsulta sobre ella misma.
    """
    cursor.execute(
        """
        SELECT DISTINCT n.n_comp, n.fecha
        FROM ventas_comercial n
        JOIN ventas_comercial o
          ON o.fecha = n.fecha AND o.n_comp = n.n_comp AND o.carga_id <> n.carga_id
        WHERE n.carga_id = %s AND n.n_comp IS NOT NULL
        """,
        (carga_id,),
    )
    pares = [(_v(f, "n_comp", 0), _v(f, "fecha", 1)) for f in cursor.fetchall()]
    borradas = 0
    for i in range(0, len(pares), 200):
        lote = pares[i:i + 200]
        cond = " OR ".join(["(n_comp = %s AND fecha = %s)"] * len(lote))
        params = [carga_id] + [x for par in lote for x in par]
        cursor.execute(f"DELETE FROM ventas_comercial WHERE carga_id = %s AND ({cond})", params)
        borradas += cursor.rowcount
    return borradas
