"""
Consultas IA — conversación con Claude (API de Anthropic) usando las herramientas de
`utils/consultas_datos.py`.

Flujo: pregunta → Claude decide qué herramientas llamar → la app las ejecuta (solo lectura,
datos agregados) → Claude redacta el reporte en markdown.

Sin ANTHROPIC_API_KEY (o con CONSULTAS_SIMULAR=1) funciona en **modo simulación**: un
intérprete simple de la pregunta llama las mismas herramientas y arma un reporte, sin costo.
Sirve para probar la pantalla y los datos mientras no hay créditos de API.

Variables de entorno:
  ANTHROPIC_API_KEY         clave de la consola (platform.claude.com)
  CONSULTAS_MODELO          default claude-sonnet-5-5
  CONSULTAS_SIMULAR         1 = forzar simulación aunque haya clave
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import requests

from utils.consultas_datos import HERRAMIENTAS, catalogo, comparar_periodos, ejecutar_herramienta, ticket_promedio, ventas

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
MODELO_DEFAULT = "claude-sonnet-5-5"
MAX_VUELTAS = 16         # llamadas a herramientas por pregunta (consulta rápida)
MAX_TOKENS_RESPUESTA = 2500
TIMEOUT_SEG = 120

# USD por millón de tokens (platform.claude.com/docs/en/about-claude/pricing, 2026-11).
# Escritura de caché: 1,25 × entrada (caché de 5 minutos).
PRECIOS = {
    "claude-opus-5-5": {"in": 4.00, "out": 20.00, "cache_read": 0.20},
    "claude-sonnet-5-5": {"in": 2.00, "out": 10.00, "cache_read": 0.10},
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50, "cache_read": 0.01},
}


def _zona_chile_hoy() -> date:
    try:
        import pytz

        return datetime.now(pytz.timezone("America/Santiago")).date()
    except Exception:
        return date.today()


def configuracion() -> dict:
    clave = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    simular = (os.environ.get("CONSULTAS_SIMULAR") or "").strip().lower() in ("1", "true", "si", "sí", "yes")
    modelo = (os.environ.get("CONSULTAS_MODELO") or MODELO_DEFAULT).strip()
    return {"clave": clave, "modelo": modelo, "simulacion": simular or not clave}


def costo_usd(modelo: str, uso: Dict[str, int]) -> float:
    p = PRECIOS.get(modelo) or PRECIOS[MODELO_DEFAULT]
    entrada = uso.get("input_tokens", 0) * p["in"]
    escritura = uso.get("cache_creation_input_tokens", 0) * p["in"] * 1.25
    lectura = uso.get("cache_read_input_tokens", 0) * p["cache_read"]
    salida = uso.get("output_tokens", 0) * p["out"]
    return round((entrada + escritura + lectura + salida) / 1_000_000, 6)


EMPRESAS_NOMBRE = {
    "comercial": "Hacienda Huentelauquen Comercial (locales/sucursales)",
    "agricola": "Agrícola Hacienda Huentelauquen (canales BOLETAS, FACTURA y TRABAJADOR en vez de sucursales)",
}


def _instrucciones(hoy: date, cat: dict, empresa: str = "comercial") -> str:
    otra = "agricola" if empresa == "comercial" else "comercial"
    return f"""Eres el analista de ventas de Huentelauquen (empresa chilena de empanadas, quesos y productos).
Respondes preguntas del directorio sobre las ventas de la empresa.

EMPRESA SELECCIONADA EN LA PANTALLA: {EMPRESAS_NOMBRE[empresa]}.
Todas las herramientas usan esta empresa por defecto. Usa empresa={otra} solo si la pregunta pide explícitamente la otra empresa, y dilo en la respuesta.

Hoy es {DIAS_ES[hoy.weekday()]} {hoy.isoformat()} (hora de Chile).
Ventas cargadas desde {cat.get('datos_desde')} hasta {cat.get('datos_hasta')} (último día con datos; lo posterior aún no se sube).
{'Canales' if empresa == 'agricola' else 'Sucursales'}: {', '.join(cat.get('sucursales') or [])}.
Familias: {', '.join(cat.get('familias') or [])}.

