"""
Agrupa canales (canal_norm) en tipos de pago para reportes (Efectivo, Redelcom, Delivery…).
Persistencia: instance/arqueo_tipos_pago.json
"""
import copy
import json
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from utils.arqueo_caja_import import normalizar_canal

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_INSTANCE = os.path.join(_BASE, "instance")
_CONFIG_PATH = os.path.join(_INSTANCE, "arqueo_tipos_pago.json")


def _ensure_dir() -> None:
    os.makedirs(_INSTANCE, exist_ok=True)


def _leer_disco() -> Dict[str, Any]:
    if not os.path.exists(_CONFIG_PATH):
        return {"grupos": []}
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"grupos": []}
        if "grupos" not in data or not isinstance(data["grupos"], list):
            data["grupos"] = []
        return data
    except Exception:
        return {"grupos": []}


# Cache en memoria por mtime (antes se leía el JSON en cada fila del reporte).
_cache_lock = threading.Lock()
_cache: Dict[str, Any] = {"key": None, "data": None, "mapa": {}}


def _cfg_cache() -> Tuple[Dict[str, Any], Dict[str, Tuple[str, str, int]]]:
    try:
        st = os.stat(_CONFIG_PATH)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    with _cache_lock:
        if _cache["data"] is not None and _cache["key"] == key:
            return _cache["data"], _cache["mapa"]
        data = _leer_disco()
        m = {}
        for g in data.get("grupos", []):
            gid = g.get("id") or ""
            label = g.get("label") or gid
            sort = g.get("sort", 9999)
            for cn in g.get("canales") or []:
                m[cn] = (gid, label, sort)
        _cache.update(key=key, data=data, mapa=m)
        return data, m


def load_tipos_pago_config() -> Dict[str, Any]:
    _ensure_dir()
    return copy.deepcopy(_cfg_cache()[0])


def save_tipos_pago_config(data: Dict[str, Any]) -> None:
    _ensure_dir()
    out = {"grupos": normalizar_grupos_config(data.get("grupos", []))}
    with open(_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    with _cache_lock:
        _cache.update(key=None, data=None, mapa={})


def normalizar_grupos_config(grupos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen_ids = set()
    seen_canales = set()
    out = []
    for g in grupos:
        if not isinstance(g, dict):
            continue
        gid = (g.get("id") or "").strip().lower().replace(" ", "_")[:40]
        if not gid or gid in seen_ids:
            continue
        label = (g.get("label") or gid).strip()[:80]
        try:
            sort = int(g.get("sort", 9999))
        except (TypeError, ValueError):
            sort = 9999
        canales_raw = g.get("canales") or []
        if isinstance(canales_raw, str):
            canales_raw = [c.strip() for c in canales_raw.split(",") if c.strip()]
        canales_norm = []
        for c in canales_raw:
            cn = normalizar_canal(c)
            if cn and cn not in seen_canales:
                seen_canales.add(cn)
                canales_norm.append(cn)
        seen_ids.add(gid)
        out.append({"id": gid, "label": label, "sort": sort, "canales": canales_norm})
    out.sort(key=lambda x: (x["sort"], x["label"].lower()))
    return out


def _mapa_canal_a_grupo() -> Dict[str, Tuple[str, str, int]]:
    """canal_norm -> (grupo_id, grupo_label, sort). No mutar lo devuelto."""
    return _cfg_cache()[1]


def resolver_tipo_pago(canal_norm: str, etiqueta_fallback: str = "") -> Tuple[str, str, int]:
    """
    Devuelve (tipo_id, tipo_label, sort).
    Si el canal no está en un grupo configurado, el tipo es el propio canal.
    """
    cn = canal_norm or ""
    m = _mapa_canal_a_grupo()
    if cn in m:
        gid, label, sort = m[cn]
        return gid, label, sort
    fb = (etiqueta_fallback or cn).strip() or cn
    return cn, fb, 9999


def listar_grupos_para_ui() -> List[Dict[str, Any]]:
    return load_tipos_pago_config().get("grupos", [])
