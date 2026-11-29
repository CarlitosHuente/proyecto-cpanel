"""
Días sin ventas por sucursal (ventas comerciales).

Uso: botón «Revisar días faltantes» en /config/comercial. Bajo demanda: una consulta
por rango de fechas (índice idx_vc_fecha) + un chequeo liviano por sucursal.

Regla: para cada sucursal oficial se revisa desde el inicio del periodo (o desde su
primera venta, si es nueva) hasta el último día con ventas de cualquier sucursal.
Todo día de ese tramo sin ninguna línea es «faltante». Los días al final (después de
su última venta) se informan aparte como «atraso»: suele ser una semana aún no subida.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional, Set, Tuple

DIAS_SEMANA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


def _a_fecha(v) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _rangos(dias: List[date]) -> List[dict]:
    """Agrupa días consecutivos: [1,2,3,7] → [1–3, 7]."""
    out: List[dict] = []
    for d in sorted(dias):
        if out and (d - out[-1]["_hasta"]).days == 1:
            out[-1]["_hasta"] = d
        else:
            out.append({"_desde": d, "_hasta": d})
    for r in out:
        desde, hasta = r.pop("_desde"), r.pop("_hasta")
        r["desde"] = desde.isoformat()
        r["hasta"] = hasta.isoformat()
        r["dias"] = (hasta - desde).days + 1
        r["texto"] = (
            f"{DIAS_SEMANA[desde.weekday()]} {desde:%d-%m-%Y}"
            if desde == hasta
            else f"{DIAS_SEMANA[desde.weekday()]} {desde:%d-%m-%Y} → {DIAS_SEMANA[hasta.weekday()]} {hasta:%d-%m-%Y}"
        )
    return out


def calcular_dias_faltantes(
    filas: Iterable[Tuple[str, object]],
    sucursales: List[str],
    inicio: date,
    con_ventas_antes: Set[str],
) -> dict:
    """
    filas: (sucursal, fecha) con ventas, desde `inicio` en adelante.
    sucursales: lista oficial a revisar (en ese orden).
    con_ventas_antes: sucursales que ya vendían antes de `inicio` (para no marcar como
        faltantes los días previos a la apertura de una sucursal nueva).
    """
    dias_por_suc: Dict[str, Set[date]] = {}
    for suc, f in filas:
        d = _a_fecha(f)
        if d is None or d < inicio:
            continue
        dias_por_suc.setdefault(suc, set()).add(d)

    todas = [d for s in sucursales for d in dias_por_suc.get(s, ())]
    fin = max(todas) if todas else None

    resultado = []
    sin_datos = []
    for suc in sucursales:
        dias = dias_por_suc.get(suc)
        if not dias:
            sin_datos.append(suc)
            continue
        desde = inicio if suc in con_ventas_antes else min(dias)
        ultima = max(dias)
        faltan = [
            desde + timedelta(days=i)
            for i in range((ultima - desde).days + 1)
            if (desde + timedelta(days=i)) not in dias
        ]
        atraso = (fin - ultima).days if fin else 0
        resultado.append({
            "sucursal": suc,
            "desde": desde.isoformat(),
            "primera_venta_en_periodo": min(dias).isoformat(),
            "ultima_venta": ultima.isoformat(),
            "dias_con_ventas": len(dias),
            "dias_faltantes": len(faltan),
            "rangos": _rangos(faltan),
            "atraso_dias": atraso,
            "atraso_texto": (
                f"Sin ventas desde {DIAS_SEMANA[(ultima + timedelta(days=1)).weekday()]} "
                f"{ultima + timedelta(days=1):%d-%m-%Y} hasta {DIAS_SEMANA[fin.weekday()]} {fin:%d-%m-%Y}"
                if atraso > 0 else ""
            ),
            "nueva": suc not in con_ventas_antes,
        })

    return {
        "inicio": inicio.isoformat(),
        "fin": fin.isoformat() if fin else None,
        "sucursales": resultado,
        "sin_datos": sin_datos,
    }


def consultar_dias_faltantes(conn, sucursales: List[str], dias: int = 90, hoy: Optional[date] = None) -> dict:
    """Lee MySQL y arma el informe. `dias`: largo del periodo hacia atrás desde hoy."""
    hoy = hoy or date.today()
    inicio = hoy - timedelta(days=max(1, int(dias)) - 1)
    with conn.cursor() as cur:
        # Usa idx_vc_fecha: solo lee el periodo pedido.
        cur.execute(
            """
            SELECT sucursal, fecha
            FROM ventas_comercial
            WHERE fecha >= %s
            GROUP BY sucursal, fecha
            """,
            (inicio,),
        )
        filas = [(r["sucursal"], r["fecha"]) for r in cur.fetchall()]
        con_antes: Set[str] = set()
        presentes = {s for s, _ in filas}
        for suc in sucursales:
            if suc not in presentes:
                continue
            cur.execute(
                "SELECT 1 AS x FROM ventas_comercial WHERE sucursal = %s AND fecha < %s LIMIT 1",
                (suc, inicio),
            )
            if cur.fetchone():
                con_antes.add(suc)
    return calcular_dias_faltantes(filas, sucursales, inicio, con_antes)