Qué datos tienes (herramientas):
- ventas / comparar_periodos: totales, rankings y comparativos por día, semana, mes, año, día de semana, sucursal, familia o producto. Con empresa=agricola, ventas de la Agrícola (canales BOLETAS, FACTURA, TRABAJADOR).
- comparar_periodos con agrupar_por=semana: evolución semanal de un producto o familia contra el año anterior (como Histórico Productos).
- ticket_promedio: boletas y ticket promedio (en la Agrícola, por documento).
- ventas_por_horario: venta por hora del día, hora peak, día de semana × hora, sucursal × hora (como Ventas por Horario), con franja horaria opcional (hora_desde/hora_hasta). En la Comercial separa unidades dentro de combos vs sueltas por hora y lista los combos vendidos en esas boletas.
- promociones: combos vs venta suelta, % de empanadas en promo, ticket con y sin promo (como Promoción vs Individual). Solo Comercial.

Reglas:
- Usa SIEMPRE las herramientas para obtener cifras. Nunca inventes ni estimes números que no vengan de ellas.
- Montos: ventas NETAS sin IVA, en pesos chilenos, sin decimales y con punto de miles (ej. $1.234.567). Porcentajes con 1 decimal.
- "Semana pasada" = lunes a domingo de la semana anterior a hoy. "Este año / lo que va del año" = desde el 1 de enero hasta el último día con datos.
- Comparativos año contra año: compara el MISMO rango de días (ej. 1-ene al último día con datos de este año vs. el mismo rango del año anterior), salvo que pidan otra cosa. Indica los rangos usados.
- Si el periodo pedido pasa del último día con datos, adviértelo (puede haber ventas sin cargar).
- Revisa "dias_con_ventas" (y dias_con_ventas_a / _b al comparar). Si un periodo tiene notoriamente menos días con ventas que el otro o que los días del rango, advierte que pueden faltar archivos por subir y que la variación puede estar distorsionada; si es posible, compara también el promedio diario (neto / días con ventas).
- Si piden algo que no está en estos datos (costos, márgenes, clientes, stock), dilo con claridad.
- "Comercial" y "Agrícola" son empresas distintas: no sumes sus ventas salvo que lo pidan, y di siempre de cuál hablas.
- Para horarios di la hora como rango (ej. 13:00–13:59). Si hay ventas sin hora registrada (sin_hora), menciónalo.
- Promo vs suelta: usa promo_vs_suelta de ventas_por_horario (no supongas recetas). Las unidades totales de un producto YA incluyen las que van dentro de combos; no sumes los packs encima. Si hay unidades sueltas en boletas con combos sin receta, advierte que podrían ser parte de esos combos.
- Para "qué bajó / qué subió" usa comparar_periodos agrupando por familia y luego por producto si aporta.

