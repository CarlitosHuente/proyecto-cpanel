"""
Consultas IA — herramientas de datos que Claude puede usar.

Claude NO escribe SQL ni ve la base: pide una de estas funciones con parámetros y recibe un
resultado agregado y acotado (pocas filas). Todas leen la caché de ventas comerciales
(`obtener_datos("comercial")`, que viene del resumen de ventas: mismas reglas de NETO que el
dashboard) y las boletas por día (ticket promedio). Solo lectura.

Montos: NETO en pesos chilenos sin IVA (igual que el dashboard).
"""

from __future__ import annotations

import unicodedata
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd

LIMITE_FILAS_MAX = 60

AGRUPACIONES = ["ninguno", "dia", "dia_semana", "semana", "mes", "anio", "sucursal", "familia", "producto"]
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


# ---------------------------------------------------------------------------
# Definición para Claude (JSON Schema)
# ---------------------------------------------------------------------------

_FILTROS = {
    "sucursal": {"type": "string", "description": "Nombre de sucursal (ver catalogo). Omitir = todas."},
    "familia": {"type": "string", "description": "Familia de productos (ver catalogo). Omitir = todas."},
    "producto": {"type": "string", "description": "Texto que debe contener la descripción del producto (sin distinguir mayúsculas)."},
}

HERRAMIENTAS: List[dict] = [
    {
        "name": "catalogo",
        "description": (
            "Devuelve la fecha de hoy, el rango de fechas con ventas cargadas, la lista de sucursales "
            "y de familias. Úsala primero si no conoces los nombres exactos o las fechas disponibles."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "ventas",
        "description": (
            "Ventas netas (sin IVA, pesos chilenos) y cantidades en un rango de fechas, con filtros "
            "opcionales y agrupación. Sirve para totales, rankings de productos, evolución por "
            "día/semana/mes y reparto por sucursal o familia."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "desde": {"type": "string", "description": "Fecha inicial YYYY-MM-DD (incluida)."},
                "hasta": {"type": "string", "description": "Fecha final YYYY-MM-DD (incluida)."},
                **_FILTROS,
                "agrupar_por": {"type": "string", "enum": AGRUPACIONES, "description": "Agrupación (default ninguno)."},
                "orden": {"type": "string", "enum": ["neto", "cantidad", "grupo"], "description": "Orden de filas (default neto desc; 'grupo' = orden natural, útil para fechas)."},
                "limite": {"type": "integer", "description": f"Máximo de filas (default 30, máx {LIMITE_FILAS_MAX})."},
            },
            "required": ["desde", "hasta"],
        },
    },
    {
        "name": "comparar_periodos",
        "description": (
            "Compara ventas netas de dos periodos (A = base/anterior, B = actual) con los mismos filtros, "
            "agrupando por familia, producto, sucursal, mes o día de semana. Devuelve neto A, neto B, "
            "diferencia y variación %. Ideal para '¿qué bajó y cuánto?'. Para comparar 'lo que va del año' "
            "contra el año pasado usa el MISMO rango de días en ambos años."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "a_desde": {"type": "string", "description": "Periodo A (base) desde YYYY-MM-DD."},
                "a_hasta": {"type": "string", "description": "Periodo A (base) hasta YYYY-MM-DD."},
                "b_desde": {"type": "string", "description": "Periodo B (actual) desde YYYY-MM-DD."},
                "b_hasta": {"type": "string", "description": "Periodo B (actual) hasta YYYY-MM-DD."},
                **_FILTROS,
                "agrupar_por": {"type": "string", "enum": ["familia", "producto", "sucursal", "mes", "dia_semana"], "description": "Default familia."},
                "orden": {"type": "string", "enum": ["caida", "alza", "neto"], "description": "caida = mayores bajas primero (default); alza = mayores subidas; neto = mayor venta B."},
                "limite": {"type": "integer", "description": f"Máximo de filas (default 25, máx {LIMITE_FILAS_MAX})."},
            },
            "required": ["a_desde", "a_hasta", "b_desde", "b_hasta"],
        },
    },
    {
        "name": "ticket_promedio",
        "description": (
            "Ticket promedio (neto por boleta) y número de boletas en un rango de fechas. Con familia, "
            "considera solo lo vendido de esa familia en las boletas que la incluyen (igual que el dashboard)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "desde": {"type": "string", "description": "YYYY-MM-DD"},
                "hasta": {"type": "string", "description": "YYYY-MM-DD"},
                "sucursal": _FILTROS["sucursal"],
                "familia": _FILTROS["familia"],
                "agrupar_por": {"type": "string", "enum": ["ninguno", "sucursal", "mes", "semana", "dia_semana"], "description": "Default ninguno."},
            },
            "required": ["desde", "hasta"],
        },
    },
]


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

