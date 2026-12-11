"""
Consultas IA — Proyectos: hilos de conversación que se guardan y se retoman.

Cada proyecto tiene:
  - contexto: supuestos y datos fijados (los edita el usuario; Claude agrega con `anotar_supuesto`).
  - resumen: resumen automático de los mensajes antiguos (para no reenviar todo el hilo).
  - mensajes: pregunta / respuesta (solo texto; los resultados de herramientas no se reenvían).

En cada pregunta Claude recibe: instrucciones + contexto + resumen + últimos VENTANA mensajes.
Tablas en `utils/consultas_db.py` (se crean solas).
"""

from __future__ import annotations

import json
import time
from datetime import date
from typing import Dict, List, Optional

from utils.consultas_db import _conn

VENTANA = 12            # mensajes recientes que se reenvían tal cual (6 preguntas + 6 respuestas)
RESUMIR_DESDE = 8       # mensajes fuera de la ventana sin resumir que gatillan un nuevo resumen
MODELO_RESUMEN = "claude-haiku-5-5"
MAX_CONTEXTO = 8000
MAX_TOKENS_PROYECTO = 4000
MAX_VUELTAS_PROYECTO = 14

HERRAMIENTA_SUPUESTO = {
    "name": "anotar_supuesto",
    "description": (
        "Guarda en el CONTEXTO del proyecto un dato, supuesto o decisión que el usuario acaba de fijar "
        "(ej. 'Arriendo del local nuevo: $2.200.000 + IVA', 'Administración no se considera'). Úsala solo "
        "cuando el usuario afirma algo que debe valer para el resto del proyecto, no para tus estimaciones."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"texto": {"type": "string", "description": "Una línea, clara y con cifras."}},
        "required": ["texto"],
    },
}


# ---------------------------------------------------------------------------
# Base de datos
# ---------------------------------------------------------------------------

def crear(usuario: str, nombre: str, empresa: str = "comercial", contexto: str = "") -> int:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO consultas_proyecto (usuario, nombre, empresa, contexto) VALUES (%s,%s,%s,%s)",
                (usuario, nombre[:160], empresa, (contexto or "")[:MAX_CONTEXTO]),
            )
            nid = cur.lastrowid
        conn.commit()
        return int(nid)
    finally:
        conn.close()


def listar(usuario: Optional[str]) -> List[dict]:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sql = (
                "SELECT p.id, p.usuario, p.nombre, p.empresa, p.actualizado_at, "
                "  (SELECT COUNT(*) FROM consultas_proyecto_msg m WHERE m.proyecto_id = p.id AND m.rol = 'user') AS preguntas, "
                "  (SELECT COALESCE(SUM(costo_usd),0) FROM consultas_proyecto_msg m WHERE m.proyecto_id = p.id) AS costo_usd "
                "FROM consultas_proyecto p WHERE p.archivado = 0 {} ORDER BY p.actualizado_at DESC LIMIT 100"
            )
            if usuario:
                cur.execute(sql.format("AND p.usuario = %s"), (usuario,))
            else:
                cur.execute(sql.format(""), ())
            return list(cur.fetchall())
    finally:
        conn.close()


def obtener(pid: int) -> Optional[dict]:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM consultas_proyecto WHERE id = %s AND archivado = 0", (pid,))
            return cur.fetchone()
    finally:
        conn.close()


def mensajes(pid: int) -> List[dict]:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, rol, contenido, pasos_json, costo_usd, segundos, error, creado_at "
                "FROM consultas_proyecto_msg WHERE proyecto_id = %s ORDER BY id",
                (pid,),
            )
            return list(cur.fetchall())
    finally:
        conn.close()


def _insertar_msg(pid: int, usuario: str, rol: str, contenido: str, r: Optional[dict] = None,
                  error: Optional[str] = None) -> int:
    r = r or {}
    uso = r.get("uso") or {}
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO consultas_proyecto_msg (proyecto_id, usuario, rol, contenido, pasos_json, modelo,
                    tokens_entrada, tokens_salida, tokens_cache, costo_usd, segundos, error)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                (
                    pid, usuario, rol, contenido,
                    json.dumps(r.get("pasos") or [], ensure_ascii=False, default=str) if r else None,
                    r.get("modelo"),
                    int(uso.get("input_tokens", 0)),
                    int(uso.get("output_tokens", 0)),
                    int(uso.get("cache_read_input_tokens", 0)) + int(uso.get("cache_creation_input_tokens", 0)),
                    float(r.get("costo_usd") or 0),
                    r.get("segundos"),
                    (error or "")[:500] or None,
                ),
            )
            nid = cur.lastrowid
            cur.execute("UPDATE consultas_proyecto SET actualizado_at = NOW() WHERE id = %s", (pid,))
        conn.commit()
        return int(nid)
    finally:
        conn.close()