Formato de la respuesta (markdown, en español):
1. Un título corto (###).
2. Resumen de 2 a 3 frases con la respuesta directa y las cifras clave.
3. Tabla(s) markdown con los datos relevantes (no más de 15 filas por tabla).
4. "Hallazgos": 2 a 5 viñetas concretas (qué subió, qué bajó, cuánto).
5. Si corresponde, una línea final "A revisar:" con advertencias (datos incompletos, días sin ventas, etc.).
Sé breve y concreto: lo leen dueños de la empresa."""


DIAS_ES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _herramientas_api(extra: Optional[List[dict]] = None) -> List[dict]:
    tools = [dict(t) for t in HERRAMIENTAS + list(extra or [])]
    # Caché de instrucciones + herramientas: se reusa en cada vuelta de la misma pregunta.
    tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}
    return tools


def _llamar_api(cfg: dict, system: str, mensajes: List[dict], extra_tools: Optional[List[dict]] = None,
                max_tokens: Optional[int] = None, usar_tools: bool = True) -> dict:
    cuerpo = {
        "model": cfg["modelo"],
        "max_tokens": max_tokens or MAX_TOKENS_RESPUESTA,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": mensajes,
    }
    if usar_tools:
        cuerpo["tools"] = _herramientas_api(extra_tools)
    return _post_api(cfg, cuerpo)


def _post_api(cfg: dict, cuerpo: dict) -> dict:
    r = requests.post(
        API_URL,
        headers={
            "x-api-key": cfg["clave"],
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        },
        json=cuerpo,
        timeout=TIMEOUT_SEG,
    )
    if r.status_code != 200:
        try:
            detalle = r.json().get("error", {}).get("message") or r.text[:300]
        except Exception:
            detalle = r.text[:300]
        if r.status_code in (401, 403):
            raise RuntimeError(f"La clave de API no es válida o no tiene permiso ({detalle}).")
        if r.status_code == 400 and "credit" in detalle.lower():
            raise RuntimeError("La cuenta de API no tiene saldo (créditos). Revisa la consola de Claude.")
        if r.status_code == 429:
            raise RuntimeError("La API está limitando la frecuencia de consultas. Intenta en un minuto.")
        raise RuntimeError(f"Error de la API ({r.status_code}): {detalle}")
    return r.json()


def _resumen_resultado(res: dict) -> str:
    """Texto breve para mostrar en 'Datos usados'."""
    if "error" in res:
        return "Error: " + str(res["error"])
    partes = []
    for k in ("total_neto", "total_neto_a", "total_neto_b", "ticket_promedio", "boletas"):
        if k in res:
            partes.append(f"{k}={res[k]:,}".replace(",", "."))
    if "filas" in res:
        partes.append(f"{len(res['filas'])} filas")
    if "sucursales" in res:
        partes.append(f"{len(res['sucursales'])} sucursales")
    return ", ".join(partes) or "ok"


def responder(pregunta: str, hoy: Optional[date] = None, empresa: str = "comercial") -> dict:
    """
    Responde una pregunta. Devuelve:
    {respuesta_md, pasos:[{herramienta, parametros, resultado, resumen}], uso:{...},
     costo_usd, modelo, simulacion, segundos}
    """
    cfg = configuracion()
    hoy = hoy or _zona_chile_hoy()
    t0 = time.time()
    if cfg["simulacion"]:
        out = _simular(pregunta, hoy)
        out.update({"modelo": cfg["modelo"], "simulacion": True, "segundos": round(time.time() - t0, 1)})
        return out

    empresa = "agricola" if empresa == "agricola" else "comercial"
    cat = catalogo(hoy, empresa=empresa)
    system = _instrucciones(hoy, cat, empresa)
    mensajes: List[dict] = [{"role": "user", "content": pregunta}]
    out = _bucle(cfg, system, mensajes, empresa)
    out["segundos"] = round(time.time() - t0, 1)
    return out


def _bucle(cfg: dict, system: str, mensajes: List[dict], empresa: str = "comercial",
           extra_tools: Optional[List[dict]] = None, ejecutar_extra=None,
           max_vueltas: int = MAX_VUELTAS, max_tokens: Optional[int] = None) -> dict:
    """Conversa con Claude ejecutando herramientas hasta la respuesta final."""
    extra_nombres = {t["name"] for t in (extra_tools or [])}
    pasos: List[dict] = []
    uso = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    texto_final = ""

    for _ in range(max_vueltas + 1):
        resp = _llamar_api(cfg, system, mensajes, extra_tools, max_tokens)
        for k in uso:
            uso[k] += int((resp.get("usage") or {}).get(k) or 0)
        contenido = resp.get("content") or []
        textos = [b.get("text", "") for b in contenido if b.get("type") == "text"]
        llamadas = [b for b in contenido if b.get("type") == "tool_use"]
        if resp.get("stop_reason") != "tool_use" or not llamadas:
            texto_final = "\n".join(t for t in textos if t).strip()
            break
        if len(pasos) >= max_vueltas:
            texto_final = "\n".join(textos).strip() or "No pude completar el análisis con las consultas permitidas. Intenta acotar la pregunta."
            break
        mensajes.append({"role": "assistant", "content": contenido})
        resultados = []
        for ll in llamadas:
            nombre = ll.get("name")
            if nombre in extra_nombres and ejecutar_extra:
                res = ejecutar_extra(nombre, ll.get("input") or {})
            else:
                res = ejecutar_herramienta(nombre, ll.get("input") or {}, empresa_defecto=empresa)
            pasos.append({
                "herramienta": nombre,
                "parametros": ll.get("input") or {},
                "resumen": _resumen_resultado(res),
                "resultado": res,
            })
            resultados.append({
                "type": "tool_result",
                "tool_use_id": ll.get("id"),
                "content": json.dumps(res, ensure_ascii=False, default=str),
                **({"is_error": True} if "error" in res else {}),
            })
        mensajes.append({"role": "user", "content": resultados})

    return {
        "respuesta_md": texto_final or "(Sin respuesta)",
        "pasos": pasos,
        "uso": uso,
        "costo_usd": costo_usd(cfg["modelo"], uso),
        "modelo": cfg["modelo"],
        "simulacion": False,
    }


# ---------------------------------------------------------------------------
# Modo simulación (sin API): interpreta lo básico de la pregunta y usa las mismas herramientas.
# ---------------------------------------------------------------------------

def _fold(s: str) -> str:
    import unicodedata

    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _clp(n) -> str:
    try:
        v = int(round(float(n)))
    except (TypeError, ValueError):
        return "—"
    return ("-" if v < 0 else "") + "$" + f"{abs(v):,}".replace(",", ".")


def _pct(v) -> str:
    return "—" if v is None else f"{v:+.1f}%".replace(".", ",")


def _detectar(pregunta: str, opciones: List[str]) -> Optional[str]:
    q = " " + re.sub(r"[^a-z0-9]+", " ", _fold(pregunta)) + " "
    mejor = None
    for o in opciones:
        claves = {re.sub(r"[^a-z0-9]+", " ", _fold(o)).strip()}
        claves |= {w for w in claves for w in w.split() if len(w) >= 4}
        for c in sorted(claves, key=len, reverse=True):
            if c and f" {c} " in q:
                if mejor is None or len(c) > len(mejor[1]):
                    mejor = (o, c)
                break
    return mejor[0] if mejor else None


def _periodo(pregunta: str, hoy: date, ultimo: date):
    q = _fold(pregunta)
    lunes = hoy - timedelta(days=hoy.weekday())
    if "semana pasada" in q or "ultima semana" in q:
        return lunes - timedelta(days=7), lunes - timedelta(days=1), "la semana pasada"
    if "esta semana" in q:
        return lunes, min(hoy, ultimo), "esta semana"
    if "mes pasado" in q:
        fin = hoy.replace(day=1) - timedelta(days=1)
        return fin.replace(day=1), fin, "el mes pasado"
    if "este mes" in q:
        return hoy.replace(day=1), min(hoy, ultimo), "este mes"
    if "ano pasado" in q:
        return date(hoy.year - 1, 1, 1), date(hoy.year - 1, 12, 31), f"el año {hoy.year - 1}"
    if "este ano" in q or "lo que va" in q or "lleva" in q:
        return date(hoy.year, 1, 1), min(hoy, ultimo), f"lo que va de {hoy.year}"
    return lunes - timedelta(days=7), lunes - timedelta(days=1), "la semana pasada"


def _simular(pregunta: str, hoy: date) -> dict:
    pasos = []

    def usar(nombre, **kw):
        res = ejecutar_herramienta(nombre, kw)
        pasos.append({"herramienta": nombre, "parametros": kw, "resumen": _resumen_resultado(res), "resultado": res})
        return res

    cat = usar("catalogo")
    if not cat.get("datos_hasta"):
        return _sim_fin("### Sin datos\nNo hay ventas cargadas.", pasos)
    ultimo = datetime.strptime(cat["datos_hasta"], "%Y-%m-%d").date()
    suc = _detectar(pregunta, cat["sucursales"])
    fam = _detectar(pregunta, cat["familias"])
    q = _fold(pregunta)
    filtros = {k: v for k, v in (("sucursal", suc), ("familia", fam)) if v}
    titulo_suc = f" — {suc}" if suc else ""

    if "compar" in q or "bajo" in q or "cayo" in q or ("ano pasado" in q and ("este ano" in q or "lleva" in q or "lo que va" in q)):
        b0, b1 = date(ultimo.year, 1, 1), ultimo
        try:
            a0, a1 = b0.replace(year=b0.year - 1), b1.replace(year=b1.year - 1)
        except ValueError:  # 29-feb
            a0, a1 = b0.replace(year=b0.year - 1), b1.replace(year=b1.year - 1, day=28)
        tot = usar("comparar_periodos", a_desde=str(a0), a_hasta=str(a1), b_desde=str(b0), b_hasta=str(b1),
                   agrupar_por="familia", orden="caida", limite=12, **filtros)
        prod = usar("comparar_periodos", a_desde=str(a0), a_hasta=str(a1), b_desde=str(b0), b_hasta=str(b1),
                    agrupar_por="producto", orden="caida", limite=8, **filtros)
        if "error" in tot:
            return _sim_fin("### No se pudo comparar\n" + tot["error"], pasos)
        filas = "\n".join(
            f"| {r['grupo']} | {_clp(r['neto_a'])} | {_clp(r['neto_b'])} | {_clp(r['diferencia'])} | {_pct(r['variacion_pct'])} |"
            for r in tot["filas"]
        )
        bajas = [r for r in prod.get("filas", []) if r["diferencia"] < 0][:5]
        da, db = tot.get("dias_con_ventas_a", 0), tot.get("dias_con_ventas_b", 0)
        aviso_dias = ""
        if da and db and abs(da - db) > max(3, 0.05 * max(da, db)):
            prom_a, prom_b = tot["total_neto_a"] / da, tot["total_neto_b"] / db
            var_dia = (prom_b - prom_a) / prom_a * 100 if prom_a else None
            aviso_dias = (
                f"\n\n**Ojo:** {a0.year} tiene {da} días con ventas y {b0.year} solo {db}: pueden faltar archivos por subir "
                f"y la variación total está distorsionada. Por día con ventas: {_clp(prom_a)} vs {_clp(prom_b)} ({_pct(var_dia)})."
            )
        hall = "\n".join(f"- **{r['grupo']}**: {_clp(r['diferencia'])} ({_pct(r['variacion_pct'])})" for r in bajas) or "- Sin productos con baja."
        md = f"""### Comparativo {a0.year} vs {b0.year}{titulo_suc}
Del {a0:%d-%m} al {a1:%d-%m} de cada año: {b0.year} suma **{_clp(tot['total_neto_b'])}** contra **{_clp(tot['total_neto_a'])}** en {a0.year}, una diferencia de **{_clp(tot['diferencia'])}** ({_pct(tot['variacion_pct'])}).

| Familia | {a0.year} | {b0.year} | Diferencia | Var. |
|---|---:|---:|---:|---:|
{filas}

**Productos con mayor baja**
{hall}{aviso_dias}

A revisar: comparación del mismo rango de días; datos cargados hasta el {ultimo:%d-%m-%Y}."""
        return _sim_fin(md, pasos)

    d0, d1, etiqueta = _periodo(pregunta, hoy, ultimo)
    agr = "familia" if suc else "sucursal"
    res = usar("ventas", desde=str(d0), hasta=str(d1), agrupar_por=agr, limite=12, **filtros)
    if "error" in res:
        return _sim_fin("### No se pudo consultar\n" + res["error"], pasos)
    tk = usar("ticket_promedio", desde=str(d0), hasta=str(d1), **filtros)
    filas = "\n".join(
        f"| {r['grupo']} | {_clp(r['neto'])} | {str(r['pct_del_total']).replace('.', ',')}% |"
        for r in res.get("filas", [])
    )
    aviso = f"\n\nA revisar: hay ventas cargadas solo hasta el {ultimo:%d-%m-%Y}." if d1 > ultimo else ""
    boletas_txt = _clp(tk.get("boletas", 0))[1:]
    md = f"""### Ventas de {etiqueta}{titulo_suc}
Del {d0:%d-%m-%Y} al {d1:%d-%m-%Y} se vendieron **{_clp(res['total_neto'])}** netos en {res['dias_con_ventas']} días con ventas. Ticket promedio: **{_clp(tk.get('ticket_promedio', 0))}** ({boletas_txt} boletas).

| {agr.capitalize()} | Neto | % del total |
|---|---:|---:|
{filas}{aviso}"""
    return _sim_fin(md, pasos)


def _sim_fin(md: str, pasos: List[dict]) -> dict:
    # Estimación de lo que costaría con la API real (≈4 caracteres por token).
    datos = sum(len(json.dumps(p["resultado"], ensure_ascii=False, default=str)) for p in pasos)
    base = 2600  # instrucciones + definición de herramientas
    vueltas = max(1, len(pasos))
    entrada = int(base * (vueltas + 1) + datos / 4 * 1.5)
    salida = int(len(md) / 4) + 150 * vueltas
    uso = {"input_tokens": entrada, "output_tokens": salida, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    nota = "\n\n---\n*Modo simulación: respuesta armada por reglas simples (sin IA) con los mismos datos que usaría Claude.*"
    return {
        "respuesta_md": md + nota,
        "pasos": pasos,
        "uso": uso,
        "costo_usd": costo_usd(configuracion()["modelo"], uso),
    }