class ErrorHerramienta(ValueError):
    """Error de parámetros: se devuelve a Claude para que corrija la llamada."""


def _fold(s: Any) -> str:
    s = unicodedata.normalize("NFD", str(s or "").strip().lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _fecha(v: Any, campo: str) -> pd.Timestamp:
    try:
        d = pd.to_datetime(str(v)[:10], format="%Y-%m-%d")
    except Exception:
        raise ErrorHerramienta(f"'{campo}' debe ser una fecha YYYY-MM-DD (recibido: {v!r}).")
    return d


def _limite(v: Any, defecto: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = defecto
    return max(1, min(n, LIMITE_FILAS_MAX))


def _datos():
    from utils.sheet_cache import obtener_boletas_comercial, obtener_datos

    return obtener_datos("comercial", copiar=False), obtener_boletas_comercial()


def _resolver(valor: Optional[str], disponibles: List[str], que: str) -> Optional[str]:
    """Nombre exacto a partir de lo que escribió Claude (sin tildes/mayúsculas; o contenido)."""
    if not valor:
        return None

    def _k(x):  # solo letras y números: "Esc.Militar" = "esc militar" = "ESC MILITAR"
        return "".join(ch for ch in _fold(x) if ch.isalnum())

    f = _k(valor)
    exactos = [d for d in disponibles if _k(d) == f]
    if exactos:
        return exactos[0]
    parciales = [d for d in disponibles if f and (f in _k(d) or _k(d) in f)]
    if len(parciales) == 1:
        return parciales[0]
    raise ErrorHerramienta(
        f"{que} '{valor}' no existe. Opciones: {', '.join(disponibles[:40])}."
    )


def _lista(serie: pd.Series) -> List[str]:
    return sorted({str(x) for x in serie.dropna().unique() if str(x).strip()})


def _filtrar(df: pd.DataFrame, desde, hasta, sucursal=None, familia=None, producto=None, usar_producto=True):
    d = df[(df["FECHA"] >= desde) & (df["FECHA"] <= hasta)]
    if sucursal:
        d = d[d["SUCURSAL"] == sucursal]
    if familia:
        d = d[d["FAMILIA"] == familia]
    if producto and usar_producto:
        d = d[d["DESCRIPCION"].astype(str).str.contains(producto, case=False, na=False, regex=False)]
    return d


def _clave_grupo(d: pd.DataFrame, agrupar_por: str) -> pd.Series:
    f = d["FECHA"]
    if agrupar_por == "dia":
        return f.dt.strftime("%Y-%m-%d")
    if agrupar_por == "dia_semana":
        return f.dt.weekday.map(lambda i: f"{i + 1}-{DIAS[i]}")
    if agrupar_por == "semana":
        iso = f.dt.isocalendar()
        return iso["year"].astype(str) + "-S" + iso["week"].astype(int).map("{:02d}".format)
    if agrupar_por == "mes":
        return f.dt.strftime("%Y-%m")
    if agrupar_por == "anio":
        return f.dt.year.astype(str)
    col = {"sucursal": "SUCURSAL", "familia": "FAMILIA", "producto": "DESCRIPCION"}[agrupar_por]
    return d[col].astype(str).where(d[col].notna(), "(sin dato)")


def _pesos(x: float) -> int:
    return int(round(float(x)))


def _resolver_filtros(df, sucursal, familia):
    suc = _resolver(sucursal, _lista(df["SUCURSAL"]), "Sucursal")
    fam = _resolver(familia, _lista(df["FAMILIA"]), "Familia")
    return suc, fam


def _texto_filtro(desde, hasta, suc, fam, prod) -> Dict[str, Any]:
    out = {"desde": desde.strftime("%Y-%m-%d"), "hasta": hasta.strftime("%Y-%m-%d")}
    if suc:
        out["sucursal"] = suc
    if fam:
        out["familia"] = fam
    if prod:
        out["producto_contiene"] = prod
    return out


# ---------------------------------------------------------------------------
# Herramientas
# ---------------------------------------------------------------------------

def catalogo(hoy: Optional[date] = None) -> dict:
    df, _ = _datos()
    hoy = hoy or datetime.now().date()
    if df.empty:
        return {"hoy": hoy.isoformat(), "datos_desde": None, "datos_hasta": None, "sucursales": [], "familias": []}
    return {
        "hoy": hoy.isoformat(),
        "hoy_dia_semana": DIAS[hoy.weekday()],
        "datos_desde": df["FECHA"].min().strftime("%Y-%m-%d"),
        "datos_hasta": df["FECHA"].max().strftime("%Y-%m-%d"),
        "sucursales": _lista(df["SUCURSAL"]),
        "familias": _lista(df["FAMILIA"]),
        "nota": "Montos NETO sin IVA en pesos chilenos. 'datos_hasta' es el último día con ventas cargadas.",
    }


def ventas(desde, hasta, sucursal=None, familia=None, producto=None, agrupar_por="ninguno", orden="neto", limite=30) -> dict:
    df, _ = _datos()
    d0, d1 = _fecha(desde, "desde"), _fecha(hasta, "hasta")
    if d1 < d0:
        raise ErrorHerramienta("'hasta' es anterior a 'desde'.")
    agrupar_por = agrupar_por or "ninguno"
    if agrupar_por not in AGRUPACIONES:
        raise ErrorHerramienta(f"agrupar_por debe ser uno de {AGRUPACIONES}.")
    suc, fam = _resolver_filtros(df, sucursal, familia)
    d = _filtrar(df, d0, d1, suc, fam, producto)
    total_neto = float(d["NETO"].sum())
    out = {
        "filtro": _texto_filtro(d0, d1, suc, fam, producto),
        "total_neto": _pesos(total_neto),
        "total_cantidad": round(float(d["CANTIDAD"].sum()), 2),
        "dias_con_ventas": int(d["FECHA"].nunique()),
    }
    if agrupar_por != "ninguno" and not d.empty:
        g = (
            d.assign(GRUPO=_clave_grupo(d, agrupar_por))
            .groupby("GRUPO")[["NETO", "CANTIDAD"]].sum()
            .reset_index()
        )
        if orden == "grupo":
            g = g.sort_values("GRUPO")
        elif orden == "cantidad":
            g = g.sort_values("CANTIDAD", ascending=False)
        else:
            g = g.sort_values("NETO", ascending=False)
        n = _limite(limite, 30)
        out["agrupado_por"] = agrupar_por
        out["filas"] = [
            {
                "grupo": r.GRUPO,
                "neto": _pesos(r.NETO),
                "cantidad": round(float(r.CANTIDAD), 2),
                "pct_del_total": round(float(r.NETO) / total_neto * 100, 1) if total_neto else 0.0,
            }
            for r in g.head(n).itertuples(index=False)
        ]
        out["filas_omitidas"] = max(0, len(g) - n)
    return out


def comparar_periodos(a_desde, a_hasta, b_desde, b_hasta, sucursal=None, familia=None, producto=None,
                      agrupar_por="familia", orden="caida", limite=25) -> dict:
    df, _ = _datos()
    a0, a1 = _fecha(a_desde, "a_desde"), _fecha(a_hasta, "a_hasta")
    b0, b1 = _fecha(b_desde, "b_desde"), _fecha(b_hasta, "b_hasta")
    agrupar_por = agrupar_por or "familia"
    if agrupar_por not in ("familia", "producto", "sucursal", "mes", "dia_semana"):
        raise ErrorHerramienta("agrupar_por debe ser familia, producto, sucursal, mes o dia_semana.")
    suc, fam = _resolver_filtros(df, sucursal, familia)
    da = _filtrar(df, a0, a1, suc, fam, producto)
    db = _filtrar(df, b0, b1, suc, fam, producto)

    def _agr(d):
        if d.empty:
            return pd.DataFrame(columns=["GRUPO", "NETO", "CANTIDAD"])
        clave = _clave_grupo(d, agrupar_por)
        if agrupar_por == "mes":  # comparar mes con mes aunque sean años distintos
            clave = d["FECHA"].dt.month.map(lambda m: f"{m:02d}")
        return d.assign(GRUPO=clave).groupby("GRUPO")[["NETO", "CANTIDAD"]].sum().reset_index()

    ga, gb = _agr(da), _agr(db)
    m = pd.merge(ga, gb, on="GRUPO", how="outer", suffixes=("_A", "_B")).fillna(0)
    m["DIF"] = m["NETO_B"] - m["NETO_A"]
    if orden == "alza":
        m = m.sort_values("DIF", ascending=False)
    elif orden == "neto":
        m = m.sort_values("NETO_B", ascending=False)
    else:
        m = m.sort_values("DIF", ascending=True)
    n = _limite(limite, 25)
    ta, tb = float(da["NETO"].sum()), float(db["NETO"].sum())

    def _var(a, b):
        return round((b - a) / a * 100, 1) if a else None

    return {
        "filtro": {
            "periodo_a": {"desde": a0.strftime("%Y-%m-%d"), "hasta": a1.strftime("%Y-%m-%d")},
            "periodo_b": {"desde": b0.strftime("%Y-%m-%d"), "hasta": b1.strftime("%Y-%m-%d")},
            **{k: v for k, v in (("sucursal", suc), ("familia", fam), ("producto_contiene", producto)) if v},
        },
        "total_neto_a": _pesos(ta),
        "total_neto_b": _pesos(tb),
        "diferencia": _pesos(tb - ta),
        "variacion_pct": _var(ta, tb),
        "cantidad_a": round(float(da["CANTIDAD"].sum()), 2),
        "cantidad_b": round(float(db["CANTIDAD"].sum()), 2),
        "dias_con_ventas_a": int(da["FECHA"].nunique()),
        "dias_con_ventas_b": int(db["FECHA"].nunique()),
        "agrupado_por": agrupar_por,
        "orden": orden,
        "filas": [
            {
                "grupo": r.GRUPO,
                "neto_a": _pesos(r.NETO_A),
                "neto_b": _pesos(r.NETO_B),
                "diferencia": _pesos(r.DIF),
                "variacion_pct": _var(float(r.NETO_A), float(r.NETO_B)),
                "cantidad_a": round(float(r.CANTIDAD_A), 2),
                "cantidad_b": round(float(r.CANTIDAD_B), 2),
            }
            for r in m.head(n).itertuples(index=False)
        ],
        "filas_omitidas": max(0, len(m) - n),
    }


def ticket_promedio(desde, hasta, sucursal=None, familia=None, agrupar_por="ninguno") -> dict:
    df, boletas = _datos()
    d0, d1 = _fecha(desde, "desde"), _fecha(hasta, "hasta")
    suc, fam = _resolver_filtros(df, sucursal, familia)
    if boletas is None:
        raise ErrorHerramienta("El ticket promedio no está disponible (falta el resumen de ventas).")
    b = boletas[(boletas["ES_TOTAL"] == (0 if fam else 1))]
    b = b[(b["FECHA"] >= d0) & (b["FECHA"] <= d1)]
    if suc:
        b = b[b["SUCURSAL"] == suc]
    if fam:
        b = b[b["FAMILIA"] == fam]

    def _t(x):
        n = int(x["BOLETAS"].sum())
        return {"boletas": n, "neto": _pesos(x["NETO"].sum()), "ticket_promedio": int(float(x["NETO"].sum()) / n) if n else 0}

    out = {"filtro": _texto_filtro(d0, d1, suc, fam, None), **_t(b)}
    agrupar_por = agrupar_por or "ninguno"
    if agrupar_por != "ninguno" and not b.empty:
        if agrupar_por not in ("sucursal", "mes", "semana", "dia_semana"):
            raise ErrorHerramienta("agrupar_por debe ser ninguno, sucursal, mes, semana o dia_semana.")
        clave = _clave_grupo(b.assign(DESCRIPCION="", FAMILIA=b["FAMILIA"]), agrupar_por)
        out["agrupado_por"] = agrupar_por
        out["filas"] = [
            {"grupo": k, **_t(g)} for k, g in b.assign(GRUPO=clave).groupby("GRUPO", sort=True)
        ][:LIMITE_FILAS_MAX]
    return out


_FUNCIONES = {
    "catalogo": catalogo,
    "ventas": ventas,
    "comparar_periodos": comparar_periodos,
    "ticket_promedio": ticket_promedio,
}


def ejecutar_herramienta(nombre: str, args: Optional[dict]) -> dict:
    """Ejecuta una herramienta. Errores de parámetros vuelven como {'error': ...} para que Claude corrija."""
    fn = _FUNCIONES.get(nombre)
    if fn is None:
        return {"error": f"Herramienta desconocida: {nombre}"}
    try:
        return fn(**(args or {}))
    except ErrorHerramienta as e:
        return {"error": str(e)}
    except TypeError as e:
        return {"error": f"Parámetros inválidos: {e}"}