def actualizar(pid: int, **campos) -> None:
    permitidos = {"nombre", "contexto", "resumen", "resumen_hasta_id", "archivado", "empresa"}
    sets = {k: v for k, v in campos.items() if k in permitidos}
    if not sets:
        return
    if "contexto" in sets:
        sets["contexto"] = (sets["contexto"] or "")[:MAX_CONTEXTO]
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE consultas_proyecto SET " + ", ".join(f"{k} = %s" for k in sets) + " WHERE id = %s",
                (*sets.values(), pid),
            )
        conn.commit()
    finally:
        conn.close()


def _registrar_costo_resumen(pid: int, usuario: str, r: dict) -> None:
    """El resumen automático también cuesta: queda como mensaje 'sistema' (no se muestra en el hilo)."""
    _insertar_msg(pid, usuario, "sistema", "(resumen automático del hilo)", r)


# ---------------------------------------------------------------------------
# Conversación
# ---------------------------------------------------------------------------

def _instrucciones_proyecto(base: str, p: dict) -> str:
    contexto = (p.get("contexto") or "").strip() or "(sin supuestos todavía)"
    resumen = (p.get("resumen") or "").strip() or "(es el comienzo de la conversación)"
    return f"""{base}

=== MODO PROYECTO ===
Estás en un PROYECTO de análisis que el usuario retoma en varias conversaciones. Proyecto: «{p.get('nombre')}».

CONTEXTO Y SUPUESTOS FIJADOS (valen para todo el proyecto; si algo nuevo los contradice, pregúntalo):
{contexto}

RESUMEN DE LA CONVERSACIÓN ANTERIOR:
{resumen}

Herramientas adicionales: estado_resultados, detalle_cuentas y fabrica_empanadas (mayor contable por centro de
costo, con los mismos prorrateos del Informe Gerencial), calcular (calculadora exacta) y anotar_supuesto.

Reglas del modo proyecto (mandan sobre el formato de consultas rápidas):
- Distingue siempre DATOS REALES (mayor contable, ventas POS) de SUPUESTOS (del usuario o tuyos). En cada
  escenario muestra una tabla de supuestos: supuesto | valor | origen (dato real / usuario / estimación tuya).
- Toda cifra de un escenario se calcula con la herramienta calcular. No hagas aritmética de memoria.
- Si faltan supuestos clave, pide solo los mínimos y propone valores de referencia basados en los datos.
- Cuando el usuario fije un dato o decisión que deba valer para el resto del proyecto, guárdalo con anotar_supuesto.
- El mayor contable es mensual y llega con desfase; dilo cuando uses meses recientes.
- Ventas del mayor por sucursal pueden incluir ventas especiales (eventos) que no son de caja: compáralas con las
  ventas POS (herramienta ventas) y avisa diferencias grandes.
- Puedes extenderte más que en una consulta rápida, pero ordenado: título, respuesta directa, tablas,
  supuestos, conclusión y "Próximos pasos" (qué dato falta o qué conviene simular después)."""


