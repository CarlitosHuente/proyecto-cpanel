"""
Consultas IA — herramientas de datos que Claude puede usar.

Claude NO escribe SQL ni ve la base: pide una de estas funciones con parámetros y recibe un
resultado agregado y acotado (pocas filas). Solo lectura. Fuentes (las mismas de las pantallas):
- ventas / comparar_periodos / catalogo: caché de ventas (`obtener_datos`) comercial (resumen de
  ventas, NETO del dashboard) o agrícola (canales BOLETAS / FACTURA / TRABAJADOR).
- ticket_promedio: boletas por día (resumen).
- ventas_por_horario: líneas cobradas con hora_pedid (`services/ventas_horario_service`).
- promociones: combos vs venta suelta (`services/promos_vs_individual_service`).

Montos: NETO en pesos chilenos sin IVA (igual que el dashboard).
"""

from __future__ import annotations

import unicodedata
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd

LIMITE_FILAS_MAX = 60

AGRUPACIONES = ["ninguno", "dia", "dia_semana", "semana", "mes", "anio", "sucursal", "familia", "producto"]
COMPARAR_GRUPOS = ["familia", "producto", "sucursal", "mes", "semana", "dia_semana"]
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


# ---------------------------------------------------------------------------
# Definición para Claude (JSON Schema)
# ---------------------------------------------------------------------------

EMPRESAS = ["comercial", "agricola"]
MAX_DIAS_HORARIO = 190  # líneas de venta en RAM: 13 meses ≈ 680 MB y 20 s

