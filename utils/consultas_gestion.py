"""
Consultas IA — herramientas de gestión para Proyectos (solo lectura).

Usan el mismo motor que el Informe Gerencial (`routes.contab_routes.calcular_matriz_gestion`):
mayor contable por centro de costo + prorrateos (Servicios Generales, cuentas globales y
traslado de la fábrica de empanadas desde Costanera a las sucursales según venta de empanadas).

Signo: el mayor se lee como SALDO_REAL = (HABER − DEBE): ingresos positivos, gastos negativos.
Requiere contexto de Flask (lee prorrateos.json desde UPLOAD_FOLDER_CONTAB).
"""

from __future__ import annotations

import ast
import operator
from typing import Any, Dict, List, Optional

import pandas as pd

MAX_MESES = 12
CC_EXCLUIDOS_DEFECTO = ("ADMINISTRACION", "ADMINISTRACIÓN")

_PERIODO = {"type": "string", "description": "Mes YYYY-MM."}

HERRAMIENTAS_GESTION: List[dict] = [
    {
        "name": "estado_resultados",
        "description": (
            "Estado de resultados de gestión por centro de costo (sucursal) desde el mayor contable, "
            "igual que el Informe Gerencial: ingresos, costo directo, margen, gastos fijos locales, "
            "gastos de administración y ventas, resultado operacional. Por defecto aplica los prorrateos "
            "(Servicios Generales y fábrica de empanadas) y excluye el centro Administración. "
            "Montos en pesos: ingresos positivos, gastos negativos. Incluye cuánto costo de fábrica "
            "absorbió cada sucursal. El mayor tiene un desfase de ~1 mes."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "desde_mes": _PERIODO,
                "hasta_mes": _PERIODO,
                "centro_costo": {"type": "string", "description": "Opcional: un centro (ej. Costanera). Omitir = todos."},
                "con_prorrateos": {"type": "boolean", "description": "Default true. false = resultado directo de cada centro, sin repartir SG ni fábrica."},
                "por_mes": {"type": "boolean", "description": "Default false (suma el rango). true = una columna por mes (solo con centro_costo)."},
                "incluir_administracion": {"type": "boolean", "description": "Default false."},
            },
            "required": ["desde_mes", "hasta_mes"],
        },
    },
    {
        "name": "detalle_cuentas",
        "description": (
            "Cuentas contables (gastos e ingresos) de un centro de costo en un rango de meses, ordenadas por "
            "monto absoluto. Muestra qué parte viene de prorrateos (nombre con '(Absorbido Fca)' = costo de "
            "fábrica recibido). Úsala para ver de qué se compone un gasto (arriendo, sueldos, etc.)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "desde_mes": _PERIODO,
                "hasta_mes": _PERIODO,
                "centro_costo": {"type": "string"},
                "con_prorrateos": {"type": "boolean", "description": "Default true."},
                "solo_gastos": {"type": "boolean", "description": "Default false."},
                "limite": {"type": "integer", "description": "Máx. filas (default 30)."},
            },
            "required": ["desde_mes", "hasta_mes", "centro_costo"],
        },
    },
    {
        "name": "fabrica_empanadas",
        "description": (
            "Fábrica de empanadas (funciona en el local de Costanera): por mes, empanadas elaboradas, costo "
            "total de fábrica (centro Fca de Empanadas + parte de las cuentas de Costanera que se traslada), "
            "costo por empanada, % de cada cuenta de Costanera que se considera de fábrica, y cómo se reparte "
            "el costo entre sucursales (según su venta de empanadas, cuenta 4101004)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"desde_mes": _PERIODO, "hasta_mes": _PERIODO},
            "required": ["desde_mes", "hasta_mes"],
        },
    },
    {
        "name": "calcular",
        "description": (
            "Calculadora exacta para simulaciones. Recibe una lista de pasos {nombre, expresion}; cada expresión "
            "usa números, + - * / ( ), y nombres de pasos anteriores. Usa SIEMPRE esta herramienta para las "
            "cuentas de un escenario (no calcules de memoria). Ej.: [{nombre:'arriendo_fab', expresion:'2500000*0.3'}, "
            "{nombre:'resultado', expresion:'ventas - arriendo_fab'}]."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pasos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"nombre": {"type": "string"}, "expresion": {"type": "string"}},
                        "required": ["nombre", "expresion"],
                    },
                }
            },
            "required": ["pasos"],
        },
    },
]


class ErrorGestion(ValueError):
    pass