def _historial_api(msgs: List[dict], desde_id: int) -> List[dict]:
    """Mensajes user/assistant posteriores al resumen, como turnos de la API (alternando)."""
    out: List[dict] = []
    for m in msgs:
        if m["id"] <= desde_id or m["rol"] not in ("user", "assistant") or m.get("error"):
            continue
        rol = m["rol"]
        texto = m["contenido"] or ""
        if out and out[-1]["role"] == rol:
            out[-1]["content"] += "\n\n" + texto
        else:
            out.append({"role": rol, "content": texto})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def _resumir_si_hace_falta(cfg: dict, p: dict, msgs: List[dict], usuario: str) -> dict:
    """Si hay demasiados mensajes fuera de la ventana, los integra al resumen (modelo económico)."""
    from utils.consultas_ia import _post_api, costo_usd

    utiles = [m for m in msgs if m["rol"] in ("user", "assistant") and not m.get("error")]
    fuera = [m for m in utiles[:-VENTANA] if m["id"] > int(p.get("resumen_hasta_id") or 0)] if len(utiles) > VENTANA else []
    if len(fuera) < RESUMIR_DESDE:
        return p
    texto = "\n\n".join(f"[{'USUARIO' if m['rol'] == 'user' else 'ANALISTA'}]\n{m['contenido']}" for m in fuera)
    cuerpo = {
        "model": MODELO_RESUMEN,
        "max_tokens": 1500,
        "system": (
            "Resumes conversaciones de análisis de negocio en español. Conserva TODAS las cifras clave, supuestos, "
            "decisiones, escenarios evaluados con sus resultados, y preguntas pendientes. Máximo 450 palabras, "
            "en viñetas agrupadas por tema. No inventes nada."
        ),
        "messages": [{
            "role": "user",
            "content": f"Resumen anterior:\n{p.get('resumen') or '(ninguno)'}\n\nNuevos mensajes a integrar:\n{texto}\n\n"
                       "Devuelve el resumen actualizado completo.",
        }],
    }
    resp = _post_api({**cfg, "modelo": MODELO_RESUMEN}, cuerpo)
    nuevo = "\n".join(b.get("text", "") for b in resp.get("content") or [] if b.get("type") == "text").strip()
    if not nuevo:
        return p
    uso = resp.get("usage") or {}
    hasta = fuera[-1]["id"]
    actualizar(p["id"], resumen=nuevo, resumen_hasta_id=hasta)
    _registrar_costo_resumen(p["id"], usuario, {"uso": uso, "costo_usd": costo_usd(MODELO_RESUMEN, uso), "modelo": MODELO_RESUMEN})
    return {**p, "resumen": nuevo, "resumen_hasta_id": hasta}


def preguntar(pid: int, usuario: str, pregunta: str, hoy: Optional[date] = None) -> Dict:
    """Agrega la pregunta al hilo, consulta a Claude y guarda la respuesta."""
    from utils.consultas_datos import catalogo
    from utils.consultas_gestion import HERRAMIENTAS_GESTION, ejecutar_gestion
    from utils.consultas_ia import _bucle, _instrucciones, _zona_chile_hoy, configuracion

    p = obtener(pid)
    if not p:
        raise ValueError("Proyecto no encontrado.")
    cfg = configuracion()
    if cfg["simulacion"]:
        raise ValueError("Los proyectos necesitan la clave de API (no funcionan en modo simulación).")
    t0 = time.time()
    hoy = hoy or _zona_chile_hoy()
    empresa = p.get("empresa") or "comercial"

    _insertar_msg(pid, usuario, "user", pregunta)
    msgs = mensajes(pid)
    p = _resumir_si_hace_falta(cfg, p, msgs, usuario)

    supuestos_nuevos: List[str] = []

    def _ejecutar_extra(nombre: str, args: dict) -> dict:
        if nombre == "anotar_supuesto":
            texto = str((args or {}).get("texto") or "").strip()
            if not texto:
                return {"error": "Falta 'texto'."}
            actual = (obtener(pid) or {}).get("contexto") or ""
            nuevo = (actual.rstrip() + "\n- " + texto).strip()
            actualizar(pid, contexto=nuevo)
            supuestos_nuevos.append(texto)
            return {"ok": True, "guardado": texto}
        return ejecutar_gestion(nombre, args)

    cat = catalogo(hoy, empresa=empresa)
    system = _instrucciones_proyecto(_instrucciones(hoy, cat, empresa), p)
    hist = _historial_api(msgs, int(p.get("resumen_hasta_id") or 0))
    if not hist or hist[-1]["role"] != "user":
        hist.append({"role": "user", "content": pregunta})
    try:
        r = _bucle(
            cfg, system, hist, empresa,
            extra_tools=HERRAMIENTAS_GESTION + [HERRAMIENTA_SUPUESTO],
            ejecutar_extra=_ejecutar_extra,
            max_vueltas=MAX_VUELTAS_PROYECTO,
            max_tokens=MAX_TOKENS_PROYECTO,
        )
    except Exception as e:
        _insertar_msg(pid, usuario, "assistant", f"**Error:** {e}", {"modelo": cfg["modelo"]}, error=str(e))
        raise
    r["segundos"] = round(time.time() - t0, 1)
    mid = _insertar_msg(pid, usuario, "assistant", r["respuesta_md"], r)
    return {**r, "id": mid, "supuestos_nuevos": supuestos_nuevos, "contexto": (obtener(pid) or {}).get("contexto")}
