"""Consultas IA: preguntas en lenguaje natural sobre las ventas (directorio)."""
from __future__ import annotations

import json

from flask import Blueprint, jsonify, render_template, request, session

from utils.auth import login_requerido, permiso_modulo

consultas_bp = Blueprint("consultas", __name__, url_prefix="/consultas")

EJEMPLOS_AGRICOLA = [
    "¿Cuánto vendió la Agrícola el mes pasado por canal?",
    "Compara las ventas de la Agrícola de este año con el año pasado y dime qué bajó",
    "¿Cuáles son los 10 productos más vendidos de la Agrícola este año?",
    "¿A qué hora se vende más en la Agrícola?",
]

EJEMPLOS = [
    "¿Cuánto vendimos la semana pasada?",
    "Compara Esc.Militar del año pasado con lo que lleva este año y dime qué bajó y cuánto",
    "¿Cuáles fueron los 10 productos más vendidos el mes pasado?",
    "¿Cómo va el ticket promedio por sucursal este mes?",
    "¿Qué día de la semana vende más Plaza Egaña?",
]


def _es_super() -> bool:
    from utils.auth import tiene_permiso

    return tiene_permiso(session.get("rol"), "*") or session.get("rol") == "superusuario"


@consultas_bp.route("/")
@login_requerido
@permiso_modulo("consultas")
def index():
    from utils.consultas_db import gasto_mes_usd, listar, tope_mensual_usd
    from utils.consultas_ia import configuracion

    cfg = configuracion()
    usuario = session.get("usuario")
    try:
        historial = listar(None if _es_super() else usuario, limite=25)
        gasto = gasto_mes_usd()
        error_db = None
    except Exception as e:
        historial, gasto, error_db = [], 0.0, str(e)
    return render_template(
        "consultas/index.html",
        simulacion=cfg["simulacion"],
        modelo=cfg["modelo"],
        historial=historial,
        gasto_mes=gasto,
        tope_mes=tope_mensual_usd(),
        ejemplos=EJEMPLOS,
        ejemplos_agricola=EJEMPLOS_AGRICOLA,
        ver_todos=_es_super(),
        error_db=error_db,
    )


@consultas_bp.route("/preguntar", methods=["POST"])
@login_requerido
@permiso_modulo("consultas")
def preguntar():
    from utils.consultas_db import consultas_hoy, gasto_mes_usd, guardar, max_diarias_usuario, tope_mensual_usd
    from utils.consultas_ia import configuracion, responder

    data = request.get_json(silent=True) or {}
    pregunta = (data.get("pregunta") or "").strip()
    if len(pregunta) < 4:
        return jsonify({"ok": False, "error": "Escribe una pregunta."}), 400
    if len(pregunta) > 1500:
        return jsonify({"ok": False, "error": "La pregunta es muy larga (máx. 1.500 caracteres)."}), 400

    empresa = "agricola" if (data.get("empresa") or "").lower().startswith("agri") else "comercial"
    texto_guardado = ("[Agrícola] " + pregunta) if empresa == "agricola" else pregunta
    usuario = session.get("usuario") or "desconocido"
    cfg = configuracion()
    if not cfg["simulacion"]:
        if gasto_mes_usd() >= tope_mensual_usd():
            return jsonify({"ok": False, "error": f"Se alcanzó el tope de gasto del mes (USD {tope_mensual_usd():.2f})."}), 429
        if consultas_hoy(usuario) >= max_diarias_usuario():
            return jsonify({"ok": False, "error": "Alcanzaste el máximo de consultas de hoy."}), 429

    try:
        resultado = responder(pregunta, empresa=empresa)
    except Exception as e:
        guardar(usuario, texto_guardado, {"modelo": cfg["modelo"], "simulacion": cfg["simulacion"]}, error=str(e))
        return jsonify({"ok": False, "error": str(e)}), 502

    cid = guardar(usuario, texto_guardado, resultado)
    return jsonify({
        "ok": True,
        "id": cid,
        "empresa": empresa,
        "pregunta_guardada": texto_guardado,
        "respuesta_md": resultado["respuesta_md"],
        "pasos": [{k: p[k] for k in ("herramienta", "parametros", "resumen")} for p in resultado["pasos"]],
        "uso": resultado["uso"],
        "costo_usd": resultado["costo_usd"],
        "modelo": resultado["modelo"],
        "simulacion": resultado["simulacion"],
        "segundos": resultado.get("segundos"),
    })


@consultas_bp.route("/<int:consulta_id>")
@login_requerido
@permiso_modulo("consultas")
def ver(consulta_id):
    from utils.consultas_db import obtener

    c = obtener(consulta_id)
    if not c or (not _es_super() and c.get("usuario") != session.get("usuario")):
        return jsonify({"ok": False, "error": "No encontrada."}), 404
    try:
        pasos = json.loads(c.get("pasos_json") or "[]")
    except ValueError:
        pasos = []
    return jsonify({
        "ok": True,
        "id": c["id"],
        "pregunta": c["pregunta"],
        "respuesta_md": c.get("respuesta_md") or (f"**Error:** {c['error']}" if c.get("error") else ""),
        "pasos": [{k: p.get(k) for k in ("herramienta", "parametros", "resumen")} for p in pasos],
        "uso": {"input_tokens": c["tokens_entrada"], "output_tokens": c["tokens_salida"], "cache": c["tokens_cache"]},
        "costo_usd": float(c["costo_usd"] or 0),
        "modelo": c.get("modelo"),
        "simulacion": bool(c.get("simulacion")),
        "segundos": float(c["segundos"]) if c.get("segundos") is not None else None,
        "creado_at": str(c.get("creado_at")),
    })