def _fold(s: Any) -> str:
    import unicodedata

    t = unicodedata.normalize("NFD", str(s or "").strip().lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn" and c.isalnum())


def _periodos(desde_mes: str, hasta_mes: str) -> List[str]:
    try:
        a = pd.Period(str(desde_mes)[:7], freq="M")
        b = pd.Period(str(hasta_mes)[:7], freq="M")
    except Exception:
        raise ErrorGestion("Los meses deben ser YYYY-MM.")
    if b < a:
        raise ErrorGestion("'hasta_mes' es anterior a 'desde_mes'.")
    pers = [str(p) for p in pd.period_range(a, b, freq="M")]
    if len(pers) > MAX_MESES:
        raise ErrorGestion(f"Máximo {MAX_MESES} meses por consulta.")
    return pers


def _config():
    from routes.contab_routes import cargar_prorrateos

    pr = cargar_prorrateos()
    return {k: pr.get(k, {}) for k in ("config_cuentas", "reglas_mensuales", "fabrica_empanadas")}


def _mayor() -> pd.DataFrame:
    from utils.sheet_cache import obtener_datos

    df = obtener_datos("mayor")
    if df is None or df.empty:
        raise ErrorGestion("No hay mayor contable cargado (Contab → Archivos).")
    df = df.copy()
    df["FECHA"] = pd.to_datetime(df["FECHA"], errors="coerce")
    df["SALDO_REAL"] = (pd.to_numeric(df["DEBE"], errors="coerce").fillna(0)
                        - pd.to_numeric(df["HABER"], errors="coerce").fillna(0)) * -1
    df["PERIODO_STR"] = df["FECHA"].dt.strftime("%Y-%m")
    for c in ("CENTRO COSTO", "CUENTA", "NOMBRE"):
        df[c] = df[c].astype(str).str.strip()
    excluir = ["COMPROBANTE DE APERTURA", "COMPROBANTE DE CIERRE", "COMPROBANTE DE REGULARIZACIÓN"]
    if "CONCEPTO" in df.columns:
        df = df[~df["CONCEPTO"].astype(str).str.upper().isin(excluir)]
    return df[df["CUENTA"].str.startswith(("3", "4"))]


def _matriz(pers: List[str], con_prorrateos: bool):
    """DataFrame procesado (mes a mes, como el Informe Gerencial) + meses sin datos."""
    from routes.contab_routes import calcular_matriz_gestion

    df = _mayor()
    cfg = _config()
    partes, sin_datos = [], []
    for per in pers:
        d = df[df["PERIODO_STR"] == per]
        if d.empty:
            sin_datos.append(per)
            continue
        partes.append(calcular_matriz_gestion(d.copy(), per, con_prorrateos, con_prorrateos, cfg))
    ultimo = df["PERIODO_STR"].dropna().max()
    if not partes:
        raise ErrorGestion(f"El mayor no tiene movimientos en {pers[0]}–{pers[-1]}. Último mes cargado: {ultimo}.")
    return pd.concat(partes, ignore_index=True), sin_datos, ultimo


def _resolver_cc(nombre: Optional[str], disponibles: List[str]) -> Optional[str]:
    if not nombre:
        return None
    f = _fold(nombre)
    exactos = [c for c in disponibles if _fold(c) == f]
    if exactos:
        return exactos[0]
    parciales = [c for c in disponibles if f and (f in _fold(c) or _fold(c) in f)]
    if len(parciales) == 1:
        return parciales[0]
    raise ErrorGestion(f"Centro de costo '{nombre}' no existe. Opciones: {', '.join(disponibles)}.")


def _excluir_adm(df: pd.DataFrame, incluir: bool) -> pd.DataFrame:
    if incluir:
        return df
    return df[~df["CENTRO COSTO"].str.upper().isin(CC_EXCLUIDOS_DEFECTO)]


def _pesos(x) -> int:
    return int(round(float(x)))


def _lineas_eerr(df_final: pd.DataFrame, columnas: List[str]) -> List[dict]:
    from routes.contab_routes import _armar_reporte_contab, cargar_clasificaciones
    from utils.gestion_estructura import armar_macros_data_cc

    data_clasif = cargar_clasificaciones()
    macros = armar_macros_data_cc(df_final, data_clasif, columnas)
    return _armar_reporte_contab(macros, columnas, data_clasif)


def estado_resultados(desde_mes, hasta_mes, centro_costo=None, con_prorrateos=True, por_mes=False,
                      incluir_administracion=False) -> dict:
    pers = _periodos(desde_mes, hasta_mes)
    con_prorrateos = con_prorrateos is not False
    df, sin_datos, ultimo = _matriz(pers, con_prorrateos)
    df = _excluir_adm(df, bool(incluir_administracion))
    centros = sorted(c for c in df["CENTRO COSTO"].dropna().unique() if c and c.lower() != "nan")
    cc = _resolver_cc(centro_costo, centros)

    out: Dict[str, Any] = {
        "meses": pers,
        "meses_sin_datos_en_mayor": sin_datos,
        "ultimo_mes_en_mayor": ultimo,
        "con_prorrateos": con_prorrateos,
        "administracion_excluida": not incluir_administracion,
        "nota": "Pesos chilenos. Ingresos positivos, gastos negativos. Resultado = suma de las líneas.",
    }

    if por_mes and cc:
        d = df[df["CENTRO COSTO"] == cc].assign(**{"CENTRO COSTO": df.loc[df["CENTRO COSTO"] == cc, "PERIODO_STR"]})
        cols = [p for p in pers if p not in sin_datos]
        rep = _lineas_eerr(d, cols)
        out["centro_costo"] = cc
        out["lineas_por_mes"] = [
            {"linea": l["titulo"], **{p: _pesos(l["totales_cc"].get(p, 0)) for p in cols}} for l in rep
        ]
        return out

    rep = _lineas_eerr(df, centros)
    cols = [cc] if cc else centros
    out["centros"] = cols
    out["lineas"] = [{"linea": l["titulo"], **{c: _pesos(l["totales_cc"].get(c, 0)) for c in cols}} for l in rep]

    absorb = df[df["NOMBRE"].str.contains(r"\(Absorbido Fca\)", regex=True, na=False)]
    if not absorb.empty:
        a = absorb.groupby("CENTRO COSTO")["SALDO_REAL"].sum()
        out["costo_fabrica_absorbido"] = {c: _pesos(a.get(c, 0)) for c in cols if c in a.index}
    if cc:
        g = df[df["CENTRO COSTO"] == cc]
        grupos = []
        for l in rep:
            for gr in l.get("grupos") or []:
                v = float((gr.get("totales_cc") or {}).get(cc, 0))
                if abs(v) >= 1:
                    grupos.append({"linea": l["titulo"], "grupo": gr.get("nombre"), "monto": _pesos(v)})
        out["grupos_del_centro"] = sorted(grupos, key=lambda x: -abs(x["monto"]))[:25]
        out["total_centro"] = _pesos(g["SALDO_REAL"].sum())
    return out


def detalle_cuentas(desde_mes, hasta_mes, centro_costo, con_prorrateos=True, solo_gastos=False, limite=30) -> dict:
    pers = _periodos(desde_mes, hasta_mes)
    con_prorrateos = con_prorrateos is not False
    df, sin_datos, ultimo = _matriz(pers, con_prorrateos)
    centros = sorted(c for c in df["CENTRO COSTO"].dropna().unique() if c and c.lower() != "nan")
    cc = _resolver_cc(centro_costo, centros)
    d = df[df["CENTRO COSTO"] == cc]
    if solo_gastos:
        d = d[d["CUENTA"].str.startswith("3")]
    g = d.groupby(["CUENTA", "NOMBRE"])["SALDO_REAL"].sum().reset_index()
    g = g[g["SALDO_REAL"].abs() >= 1]
    g = g.reindex(g["SALDO_REAL"].abs().sort_values(ascending=False).index)
    try:
        n = max(1, min(int(limite or 30), 60))
    except (TypeError, ValueError):
        n = 30
    return {
        "centro_costo": cc,
        "meses": pers,
        "meses_sin_datos_en_mayor": sin_datos,
        "ultimo_mes_en_mayor": ultimo,
        "con_prorrateos": con_prorrateos,
        "total": _pesos(d["SALDO_REAL"].sum()),
        "cuentas": [{"cuenta": r.CUENTA, "nombre": r.NOMBRE, "monto": _pesos(r.SALDO_REAL)} for r in g.head(n).itertuples(index=False)],
        "cuentas_omitidas": max(0, len(g) - n),
    }


def fabrica_empanadas(desde_mes, hasta_mes) -> dict:
    pers = _periodos(desde_mes, hasta_mes)
    cfg = _config()
    fab = cfg.get("fabrica_empanadas") or {}
    costanera_pct = fab.get("costanera_prorrateos", {})
    costeo = fab.get("costeo_periodos", {})
    df = _mayor()
    nombres = df.drop_duplicates("CUENTA").set_index("CUENTA")["NOMBRE"].to_dict()
    procesado, sin_datos, ultimo = _matriz(pers, True)

    def _regla(per):
        if per in costanera_pct:
            return costanera_pct[per]
        ants = [p for p in costanera_pct if p < per]
        return costanera_pct[max(ants)] if ants else {}

    meses = []
    for per in pers:
        if per in sin_datos:
            meses.append({"mes": per, "sin_datos_en_mayor": True})
            continue
        d = df[df["PERIODO_STR"] == per]
        p = procesado[procesado["PERIODO_STR"] == per]
        fca_directo = float(d[d["CENTRO COSTO"].str.lower().str.contains("fca|fabrica", regex=True)]["SALDO_REAL"].sum())
        absorb = p[p["NOMBRE"].str.contains(r"\(Absorbido Fca\)", regex=True, na=False)]
        total_fab = float(absorb["SALDO_REAL"].sum())
        desde_costanera = total_fab - fca_directo
        emp = d[d["CUENTA"] == "4101004"].groupby("CENTRO COSTO")["SALDO_REAL"].sum()
        emp = emp[emp > 0]
        reparto = {c: round(float(v / emp.sum() * 100), 1) for c, v in emp.items()} if emp.sum() else {}
        elab = float((costeo.get(per) or {}).get("empanadas_elaboradas") or 0)
        meses.append({
            "mes": per,
            "empanadas_elaboradas": int(elab) if elab else None,
            "costo_fabrica_total": _pesos(total_fab),
            "de_centro_fca_empanadas": _pesos(fca_directo),
            "trasladado_desde_costanera": _pesos(desde_costanera),
            "costo_por_empanada": _pesos(total_fab / elab) if elab else None,
            "reparto_pct_por_venta_empanadas": reparto,
            "absorbido_por_centro": {c: _pesos(v) for c, v in absorb.groupby("CENTRO COSTO")["SALDO_REAL"].sum().items()},
            "pct_cuentas_costanera_a_fabrica": {nombres.get(k, k): v for k, v in _regla(per).items() if v},
        })
    return {
        "meses": meses,
        "ultimo_mes_en_mayor": ultimo,
        "nota": (
            "Costos negativos. El traslado solo ocurre en meses con movimiento en la cuenta 3101002. "
            "pct_cuentas_costanera_a_fabrica = fracción de cada cuenta de Costanera que se considera fábrica "
            "(el resto queda como costo del punto de venta Costanera)."
        ),
    }


_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _eval(nodo, vars_: Dict[str, float]) -> float:
    if isinstance(nodo, ast.Expression):
        return _eval(nodo.body, vars_)
    if isinstance(nodo, ast.Constant) and isinstance(nodo.value, (int, float)):
        return float(nodo.value)
    if isinstance(nodo, ast.Name):
        if nodo.id not in vars_:
            raise ErrorGestion(f"'{nodo.id}' no está definido en pasos anteriores.")
        return vars_[nodo.id]
    if isinstance(nodo, ast.BinOp) and type(nodo.op) in _OPS:
        a, b = _eval(nodo.left, vars_), _eval(nodo.right, vars_)
        if isinstance(nodo.op, ast.Div) and b == 0:
            raise ErrorGestion("División por cero.")
        return _OPS[type(nodo.op)](a, b)
    if isinstance(nodo, ast.UnaryOp) and type(nodo.op) in _OPS:
        return _OPS[type(nodo.op)](_eval(nodo.operand, vars_))
    raise ErrorGestion("Solo se permiten números, nombres de pasos anteriores y + - * / ( ).")


def calcular(pasos) -> dict:
    if not isinstance(pasos, list) or not pasos:
        raise ErrorGestion("'pasos' debe ser una lista de {nombre, expresion}.")
    if len(pasos) > 60:
        raise ErrorGestion("Máximo 60 pasos.")
    vars_: Dict[str, float] = {}
    res = []
    for p in pasos:
        nombre = str((p or {}).get("nombre") or "").strip()
        expr = str((p or {}).get("expresion") or "").strip()
        if not nombre.isidentifier():
            raise ErrorGestion(f"Nombre inválido: {nombre!r} (usa letras, números y _).")
        try:
            arbol = ast.parse(expr, mode="eval")
        except SyntaxError:
            raise ErrorGestion(f"Expresión inválida en '{nombre}': {expr}")
        v = _eval(arbol, vars_)
        vars_[nombre] = v
        res.append({"nombre": nombre, "expresion": expr, "valor": round(v, 4)})
    return {"resultados": res}


FUNCIONES_GESTION = {
    "estado_resultados": estado_resultados,
    "detalle_cuentas": detalle_cuentas,
    "fabrica_empanadas": fabrica_empanadas,
    "calcular": calcular,
}


def ejecutar_gestion(nombre: str, args: Optional[dict]) -> dict:
    fn = FUNCIONES_GESTION.get(nombre)
    if fn is None:
        return {"error": f"Herramienta desconocida: {nombre}"}
    try:
        return fn(**(args or {}))
    except ErrorGestion as e:
        return {"error": str(e)}
    except TypeError as e:
        return {"error": f"Parámetros inválidos: {e}"}