_EMPRESA = {
    "type": "string",
    "enum": EMPRESAS,
    "description": (
        "comercial (default) = sucursales/locales de Hacienda Huentelauquen Comercial. "
        "agricola = Agrícola Hacienda Huentelauquen; sus 'sucursales' son canales: BOLETAS, FACTURA, TRABAJADOR."
    ),
}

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
            "y de familias de la empresa indicada. Úsala si no conoces los nombres exactos o las fechas disponibles."
        ),
        "input_schema": {"type": "object", "properties": {"empresa": _EMPRESA}},
    },
    {
        "name": "ventas",
        "description": (
            "Ventas netas (sin IVA, pesos chilenos) y cantidades en un rango de fechas, con filtros "
            "opcionales y agrupación. Sirve para totales, rankings de productos, evolución por "
            "día/semana/mes y reparto por sucursal o familia. Para ventas por HORA usa ventas_por_horario."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "empresa": _EMPRESA,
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
            "contra el año pasado usa el MISMO rango de días en ambos años. agrupar_por=semana compara por "
            "número de semana ISO (como la pantalla Histórico Productos: producto vs año anterior)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "empresa": _EMPRESA,
                "a_desde": {"type": "string", "description": "Periodo A (base) desde YYYY-MM-DD."},
                "a_hasta": {"type": "string", "description": "Periodo A (base) hasta YYYY-MM-DD."},
                "b_desde": {"type": "string", "description": "Periodo B (actual) desde YYYY-MM-DD."},
                "b_hasta": {"type": "string", "description": "Periodo B (actual) hasta YYYY-MM-DD."},
                **_FILTROS,
                "agrupar_por": {"type": "string", "enum": COMPARAR_GRUPOS, "description": "Default familia. mes y semana comparan por número de mes/semana aunque los años sean distintos."},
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
            "considera solo lo vendido de esa familia en las boletas que la incluyen (igual que el dashboard). "
            "Con empresa=agricola cuenta documentos distintos (boletas/facturas) de la Agrícola."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "empresa": _EMPRESA,
                "desde": {"type": "string", "description": "YYYY-MM-DD"},
                "hasta": {"type": "string", "description": "YYYY-MM-DD"},
                "sucursal": _FILTROS["sucursal"],
                "familia": _FILTROS["familia"],
                "agrupar_por": {"type": "string", "enum": ["ninguno", "sucursal", "mes", "semana", "dia_semana"], "description": "Default ninguno."},
            },
            "required": ["desde", "hasta"],
        },
    },
    {
        "name": "ventas_por_horario",
        "description": (
            "Ventas por HORA del pedido (hora_pedid de cada boleta), igual que la pantalla 'Ventas por Horario': "
            "neto, boletas, cantidad, ticket promedio y % por hora, hora peak y, si se pide, cruce día de "
            "semana × hora o sucursal × hora. Filtros: empresa, sucursal, familia, producto y franja horaria. "
            "En la Comercial separa cada hora en unidades vendidas DENTRO de combos/promociones y unidades "
            "SUELTAS (según la receta de cada combo, boleta por boleta) y lista los combos vendidos en el filtro. "
            f"Rango máximo {MAX_DIAS_HORARIO} días (lee las líneas de venta, no el resumen)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "empresa": _EMPRESA,
                "desde": {"type": "string", "description": "YYYY-MM-DD"},
                "hasta": {"type": "string", "description": "YYYY-MM-DD"},
                **_FILTROS,
                "hora_desde": {"type": "integer", "description": "Hora inicial 0-23 (incluida). Ej. 13 para desde las 13:00."},
                "hora_hasta": {"type": "integer", "description": "Hora final 0-23 (incluida). Ej. 14 para hasta las 14:59."},
                "detalle": {
                    "type": "string",
                    "enum": ["hora", "dia_semana_hora", "sucursal_hora"],
                    "description": "hora (default) = 24 filas; dia_semana_hora = neto por día de semana y hora; sucursal_hora = neto por sucursal y hora.",
                },
            },
            "required": ["desde", "hasta"],
        },
    },
    {
        "name": "promociones",
        "description": (
            "Promoción vs venta individual (pantalla 'Promoción vs Individual', solo comercial): packs/combos "
            "vendidos, neto en combos, % de boletas con promo, ticket con y sin promo, por categoría "
            "(Empanadas, Néctar, Bebidas, Helados, Pizza) unidades en promo vs sueltas y precio efectivo, y ranking de combos. "
            "No filtra por hora: para promo vs suelta en una franja horaria usa ventas_por_horario."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "desde": {"type": "string", "description": "YYYY-MM-DD"},
                "hasta": {"type": "string", "description": "YYYY-MM-DD"},
                "sucursal": _FILTROS["sucursal"],
                "limite": {"type": "integer", "description": "Máximo de combos en el ranking (default 15)."},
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


def _empresa(v: Any) -> str:
    e = _fold(v or "comercial")
    if e.startswith("agri"):
        return "agricola"
    if e.startswith("comer") or not e:
        return "comercial"
    raise ErrorHerramienta(f"empresa debe ser una de {EMPRESAS}.")


def _datos(empresa: str = "comercial"):
    from utils.sheet_cache import obtener_boletas_comercial, obtener_datos

    if empresa == "agricola":
        df = obtener_datos("agricola", copiar=False)
        if df is not None and not df.empty:
            df = df[df["FECHA"] >= pd.Timestamp("2000-01-01")]  # hay filas con fecha vacía (1970)
            if "FAMILIA" in df.columns:
                df = df.assign(FAMILIA=df["FAMILIA"].fillna("(sin familia)"))
        return df, None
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

def catalogo(hoy: Optional[date] = None, empresa=None) -> dict:
    emp = _empresa(empresa)
    df, _ = _datos(emp)
    hoy = hoy or datetime.now().date()
    if df is None or df.empty:
        return {"empresa": emp, "hoy": hoy.isoformat(), "datos_desde": None, "datos_hasta": None, "sucursales": [], "familias": []}
    return {
        "empresa": emp,
        "hoy": hoy.isoformat(),
        "hoy_dia_semana": DIAS[hoy.weekday()],
        "datos_desde": df["FECHA"].min().strftime("%Y-%m-%d"),
        "datos_hasta": df["FECHA"].max().strftime("%Y-%m-%d"),
        "sucursales": _lista(df["SUCURSAL"]),
        "familias": _lista(df["FAMILIA"]),
        "nota": "Montos NETO sin IVA en pesos chilenos. 'datos_hasta' es el último día con ventas cargadas.",
    }


def ventas(desde, hasta, sucursal=None, familia=None, producto=None, agrupar_por="ninguno", orden="neto", limite=30,
           empresa=None) -> dict:
    emp = _empresa(empresa)
    df, _ = _datos(emp)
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
        "empresa": emp,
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
                      agrupar_por="familia", orden="caida", limite=25, empresa=None) -> dict:
    emp = _empresa(empresa)
    df, _ = _datos(emp)
    a0, a1 = _fecha(a_desde, "a_desde"), _fecha(a_hasta, "a_hasta")
    b0, b1 = _fecha(b_desde, "b_desde"), _fecha(b_hasta, "b_hasta")
    agrupar_por = agrupar_por or "familia"
    if agrupar_por not in COMPARAR_GRUPOS:
        raise ErrorHerramienta(f"agrupar_por debe ser uno de {COMPARAR_GRUPOS}.")
    suc, fam = _resolver_filtros(df, sucursal, familia)
    da = _filtrar(df, a0, a1, suc, fam, producto)
    db = _filtrar(df, b0, b1, suc, fam, producto)

    def _agr(d):
        if d.empty:
            return pd.DataFrame(columns=["GRUPO", "NETO", "CANTIDAD"])
        clave = _clave_grupo(d, agrupar_por)
        if agrupar_por == "mes":  # comparar mes con mes aunque sean años distintos
            clave = d["FECHA"].dt.month.map(lambda m: f"{m:02d}")
        elif agrupar_por == "semana":  # semana ISO N de un año vs semana N del otro
            clave = d["FECHA"].dt.isocalendar()["week"].astype(int).map(lambda w: f"S{w:02d}")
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

    if agrupar_por in ("mes", "semana"):  # series de tiempo: orden cronológico y completas (≤ 53 filas)
        m = m.sort_values("GRUPO")
        n = LIMITE_FILAS_MAX
    return {
        "empresa": emp,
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


def _ticket_agricola(desde, hasta, sucursal=None, familia=None, agrupar_por="ninguno") -> dict:
    df, _ = _datos("agricola")
    d0, d1 = _fecha(desde, "desde"), _fecha(hasta, "hasta")
    suc, fam = _resolver_filtros(df, sucursal, familia)
    if "N_BOLETA" not in df.columns:
        raise ErrorHerramienta("La Agrícola no tiene número de boleta cargado.")
    d = _filtrar(df, d0, d1, suc, fam)

    def _t(x):
        n = int(x["N_BOLETA"].nunique())
        neto = float(x["NETO"].sum())
        return {"boletas": n, "neto": _pesos(neto), "ticket_promedio": int(neto / n) if n else 0}

    out = {"empresa": "agricola", "filtro": _texto_filtro(d0, d1, suc, fam, None), **_t(d)}
    agrupar_por = agrupar_por or "ninguno"
    if agrupar_por != "ninguno" and not d.empty:
        if agrupar_por not in ("sucursal", "mes", "semana", "dia_semana"):
            raise ErrorHerramienta("agrupar_por debe ser ninguno, sucursal, mes, semana o dia_semana.")
        clave = _clave_grupo(d, agrupar_por)
        out["agrupado_por"] = agrupar_por
        out["filas"] = [{"grupo": k, **_t(g)} for k, g in d.assign(GRUPO=clave).groupby("GRUPO", sort=True)][:LIMITE_FILAS_MAX]
    return out


def ticket_promedio(desde, hasta, sucursal=None, familia=None, agrupar_por="ninguno", empresa=None) -> dict:
    if _empresa(empresa) == "agricola":
        return _ticket_agricola(desde, hasta, sucursal, familia, agrupar_por)
    df, boletas = _datos("comercial")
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


def _rango_horario(desde, hasta):
    d0, d1 = _fecha(desde, "desde"), _fecha(hasta, "hasta")
    if d1 < d0:
        raise ErrorHerramienta("'hasta' es anterior a 'desde'.")
    if (d1 - d0).days + 1 > MAX_DIAS_HORARIO:
        raise ErrorHerramienta(
            f"Rango demasiado largo ({(d1 - d0).days + 1} días); máximo {MAX_DIAS_HORARIO}. Divide la consulta."
        )
    return d0, d1


def _hora_param(v, campo):
    if v is None or v == "":
        return None
    try:
        h = int(v)
    except (TypeError, ValueError):
        raise ErrorHerramienta(f"'{campo}' debe ser una hora entera 0-23.")
    if not 0 <= h <= 23:
        raise ErrorHerramienta(f"'{campo}' debe estar entre 0 y 23.")
    return h


def _cargar_combos(d0, d1, sucursal=None) -> pd.DataFrame:
    """Líneas de combos (rubro PROMOCIÓN) del rango: el dashboard y el horario las excluyen."""
    from utils.db import get_db_connection

    sql = (
        "SELECT fecha, sucursal, n_comp, des_articu, cantidad, sub_rengl FROM ventas_comercial "
        "WHERE UPPER(TRIM(estado)) IN ('COBRADO', 'COBRADA', 'DESPACH./COBRADA') "
        "AND fecha >= %s AND fecha <= %s AND UPPER(rubro) LIKE 'PROMOC%%'"
    )
    params = [d0.strftime("%Y-%m-%d"), d1.strftime("%Y-%m-%d")]
    if sucursal:
        sql += " AND sucursal = %s"
        params.append(sucursal)
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        return pd.DataFrame(columns=["FECHA", "SUCURSAL", "N_BOLETA", "DESCRIPCION", "CANTIDAD", "SUB_RENGL"])
    c = pd.DataFrame(rows)
    c.columns = c.columns.str.upper()
    c = c.rename(columns={"N_COMP": "N_BOLETA", "DES_ARTICU": "DESCRIPCION"})
    c["FECHA"] = pd.to_datetime(c["FECHA"], errors="coerce")
    c["CANTIDAD"] = pd.to_numeric(c["CANTIDAD"], errors="coerce").fillna(0)
    c["SUB_RENGL"] = pd.to_numeric(c["SUB_RENGL"], errors="coerce").fillna(0)
    return c


def _separar_promo(df: pd.DataFrame, combos: pd.DataFrame) -> pd.DataFrame:
    """
    Agrega a cada línea de producto UNID_PROMO / UNID_SUELTA (y NETO_PROMO).
    Por boleta y categoría: unidades en combo = min(packs × receta, unidades vendidas de esa
    categoría en la boleta); se reparten proporcionalmente entre sus líneas. El POS registra la
    línea del combo y además cada producto que lo compone, en la misma boleta.
    """
    from services.promos_vs_individual_service import (
        CATEGORIAS, COMBOS_IGNORADOS, _fold as _fold_p, _mask_categoria, _receta_para_desc,
    )

    df = df.copy()
    df["FAMILIA_FOLD"] = df["FAMILIA"].map(_fold_p)
    df["DESC_FOLD"] = df["DESCRIPCION"].map(_fold_p)
    df["CAT"] = None
    for cat in CATEGORIAS:
        m = _mask_categoria(df, cat) & df["CAT"].isna()
        df.loc[m, "CAT"] = cat
    df["UNID_PROMO"] = 0.0
    df["BOLETA_CON_COMBO_SIN_RECETA"] = False
    clave = ["SUCURSAL", "FECHA", "N_BOLETA"]
    if not combos.empty:
        combos = combos.assign(RECETA=combos["DESCRIPCION"].map(lambda x: _receta_para_desc(_fold_p(x))))
        filas = []
        for r in combos.itertuples(index=False):
            if r.RECETA:
                for cat, u in r.RECETA.items():
                    filas.append((r.SUCURSAL, r.FECHA, r.N_BOLETA, cat, float(r.CANTIDAD) * float(u)))
        if filas:
            pu = pd.DataFrame(filas, columns=clave + ["CAT", "PROMO_U"]).groupby(clave + ["CAT"])["PROMO_U"].sum()
            tot = df[df["CAT"].notna()].groupby(clave + ["CAT"])["CANTIDAD"].sum()
            ratio = (pu.reindex(tot.index).fillna(0) / tot).clip(upper=1).fillna(0).rename("RATIO")
            df = df.merge(ratio.reset_index(), on=clave + ["CAT"], how="left")
            df["UNID_PROMO"] = df["CANTIDAD"] * df["RATIO"].fillna(0)
            df = df.drop(columns=["RATIO"])
        ignorado = combos["DESCRIPCION"].map(lambda x: _fold_p(x) in COMBOS_IGNORADOS)
        sin_rec = combos[combos["RECETA"].isna() & ~ignorado][clave].drop_duplicates()
        if not sin_rec.empty:
            df = df.merge(sin_rec.assign(_SR=True), on=clave, how="left")
            df["BOLETA_CON_COMBO_SIN_RECETA"] = df["_SR"].eq(True)
            df = df.drop(columns=["_SR"])
    df["UNID_SUELTA"] = df["CANTIDAD"] - df["UNID_PROMO"]
    df["NETO_PROMO"] = df["NETO"] * (df["UNID_PROMO"] / df["CANTIDAD"].where(df["CANTIDAD"] != 0)).fillna(0)
    return df


def ventas_por_horario(desde, hasta, sucursal=None, familia=None, producto=None, detalle="hora", empresa=None,
                       hora_desde=None, hora_hasta=None) -> dict:
    from services.ventas_horario_service import _cargar_lineas

    emp = _empresa(empresa)
    d0, d1 = _rango_horario(desde, hasta)
    detalle = detalle or "hora"
    if detalle not in ("hora", "dia_semana_hora", "sucursal_hora"):
        raise ErrorHerramienta("detalle debe ser hora, dia_semana_hora o sucursal_hora.")
    base, _ = _datos(emp)  # solo para validar nombres
    suc, fam = _resolver_filtros(base, sucursal, familia)
    h0, h1 = _hora_param(hora_desde, "hora_desde"), _hora_param(hora_hasta, "hora_hasta")
    if h0 is not None and h1 is not None and h1 < h0:
        raise ErrorHerramienta("'hora_hasta' es anterior a 'hora_desde'.")
    df = _cargar_lineas(emp, suc, d0.strftime("%Y-%m-%d"), d1.strftime("%Y-%m-%d"))
    if not df.empty and (h0 is not None or h1 is not None):
        lo, hi = (h0 if h0 is not None else 0), (h1 if h1 is not None else 23)
        df = df[df["HORA"].notna() & df["HORA"].between(lo, hi)]
    con_promo = emp == "comercial" and not df.empty
    if con_promo:  # antes de filtrar familia/producto: el reparto se hace con la boleta completa
        combos = _cargar_combos(d0, d1, suc)
        df = _separar_promo(df, combos)
    if not df.empty:
        if fam:
            df = df[df["FAMILIA"].astype(str) == fam]
        if producto:
            df = df[df["DESCRIPCION"].astype(str).str.contains(producto, case=False, na=False, regex=False)]
    filtro = _texto_filtro(d0, d1, suc, fam, producto)
    if h0 is not None or h1 is not None:
        filtro["franja"] = f"{(h0 or 0):02d}:00–{(h1 if h1 is not None else 23):02d}:59"
    out: Dict[str, Any] = {"empresa": emp, "filtro": filtro, "detalle": detalle}
    con_promo = con_promo and not df.empty
    if df.empty:
        out.update({"total_neto": 0, "total_boletas": 0, "filas": [], "nota": "Sin ventas en el filtro."})
        return out

    bol_col = "N_BOLETA" if "N_BOLETA" in df.columns else None

    def _bol(x):
        return int(x[bol_col].nunique()) if bol_col else 0

    total = float(df["NETO"].sum())
    con = df[df["HORA"].notna()].copy()
    con["HORA"] = con["HORA"].astype(int)
    sin = df[df["HORA"].isna()]
    out.update({
        "total_neto": _pesos(total),
        "total_boletas": _bol(df),
        "total_cantidad": round(float(df["CANTIDAD"].sum()), 2),
        "dias_con_ventas": int(df["FECHA"].nunique()),
        "sin_hora": {"neto": _pesos(sin["NETO"].sum()), "boletas": _bol(sin)} if not sin.empty else None,
    })
    if con.empty:
        out["filas"] = []
        return out

    por_h = con.groupby("HORA")
    filas = []
    for h, g in por_h:
        n, b = float(g["NETO"].sum()), _bol(g)
        fila = {
            "hora": f"{h:02d}:00",
            "neto": _pesos(n),
            "boletas": b,
            "cantidad": round(float(g["CANTIDAD"].sum()), 2),
            "ticket_promedio": int(n / b) if b else 0,
            "pct_neto": round(n / total * 100, 1) if total else 0.0,
        }
        if con_promo:
            fila["unid_en_combo"] = round(float(g["UNID_PROMO"].sum()), 2)
            fila["unid_sueltas"] = round(float(g["UNID_SUELTA"].sum()), 2)
        filas.append(fila)
    pico = max(filas, key=lambda r: r["neto"])
    out["hora_peak"] = {"hora": pico["hora"], "neto": pico["neto"], "pct_neto": pico["pct_neto"]}
    out["por_hora"] = filas

    if con_promo:
        u_tot = float(df["CANTIDAD"].sum())
        u_pro = float(df["UNID_PROMO"].sum())
        boletas_filtro = df[["SUCURSAL", "FECHA", "N_BOLETA"]].drop_duplicates()
        cmb = combos.merge(boletas_filtro, on=["SUCURSAL", "FECHA", "N_BOLETA"]) if not combos.empty else combos
        if not cmb.empty:
            from services.promos_vs_individual_service import _fold as _fold_p, _receta_para_desc
            cg = cmb.groupby("DESCRIPCION").agg(packs=("CANTIDAD", "sum"), sub=("SUB_RENGL", "sum")).reset_index()
            cg = cg.sort_values("packs", ascending=False)
            lista_combos = [
                {
                    "combo": str(r.DESCRIPCION).strip(),
                    "packs": round(float(r.packs), 2),
                    "neto_combo": _pesos(float(r.sub) / 1.19),
                    "receta": _receta_para_desc(_fold_p(r.DESCRIPCION)),
                }
                for r in cg.head(15).itertuples(index=False)
            ]
        else:
            lista_combos = []
        u_sr = float(df.loc[df["BOLETA_CON_COMBO_SIN_RECETA"], "UNID_SUELTA"].sum())
        out["promo_vs_suelta"] = {
            "unidades_total": round(u_tot, 2),
            "unidades_en_combo": round(u_pro, 2),
            "unidades_sueltas": round(u_tot - u_pro, 2),
            "pct_en_combo": round(u_pro / u_tot * 100, 1) if u_tot else 0.0,
            "neto_lista_en_combo": _pesos(df["NETO_PROMO"].sum()),
            "combos_en_estas_boletas": lista_combos,
            "unidades_sueltas_en_boletas_con_combo_sin_receta": round(u_sr, 2),
            "nota": (
                "unidades_total incluye las que van dentro de combos (el POS registra cada producto del combo "
                "y además la línea del combo). En combo = según receta del combo en la misma boleta. "
                "Si unidades_sueltas_en_boletas_con_combo_sin_receta > 0, parte de esas 'sueltas' podría ser "
                "de un combo sin receta cargada: adviértelo."
            ),
        }

    if detalle == "dia_semana_hora":
        con["DIA"] = con["FECHA"].dt.weekday
        piv = con.pivot_table(index="DIA", columns="HORA", values="NETO", aggfunc="sum", fill_value=0)
        dias_n = con.groupby("DIA")["FECHA"].nunique()
        out["dia_semana_hora"] = [
            {
                "dia": DIAS[int(d)],
                "dias_en_rango": int(dias_n.get(d, 0)),
                "neto_por_hora": {f"{int(h):02d}": _pesos(v) for h, v in row.items() if v},
            }
            for d, row in piv.iterrows()
        ]
        out["nota"] = "neto_por_hora es el total del rango; divide por dias_en_rango para el promedio de un día."
    elif detalle == "sucursal_hora":
        piv = con.pivot_table(index="SUCURSAL", columns="HORA", values="NETO", aggfunc="sum", fill_value=0)
        out["sucursal_hora"] = [
            {"sucursal": str(sc), "neto_por_hora": {f"{int(h):02d}": _pesos(v) for h, v in row.items() if v}}
            for sc, row in piv.iterrows()
        ]
    return out


def promociones(desde, hasta, sucursal=None, limite=15) -> dict:
    from services.promos_vs_individual_service import calcular_promos_vs_individual

    d0, d1 = _rango_horario(desde, hasta)
    base, _ = _datos("comercial")
    suc = _resolver(sucursal, _lista(base["SUCURSAL"]), "Sucursal") if sucursal else None
    r = calcular_promos_vs_individual(suc or "TODAS", d0.strftime("%Y-%m-%d"), d1.strftime("%Y-%m-%d"))
    n = _limite(limite, 15)
    ranking = sorted(r.get("ranking_combos") or [], key=lambda x: -float(x.get("neto") or 0))
    return {
        "filtro": _texto_filtro(d0, d1, suc, None, None),
        "kpis": r.get("kpis"),
        "por_categoria": r.get("por_categoria"),
        "ranking_combos": [
            {k: c.get(k) for k in ("descripcion", "packs", "neto", "pct_mix", "precio_bruto_prom", "unidades")}
            for c in ranking[:n]
        ],
        "combos_omitidos": max(0, len(ranking) - n),
        "combos_sin_receta": len(r.get("sin_receta") or []),
        "nota": (
            "neto_promo = lo cobrado en combos (sin IVA). pct_promo de cada categoría = unidades vendidas dentro "
            "de combos / total. precio_efectivo_* en pesos brutos por unidad."
        ),
    }


_FUNCIONES = {
    "catalogo": catalogo,
    "ventas": ventas,
    "comparar_periodos": comparar_periodos,
    "ticket_promedio": ticket_promedio,
    "ventas_por_horario": ventas_por_horario,
    "promociones": promociones,
}


_CON_EMPRESA = {"catalogo", "ventas", "comparar_periodos", "ticket_promedio", "ventas_por_horario"}


def ejecutar_herramienta(nombre: str, args: Optional[dict], empresa_defecto: Optional[str] = None) -> dict:
    """Ejecuta una herramienta. Errores de parámetros vuelven como {'error': ...} para que Claude corrija.
    empresa_defecto: la empresa elegida en la pantalla; se usa si Claude no indica otra."""
    fn = _FUNCIONES.get(nombre)
    if fn is None:
        return {"error": f"Herramienta desconocida: {nombre}"}
    args = dict(args or {})
    if empresa_defecto and nombre in _CON_EMPRESA and not args.get("empresa"):
        args["empresa"] = empresa_defecto
    try:
        return fn(**args)
    except ErrorHerramienta as e:
        return {"error": str(e)}
    except TypeError as e:
        return {"error": f"Parámetros inválidos: {e}"}
